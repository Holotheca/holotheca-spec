#!/usr/bin/env python3
"""HTXT1 bounds regression: R4-1 descriptor binding and R4-2 minimal LEB128.

Usage: python test_htxt1_bounds.py --cli <holotheca.exe> [--keep DIR]

Stdlib only. Every bundle is built in memory from a small table and written
to a TemporaryDirectory (never to the workspace data). The same fixtures are
checked by the product (`bundle verify`, `bundle text`) and by the independent
checker `check_bundle.py`.
"""
from __future__ import annotations
import argparse
import array
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKER = HERE / "check_bundle.py"
BLOCK = 65536
MAGIC = b"HOLOBN1\0"
BLOCK_MAGIC = b"HBLK1\0\0\0"
END_MAGIC = b"HOLOEND1"

ap = argparse.ArgumentParser()
ap.add_argument("--cli", required=True)
ap.add_argument("--keep")
ns = ap.parse_args()
CLI = str(Path(ns.cli).resolve())
FAIL = 0
CHECKS = 0


def check(name, cond, detail=""):
    global FAIL, CHECKS
    CHECKS += 1
    if not cond:
        FAIL += 1
        print("FAIL %s %s" % (name, detail), flush=True)
    return cond


# --------------------------------------------------------------------------
# In-test tokenizer / htxt1 builder (canonical minimal encodings).
# --------------------------------------------------------------------------
def tokenize(text):
    b = text.encode("utf-8", "surrogateescape")
    out = []; i = 0; pos = 0
    while i < len(b):
        c = b[i]
        if c < 0x80:
            if chr(c).isalnum():
                st = i
                while i < len(b) and b[i] < 0x80 and chr(b[i]).isalnum():
                    i += 1
                out.append((b[st:min(i, st + 15)].lower(), pos, st, i - st)); pos += 1
            else:
                i += 1
        else:
            n = 2 if c & 0xe0 == 0xc0 else 3 if c & 0xf0 == 0xe0 else 4 if c & 0xf8 == 0xf0 else 1
            n = min(n, len(b) - i)
            out.append((b[i:i + n], pos, i, n)); pos += 1; i += n
    return out


def put_varint(out, v):
    while v >= 0x80:
        out.append((v & 0x7f) | 0x80); v >>= 7
    out.append(v)


def put_field(out, name, value, fields):
    start = len(out)
    put_varint(out, value)
    fields.append((name, start, len(out), value))


def collect_terms(values):
    docs = {}
    for row, v in enumerate(values):
        if not isinstance(v, str):
            continue
        for tok, pos, off, ln in tokenize(v):
            docs.setdefault(tok, []).append((row, pos, off, ln))
    return docs


def encode_posting(recs, fields=None):
    out = bytearray(); prev_row = 0; i = 0
    if fields is None:
        fields = []
    while i < len(recs):
        row = recs[i][0]; j = i
        while j < len(recs) and recs[j][0] == row:
            j += 1
        put_field(out, "doc", row - prev_row, fields); prev_row = row
        put_field(out, "freq", j - i, fields)
        pp = oo = 0
        for k in range(i, j):
            _, p, o, ln = recs[k]
            put_field(out, "pos", p - pp, fields); pp = p
            put_field(out, "off", o - oo, fields); oo = o
            put_field(out, "len", ln, fields)
        i = j
    return bytes(out), fields


def assemble_index(doc_count, entries):
    """entries: list of (term_bytes, post_bytes, ndocs, occ) sorted by term."""
    index_body = bytearray(); payloads = []; rel = 0
    offsets = [0]; total = 0
    for term, post, ndocs, occ in entries:
        index_body += struct.pack("<H", len(term)) + term + struct.pack("<QIII", rel, ndocs, occ, len(post))
        payloads.append(post); rel += len(post); offsets.append(len(index_body)); total += occ
    ds = 40 + (len(entries) + 1) * 8
    pb = ds + len(index_body)
    head = bytearray(40); head[:8] = b"HTXT1\0\0\0"
    struct.pack_into("<IIQQQ", head, 8, 1, 0, doc_count, len(entries), pb)
    offbytes = b"".join(struct.pack("<Q", o) for o in offsets)
    return bytes(head) + offbytes + bytes(index_body) + b"".join(payloads), total


