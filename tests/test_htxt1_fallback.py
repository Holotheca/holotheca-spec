#!/usr/bin/env python3
"""Corrupt-index regression: native phrase vs token-equivalent scan fallback.

Usage: python test_htxt1_fallback.py --cli <holotheca.exe> [--bundles data/bundles]
"""
import argparse, hashlib, json, struct, subprocess, tempfile
from pathlib import Path

ap = argparse.ArgumentParser(); ap.add_argument("--cli", required=True)
ap.add_argument("--bundles", default="data/bundles"); ns = ap.parse_args()
src = Path(ns.bundles)/"chronology.holobundle"
orig_digest = hashlib.sha256(src.read_bytes()).hexdigest()
data = bytearray(src.read_bytes())
catoff, clen = struct.unpack_from("<QQ", data, 56)
cat = data[catoff:catoff+clen]; obj = json.loads(cat)
ix = next(x for x in obj["native_indexes"] if x.get("kind") == "fulltext" and x["column"] == "regime")
old = ix["sha256"].encode(); pos = cat.find(old); assert pos >= 0 and len(old) == 64
newcat = cat[:pos] + (b"0" if old[:1] != b"0" else b"1") + cat[pos+1:]
# Re-sign catalog/footer/header so bundle framing remains valid while the
# full-text descriptor digest no longer matches its blob.
csha = hashlib.sha256(newcat).digest(); data[catoff:catoff+clen] = newcat
data[-32:] = csha; data[72:104] = csha; data[104:136] = hashlib.sha256(data[:104]).digest()
with tempfile.TemporaryDirectory(prefix="htxt1-corrupt-") as td:
    bad = Path(td)/"chronology-badindex.holobundle"; bad.write_bytes(data)
    cases = [("西周", 2), ("西 周", 2), ("西\t周", 2), ("西，周", 2),
             ("西周", 1), ("西周", 1000), ("不存在", 2)]
    for q, limit in cases:
        out = []
        for b in (src, bad):
            p = subprocess.run([ns.cli, "bundle", str(b), "text", "chronology", "regime", q,
                                "--limit", str(limit)], capture_output=True)
            assert p.returncode == 0, (q, p.returncode, p.stderr)
            out.append(json.loads(p.stdout))
        proj = lambda hs: [(x["row_index"], x["byte_start"], x["byte_end"]) for x in hs]
        assert proj(out[0]) == proj(out[1]), (q, limit, out[0], out[1])
        assert all(x["access"] == "native_fulltext" for x in out[0])
        assert all(x["access"] == "scan_fallback" and x["degraded"] for x in out[1])
    for q in ("", "  "):
        for b in (src, bad):
            p = subprocess.run([ns.cli, "bundle", str(b), "text", "chronology", "regime", q,
                                "--limit", "2"], capture_output=True)
            assert p.returncode != 0 and not p.stdout
print("HTXT1_FALLBACK_REGRESSION_PASS cases=%d bundle_unchanged=%s" %
      (len(cases)+2, hashlib.sha256(src.read_bytes()).hexdigest() == orig_digest))
