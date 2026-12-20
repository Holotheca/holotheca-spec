#!/usr/bin/env python3
"""Independent minimal htxt1 fixture and corruption regression (stdlib only)."""
import hashlib, json, struct
from pathlib import Path

HERE = Path(__file__).resolve().parent

def varint(buf, p):
    v = 0; sh = 0; start = p
    while p < len(buf) and sh <= 63:
        c = buf[p]; p += 1
        if sh == 63 and (c & 0x7f) > 1: raise ValueError("varint overflow")
        v |= (c & 127) << sh
        if c < 128:
            if p - start > 1 and c == 0: raise ValueError("varint non-minimal")
            return v, p
        sh += 7
    raise ValueError("varint truncation")

def parse(blob):
    if len(blob) < 40 or blob[:8] != b"HTXT1\0\0\0": raise ValueError("header")
    ver, flags, docs, terms, pb = struct.unpack_from("<IIQQQ", blob, 8)
    ds = 40 + (terms + 1) * 8
    if ver != 1 or flags or not (ds <= pb <= len(blob)): raise ValueError("geometry")
    offs = struct.unpack_from("<" + "Q" * (terms + 1), blob, 40)
    if offs[0] or offs[-1] != pb - ds or any(a >= b for a, b in zip(offs, offs[1:])): raise ValueError("offsets")
    dic = {}; last = None; tokens = 0
    for i in range(terms):
        p = ds + offs[i]; tl = struct.unpack_from("<H", blob, p)[0]
        if p + 22 + tl > pb: raise ValueError("entry bound")
        term = blob[p+2:p+2+tl]
        if last is not None and last >= term: raise ValueError("term order")
        last = term
        po, dc, occ, plen = struct.unpack_from("<QIII", blob, p+2+tl)
        if pb + po + plen > len(blob): raise ValueError("posting bound")
        b = blob[pb+po:pb+po+plen]; at = 0; row = 0; got = 0; post = []
        for _ in range(dc):
            d, at = varint(b, at); row += d; f, at = varint(b, at)
            if row >= docs or f == 0: raise ValueError("doc")
            pos = off = 0; occs = []
            for _ in range(f):
                dp, at = varint(b, at); do, at = varint(b, at); ln, at = varint(b, at)
                pos += dp; off += do; occs.append((pos, off, ln)); got += 1
            post.append((row, occs))
        if at != len(b) or got != occ: raise ValueError("posting counts")
        dic[term] = post; tokens += got
    return docs, dic, tokens

def toks(s):
    b = s.encode("utf-8"); out = []; i = 0; pos = 0
    while i < len(b):
        c = b[i]
        if c < 128:
            if chr(c).isalnum() and c < 128:
                st = i
                while i < len(b) and b[i] < 128 and chr(b[i]).isalnum(): i += 1
                out.append((b[st:min(i, st+15)].lower(), pos, st, i-st)); pos += 1
            else: i += 1
        else:
            n = 2 if c & 0xe0 == 0xc0 else 3 if c & 0xf0 == 0xe0 else 4 if c & 0xf8 == 0xf0 else 1
            out.append((b[i:i+n], pos, i, n)); pos += 1; i += n
    return out

def phrase(docs, dic, q, limit):
    qt = [x[0] for x in toks(q)]
    if not qt: raise ValueError("empty")
    if any(t not in dic for t in qt): return []
    maps = [{r: o for r, o in dic[t]} for t in qt]; hits = []
    for row, first in dic[qt[0]]:
        if any(row not in m for m in maps[1:]): continue
        for pos, off, _ in first:
            try: occ = [m[row][next(i for i, x in enumerate(m[row]) if x[0] == pos+j)] for j, m in enumerate(maps)]
            except StopIteration: continue
            if len(hits) < limit: hits.append({"row_index": row, "byte_start": off, "byte_end": occ[-1][1]+occ[-1][2]})
    return hits

blob = (HERE/"fixtures/htxt1-minimal.bin").read_bytes()
expect = json.loads((HERE/"fixtures/htxt1-minimal.expected.json").read_text(encoding="utf-8"))
assert hashlib.sha256(blob).hexdigest() == expect["sha256"]
docs, dic, tokens = parse(blob)
assert (docs, len(dic), tokens) == (expect["doc_count"], expect["term_count"], expect["token_count"])
for q in expect["queries"]: assert phrase(docs, dic, q["query"], q["limit"]) == q["hits"], q
# Every stored occurrence agrees with independently tokenized source text.
for term, posts in dic.items():
    for row, occs in posts:
        actual = [(po, off, ln) for tok, po, off, ln in toks(expect["values"][row]) if tok == term]
        assert actual == occs, (term, row)
bad = 0
for mut in (blob[:-1], blob[:20], blob[:8]+b"X"+blob[9:]):
    try: parse(mut)
    except (ValueError, struct.error): bad += 1
badblob = bytearray(blob); badblob[40+0:40+8] = b"\xff"*8
try: parse(bytes(badblob))
except (ValueError, struct.error): bad += 1
assert bad == 4
# R4-2: minimal unsigned LEB128 (7 payload bits, 64-bit bound) positive and
# negative matrix on the independent decoder.
for enc, want in ((b"\x00", 0), (b"\x7f", 127), (b"\x80\x01", 128), (b"\xff\x01", 255),
                  (b"\x80\x80\x01", 16384), (b"\xff" * 9 + b"\x01", (1 << 64) - 1)):
    assert varint(enc, 0) == (want, len(enc)), enc
bad_varints = [b"\x81\x00", b"\x80\x00", b"\x80\x80\x00", b"\x80",
               b"\xff" * 9 + b"\x02", b"\xff" * 10 + b"\x01"]
for enc in bad_varints:
    try:
        varint(enc, 0); raise AssertionError(enc)
    except ValueError:
        pass
print("HTXT1_FIXTURE_PASS terms=%d tokens=%d queries=%d negatives=%d varint_positives=%d varint_negatives=%d" %
      (len(dic), tokens, len(expect["queries"]), bad, 6, len(bad_varints)))