def build_index(values):
    """Canonical htxt1 blob for values; returns (blob, meta, details)."""
    docs = collect_terms(values)
    entries = []; details = {}
    for term in sorted(docs):
        post, fields = encode_posting(docs[term])
        nd = sum(1 for f in fields if f[0] == "doc")
        occ = len(docs[term])
        entries.append((term, post, nd, occ))
        details[term] = (post, fields, nd, occ)
    blob, total = assemble_index(len(values), entries)
    meta = {"doc_count": len(values), "term_count": len(entries), "token_count": total}
    return blob, meta, details


# --------------------------------------------------------------------------
# Raw bundle writer (codec 0 blocks only; same layout as bundle-v1).
# --------------------------------------------------------------------------
class RawBlocks:
    def __init__(self, f):
        self.f = f; self.buf = bytearray(); self.logical = 0; self.offsets = []

    def _flush(self):
        if not self.buf:
            return
        raw = bytes(self.buf); self.buf.clear()
        off = self.f.tell(); self.offsets.append(off)
        self.f.write(struct.pack("<8sB3xIII", BLOCK_MAGIC, 0, len(raw), len(raw),
                                 zlib.crc32(raw) & 0xffffffff))
        self.f.write(raw)

    def write(self, data):
        start = self.logical; view = memoryview(data)
        while view:
            room = BLOCK - len(self.buf); take = min(room, len(view))
            self.buf.extend(view[:take]); view = view[take:]; self.logical += take
            if len(self.buf) == BLOCK:
                self._flush()
        return start

    def finish(self):
        self._flush()


def enc_row(v):
    if v is None:
        return struct.pack("<IB", 1, 0)
    if isinstance(v, int):
        return struct.pack("<IBq", 1, 1, v)
    b = v.encode("utf-8", "surrogateescape")
    return struct.pack("<IBI", 1, 3, len(b)) + b


def write_bundle(path, values, blob, meta, table="data", column="body",
                 descriptor_table=None, descriptor_column=None):
    with open(path, "wb") as z:
        z.write(bytes(4096))
        w = RawBlocks(z)
        start = w.logical; ends = array.array("Q"); n = 0
        for v in values:
            rec = enc_row(v); at = w.write(rec); ends.append(at - start); n += 1
        data_length = w.logical - start; ends.append(data_length)
        if sys.byteorder != "little":
            ends.byteswap()
        dir_offset = w.write(ends.tobytes())
        info = {"row_count": n, "data_offset": start, "data_length": data_length,
                "dir_offset": dir_offset}
        ix = dict(kind="fulltext", encoding="htxt1",
                  table=table if descriptor_table is None else descriptor_table,
                  column=column if descriptor_column is None else descriptor_column,
                  logical_offset=w.write(blob), length=len(blob),
                  sha256=hashlib.sha256(blob).hexdigest(), **meta)
        w.finish()
        bt = z.tell()
        for off in w.offsets:
            z.write(struct.pack("<Q", off))
        obj = dict(format="holo.bundle", version=1, package_id="r5-bounds",
                   block_size=BLOCK,
                   source=dict(path="r5", sha256="0" * 64, bytes=1),
                   corpora=[dict(id="r5", name="r5")],
                   tables=[dict(name=table, origin="primary:r5",
                                columns=[dict(name=column, type="TEXT", not_null=False,
                                              primary_key=False)], **info)],
                   attachments=[], native_indexes=[ix])
        cat = json.dumps(obj, separators=(",", ":")).encode()
        o = z.tell(); z.write(cat)
        h = hashlib.sha256(cat).digest(); size = z.tell() + 64
        z.write(struct.pack("<8sQQQ32s", END_MAGIC, size, o, len(cat), h))
        head = struct.pack("<8sIIIIQQQQQQ32s", MAGIC, 1, 4096, 0, BLOCK, size, 4096,
                           len(w.offsets), bt, o, len(cat), h)
        z.seek(0)
        z.write(head + hashlib.sha256(head).digest())


# --------------------------------------------------------------------------
# Runners
# --------------------------------------------------------------------------
def run(args, cwd):
    return subprocess.run([CLI] + args, cwd=str(cwd), capture_output=True)


