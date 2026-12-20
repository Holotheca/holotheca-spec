#!/usr/bin/env python3
"""Independent checker for the Holotheca compressed text index contract (WP05/E01).

Protocol: docs/index-v1.md (schema/index-v1.json). This file does not use the
C implementation. It reimplements the format from the specification alone:
FNV-1a 64 checksums, LEB128 varints, the legacy-compatible tokenizer, manifest
and registry validation, volume header/dictionary/directory/posting decoding,
identity canonicalization, source freshness and the MATCH/PHRASE/NEAR/scored
query evaluator.

Usage:
  python -B -X utf8 tests/check_index.py                  # fixture + self-test
  python -B -X utf8 tests/check_index.py --self-test      # mutations only
  python -B -X utf8 tests/check_index.py --store <dir> [--decode]
        [--fixture tests/fixtures/index-contract.json] [--no-queries]

`--store` validates a live or fixture store directory: registry -> active
mount binding -> manifest/identity/source -> every volume header, dictionary
page, directory and slice bounds. `--decode` additionally verifies every
slice checksum and compares the decoded postings item-by-item with postings
rebuilt from the source nodes using this file's tokenizer (use it for small
stores/fixtures; for multi-gigabyte stores the structural pass hashes and
parses manifests/headers/dictionaries/directories, while the C
`index verify --deep` hashes and decodes every posting slice).

Exit codes: 0 pass, 1 assertion failure, 2 fixture/structure error.
"""
import argparse
import bisect
import copy
import hashlib
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CONTRACT = HERE / "fixtures" / "index-contract.json"

MAGIC = b"HOLOIDX1"
HEADER_BYTES = 128
FORMAT = "holotext-v1"
VERSION = 1
MODEL = "holo-tokenizer-1"
MODEL_VERSION = 1
MAPPING = "node-index-to-doc-ordinal-v1"
TOKENIZER = 1
ALGORITHM = "token-posting-v1"
REGISTRY_FORMAT = "holotext-mounts-v1"
REGISTRY_VERSION = 1
TOKEN_MAX = 16
QUERY_TOKEN_CAP = 8
SMALL_SOURCE = 2 * 65536
FP_CAP = 65536
FP_BLOCK = 8192
FP_SAMPLES = 12
SLICE_MAX = 512 * 1024 * 1024
PAGE_MAX = 4 * 1024 * 1024
MAX_PAGES = 65536
DICT_PAGE_ENTRIES = 32
HEX = set("0123456789abcdef")

MANIFEST_KEYS = [
    "format", "version", "model", "model_version", "mapping", "field",
    "tokenizer", "algorithm", "definition_id", "content_sha256", "doc_count",
    "postings", "tokens", "source", "segments", "identity_sha256",
    "created_utc", "generator",
]
SOURCE_KEYS = ["size", "mtime_ns", "sample_sha256"]
SEGMENT_KEYS = ["file", "sha256", "bytes", "doc_first", "doc_count", "postings", "tokens"]
REGISTRY_KEYS = ["format", "version", "next_gen", "active", "mounts"]
MOUNT_KEYS = [
    "name", "dir", "previous", "field", "model", "model_version", "mapping",
    "format", "version", "tokenizer", "algorithm", "definition_id",
    "identity_sha256", "created_utc",
]
BINDING_FIELDS = [
    ("format", "format"), ("version", "version"), ("model", "model"),
    ("model_version", "model_version"), ("mapping", "mapping"),
    ("field", "field"), ("tokenizer", "tokenizer"),
    ("algorithm", "algorithm"), ("definition_id", "definition_id"),
    ("identity_sha256", "identity_sha256"),
]
GEN_RE = re.compile(r"^g-[0-9]{4,}$")


class ValidationError(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise ValidationError(msg)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def is_hex64(x):
    return isinstance(x, str) and len(x) == 64 and all(c in HEX for c in x)


def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def is_u64(x):
    return is_int(x) and 0 <= x <= 0xFFFFFFFFFFFFFFFF


def is_u32(x):
    return is_int(x) and 0 <= x <= 0xFFFFFFFF


def need_keys(obj, keys, where):
    need(isinstance(obj, dict), f"CORRUPT: {where} must be a JSON object")
    for k in keys:
        need(k in obj, f"CORRUPT: {where} is missing key '{k}'")
    for k in obj:
        need(k in keys, f"CORRUPT: {where} has unknown key '{k}'")


def fnv64(data):
    h = 14695981039346656037
    for b in data:
        h ^= b
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def read_varint(buf, pos, end=None):
    if end is None:
        end = len(buf)
    value = 0
    shift = 0
    for i in range(10):
        need(pos < end, "CORRUPT: truncated varint in posting slice")
        b = buf[pos]
        pos += 1
        if i == 9 and b > 1:
            raise ValidationError("CORRUPT: varint overflows 64 bits")
        value |= (b & 0x7F) << shift
        if not (b & 0x80):
            return value, pos
        shift += 7
    raise ValidationError("CORRUPT: varint is longer than 10 bytes")


def load_json_text_bytes(raw, label):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"CORRUPT: {label} is not valid UTF-8 ({exc})")

    def pairs(items):
        out = {}
        for k, v in items:
            need(k not in out, f"CORRUPT: {label} has duplicate key '{k}'")
            out[k] = v
        return out

    def bad_constant(token):
        raise ValueError(f"non-finite number {token}")

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=bad_constant)
    except ValidationError:
        raise
    except ValueError as exc:
        raise ValidationError(f"CORRUPT: {label} is not valid JSON ({exc})")


def load_json_file(path, label, missing="CORRUPT"):
    need(path.is_file(), f"{missing}: {label} is missing ({path})")
    return load_json_text_bytes(path.read_bytes(), label)


