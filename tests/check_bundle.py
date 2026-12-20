#!/usr/bin/env python3
"""Independent checker for holobundle v1 (spec/docs/bundle-v1.md).

Usage: check_bundle.py FILE.holobundle [--source SOURCE.sqlite]
Without --source it verifies all framing, blocks, row records and attachments.
With --source it also compares every base table row/column/value read-only.
"""
from __future__ import annotations
import argparse
import ctypes
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import sys
import urllib.parse
import zlib

U32 = struct.Struct("<I")
U64 = struct.Struct("<Q")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle")
    ap.add_argument("--source")
    ap.add_argument("--no-zstd", action="store_true")
    ap.add_argument("--skip-token-source", action="store_true",
                    help="decode htxt structure only; skip occurrence/source token comparison")
    ap.add_argument("--ascii-token-source-only", action="store_true",
                    help="source-compare every ASCII-title run occurrence; other terms structural only")
    ns = ap.parse_args()
    path = Path(ns.bundle)
    data = memoryview(path.read_bytes())
    total_bytes = len(data)
    errors = []
    def require(ok, msg):
        if not ok:
            raise ValueError(msg)
    try:
        require(len(data) >= 4096 + 64, "too short")
        require(bytes(data[:8]) == b"HOLOBN1\0", "magic")
        version, hsize, flags, block = struct.unpack_from("<IIII", data, 8)
        require((version, hsize, flags, block) == (1, 4096, 0, 65536), "version/header geometry")
        require(bytes(data[104:136]) == hashlib.sha256(data[:104]).digest(), "header checksum")
        fsize, doff, nb, btoff, coff, clen = struct.unpack_from("<QQQQQQ", data, 24)
        csha = bytes(data[72:104])
        require(fsize == len(data) and doff == 4096 and nb > 0, "size/block count")
        require(coff == btoff + nb * 8 and btoff > doff and coff > btoff, "section offsets")
        require(len(data) - coff - clen == 64, "footer position")
        foot = data[coff + clen:]
        require(bytes(foot[:8]) == b"HOLOEND1", "footer magic")
        ff, fco, fcl = struct.unpack_from("<QQQ", foot, 8)
        require((ff, fco, fcl, bytes(foot[32:64])) == (fsize, coff, clen, csha), "footer binding")
        catalog_bytes = bytes(data[coff:coff + clen])
        require(hashlib.sha256(catalog_bytes).digest() == csha, "catalog SHA-256")
        catalog = json.loads(catalog_bytes.decode("utf-8"))
        require(catalog.get("format") == "holo.bundle" and catalog.get("version") == 1, "catalog version")
        require(catalog.get("block_size") == block, "catalog block size")
        offsets = [U64.unpack_from(data, btoff + i * 8)[0] for i in range(nb)]
        require(all(doff <= o and o + 24 <= btoff for o in offsets), "block offset range")
        require(all(a < b for a, b in zip(offsets, offsets[1:])), "block offsets strictly increasing")
        lib = None
        if not ns.no_zstd:
            for cand in [r"C:\msys64\mingw64\bin\libzstd.dll", "libzstd.dll", "libzstd.so.1", "libzstd.dylib"]:
                try:
                    lib = ctypes.CDLL(cand)
                    break
                except OSError:
                    pass
        stream = bytearray()
        seen_codecs = [0, 0]
        for bi, off in enumerate(offsets):
            require(bytes(data[off:off + 8]) == b"HBLK1\0\0\0", f"block {bi} magic")
            codec = data[off + 8]
            require(data[off + 9:off + 12] == b"\0\0\0", f"block {bi} reserved")
            rlen, slen, crc = struct.unpack_from("<III", data, off + 12)
            require(1 <= rlen <= block and off + 24 + slen <= btoff, f"block {bi} lengths")
            payload = bytes(data[off + 24:off + 24 + slen])
            if codec == 0:
                require(slen == rlen, f"block {bi} raw length")
                raw = payload
            elif codec == 1:
                require(lib is not None and slen <= block, f"block {bi} zstd unavailable/size")
                lib.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
                lib.ZSTD_decompress.restype = ctypes.c_size_t
                lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
                lib.ZSTD_isError.restype = ctypes.c_uint
                dst = ctypes.create_string_buffer(rlen)
                got = lib.ZSTD_decompress(dst, rlen, payload, slen)
                require(not lib.ZSTD_isError(got) and got == rlen, f"block {bi} zstd decode")
                raw = dst.raw
            else:
                raise ValueError(f"block {bi} unknown codec {codec}")
            seen_codecs[codec] += 1
            require(zlib.crc32(raw) & 0xFFFFFFFF == crc, f"block {bi} CRC")
            stream.extend(raw)
        logical = stream
        # The compressed image is no longer needed after CRC-verified blocks
        # and catalog/footer have been consumed. Release it before deep indexes
        # so huge packages can run occurrence-source validation without
        # retaining both compressed bytes and decoded row caches.
        data.release()
        del data

        def slice_logic(off, length):
            require(off >= 0 and length >= 0 and off + length <= len(logical), "logical range")
            return logical[off:off + length]

        def decode(record):
            p = 0
            require(len(record) >= 4, "row short")
            (n,) = U32.unpack_from(record, p); p += 4
            vals = []
            for _ in range(n):
                require(p < len(record), "row value tag truncation")
                tag = record[p]; p += 1
                if tag == 0:
                    vals.append(None)
                elif tag in (1, 2):
                    require(p + 8 <= len(record), "row fixed truncation")
                    if tag == 1:
                        vals.append(struct.unpack_from("<q", record, p)[0])
                    else:
                        rawbits = record[p:p+8]
                        vals.append(("REAL_BITS", rawbits.hex()))
                    p += 8
                elif tag in (3, 4):
                    require(p + 4 <= len(record), "row variable length truncation")
                    (ln,) = U32.unpack_from(record, p); p += 4
                    require(p + ln <= len(record), "row variable truncation")
                    body = record[p:p+ln]; p += ln
                    vals.append(body if tag == 4 else body.decode("utf-8", "surrogateescape"))
                else:
                    raise ValueError(f"unknown value tag {tag}")
            require(p == len(record), "row trailing bytes")
            return vals

        total_rows = 0
        table_dirs = {}
        table_summaries = []
        for t in catalog["tables"]:
            n = t["row_count"]; cols = t["columns"]; do = t["data_offset"]; dl = t["data_length"]; dd = t["dir_offset"]
            require(n >= 0 and len(cols) > 0 and dl >= 0, "table dimensions")
            directory = slice_logic(dd, (n + 1) * 8)
            ends = [U64.unpack_from(directory, i * 8)[0] for i in range(n + 1)]
            table_dirs[t["name"]] = (t, ends)
            require(ends[0] == 0 and ends[-1] == dl, "directory endpoints")
            require(all(a <= b for a, b in zip(ends, ends[1:])), "directory monotonic")
            src_con = None
            src_cur = None
            src_buf = []
            if ns.source:
                p = Path(ns.source).resolve()
                origin = t.get("origin", "")
                if origin.startswith("auxiliary:"):
                    p = p.parent.parent / origin.split(":", 1)[1]
                uri = "file:" + urllib.parse.quote(p.as_posix(), safe="/:") + "?mode=ro&immutable=1"
                src_con = sqlite3.connect(uri, uri=True)
                src_con.execute("PRAGMA query_only=ON")
                src_con.text_factory = lambda b: b.decode("utf-8", "surrogateescape")
                got_cols = [r[0] for r in src_con.execute(f'SELECT * FROM "{t["name"]}" LIMIT 0').description]
                require(got_cols == [c["name"] for c in cols], f"{t['name']} column names")
                src_cur = src_con.execute(f'SELECT * FROM "{t["name"]}"')
            for i in range(n):
                require(ends[i + 1] - ends[i] >= 4, "empty row record")
                vals = decode(logical[do + ends[i]:do + ends[i + 1]])
                require(len(vals) == len(cols), f"{t['name']} row {i} column count")
                if ns.source:
                    if not src_buf:
                        src_buf = src_cur.fetchmany(4096)
                    require(len(src_buf) > 0, f"{t['name']} source has too few rows")
                    srcrow = src_buf.pop(0)
                    for ci, (a, b) in enumerate(zip(srcrow, vals)):
                        if isinstance(a, float):
                            ok = isinstance(b, tuple) and b[0] == "REAL_BITS" and b[1] == struct.pack("<d", a).hex()
                        else:
                            ok = a == b and type(a) is type(b)
                        require(ok, f"{t['name']} row {i} column {ci} value mismatch")
            total_rows += n
            table_summaries.append({"name": t["name"], "rows": n, "columns": len(cols)})
            if ns.source:
                require(not src_buf and src_cur.fetchone() is None, f"{t['name']} bundle has too many rows")
                src_con.close()
        # Independent hidx1 validation: decode every key and verify it is
        # strictly sorted and that the bundle row at the stored row index
        # really carries that primary-key value.
        index_summaries = []
        index_entries = 0
        for ix in catalog.get("native_indexes", []):
            require((ix.get("kind"), ix.get("encoding")) in (("primary_key", "hidx1"), ("fulltext", "htxt1")),
                    "native index kind/encoding")
            body = bytes(slice_logic(ix["logical_offset"], ix["length"]))
            require(hashlib.sha256(body).hexdigest() == ix["sha256"], "native index digest")
            if ix["kind"] == "fulltext":
                require(len(body) >= 40 and body[:8] == b"HTXT1\0\0\0", "htxt magic")
                iv, flags, docs_total, terms_total, post_base = struct.unpack_from("<IIQQQ", body, 8)
                require(iv == 1 and flags == 0 and docs_total == ix["doc_count"] and terms_total == ix["term_count"], "htxt header")
                ds = 40 + (terms_total + 1) * 8
                require(ds <= post_base <= len(body), "htxt sections")
                # R4-1: the descriptor is bound to a real table and column and
                # its doc_count must equal that table's row count (NULL and
                # non-TEXT rows are rows too), not just the header's own copy.
                require(ix["table"] in table_dirs, "htxt descriptor unknown table")
                t, ends = table_dirs[ix["table"]]
                colnames = [c["name"] for c in t["columns"]]
                require(ix["column"] in colnames, "htxt descriptor unknown column")
                require(docs_total == t["row_count"], "htxt descriptor doc_count differs from table row count")
                colidx = colnames.index(ix["column"])
                # Deep occurrence/source-token validation caches decoded row bytes.
                # Up to ~3.2 GB table data is intentional for the final shenbao
                # full occurrence audit; callers may pass --skip-token-source on
                # memory-constrained hosts.
                token_cache = {} if t["data_length"] <= 3200 * 1024 * 1024 else None
                offs = [U64.unpack_from(body, 40 + i * 8)[0] for i in range(terms_total + 1)]
                require(offs[0] == 0 and offs[-1] == post_base - ds and all(a < b for a, b in zip(offs, offs[1:])), "htxt dictionary offsets")
                prev_term = None; occ_total = 0
                for ti in range(terms_total):
                    p = ds + offs[ti]
                    tl = struct.unpack_from("<H", body, p)[0]; term = body[p+2:p+2+tl]
                    require(prev_term is None or prev_term < term, "htxt dictionary order")
                    prev_term = term
                    po, docs, occ, plen = struct.unpack_from("<QIII", body, p + 2 + tl)
                    require(po + plen <= len(body) - post_base, "htxt posting bounds")
                    buf = body[post_base+po:post_base+po+plen]; at = 0; last_row = 0
                    def getvar():
                        nonlocal at
                        v = 0; sh = 0; start = at
                        while at < len(buf):
                            c = buf[at]; at += 1
                            if sh == 63 and (c & 0x7f) > 1: raise ValueError("htxt varint overflow")
                            v |= (c & 127) << sh
                            if c < 128:
                                # R4-2: unsigned LEB128 must be minimal; a
                                # multi-byte value never ends in a zero group.
                                if at - start > 1 and c == 0: raise ValueError("htxt non-minimal varint")
                                return v
                            sh += 7
                        raise ValueError("htxt varint truncation")
                    require(docs > 0 and occ > 0, "htxt empty posting descriptor")
                    total = 0
                    for di in range(docs):
                        d = getvar(); freq = getvar()
                        require(di == 0 or d > 0, "htxt document delta not increasing")
                        require(freq > 0, "htxt empty frequency")
                        last_row += d; require(last_row < t["row_count"], "htxt row range"); total += freq
                        require(total <= occ, "htxt occurrence total")
                        raw = None
                        need_raw = not ns.skip_token_source and (
                            not ns.ascii_token_source_only or term[0] < 0x80)
                        if need_raw:
                            if token_cache is not None:
                                raw = token_cache.get(last_row)
                            if raw is None:
                                actual = decode(logical[t["data_offset"] + ends[last_row]:
                                                       t["data_offset"] + ends[last_row + 1]])[colidx]
                                require(isinstance(actual, str), "htxt source text type")
                                raw = actual.encode("utf-8", "surrogateescape")
                                if token_cache is not None and len(token_cache) < 100000:
                                    token_cache[last_row] = raw
                        pos = 0; off = 0; last_pos = -1; last_off = -1
                        for oj in range(freq):
                            dp = getvar(); do = getvar(); ln = getvar()
                            require(oj == 0 or (dp > 0 and do > 0), "htxt occurrence delta not increasing")
                            require(ln > 0, "htxt occurrence length")
                            pos += dp; off += do
                            require(pos <= 0xffffffff and off <= 0xffffffff and ln <= 0xffffffff, "htxt occurrence bounds")
                            require(pos > last_pos and off > last_off, "htxt position/offset monotonic bounds")
                            last_pos = pos; last_off = off
                            if raw is not None:
                                require(off + ln <= len(raw), "htxt source occurrence bounds")
                                if raw[off] < 0x80:
                                    require(raw[off:off + min(ln, 15)].lower() == term, "htxt ASCII source token mismatch")
                                else:
                                    require(raw[off:off + ln] == term, "htxt UTF-8 source token mismatch")
                    require(at == len(buf) and total == occ, "htxt posting counts")
                    occ_total += occ
                require(occ_total == ix["token_count"], "htxt token total")
                index_entries += occ_total
                index_summaries.append({"table": ix["table"], "column": ix["column"], "kind": "fulltext", "terms": terms_total, "tokens": occ_total})
                continue
            require(ix.get("key_type") in ("text", "integer"), "native index key type")
            require(body[:8] == b"HIDX1\0\0\0", "native index magic")
            iv, ik, count = struct.unpack_from("<IIQ", body, 8)
            require(iv == 1 and ik == 1 and count == ix["entry_count"], "native index header")
            es = ix["entries_start"]
            require(es == 24 + (count + 1) * 8 and es <= len(body), "native index geometry")
            require(ix["table"] in table_dirs, "native index table")
            t, ends = table_dirs[ix["table"]]
            colidx = [c["name"] for c in t["columns"]].index(ix["column"])
            previous = None
            for j in range(count):
                a = U64.unpack_from(body, 24 + j * 8)[0]
                c = U64.unpack_from(body, 24 + (j + 1) * 8)[0]
                require(es + a + 8 <= es + c <= len(body), "native index entry bounds")
                e = body[es + a:es + c]
                if ix["key_type"] == "integer":
                    require(len(e) == 16, "integer index entry width")
                    key = struct.unpack_from("<q", e, 0)[0]
                    row = U64.unpack_from(e, 8)[0]
                    order = key
                else:
                    klen = U32.unpack_from(e, 0)[0]
                    require(klen + 12 == len(e), "text index entry width")
                    raw_key = e[4:4+klen]
                    key = raw_key.decode("utf-8", "surrogateescape")
                    row = U64.unpack_from(e, 4+klen)[0]
                    order = raw_key
                require(row < t["row_count"], "native index row range")
                if previous is not None:
                    require(order > previous, "native index key order/duplicates")
                previous = order
                actual = decode(logical[t["data_offset"] + ends[row]:
                                         t["data_offset"] + ends[row + 1]])[colidx]
                require(type(actual) is type(key) and actual == key,
                        "native index key disagrees with bundle row")
            index_entries += count
            index_summaries.append({"table": ix["table"], "column": ix["column"],
                                    "key_type": ix["key_type"], "entries": count})
        for a in catalog.get("attachments", []):
            body = slice_logic(a["logical_offset"], a["length"])
            require(hashlib.sha256(body).hexdigest() == a["sha256"], f"attachment {a['name']} digest")
        print(json.dumps({"ok": True, "package_id": catalog["package_id"], "bytes": total_bytes,
                          "blocks": nb, "codecs": {"raw": seen_codecs[0], "zstd": seen_codecs[1]},
                          "tables": table_summaries, "rows": total_rows,
                          "attachments": len(catalog.get("attachments", [])),
                          "native_indexes": index_summaries,
                          "native_index_entries": index_entries,
                          "source_compared": bool(ns.source)}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