def verify_rc(path, cwd):
    r = run(["bundle", str(path), "verify"], cwd)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def checker_rc(path, cwd):
    r = subprocess.run([sys.executable, "-B", str(CHECKER), str(path)], cwd=str(cwd),
                       capture_output=True)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def query(path, phrase, limit, cwd):
    r = run(["bundle", str(path), "text", "data", "body", phrase, "--limit", str(limit)], cwd)
    out = r.stdout.decode("utf-8", "replace").strip()
    err = r.stderr.decode("utf-8", "replace")
    try:
        hits = json.loads(out) if out else None
    except ValueError:
        hits = None
    return r.returncode, hits, out, err


def proj(hits):
    return [(h["row_index"], h["byte_start"], h["byte_end"]) for h in hits]


def expect_native(path, phrase, limit, want, cwd, label):
    rc, hits, out, err = query(path, phrase, limit, cwd)
    ok = rc == 0 and hits is not None and proj(hits) == want and \
        all(h["access"] == "native_fulltext" and h["index"] == "htxt1" for h in hits)
    check(label + ":native", ok, "%r %r %r" % (rc, out[:200], err[:200]))
    return hits


def expect_fallback(path, phrase, limit, want, cwd, label):
    rc, hits, out, err = query(path, phrase, limit, cwd)
    ok = rc == 0 and hits is not None and proj(hits) == want and \
        all(h["access"] == "scan_fallback" and h["index"] == "htxt1" and h["degraded"] is True
            for h in hits) and "answered by scanning" in err
    check(label + ":fallback", ok, "%r %r %r" % (rc, out[:200], err[:200]))
    return hits