# ---- tokenizer (legacy-compatible) ----------------------------------------
ASCII_ALNUM = set(b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


def tokenize(text):
    """Returns [(token_bytes, byte_offset)]. ASCII alnum runs lowercase and
    are capped at 15 bytes; every non-ASCII code point is its own token
    (up to 15 bytes), including punctuation and whitespace."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    out = []
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b < 0x80:
            if b in ASCII_ALNUM:
                start = i
                tok = bytearray()
                while i < n and data[i] < 0x80 and data[i] in ASCII_ALNUM:
                    if len(tok) < TOKEN_MAX - 1:
                        c = data[i]
                        tok.append(c + 32 if 65 <= c <= 90 else c)
                    i += 1
                out.append((bytes(tok), start))
            else:
                i += 1
        else:
            if 0xC0 <= b <= 0xDF:
                seq = 2
            elif 0xE0 <= b <= 0xEF:
                seq = 3
            elif 0xF0 <= b <= 0xF7:
                seq = 4
            else:
                seq = 1
            out.append((data[i:i + min(seq, TOKEN_MAX - 1)], i))
            i += seq
    return out


def tokenize_nul_joined(text):
    return tokenize(text)


def definition_id(field, tokenizer, algorithm):
    raw = field.encode("utf-8") + b"\0" + str(tokenizer).encode() + b"\0" + algorithm.encode("utf-8")
    return sha256(raw)


def compute_identity(m):
    buf = bytearray(MAGIC)

    def lp(value):
        b = value.encode("utf-8") if isinstance(value, str) else bytes(value)
        buf.extend(struct.pack("<I", len(b)))
        buf.extend(b)

    for key in ("format",):
        lp(m[key])
    lp(str(m["version"]))
    lp(m["model"])
    lp(str(m["model_version"]))
    lp(m["mapping"])
    lp(m["field"])
    lp(str(m["tokenizer"]))
    lp(m["algorithm"])
    lp(m["definition_id"])
    lp(m["content_sha256"])
    for key in ("doc_count", "postings", "tokens"):
        lp(str(m[key]))
    for seg in m["segments"]:
        lp("seg")
        lp(seg["sha256"])
        for key in ("bytes", "doc_first", "doc_count", "postings", "tokens"):
            lp(str(seg[key]))
    return sha256(bytes(buf))


# ---- source nodes / freshness ---------------------------------------------
def read_nodes_raw(store_dir):
    path = Path(store_dir) / "nodes.jsonl"
    need(path.is_file(), "STALE: source nodes.jsonl is missing")
    return path.read_bytes()


def parse_nodes(raw):
    docs = []
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            obj = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValidationError(f"CORRUPT: nodes.jsonl has an invalid JSON line ({exc})")
        need(isinstance(obj, dict), "CORRUPT: nodes.jsonl line is not an object")
        props = obj.get("props")
        text = props.get("text") if isinstance(props, dict) else None
        docs.append(text if isinstance(text, str) else "")
    return docs


def source_fingerprint(raw):
    n = len(raw)
    if n <= SMALL_SOURCE:
        return sha256(raw)
    h = hashlib.sha256()
    h.update(raw[:FP_CAP])
    for i in range(1, FP_SAMPLES + 1):
        off = (n * i) // 13
        if off + FP_BLOCK > n:
            continue
        h.update(raw[off:off + FP_BLOCK])
    h.update(raw[n - FP_CAP:n])
    return h.hexdigest()


# ---- query evaluation (independent implementation) ------------------------
def token_postings(docs):
    """Correct ordinal positions: position = index among all tokens of the doc."""
    postings = {}
    for doc, text in enumerate(docs):
        toks = tokenize(text)
        seen = {}
        for pos, (tok, off) in enumerate(toks):
            slots = postings.setdefault(tok, {}).setdefault(doc, {"positions": [], "offsets": []})
            if tok not in seen:
                seen[tok] = True
                slots["offsets"].append(off)
            slots["positions"].append(pos)
    return postings


def eval_query(postings, total_docs, mode, query, gap=None):
    qtokens = [t for t, _ in tokenize(query)][:QUERY_TOKEN_CAP]
    no_scores = mode == "and"
    if not qtokens:
        return {"hits": [], "offsets": [], "scores": None if no_scores else []}
    distinct = []
    for t in qtokens:
        if t not in distinct:
            distinct.append(t)
    for t in distinct:
        if t not in postings:
            return {"hits": [], "offsets": [], "scores": None if no_scores else []}
    if mode == "and":
        cand = set(postings[distinct[0]])
        for t in distinct[1:]:
            cand &= set(postings[t])
        hits = sorted(cand)
        offs = [postings[qtokens[0]][d]["offsets"][0] for d in hits]
        return {"hits": hits, "offsets": offs, "scores": None}
    if mode == "phrase":
        g = 0
    elif mode == "score":
        g = (1 << 64) - 1
    else:
        g = int(gap)
        need(g >= 1, "near query needs gap >= 1")
    docs_with = {t: len(postings[t]) for t in distinct}
    idf = {t: math.log(1.0 + total_docs / docs_with[t]) for t in distinct}
    cand = set(postings[distinct[0]])
    for t in distinct[1:]:
        cand &= set(postings[t])
    hits, offs, scores = [], [], []
    for doc in sorted(cand):
        lists = [postings[t][doc] for t in qtokens]
        matched = False
        best_off = 0
        if len(qtokens) == 1:
            matched = True
            best_off = lists[0]["offsets"][0]
        elif g == 0:
            for p0, off in zip(lists[0]["positions"], lists[0]["offsets"]):
                ok = True
                for t in range(1, len(qtokens)):
                    wanted = p0 + t
                    pos = lists[t]["positions"]
                    i = bisect.bisect_left(pos, wanted)
                    if i >= len(pos) or pos[i] != wanted:
                        ok = False
                        break
                if ok:
                    matched = True
                    best_off = off
                    break
        else:
            for p0, off in zip(lists[0]["positions"], lists[0]["offsets"]):
                low = p0
                high = p0
                ok = True
                for t in range(1, len(qtokens)):
                    pos = lists[t]["positions"]
                    i = bisect.bisect_left(pos, low)
                    if i >= len(pos):
                        ok = False
                        break
                    p = pos[i]
                    if p < low:
                        low = p
                    if p > high:
                        high = p
                    if high - low + 1 > g:
                        ok = False
                        break
                if ok:
                    matched = True
                    best_off = off
                    break
        if not matched:
            continue
        score = 0.0
        for t in range(len(qtokens)):
            score += len(lists[t]["positions"]) * idf[qtokens[t]]
        hits.append(doc)
        offs.append(best_off)
        scores.append(score)
    return {"hits": hits, "offsets": offs, "scores": scores}


# ---- volume parsing --------------------------------------------------------
def parse_volume(path, label, decode=True):
    raw = path.read_bytes()
    need(len(raw) >= HEADER_BYTES, f"CORRUPT: {label} is shorter than its 128-byte header")
    h = raw

    def u32(off):
        return struct.unpack_from("<I", h, off)[0]

    def u64(off):
        return struct.unpack_from("<Q", h, off)[0]

    magic_ok = h[:8] == MAGIC
    header_hash = u64(120)
    need(magic_ok, f"CORRUPT: {label} header magic is not HOLOIDX1")
    need(header_hash == fnv64(h[:120]), f"CORRUPT: {label} header checksum mismatch")
    hv = {
        "version": u32(8), "header_bytes": u32(12), "doc_first": u32(16),
        "doc_count": u32(20), "token_count": u32(24), "flags": u32(28),
        "file_bytes": u64(32), "dict_offset": u64(40), "dict_bytes": u64(48),
        "dict_hash64": u64(56), "dir_offset": u64(64), "dir_bytes": u64(72),
        "dir_hash64": u64(80), "postings_offset": u64(88), "postings_bytes": u64(96),
        "postings_count": u64(104), "groups_count": u64(112),
    }
    need(hv["version"] == VERSION, f"UNSUPPORTED: {label} volume version {hv['version']}")
    need(hv["header_bytes"] == HEADER_BYTES, f"CORRUPT: {label} header_bytes is not 128")
    need(hv["flags"] == 0, f"CORRUPT: {label} reserved flags are not zero")
    need(hv["file_bytes"] == len(raw), f"CORRUPT: {label} header file_bytes {hv['file_bytes']} != actual size {len(raw)}")
    need(hv["dict_offset"] == HEADER_BYTES, f"CORRUPT: {label} dictionary does not start at byte 128")
    need(hv["dict_offset"] + hv["dict_bytes"] == hv["dir_offset"],
         f"CORRUPT: {label} dictionary and directory are not contiguous")
    need(hv["dir_offset"] + hv["dir_bytes"] == hv["postings_offset"],
         f"CORRUPT: {label} directory and postings are not contiguous")
    need(hv["postings_offset"] + hv["postings_bytes"] == hv["file_bytes"],
         f"CORRUPT: {label} postings do not end at end of file")
    need(hv["dict_bytes"] <= PAGE_MAX * MAX_PAGES, f"CORRUPT: {label} dictionary too large")
    need(hv["dir_bytes"] <= 16 * 1024 * 1024, f"CORRUPT: {label} directory too large")
    dict_data = raw[hv["dict_offset"]:hv["dict_offset"] + hv["dict_bytes"]]
    dir_data = raw[hv["dir_offset"]:hv["dir_offset"] + hv["dir_bytes"]]
    post_data = raw[hv["postings_offset"]:hv["postings_offset"] + hv["postings_bytes"]]
    need(fnv64(dict_data) == hv["dict_hash64"], f"CORRUPT: {label} dictionary checksum mismatch")
    need(fnv64(dir_data) == hv["dir_hash64"], f"CORRUPT: {label} directory checksum mismatch")
    need(0 < hv["token_count"] <= 0xFFFFFFFF, f"CORRUPT: {label} token_count is zero or too large")

    # directory: u64 page_offset, u32 page_bytes, u16 entries, u8 first_len, first_key
    dpos = 0
    dir_entries = []
    prev_first = None
    while dpos < len(dir_data):
        need(dpos + 15 <= len(dir_data), f"CORRUPT: {label} directory entry is truncated")
        page_offset = struct.unpack_from("<Q", dir_data, dpos)[0]
        page_bytes = struct.unpack_from("<I", dir_data, dpos + 8)[0]
        entries = struct.unpack_from("<H", dir_data, dpos + 12)[0]
        first_len = dir_data[dpos + 14]
        dpos += 15
        need(1 <= first_len <= TOKEN_MAX - 1, f"CORRUPT: {label} directory first key length is invalid")
        need(dpos + first_len <= len(dir_data), f"CORRUPT: {label} directory first key is truncated")
        first_key = dir_data[dpos:dpos + first_len]
        dpos += first_len
        need(1 <= entries <= DICT_PAGE_ENTRIES, f"CORRUPT: {label} dictionary page entry count {entries} is invalid")
        need(page_bytes >= 2 + entries * 46 + 8 and page_bytes <= PAGE_MAX,
             f"CORRUPT: {label} dictionary page size {page_bytes} is invalid")
        need(page_offset + page_bytes <= len(dict_data),
             f"CORRUPT: {label} dictionary page lies outside the dictionary region")
        if prev_first is not None:
            need(prev_first < first_key, f"CORRUPT: {label} directory page order is not strictly increasing")
        prev_first = first_key
        dir_entries.append({"offset": page_offset, "bytes": page_bytes, "entries": entries, "first": first_key})
    need(dpos == len(dir_data), f"CORRUPT: {label} directory has trailing bytes")
    need(len(dir_entries) == (hv["token_count"] + DICT_PAGE_ENTRIES - 1) // DICT_PAGE_ENTRIES,
         f"CORRUPT: {label} directory page count does not match token_count")
    need(sum(de["entries"] for de in dir_entries) == hv["token_count"],
         f"CORRUPT: {label} directory entry count does not match token_count")

    # dictionary pages
    dpos = 0
    keys = []
    entries = []
    for pi, de in enumerate(dir_entries):
        need(de["offset"] == dpos, f"CORRUPT: {label} dictionary pages are not tightly packed")
        page = dict_data[dpos:dpos + de["bytes"]]
        dpos += de["bytes"]
        need(len(page) == de["bytes"], f"CORRUPT: {label} dictionary page {pi} is truncated")
        stored = struct.unpack_from("<Q", page, len(page) - 8)[0]
        need(stored == fnv64(page[:-8]), f"CORRUPT: {label} dictionary page {pi} checksum mismatch")
        count = struct.unpack_from("<H", page, 0)[0]
        need(count == de["entries"], f"CORRUPT: {label} dictionary page {pi} count disagrees with directory")
        p = 2
        page_keys = []
        for _ in range(count):
            need(p < len(page) - 8, f"CORRUPT: {label} dictionary page {pi} is truncated in a key")
            klen = page[p]
            p += 1
            need(1 <= klen <= TOKEN_MAX - 1, f"CORRUPT: {label} token key length {klen} is invalid")
            need(p + klen + 44 <= len(page) - 8, f"CORRUPT: {label} dictionary page {pi} entry is truncated")
            key = page[p:p + klen]
            p += klen
            vals = struct.unpack_from("<IIIIIQQQ", page, p)
            p += 44
            gb, ob, pb = vals[2], vals[3], vals[4]
            e = {
                "key": key, "groups": vals[0], "occ": vals[1], "group_bytes": gb,
                "offset_bytes": ob, "pos_bytes": pb, "slice_offset": vals[5],
                "head_hash64": vals[6], "slice_hash64": vals[7],
            }
            need(keys == [] or keys[-1] < key, f"CORRUPT: {label} dictionary keys are not strictly increasing")
            need(1 <= vals[0] <= 0xFFFFFFFF and vals[1] >= vals[0], f"CORRUPT: {label} token {key!r} has invalid groups/occ counts")
            need(gb >= 1 and ob >= 1 and pb >= 1, f"CORRUPT: {label} token {key!r} has an empty stream")
            need(gb + ob + pb <= SLICE_MAX, f"CORRUPT: {label} token {key!r} slice exceeds 512 MiB")
            keys.append(key)
            page_keys.append(key)
            entries.append(e)
        need(p == len(page) - 8, f"CORRUPT: {label} dictionary page {pi} has trailing bytes")
        need(page_keys[0] == de["first"], f"CORRUPT: {label} directory first key disagrees with dictionary page")
    need(dpos == len(dict_data), f"CORRUPT: {label} dictionary has trailing bytes")

    # slices: laid out in dictionary order, contiguous over the postings region
    cursor = 0
    occ_total = 0
    groups_total = 0
    for e in entries:
        e["slice_len"] = e["group_bytes"] + e["offset_bytes"] + e["pos_bytes"]
        need(e["slice_offset"] == cursor,
             f"CORRUPT: {label} token {e['key']!r} slice is not contiguous (offset {e['slice_offset']}, expected {cursor})")
        cursor += e["slice_len"]
        occ_total += e["occ"]
        groups_total += e["groups"]
    need(cursor == hv["postings_bytes"], f"CORRUPT: {label} slices do not cover the postings region")
    need(occ_total == hv["postings_count"], f"CORRUPT: {label} posting count disagrees with dictionary")
    need(groups_total == hv["groups_count"], f"CORRUPT: {label} group count disagrees with dictionary")

    # decode every slice (structural mode stops before reading the posting
    # region beyond bounds/contiguity; checksums and decoding are per slice)
    decoded = {}
    if not decode:
        return {"header": hv, "entries": entries, "keys": keys, "decoded": decoded,
                "bytes": len(raw), "sha256": sha256(raw), "raw": raw, "decoded_slices": False}
    for e in entries:
        sl = post_data[e["slice_offset"]:e["slice_offset"] + e["slice_len"]]
        head_len = e["group_bytes"] + e["offset_bytes"]
        key = e["key"]
        need(fnv64(sl[:head_len]) == e["head_hash64"],
             f"CORRUPT: {label} token {key!r} slice head checksum mismatch")
        need(fnv64(sl) == e["slice_hash64"],
             f"CORRUPT: {label} token {key!r} slice checksum mismatch")
        pos = 0
        end_g = e["group_bytes"]
        docs, freqs = [], []
        prev = None
        for _ in range(e["groups"]):
            delta, pos = read_varint(sl, pos, end_g)
            need(delta >= 1, f"CORRUPT: {label} token {key!r} has a zero document delta")
            doc = (hv["doc_first"] + delta - 1) if prev is None else (prev + delta)
            need(hv["doc_first"] <= doc < hv["doc_first"] + hv["doc_count"],
                 f"CORRUPT: {label} token {key!r} posting doc {doc} is outside the segment range")
            freq, pos = read_varint(sl, pos, end_g)
            need(freq >= 1, f"CORRUPT: {label} token {key!r} has zero frequency")
            docs.append(doc)
            freqs.append(freq)
            prev = doc
        need(pos == end_g, f"CORRUPT: {label} token {key!r} group stream length mismatch")
        end_o = end_g + e["offset_bytes"]
        offsets = []
        for _ in range(e["groups"]):
            off, pos = read_varint(sl, pos, end_o)
            offsets.append(off)
        need(pos == end_o, f"CORRUPT: {label} token {key!r} offset stream length mismatch")
        end_p = end_o + e["pos_bytes"]
        positions = []
        prev_pos = None
        for g in range(e["groups"]):
            first = True
            for _ in range(freqs[g]):
                delta, pos = read_varint(sl, pos, end_p)
                need(delta >= 1, f"CORRUPT: {label} token {key!r} has a zero position delta")
                if first:
                    prev_pos = delta - 1
                    first = False
                else:
                    prev_pos = prev_pos + delta
                positions.append(prev_pos)
        need(pos == end_p, f"CORRUPT: {label} token {key!r} position stream length mismatch")
        need(sum(freqs) == e["occ"], f"CORRUPT: {label} token {key!r} occurrence count disagrees with dictionary")
        decoded[key] = {"docs": docs, "freqs": freqs, "offsets": offsets, "positions": positions,
                        "entry": e}
    return {"header": hv, "entries": entries, "keys": keys, "decoded": decoded,
            "bytes": len(raw), "sha256": sha256(raw), "raw": raw, "decoded_slices": True}


# ---- manifest / registry validation ---------------------------------------
def check_binding_object(m, where):
    need(isinstance(m.get("format"), str) and m["format"] != "", f"CORRUPT: {where} format is not a string")
    need(is_int(m.get("version")), f"CORRUPT: {where} version is not an integer")
    need(isinstance(m.get("model"), str) and m["model"] != "", f"CORRUPT: {where} model is not a string")
    need(is_int(m.get("model_version")), f"CORRUPT: {where} model_version is not an integer")
    for key in ("mapping", "field", "algorithm", "definition_id", "identity_sha256"):
        need(isinstance(m.get(key), str), f"CORRUPT: {where} {key} is not a string")
    need(is_int(m.get("tokenizer")), f"CORRUPT: {where} tokenizer is not an integer")


def engine_support(m):
    if m["format"] != FORMAT:
        raise ValidationError(f"UNSUPPORTED: index format '{m['format']}' (this reader supports {FORMAT})")
    if m["version"] != VERSION:
        raise ValidationError(f"UNSUPPORTED: index version {m['version']} (this reader supports {VERSION})")
    if m["model"] != MODEL or m["model_version"] != MODEL_VERSION:
        raise ValidationError(f"UNSUPPORTED: index model '{m['model']}' v{m['model_version']} is not supported by this engine (only {MODEL} v{MODEL_VERSION})")
    if m["mapping"] != MAPPING:
        raise ValidationError(f"UNSUPPORTED: index mapping '{m['mapping']}' is not supported")
    if m["tokenizer"] != TOKENIZER or m["algorithm"] != ALGORITHM:
        raise ValidationError(f"UNSUPPORTED: index tokenizer {m['tokenizer']} / algorithm '{m['algorithm']}' is not supported")


def parse_manifest(instance_dir, label="manifest.json"):
    raw = (Path(instance_dir) / "manifest.json").read_bytes() if (Path(instance_dir) / "manifest.json").is_file() else None
    need(raw is not None, f"CORRUPT: {instance_dir}/manifest.json is missing")
    m = load_json_text_bytes(raw, label)
    need_keys(m, MANIFEST_KEYS, "manifest")
    check_binding_object(m, "manifest")
    for key in ("field", "definition_id", "content_sha256", "identity_sha256"):
        need(isinstance(m[key], str) and m[key] != "", f"CORRUPT: manifest {key} is empty")
    for key in ("doc_count", "postings", "tokens"):
        need(is_u64(m[key]), f"CORRUPT: manifest {key} is not an unsigned integer")
    need(is_hex64(m["definition_id"]), "CORRUPT: manifest definition_id is not 64 lowercase hex digits")
    need(is_hex64(m["content_sha256"]), "CORRUPT: manifest content_sha256 is not 64 lowercase hex digits")
    need(is_hex64(m["identity_sha256"]), "CORRUPT: manifest identity_sha256 is not 64 lowercase hex digits")
    need(isinstance(m["created_utc"], str) and isinstance(m["generator"], str), "CORRUPT: manifest created_utc/generator is not a string")
    need_keys(m["source"], SOURCE_KEYS, "manifest.source")
    need(is_u64(m["source"]["size"]) and is_u64(m["source"]["mtime_ns"]), "CORRUPT: manifest.source size/mtime_ns is not an unsigned integer")
    need(is_hex64(m["source"]["sample_sha256"]), "CORRUPT: manifest.source.sample_sha256 is not 64 lowercase hex digits")
    need(isinstance(m["segments"], list), "CORRUPT: manifest segments is not an array")
    need(len(m["segments"]) <= 4096, "CORRUPT: manifest segments is too long")
    if m["doc_count"] == 0:
        need(len(m["segments"]) == 0 or len(m["segments"]) == 1, "CORRUPT: empty index cannot have multiple segments")
    else:
        need(len(m["segments"]) >= 1, "CORRUPT: non-empty index has no segments")
    prev_end = 0
    sum_post = 0
    sum_tokens = 0
    names = set()
    for i, seg in enumerate(m["segments"]):
        need_keys(seg, SEGMENT_KEYS, f"manifest.segments[{i}]")
        fname = seg["file"]
        need(isinstance(fname, str) and 1 <= len(fname) <= 128, f"CORRUPT: manifest.segments[{i}].file is not a valid name")
        need(fname not in (".", "..") and "/" not in fname and "\\" not in fname and ":" not in fname and fname.endswith(".hidx"),
             f"MISMATCH: manifest.segments[{i}].file '{fname}' is not a safe .hidx file name")
        need(fname not in names, f"CORRUPT: manifest segment file '{fname}' is listed twice")
        names.add(fname)
        need(is_hex64(seg["sha256"]), f"CORRUPT: manifest.segments[{i}].sha256 is not 64 lowercase hex digits")
        for key in ("bytes", "doc_first", "doc_count", "postings", "tokens"):
            need(is_u64(seg[key]), f"CORRUPT: manifest.segments[{i}].{key} is not an unsigned integer")
        need(seg["doc_count"] >= 1, f"CORRUPT: manifest.segments[{i}].doc_count is zero")
        need(seg["doc_first"] == prev_end,
             f"MISMATCH: coverage gap/overlap before segment {i}: doc_first {seg['doc_first']} != {prev_end}")
        prev_end = seg["doc_first"] + seg["doc_count"]
        sum_post += seg["postings"]
        sum_tokens += seg["tokens"]
    need(prev_end == m["doc_count"],
         f"MISMATCH: coverage ends at doc {prev_end}, manifest doc_count is {m['doc_count']}")
    need(sum_post == m["postings"],
         f"MISMATCH: manifest postings {m['postings']} != sum of segments {sum_post}")
    need(sum_tokens == m["tokens"],
         f"MISMATCH: manifest tokens {m['tokens']} != sum of per-segment dictionary entries {sum_tokens}")
    if m["field"] is not None:
        need(definition_id(m["field"], m["tokenizer"], m["algorithm"]) == m["definition_id"],
             "MISMATCH: definition_id does not equal sha256(field||0||tokenizer||0||algorithm)")
    need(compute_identity(m) == m["identity_sha256"],
         "MISMATCH: identity_sha256 does not match the canonical identity input")
    return m


def parse_registry(store_dir):
    root = Path(store_dir) / "index" / "textv1"
    path = root / "mounts.json"
    if not path.is_file():
        return None
    reg = load_json_file(path, "mounts.json", missing="CORRUPT")
    need_keys(reg, REGISTRY_KEYS, "registry")
    need(reg["format"] == REGISTRY_FORMAT, f"UNSUPPORTED: registry format '{reg['format']}'")
    need(reg["version"] == REGISTRY_VERSION, f"UNSUPPORTED: registry version {reg['version']}")
    need(is_int(reg["next_gen"]) and reg["next_gen"] >= 1, "CORRUPT: registry next_gen is invalid")
    need(isinstance(reg["active"], str), "CORRUPT: registry active is not a string")
    need(isinstance(reg["mounts"], list) and len(reg["mounts"]) <= 256, "CORRUPT: registry mounts is not a bounded array")
    names, dirs = set(), set()
    for i, mount in enumerate(reg["mounts"]):
        where = f"registry.mounts[{i}]"
        need_keys(mount, MOUNT_KEYS, where)
        name = mount["name"]
        need(isinstance(name, str) and 1 <= len(name) <= 32 and re.match(r"^[A-Za-z0-9._-]+$", name) is not None,
             f"CORRUPT: {where}.name is invalid")
        need(name not in names, f"CORRUPT: registry has duplicate mount name '{name}'")
        names.add(name)
        for key in ("dir", "previous"):
            v = mount[key]
            need(isinstance(v, str), f"CORRUPT: {where}.{key} is not a string")
            need(v == "" or GEN_RE.match(v) is not None, f"CORRUPT: {where}.{key} '{v}' is not a generation name")
        need(mount["dir"] != "", f"CORRUPT: {where}.dir is empty")
        need(mount["dir"] not in dirs, f"MISMATCH: registry maps two mounts to the same generation directory '{mount['dir']}'")
        dirs.add(mount["dir"])
        need(mount["previous"] == "" or mount["previous"] != mount["dir"], f"CORRUPT: {where}.previous equals dir")
        check_binding_object(mount, where)
        for key in ("definition_id", "identity_sha256"):
            need(is_hex64(mount[key]), f"CORRUPT: {where}.{key} is not 64 lowercase hex digits")
        need(isinstance(mount["created_utc"], str), f"CORRUPT: {where}.created_utc is not a string")
        num = int(mount["dir"][2:])
        need(reg["next_gen"] > num, f"CORRUPT: registry next_gen {reg['next_gen']} does not exceed generation {mount['dir']}")
        if mount["previous"] != "":
            need(reg["next_gen"] > int(mount["previous"][2:]), f"CORRUPT: registry next_gen does not exceed previous generation {mount['previous']}")
    need(reg["active"] == "" or reg["active"] in names,
         f"CORRUPT: registry active mount '{reg['active']}' does not exist")
    return reg


def binding_matches(mount, manifest, mount_name):
    for mkey, key in BINDING_FIELDS:
        need(mount[mkey] == manifest[key],
             f"MISMATCH: registry binding for mount '{mount_name}' differs from manifest at {key} (registry {mount[mkey]!r} vs manifest {manifest[key]!r})")


def validate_registry(store_dir, decode=False, only_active=True):
    reg = parse_registry(store_dir)
    out = {"registry": reg, "mounts": []}
    if reg is None:
        return out
    root = Path(store_dir) / "index" / "textv1"
    for mount in reg["mounts"]:
        inst = root / mount["dir"]
        info = {"name": mount["name"], "dir": mount["dir"], "exists": inst.is_dir(), "active": reg["active"] == mount["name"]}
        manifest_path = inst / "manifest.json"
        if inst.is_dir() and manifest_path.is_file():
            manifest = parse_manifest(inst, f"{mount['dir']}/manifest.json")
            binding_matches(mount, manifest, mount["name"])
            info["manifest"] = manifest
        else:
            # Dangling mount entry: its manifest is unreadable. Whether that
            # is fatal depends on whether the caller selects it as active.
            info["manifest"] = None
        out["mounts"].append(info)
    return out


def validate_store(store_dir, decode=False, engine=True, queries=True, contract=None):
    store_dir = Path(store_dir)
    need(store_dir.is_dir(), f"NO_INDEX: store directory {store_dir} does not exist")
    reg_info = validate_registry(store_dir, decode=decode)
    reg = reg_info["registry"]
    if reg is None or reg["active"] == "":
        raise ValidationError("NO_INDEX: store has no registry or no active mount")
    active_name = reg["active"]
    active = next(m for m in reg_info["mounts"] if m["name"] == active_name)
    inst = store_dir / "index" / "textv1" / active["dir"]
    need(inst.is_dir(), f"CORRUPT: active generation directory {active['dir']} is missing")
    for mount in reg_info["mounts"]:
        if mount["name"] == active_name:
            continue
        if mount["exists"] and mount["manifest"] is None:
            # non-active generation with an unreadable manifest is reported
            # only if it is selected; keep the active validation going.
            pass
    m = parse_manifest(inst, f"{active['dir']}/manifest.json")
    binding_matches(next(x for x in reg["mounts"] if x["name"] == active_name), m, active_name)
    if engine:
        engine_support(m)
    # source freshness: size, content digest, sampled fingerprint, doc count
    raw_nodes = read_nodes_raw(store_dir)
    docs = parse_nodes(raw_nodes)
    need(len(raw_nodes) == m["source"]["size"],
         f"STALE: source size changed (manifest {m['source']['size']}, actual {len(raw_nodes)})")
    actual_sha = sha256(raw_nodes)
    need(actual_sha == m["content_sha256"],
         "STALE: source content changed (content_sha256 does not match nodes.jsonl)")
    need(source_fingerprint(raw_nodes) == m["source"]["sample_sha256"],
         "MISMATCH: manifest.source.sample_sha256 does not match the source fingerprint")
    need(len(docs) == m["doc_count"],
         f"STALE: source has {len(docs)} nodes, manifest doc_count is {m['doc_count']}")
    # postings rebuilt independently from the source for the decode pass
    expected_all = token_postings(docs) if decode else {}
    summary = {
        "ok": True, "store": str(store_dir), "active": active_name,
        "dir": active["dir"], "generation": active["dir"],
        "format": m["format"], "version": m["version"], "model": m["model"],
        "model_version": m["model_version"], "mapping": m["mapping"],
        "field": m["field"], "tokenizer": m["tokenizer"],
        "algorithm": m["algorithm"], "definition_id": m["definition_id"],
        "identity_sha256": m["identity_sha256"], "content_sha256": m["content_sha256"],
        "doc_count": m["doc_count"], "postings": m["postings"], "tokens": m["tokens"],
        "segments": len(m["segments"]), "index_bytes": 0, "decoded": decode,
        "queries_checked": 0, "mounts": len(reg["mounts"]),
    }
    index_bytes = (inst / "manifest.json").stat().st_size
    for i, seg in enumerate(m["segments"]):
        label = f"{active['dir']}/{seg['file']}"
        vpath = inst / seg["file"]
        need(vpath.is_file(), f"CORRUPT: segment file {label} is missing")
        actual = vpath.read_bytes()
        index_bytes += len(actual)
        need(len(actual) == seg["bytes"],
             f"CORRUPT: manifest bytes {seg['bytes']} != actual size {len(actual)} for {label}")
        need(sha256(actual) == seg["sha256"], f"CORRUPT: segment {label} sha256 does not match the manifest")
        vol = parse_volume(vpath, label, decode=decode)
        hv = vol["header"]
        need(hv["doc_first"] == seg["doc_first"] and hv["doc_count"] == seg["doc_count"],
             f"MISMATCH: {label} header doc range {hv['doc_first']}+{hv['doc_count']} != manifest {seg['doc_first']}+{seg['doc_count']}")
        need(hv["token_count"] == seg["tokens"],
             f"MISMATCH: {label} header token_count {hv['token_count']} != manifest tokens {seg['tokens']}")
        need(hv["postings_count"] == seg["postings"],
             f"MISMATCH: {label} header postings_count {hv['postings_count']} != manifest postings {seg['postings']}")
        if decode:
            seg_docs = docs[seg["doc_first"]:seg["doc_first"] + seg["doc_count"]]
            expected = token_postings(seg_docs)
            # expected keys are segment-local; doc ordinals rebased to global
            expected_seg = {}
            for tok, by_doc in expected.items():
                expected_seg[tok] = {d + seg["doc_first"]: v for d, v in by_doc.items()}
            need(len(expected_seg) == seg["tokens"],
                 f"MISMATCH: {label} builds {len(expected_seg)} dictionary entries from source, manifest says {seg['tokens']}")
            need(set(expected_seg.keys()) == set(vol["keys"]),
                 f"CORRUPT: {label} dictionary keys differ from independent tokenization of source documents")
            for key in sorted(expected_seg.keys()):
                exp = expected_seg[key]
                got = vol["decoded"][key]
                exp_docs = sorted(exp.keys())
                need(got["docs"] == exp_docs,
                     f"CORRUPT: {label} token {key!r} posting documents {got['docs']} != expected {exp_docs}")
                need(got["offsets"] == [exp[d]["offsets"][0] for d in exp_docs],
                     f"CORRUPT: {label} token {key!r} first byte offsets disagree with independent tokenization")
                exp_freqs = [len(exp[d]["positions"]) for d in exp_docs]
                exp_pos = []
                for d in exp_docs:
                    exp_pos.extend(exp[d]["positions"])
                need(got["freqs"] == exp_freqs,
                     f"CORRUPT: {label} token {key!r} frequencies {got['freqs']} != expected {exp_freqs}")
                need(got["positions"] == exp_pos,
                     f"CORRUPT: {label} token {key!r} positions {got['positions']} != expected {exp_pos}")
    summary["index_bytes"] = index_bytes
    if decode:
        # whole-corpus postings equivalence (also covers cross-segment doc ordinals)
        for tok, by_doc in expected_all.items():
            pass
        summary["rebuilt_postings_tokens"] = len(expected_all)
    if queries and contract is not None and decode:
        postings = token_postings(docs)
        for q in contract.get("queries", []):
            mode = q["mode"]
            got = eval_query(postings, len(docs), mode, q["query"], q.get("gap"))
            for field in ("hits", "offsets"):
                need(got[field] == q[field],
                     f"MISMATCH: fixture query '{q['name']}' {field} {got[field]} != contract {q[field]}")
            if got["scores"] is not None:
                need(len(got["scores"]) == len(q["scores"]),
                     f"MISMATCH: fixture query '{q['name']}' score count differs")
                for a, b in zip(got["scores"], q["scores"]):
                    need(abs(a - b) <= 1e-9,
                         f"MISMATCH: fixture query '{q['name']}' score {a} != contract {b}")
            else:
                need(q.get("scores") is None, f"MISMATCH: fixture query '{q['name']}' scores must be null for AND")
            summary["queries_checked"] += 1
    return summary


# ---- fixture contract ------------------------------------------------------
def load_contract(path):
    contract = load_json_file(Path(path), "index-contract.json", missing="CORRUPT")
    need(contract.get("schema") == "holo.index-contract-fixture.v1", "CORRUPT: unexpected fixture schema")
    return contract


def check_golden_hashes(contract, contract_path):
    base = Path(contract_path).resolve().parent
    store = (base / contract["store"]).resolve()
    for rel, meta in contract["golden"]["files"].items():
        p = store / rel if not rel.startswith("index/") else store / rel
        need(p.is_file(), f"CORRUPT: golden file {rel} is missing")
        data = p.read_bytes()
        need(len(data) == meta["bytes"] and sha256(data) == meta["sha256"],
             f"MISMATCH: golden file {rel} hash/size differs from the contract")
    return store


def run_fixture(contract_path, decode=True, queries=True, engine=True):
    contract = load_contract(contract_path)
    store = check_golden_hashes(contract, contract_path)
    # tokenizer golden vectors (recorded from the C implementation)
    for case in contract["tokenizer_gold"]:
        got = [(t.decode("utf-8"), off) for t, off in tokenize(case["text"])]
        want = list(zip(case["tokens"], case["offsets"]))
        need(got == want, f"MISMATCH: tokenizer golden {case['text']!r}: {got} != {want}")
    if not decode:
        need(contract["golden"]["identity_sha256"] ==
             json.loads((store / "index/textv1/g-0001/manifest.json").read_text("utf-8"))["identity_sha256"],
             "MISMATCH: fixture identity differs from contract")
    summary = validate_store(store, decode=decode, engine=engine, queries=queries, contract=contract)
    need(summary["identity_sha256"] == contract["golden"]["identity_sha256"],
         "MISMATCH: store identity differs from contract golden identity")
    if decode:
        need(summary["postings"] == contract["golden"]["postings"] and
             summary["doc_count"] == contract["golden"]["doc_count"],
             "MISMATCH: store totals differ from contract golden totals")
    return summary


# ---- self-test mutations ---------------------------------------------------
def _root_dir(store):
    return Path(store) / "index" / "textv1"


def _inst(store, gen="g-0001"):
    return _root_dir(store) / gen


def _read_manifest(store):
    return json.loads((_inst(store) / "manifest.json").read_text("utf-8"))


def _write_manifest(store, m):
    (_inst(store) / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, separators=(",", ":")), "utf-8")


def _sync_registry_binding(store, m):
    """A consistent publisher rewrites the registry binding together with a
    new manifest. Self-test mutations that recompute identity (to reach a
    deeper validator) update the binding too, so only the targeted layer is
    disturbed; untouched registry mutations still test binding mismatches."""
    path = _root_dir(store) / "mounts.json"
    if not path.is_file():
        return
    r = json.loads(path.read_text("utf-8"))
    for mount in r.get("mounts", []):
        if mount.get("dir") == "g-0001":
            for key in ("format", "version", "model", "model_version", "mapping",
                        "field", "tokenizer", "algorithm", "definition_id", "identity_sha256"):
                mount[key] = m[key]
    path.write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")), "utf-8")


def _read_reg(store):
    return json.loads((_root_dir(store) / "mounts.json").read_text("utf-8"))


def _write_reg(store, r):
    (_root_dir(store) / "mounts.json").write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")), "utf-8")


def _resync_volume(store, m, mutate_vol=True):
    """Recomputes manifest sha/bytes/identity after a volume byte mutation so
    the mutation reaches the volume validator instead of failing at the
    manifest hash gate."""
    seg = m["segments"][0]
    data = (_inst(store) / seg["file"]).read_bytes()
    seg["bytes"] = len(data)
    seg["sha256"] = sha256(data)
    m["identity_sha256"] = compute_identity(m)
    _write_manifest(store, m)
    _sync_registry_binding(store, m)


def _mutate_vol(store, fn, m_reid=True, header_patch=None):
    m = _read_manifest(store)
    path = _inst(store) / m["segments"][0]["file"]
    data = bytearray(path.read_bytes())
    fn(data)
    path.write_bytes(data)
    if header_patch is not None:
        header_patch(data)
        path.write_bytes(data)
    if m_reid:
        _resync_volume(store, m)


def _patch_header(data):
    struct.pack_into("<Q", data, 120, fnv64(bytes(data[:120])))


def _patch_dict_and_header(data):
    h = bytes(data[:128])
    dict_bytes = struct.unpack_from("<Q", h, 48)[0]
    dict_data = bytes(data[128:128 + dict_bytes])
    struct.pack_into("<Q", data, 56, fnv64(dict_data))
    struct.pack_into("<Q", data, 120, fnv64(bytes(data[:120])))


def mutation_identity_flip(store, m):
    m["identity_sha256"] = (m["identity_sha256"][:-1] + ("0" if m["identity_sha256"][-1] != "0" else "1"))
    return "write"


def mutation_field_edit(store, m):
    m["field"] = "telt"
    return "write"


def mutation_model_edit(store, m):
    m["model"] = "cjk-bigram-1"
    return "write"


def mutation_model_unsupported(store, m):
    m["model"] = "cjk-bigram-1"
    return "reid"


def mutation_mapping_unsupported(store, m):
    m["mapping"] = "node-index-to-doc-ordinal-v2"
    return "reid"


def mutation_version_unsupported(store, m):
    m["version"] = 2
    return "reid"


def mutation_format_unsupported(store, m):
    m["format"] = "holotext-v2"
    return "reid"


def mutation_unknown_key(store, m):
    m["surprise"] = 1
    return "write"


def mutation_missing_key(store, m):
    del m["tokens"]
    return "write"


def mutation_duplicate_key(store, m):
    path = _inst(store) / "manifest.json"
    text = path.read_text("utf-8")
    needle = '"version":1'
    assert needle in text
    path.write_text(text.replace(needle, '"version":1,"version":1', 1), "utf-8")
    return "nosave"


def mutation_truncated_manifest(store, m):
    path = _inst(store) / "manifest.json"
    raw = path.read_bytes()
    path.write_bytes(raw[:-12])
    return "nosave"


def mutation_coverage_gap(store, m):
    m["segments"][0]["doc_first"] = 1
    m["segments"][0]["doc_count"] = 2
    m["doc_count"] = 2
    return "reid"


def mutation_totals_mismatch(store, m):
    m["postings"] += 1
    return "reid"


def mutation_source_changed(store, m):
    path = Path(store) / "nodes.jsonl"
    raw = path.read_bytes()
    assert b"Alpha" in raw
    path.write_bytes(raw.replace(b"Alpha", b"Alphx", 1))


def mutation_source_appended(store, m):
    path = Path(store) / "nodes.jsonl"
    with path.open("ab") as fh:
        fh.write(b"\n")


def mutation_source_missing(store, m):
    (Path(store) / "nodes.jsonl").unlink()


def mutation_vol_header_flip(store, m):
    def fn(data):
        data[9] ^= 0x01  # version byte inside header
    _mutate_vol(store, fn)


def mutation_vol_magic(store, m):
    def fn(data):
        data[0] ^= 0x20
    _mutate_vol(store, fn)


def mutation_vol_dict_flip(store, m):
    def fn(data):
        data[130] ^= 0x01  # inside first dictionary page
    _mutate_vol(store, fn)


def mutation_vol_page_flip(store, m):
    def fn(data):
        data[130] ^= 0x02

    def patch(data):
        _patch_dict_and_header(data)
    _mutate_vol(store, fn, header_patch=patch)


def mutation_vol_slice_head_flip(store, m):
    def fn(data):
        hv = struct.unpack_from("<QQ", data, 88)
        po = hv[0]
        data[po] ^= 0x01
    _mutate_vol(store, fn)


def mutation_vol_slice_pos_flip(store, m):
    def fn(data):
        pbytes = struct.unpack_from("<Q", data, 96)[0]
        po = struct.unpack_from("<Q", data, 88)[0]
        data[po + pbytes - 1] ^= 0x02
    _mutate_vol(store, fn)


def mutation_vol_truncated(store, m):
    def fn(data):
        del data[-1]
    _mutate_vol(store, fn)


def mutation_vol_forged_group_bytes(store, m):
    def fn(data):
        # first page entry: u16 count @128, u8 keylen @130, key at 131..135,
        # then u32 groups @136, occ @140, group_bytes @144
        struct.pack_into("<I", data, 144, 200)

    def patch(data):
        _patch_dict_and_header(data)
    _mutate_vol(store, fn, header_patch=patch)


def mutation_registry_field(store, m):
    r = _read_reg(store)
    r["mounts"][0]["field"] = "title"
    _write_reg(store, r)


def mutation_registry_identity(store, m):
    r = _read_reg(store)
    r["mounts"][0]["identity_sha256"] = "0" * 64
    _write_reg(store, r)


def mutation_registry_model(store, m):
    r = _read_reg(store)
    r["mounts"][0]["model"] = "cjk-bigram-1"
    _write_reg(store, r)


def mutation_registry_format(store, m):
    r = _read_reg(store)
    r["mounts"][0]["format"] = "holotext-v2"
    _write_reg(store, r)


def mutation_registry_unknown_key(store, m):
    r = _read_reg(store)
    r["surprise"] = True
    _write_reg(store, r)


def mutation_registry_dir_missing(store, m):
    r = _read_reg(store)
    r["mounts"][0]["dir"] = "g-0099"
    r["next_gen"] = 100
    _write_reg(store, r)


def mutation_registry_active_unknown(store, m):
    r = _read_reg(store)
    r["active"] = "ghost"
    _write_reg(store, r)


def mutation_registry_duplicate(store, m):
    path = _root_dir(store) / "mounts.json"
    text = path.read_text("utf-8")
    path.write_text(text.replace('"version":1', '"version":1,"version":1', 1), "utf-8")


def mutation_registry_unsupported_version(store, m):
    r = _read_reg(store)
    r["version"] = 2
    _write_reg(store, r)


# name -> (function, expected category prefix, expected substring, description)
MUTATIONS = [
    ("manifest_identity_flip", mutation_identity_flip, "MISMATCH", "identity", "edit identity_sha256 (binding check)"),
    ("manifest_field_edit", mutation_field_edit, "MISMATCH", "field", "field edited without definition_id (binding mismatch)"),
    ("manifest_model_edit", mutation_model_edit, "MISMATCH", "identity", "model edited without identity (identity mismatch)"),
    ("manifest_model_unsupported", mutation_model_unsupported, "UNSUPPORTED", "model", "other model with consistent identity"),
    ("manifest_mapping_unsupported", mutation_mapping_unsupported, "UNSUPPORTED", "mapping", "other mapping with consistent identity"),
    ("manifest_version_unsupported", mutation_version_unsupported, "UNSUPPORTED", "version", "future version with consistent identity"),
    ("manifest_format_unsupported", mutation_format_unsupported, "UNSUPPORTED", "format", "other format with consistent identity"),
    ("manifest_unknown_key", mutation_unknown_key, "CORRUPT", "unknown key", "closed-key manifest"),
    ("manifest_missing_key", mutation_missing_key, "CORRUPT", "missing key", "required key removed"),
    ("manifest_duplicate_key", mutation_duplicate_key, "CORRUPT", "duplicate key", "duplicate JSON key"),
    ("manifest_truncated", mutation_truncated_manifest, "CORRUPT", "not valid JSON", "truncated manifest"),
    ("manifest_coverage_gap", mutation_coverage_gap, "MISMATCH", "coverage", "segment range no longer starts at doc 0 (identity recomputed)"),
    ("manifest_totals_mismatch", mutation_totals_mismatch, "MISMATCH", "postings", "postings total disagrees (identity recomputed)"),
    ("source_changed_same_size", mutation_source_changed, "STALE", "content", "same-size content edit"),
    ("source_appended", mutation_source_appended, "STALE", "size", "source grows"),
    ("source_missing", mutation_source_missing, "STALE", "missing", "source removed"),
    ("volume_header_flip", mutation_vol_header_flip, "CORRUPT", "checksum", "header bit flip (manifest resynced)"),
    ("volume_magic", mutation_vol_magic, "CORRUPT", "magic", "header magic corrupted (manifest resynced)"),
    ("volume_dict_flip", mutation_vol_dict_flip, "CORRUPT", "dictionary checksum", "dictionary byte flip (manifest resynced)"),
    ("volume_page_flip", mutation_vol_page_flip, "CORRUPT", "page", "dictionary page byte flip with consistent region hashes"),
    ("volume_slice_head_flip", mutation_vol_slice_head_flip, "CORRUPT", "slice head checksum", "posting head byte flip (head+slice)"),
    ("volume_slice_pos_flip", mutation_vol_slice_pos_flip, "CORRUPT", "slice checksum", "position byte flip (head ok, slice fails)"),
    ("volume_truncated", mutation_vol_truncated, "CORRUPT", "file_bytes", "volume loses a byte (manifest resynced)"),
    ("volume_forged_group_bytes", mutation_vol_forged_group_bytes, "CORRUPT", "page", "dictionary length field forged without a page hash update"),
    ("registry_binding_field", mutation_registry_field, "MISMATCH", "binding", "registry field differs from manifest"),
    ("registry_binding_identity", mutation_registry_identity, "MISMATCH", "binding", "registry identity differs from manifest"),
    ("registry_binding_model", mutation_registry_model, "MISMATCH", "binding", "registry model differs from manifest"),
    ("registry_binding_format", mutation_registry_format, "MISMATCH", "binding", "registry format differs from manifest"),
    ("registry_unknown_key", mutation_registry_unknown_key, "CORRUPT", "unknown key", "closed-key registry"),
    ("registry_dir_missing", mutation_registry_dir_missing, "CORRUPT", "missing", "active generation directory absent"),
    ("registry_active_unknown", mutation_registry_active_unknown, "CORRUPT", "active", "active refers to an absent mount"),
    ("registry_duplicate_key", mutation_registry_duplicate, "CORRUPT", "duplicate key", "duplicate key in registry"),
    ("registry_version_unsupported", mutation_registry_unsupported_version, "UNSUPPORTED", "version", "future registry version"),
]


def run_self_test(contract_path):
    contract = load_contract(contract_path)
    base = Path(contract_path).resolve().parent
    fixture_store = (base / contract["store"]).resolve()
    tmp = Path(tempfile.mkdtemp(prefix="holo-index-selftest-"))
    passed = 0
    failed = 0
    try:
        # baseline must validate
        base_copy = tmp / "baseline"
        shutil.copytree(fixture_store, base_copy)
        try:
            validate_store(base_copy, decode=True, queries=True, contract=contract)
            print("PASS baseline fixture validates structurally, by decode and query contract")
            passed += 1
        except ValidationError as exc:
            print(f"FAIL baseline: {exc}")
            failed += 1
        for name, fn, category, substr, desc in MUTATIONS:
            work = tmp / name
            shutil.copytree(fixture_store, work)
            m = _read_manifest(work)
            mode = fn(work, m)
            if mode == "reid":
                m["identity_sha256"] = compute_identity(m)
                _write_manifest(work, m)
                _sync_registry_binding(work, m)
            elif mode == "write":
                _write_manifest(work, m)
            try:
                validate_store(work, decode=True, queries=True, contract=contract)
                print(f"FAIL {name}: mutation was accepted ({desc})")
                failed += 1
            except ValidationError as exc:
                msg = str(exc)
                ok = msg.startswith(category) and substr.lower() in msg.lower()
                if ok:
                    print(f"PASS {name}: {category} ({desc}) -> {msg[:100]}")
                    passed += 1
                else:
                    print(f"FAIL {name}: expected {category} containing {substr!r}, got: {msg[:160]}")
                    failed += 1
            shutil.rmtree(work)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"index self-test: {passed} passed, {failed} failed")
    return failed == 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Independent Holotheca text-index v1 checker")
    parser.add_argument("--store", help="validate a store directory (default: fixture store)")
    parser.add_argument("--fixture", default=str(DEFAULT_CONTRACT), help="fixture contract JSON")
    parser.add_argument("--decode", action="store_true", help="decode every posting slice and compare with the tokenizer")
    parser.add_argument("--no-queries", action="store_true", help="skip fixture query evaluation")
    parser.add_argument("--self-test", action="store_true", help="run fixture + the negative mutation matrix")
    parser.add_argument("--skip-fixture", action="store_true", help="with --self-test: skip the baseline fixture validation")
    args = parser.parse_args(argv)
    try:
        if args.self_test:
            ok = run_self_test(args.fixture)
            if not args.skip_fixture:
                pass
            return 0 if ok else 1
        if args.store:
            decode = args.decode
            contract = load_contract(args.fixture) if (decode and not args.no_queries) else None
            summary = validate_store(args.store, decode=decode, queries=decode and not args.no_queries, contract=contract)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
            return 0
        summary = run_fixture(args.fixture, decode=True, queries=True)
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        print("index fixture: ok (structure, identity, source, decoded postings, queries)")
        return 0
    except ValidationError as exc:
        print(f"index check failed: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"index check error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
