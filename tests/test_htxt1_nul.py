#!/usr/bin/env python3
"""Embedded-NUL regression: native htxt1 vs token-equivalent fallback.

Usage: python test_htxt1_nul.py --cli <holotheca.exe>
"""
import argparse, hashlib, json, struct, subprocess, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser(); ap.add_argument("--cli", required=True); ns = ap.parse_args()
good = HERE/"fixtures/htxt1-nul.holobundle"
expected = json.loads((HERE/"fixtures/htxt1-nul.expected.json").read_text(encoding="utf-8"))
data = bytearray(good.read_bytes()); catoff, clen = struct.unpack_from("<QQ", data, 56)
cat = bytes(data[catoff:catoff+clen]); obj = json.loads(cat)
ix = next(x for x in obj["native_indexes"] if x.get("kind") == "fulltext")
old = ix["sha256"].encode(); pos = cat.find(old); assert pos >= 0
newcat = cat[:pos] + (b"0" if old[:1] != b"0" else b"1") + cat[pos+1:]
csha = hashlib.sha256(newcat).digest(); data[catoff:catoff+clen] = newcat
data[-32:] = csha; data[72:104] = csha; data[104:136] = hashlib.sha256(data[:104]).digest()
with tempfile.TemporaryDirectory(prefix="htxt1-nul-") as td:
    degraded = Path(td)/"degraded.holobundle"; degraded.write_bytes(data)
    for case in expected["queries"]:
        q, limit, want = case["query"], case["limit"], case["hits"]
        for path, access in ((good, "native_fulltext"), (degraded, "scan_fallback")):
            p = subprocess.run([ns.cli, "bundle", str(path), "text", "data", "body", q,
                                "--limit", str(limit)], capture_output=True)
            assert p.returncode == 0, (q, p.returncode, p.stderr)
            got = json.loads(p.stdout); assert len(got) == len(want), (q, access, got, want)
            for g, w in zip(got, want):
                assert (g["row_index"], g["byte_start"], g["byte_end"]) == (w["row_index"], w["byte_start"], w["byte_end"]), (q, access, g, w)
                assert g["access"] == access and g["index"] == "htxt1"
                if access == "scan_fallback":
                    assert g["degraded"] is True and b"answered by scanning" in p.stderr
    # Deep verifier rejects the independently produced malformed-trailing-
    # varint fixture (outer digest/CRC valid); affected query explicitly
    # degrades to the correct non-NUL source hit instead of passing silently.
    malformed = HERE/"fixtures/htxt1-malformed-trailing-varint.holobundle"
    p = subprocess.run([ns.cli, "bundle", str(malformed), "verify"], capture_output=True)
    assert p.returncode != 0 and b"native fulltext occurrence invalid" in p.stderr, (p.returncode, p.stdout, p.stderr)
    p = subprocess.run([ns.cli, "bundle", str(malformed), "text", "data", "body", "a，b", "--limit", "3"], capture_output=True)
    assert p.returncode == 0 and b"answered by scanning" in p.stderr
    got = json.loads(p.stdout)
    assert [(g["row_index"], g["byte_start"], g["byte_end"]) for g in got] == [(7, 0, 5)], got
    assert got[0]["access"] == "scan_fallback" and got[0]["degraded"] is True
    p = subprocess.run([ns.cli, "bundle", str(good), "verify"], capture_output=True)
    assert p.returncode == 0 and json.loads(p.stdout)["ok"] is True
print("HTXT1_NUL_REGRESSION_PASS queries=%d modes=2 malformed_verify=rejected malformed_query=degraded" % len(expected["queries"]))