# --------------------------------------------------------------------------
# Test bodies
# --------------------------------------------------------------------------
def main():
    global FAIL, CHECKS
    tmp = Path(ns.keep).resolve() if ns.keep else Path(tempfile.mkdtemp(prefix="htxt1-bounds-"))
    if ns.keep:
        tmp.mkdir(parents=True, exist_ok=True)
    cwd = tmp

    # ---- A. Legal controls: NUL bytes, cross-block offset, overlaps. ----
    a_values = ["\0\0A\0\0a\0a\0", "\0" * 65537 + "a"]
    blob, meta, _ = build_index(a_values)
    pa = tmp / "control.holobundle"
    write_bundle(pa, a_values, blob, meta)
    rc, msg = verify_rc(pa, cwd); check("control:verify", rc == 0 and '"ok":true' in msg, msg[:200])
    rc, msg = checker_rc(pa, cwd); check("control:checker", rc == 0, msg[:200])
    expect_native(pa, "a", 5, [(0, 2, 3), (0, 5, 6), (0, 7, 8), (1, 65537, 65538)], cwd, "control:a")
    expect_native(pa, "a a", 5, [(0, 2, 6), (0, 5, 8)], cwd, "control:aa")
    expect_native(pa, "a a a", 5, [(0, 2, 8)], cwd, "control:aaa")
    expect_native(pa, "a", 2, [(0, 2, 3), (0, 5, 6)], cwd, "control:limit2")
    expect_native(pa, "a", 0, [], cwd, "control:limit0")
    # control: no hit phrase is a clean native []
    rc, hits, out, err = query(pa, "zzz", 5, cwd)
    check("control:absent", rc == 0 and hits == [] and "degraded" not in err, out + err)

    # A degraded (digest mismatch) control still falls back equivalently.
    pa_bad = tmp / "degraded.holobundle"
    # Build via helper, flip the descriptor digest, re-sign catalog/footer/header.
    write_bundle(pa_bad, a_values, blob, meta)
    d = bytearray(pa_bad.read_bytes())
    catoff, clen = struct.unpack_from("<QQ", d, 56)
    cat = bytes(d[catoff:catoff + clen])
    old = hashlib.sha256(blob).hexdigest().encode(); pos = cat.find(old)
    newcat = cat[:pos] + (b"0" if old[:1] != b"0" else b"1") + cat[pos + 1:]
    csha = hashlib.sha256(newcat).digest(); d[catoff:catoff + clen] = newcat
    d[-32:] = csha; d[72:104] = csha; d[104:136] = hashlib.sha256(d[:104]).digest()
    pa_bad.write_bytes(d)
    rc, msg = verify_rc(pa_bad, cwd); check("degraded:verify", rc != 0, msg[:200])
    rc, msg = checker_rc(pa_bad, cwd); check("degraded:checker", rc != 0, msg[:200])
    expect_fallback(pa_bad, "a", 5, [(0, 2, 3), (0, 5, 6), (0, 7, 8), (1, 65537, 65538)], cwd, "degraded:a")

    # ---- B. R4-1 descriptor binding. ----
    # B1. two-row table, descriptor+header claim three rows, second doc id 2.
    b1 = tmp / "row_mismatch_more.holobundle"
    mb = bytearray(blob)
    pb = struct.unpack_from("<Q", mb, 32)[0]
    base_meta = dict(meta)
    # build the mismatching copy from the same layout as the QH probe.
    b1_blob, b1_meta, _ = build_index(a_values)
    m2 = bytearray(b1_blob); pb2 = struct.unpack_from("<Q", m2, 32)[0]
    struct.pack_into("<Q", m2, 16, 3)       # header doc_count
    m2[pb2 + 11] = 2                        # second document id 1 -> 2
    write_bundle(b1, a_values, bytes(m2), dict(meta, doc_count=3))
    rc, msg = verify_rc(b1, cwd)
    check("row_mismatch_more:verify", rc != 0 and "doc_count" in msg, msg[:200])
    rc, msg = checker_rc(b1, cwd)
    check("row_mismatch_more:checker", rc != 0 and "doc_count" in msg, msg[:200])
    want_a = [(0, 2, 3), (0, 5, 6), (0, 7, 8), (1, 65537, 65538)]
    hits = expect_fallback(b1, "a", 5, want_a, cwd, "row_mismatch_more:a")
    check("row_mismatch_more:no-phantom-row", hits is not None and all(h["row_index"] < 2 for h in hits))
    expect_fallback(b1, "a a", 5, [(0, 2, 6), (0, 5, 8)], cwd, "row_mismatch_more:aa")
    expect_fallback(b1, "a a a", 5, [(0, 2, 8)], cwd, "row_mismatch_more:aaa")

    # B2. three-row table, descriptor says two: the third row must still be found
    #     by the source scan fallback (index understates the row count).
    b2_values = ["a", "a", "a"]
    b2_blob, _, b2_details = build_index(b2_values)
    # shrink the declared count to 2 and drop the posting of row 2 by rebuilding
    # the prefix postings: doc0 row0, doc1 row1.
    t_a = b"a"
    post_full, fields_full = b2_details[t_a][0], b2_details[t_a][1]
    post_two, _ = encode_posting([r for r in [(0, 0, 0, 1), (1, 0, 0, 1)]])
    blob2, total2 = assemble_index(2, [(t_a, post_two, 2, 2)])
    b2 = tmp / "row_mismatch_fewer.holobundle"
    write_bundle(b2, b2_values, blob2, {"doc_count": 2, "term_count": 1, "token_count": total2})
    rc, msg = verify_rc(b2, cwd)
    check("row_mismatch_fewer:verify", rc != 0 and "doc_count" in msg, msg[:200])
    rc, msg = checker_rc(b2, cwd)
    check("row_mismatch_fewer:checker", rc != 0 and "doc_count" in msg, msg[:200])
    expect_fallback(b2, "a", 5, [(0, 0, 1), (1, 0, 1), (2, 0, 1)], cwd, "row_mismatch_fewer:a")

    # B3. descriptor names a missing table / column.
    b3 = tmp / "bad_table.holobundle"
    write_bundle(b3, a_values, blob, meta, descriptor_table="missing")
    rc, msg = verify_rc(b3, cwd)
    check("bad_table:verify", rc != 0 and "unknown table" in msg, msg[:200])
    rc, msg = checker_rc(b3, cwd); check("bad_table:checker", rc != 0 and "unknown table" in msg, msg[:200])
    rc, hits, out, err = query(b3, "a", 5, cwd)
    check("bad_table:query-fails", rc != 0 and out == "", "%r %r %r" % (rc, out[:100], err[:160]))

    b4 = tmp / "bad_column.holobundle"
    write_bundle(b4, a_values, blob, meta, descriptor_column="missing")
    rc, msg = verify_rc(b4, cwd)
    check("bad_column:verify", rc != 0 and "unknown column" in msg, msg[:200])
    rc, msg = checker_rc(b4, cwd); check("bad_column:checker", rc != 0 and "unknown column" in msg, msg[:200])
    rc, hits, out, err = query(b4, "a", 5, cwd)
    check("bad_column:query-fails", rc != 0 and out == "", "%r %r %r" % (rc, out[:100], err[:160]))

    # B4. doc_count matches the table but a posting document id is out of range.
    b5 = tmp / "bad_row.holobundle"
    m5 = bytearray(b1_blob); # header doc_count 2, doc id 2 -> out of range
    m5[pb2 + 11] = 2
    write_bundle(b5, a_values, bytes(m5), meta)
    rc, msg = verify_rc(b5, cwd); check("bad_row:verify", rc != 0, msg[:200])
    rc, msg = checker_rc(b5, cwd); check("bad_row:checker", rc != 0 and "row range" in msg, msg[:200])
    expect_fallback(b5, "a", 5, want_a, cwd, "bad_row:a")

    # B5. empty table and all-NULL/non-TEXT rows: doc_count is the table row count.
    for label, vals in (("empty_table", []), ("all_null_rows", [None, None, None])):
        bl, mt, _ = build_index(vals)
        p = tmp / (label + ".holobundle")
        write_bundle(p, vals, bl, mt)
        rc, msg = verify_rc(p, cwd)
        check(label + ":verify", rc == 0, "%r %r" % (rc, msg[:200]))
        rc, msg = checker_rc(p, cwd); check(label + ":checker", rc == 0, "%r %r" % (rc, msg[:200]))
        rc, hits, out, err = query(p, "a", 5, cwd)
        check(label + ":query", rc == 0 and hits == [], "%r %r %r" % (rc, out[:120], err[:160]))

    # B6. NULL and non-TEXT rows count toward doc_count; only TEXT contributes.
    b6_values = [None, "a", 7, "", "a a"]
    b6_blob, b6_meta, _ = build_index(b6_values)
    b6 = tmp / "null_and_types.holobundle"
    write_bundle(b6, b6_values, b6_blob, b6_meta)
    rc, msg = verify_rc(b6, cwd); check("null_and_types:verify", rc == 0, msg[:200])
    rc, msg = checker_rc(b6, cwd); check("null_and_types:checker", rc == 0, msg[:200])
    expect_native(b6, "a", 10, [(1, 0, 1), (4, 0, 1), (4, 2, 3)], cwd, "null_and_types:a")

    # B7. first and last row hits.
    b7_values = ["a"] + ["x"] * 8 + ["a"]
    b7_blob, b7_meta, _ = build_index(b7_values)
    b7 = tmp / "first_last_rows.holobundle"
    write_bundle(b7, b7_values, b7_blob, b7_meta)
    rc, msg = verify_rc(b7, cwd); check("first_last_rows:verify", rc == 0, msg[:200])
    rc, msg = checker_rc(b7, cwd); check("first_last_rows:checker", rc == 0, msg[:200])
    expect_native(b7, "a", 10, [(0, 0, 1), (9, 0, 1)], cwd, "first_last_rows:a")

    # ---- C. R4-2 minimal unsigned LEB128 on every posting field. ----
    c_values = ["a b a", "a"]
    c_blob, c_meta, c_details = build_index(c_values)
    pc = tmp / "min_base.holobundle"
    write_bundle(pc, c_values, c_blob, c_meta)
    rc, msg = verify_rc(pc, cwd); check("min_base:verify", rc == 0, msg[:200])
    rc, msg = checker_rc(pc, cwd); check("min_base:checker", rc == 0, msg[:200])
    base_a = [(0, 0, 1), (0, 4, 5), (1, 0, 1)]
    expect_native(pc, "a", 10, base_a, cwd, "min_base:a")
    expect_native(pc, "a b", 10, [(0, 0, 3)], cwd, "min_base:ab")
    expect_native(pc, "b a", 10, [(0, 2, 5)], cwd, "min_base:ba")
    expect_native(pc, "a a", 10, [], cwd, "min_base:aa")
    expect_native(pc, "a", 128, base_a, cwd, "min_base:limit128")
    expect_native(pc, "a", 2, base_a[:2], cwd, "min_base:limit2")

    post, fields, nd, occ = c_details[b"a"]
    def pick(name, want_value=None, skip=0):
        for idx, f in enumerate(fields):
            if f[0] == name and (want_value is None or f[3] == want_value):
                if skip == 0:
                    return f
                skip -= 1
        raise AssertionError("no field %s" % name)

    targets = [("doc", pick("doc", 1)), ("freq", pick("freq")),
               ("pos", pick("pos", 2)), ("off", pick("off", 4)), ("len", pick("len"))]

    def nonminimal_bytes(v, extra):
        b = bytearray()
        put_varint(b, v)
        b[-1] |= 0x80
        for _ in range(extra - 1):
            b.append(0x80)
        b.append(0x00)
        return bytes(b)

    variants = ["nonminimal1", "nonminimal2", "truncated", "overflow10", "overflow11"]
    count = 0
    for fname, (_, s, e, val) in targets:
        orig = post[s:e]
        for variant in variants:
            if variant == "nonminimal1":
                rep = nonminimal_bytes(val, 1)
            elif variant == "nonminimal2":
                rep = nonminimal_bytes(val, 2)
            elif variant == "truncated":
                rep = bytes(orig[:-1]) + bytes([orig[-1] | 0x80])
            elif variant == "overflow10":
                rep = b"\xff" * 9 + b"\x02"
            else:
                rep = b"\xff" * 10 + b"\x01"
            mutated = post[:s] + rep + post[e:]
            bl, total = assemble_index(len(c_values), [(b"a", mutated, nd, occ)])
            mt = {"doc_count": len(c_values), "term_count": 1, "token_count": total}
            p = tmp / ("varint_%s_%s.holobundle" % (fname, variant))
            write_bundle(p, c_values, bl, mt)
            label = "varint_%s_%s" % (fname, variant)
            rc, msg = verify_rc(p, cwd)
            check(label + ":verify", rc != 0, "%r %r" % (rc, msg[:160]))
            rc, msg = checker_rc(p, cwd)
            check(label + ":checker", rc != 0, "%r %r" % (rc, msg[:160]))
            # query must not trust the corrupt index: explicit scan fallback
            expect_fallback(p, "a", 10, base_a, cwd, label)
            count += 1

    # ---- D. Legal zero / 127 / 128 / multi-byte positives. ----
    # (label, values, phrase, want hits, term whose posting must be multi-byte or None)
    legals = [
        ("zero_controls", ["a"], "a", [(0, 0, 1)], None),
        ("len127", ["x" * 127], "x" * 127, [(0, 0, 127)], None),
        ("len128", ["x" * 128], "x" * 128, [(0, 0, 128)], b"x" * 15),
        ("off127", [" " * 127 + "a"], "a", [(0, 127, 128)], None),
        ("posoff128", ["z " * 128 + "a"], "a", [(0, 256, 257)], b"a"),
        ("freq127", ["a " * 127], "a", [(0, 2 * k, 2 * k + 1) for k in range(127)], None),
        ("freq128", ["a " * 128], "a", [(0, 2 * k, 2 * k + 1) for k in range(128)], b"a"),
        ("docdelta128", ["b"] * 128 + ["a"], "a", [(128, 0, 1)], b"a"),
    ]
    for label, vals, phrase, want, multi_term in legals:
        bl, mt, dt = build_index(vals)
        p = tmp / (label + ".holobundle")
        write_bundle(p, vals, bl, mt)
        rc, msg = verify_rc(p, cwd); check(label + ":verify", rc == 0, "%r %r" % (rc, msg[:200]))
        rc, msg = checker_rc(p, cwd); check(label + ":checker", rc == 0, "%r %r" % (rc, msg[:200]))
        limit = max(len(want), 1)
        expect_native(p, phrase, limit, want, cwd, label)
        # the canonical builder really emitted a multi-byte (>=128) varint
        if multi_term is not None:
            raw = dt[multi_term][0]
            has_multi = any((b & 0x80) for b in raw)
            check(label + ":multibyte-encoded", has_multi, raw[:24].hex())

    if FAIL:
        print("HTXT1_BOUNDS_FAIL checks=%d failed=%d" % (CHECKS, FAIL))
        return 1
    print("HTXT1_BOUNDS_PASS checks=%d fixtures=%d" % (CHECKS, len(list(tmp.glob('*.holobundle')))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
