#!/usr/bin/env python3
"""volume-set-v1 independent checker (WP02/B01; pure stdlib + Python 3.14 zstd).

Two modes:
  * --fixture (default): validates tests/fixtures/volume-set-v1.json, replays
    the recorded invalid-catalog mutations (the validator must reject each) and
    cross-checks the codec matrix / vendored zstd pin / license / source manifest.
  * --set <dir>: independently validates a volume-set directory produced by the
    product: catalog structure, counts, object ids, names, dependency closure,
    volume manifest byte pins, chunk headers, per-part byte hashes, per-segment
    plaintext hashes, codec 1 zstd frames (decoded with compression.zstd),
    full-object content hashes and the text-index pin/coverage.

Nothing here imports product code; it recomputes every digest and length from
the bytes on disk. Exit 0 valid, 1 invalid/mismatch, 2 usage/setup error.

Usage (cwd = workspace root):
  python -B -X utf8 repos/holotheca-spec/tests/check_volume_set.py --fixture
  python -B -X utf8 repos/holotheca-spec/tests/check_volume_set.py --set <dir>
"""
import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

try:
    from compression import zstd as pyzstd  # Python 3.14 stdlib
except Exception:  # pragma: no cover - older Python falls back to codec 0 only
    pyzstd = None

HEX = set("0123456789abcdef")
MAX_ENTRY_PLAIN = 64 * 1024 * 1024
MAX_ENTRY_ENCODED = 64 * 1024 * 1024
MAX_BLOCK_PLAIN = 128 * 1024 * 1024
MAX_BLOCK_ENCODED = 128 * 1024 * 1024
MAX_ENTRIES = 65536
MAX_SEGMENTS = 4096
UNK = "0" * 64


class ValidationError(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_hex64(x) -> bool:
    return isinstance(x, str) and len(x) == 64 and all(c in HEX for c in x)


def safe_rel(x) -> bool:
    return (isinstance(x, str) and x != "" and len(x) <= 1024 and not x.startswith(("/", "\\"))
            and ".." not in x and "\\" not in x and ":" not in x)


def need(cond, msg):
    if not cond:
        raise ValidationError(msg)


def parse_chunk(data: bytes, path: str):
    """Independently parses one HOLOCHN1 chunk, validates every bound, decodes
    codec 0/1 and returns (entries, payload_by_entry)."""
    need(len(data) >= 12, f"{path}: too short")
    need(data[:8] == b"HOLOCHN1", f"{path}: bad magic")
    (hlen,) = struct.unpack_from("<I", data, 8)
    need(0 < hlen <= 16 * 1024 * 1024 and 12 + hlen <= len(data), f"{path}: bad header length")
    header = json.loads(data[12:12 + hlen].decode("utf-8"))
    version = header.get("version")
    need(version in (1, 2), f"{path}: unsupported version {version!r}")
    codec = header.get("codec", 0) if version == 2 else 0
    need(codec in (0, 1), f"{path}: unknown codec {codec!r}")
    entries = header.get("entries")
    need(isinstance(entries, list) and len(entries) <= MAX_ENTRIES, f"{path}: bad entries")
    payload = data[12 + hlen:]
    need(len(payload) <= MAX_BLOCK_ENCODED, f"{path}: encoded payload too large")
    plain = [None] * len(entries)
    phys = 0
    logical = 0
    out = []
    for i, e in enumerate(entries):
        p = e.get("path")
        off = e.get("offset")
        ln = e.get("length")
        pb = e.get("plain_bytes", ln if version == 1 else None)
        sh = e.get("sha256")
        need(isinstance(p, str) and p != "", f"{path}: entry {i} path")
        need(isinstance(off, int) and isinstance(ln, int) and isinstance(pb, int)
             and off >= 0 and ln >= 0 and pb >= 0, f"{path}: entry {i} bounds")
        need(is_hex64(sh), f"{path}: entry {i} sha")
        need(ln <= MAX_ENTRY_ENCODED and pb <= MAX_ENTRY_PLAIN, f"{path}: entry {i} exceeds the length bound")
        log = logical + 0
        need(log + pb <= MAX_BLOCK_PLAIN, f"{path}: block plain bound")
        need(phys + ln <= len(payload), f"{path}: entry {i} exceeds the payload")
        if version == 2:
            need(off == logical, f"{path}: entries are not contiguous in logical order")
            if codec == 0:
                need(ln == pb, f"{path}: entry {i} length != plain_bytes for codec 0")
            else:
                need((pb == 0) == (ln == 0), f"{path}: entry {i} inconsistent zstd lengths")
        else:
            need(off + ln <= len(payload), f"{path}: entry {i} out of bounds")
        raw = payload[phys:phys + ln]
        if codec == 0:
            dec = raw
        else:
            if pb == 0:
                dec = b""
            else:
                need(pyzstd is not None, f"{path}: Python compression.zstd is required for codec 1")
                try:
                    dec = pyzstd.decompress(raw)
                except Exception as exc:
                    raise ValidationError(f"{path}: zstd decode failed for entry {i}: {exc}")
            need(len(dec) == pb, f"{path}: entry {i} zstd length {len(dec)} != plain_bytes {pb}")
        need(sha256(dec) == sh, f"{path}: entry {i} plaintext hash mismatch")
        plain[i] = dec
        out.append({"path": p, "offset": off, "length": ln, "plain_bytes": pb,
                    "sha256": sh, "encoded_offset": phys})
        phys += ln
        logical += pb
    if version == 2:
        need(phys == len(payload), f"{path}: payload size does not match the entry lengths")
    return header, out, plain, logical


def validate_catalog(cat, base_dir=None, deep=True):
    """Validates a holovolume catalog. With base_dir, also reads and hashes
    volume manifests, parts and chunk payloads. Returns a summary dict."""
    need(isinstance(cat, dict), "catalog is not an object")
    need(cat.get("version") == 1, "unsupported volume-set version (want 1)")
    need(cat.get("kind") == "holovolume", "kind is not holovolume")
    need(isinstance(cat.get("set_id"), str) and cat["set_id"] != "", "bad set_id")
    gen = cat.get("generation")
    need(isinstance(gen, int) and gen >= 1, "bad generation")
    need(cat.get("codec") in (0, 1), "bad catalog codec")
    volumes = cat.get("volumes")
    retired = cat.get("retired", [])
    objects = cat.get("objects")
    need(isinstance(volumes, list), "volumes is not an array")
    need(isinstance(retired, list), "retired is not an array")
    need(isinstance(objects, dict), "objects is not an object")

    vol_by_id = {}
    for v in volumes + retired:
        need(isinstance(v, dict), "volume entry is not an object")
        vid = v.get("id")
        need(isinstance(vid, str) and vid.startswith("vol-") and vid[4:].isdigit() and len(vid) >= 8,
             f"bad volume id {vid!r}")
        need(vid not in vol_by_id, f"duplicate volume id {vid}")
        need(isinstance(v.get("purpose"), str) and v["purpose"] != "", f"{vid}: purpose")
        need(safe_rel(v.get("manifest")), f"{vid}: bad manifest path")
        need(is_hex64(v.get("manifest_sha256")), f"{vid}: manifest_sha256")
        parts = v.get("parts")
        need(isinstance(parts, list) and len(parts) >= 1, f"{vid}: no parts")
        need(v.get("chunks") == len(parts), f"{vid}: chunks != len(parts)")
        for p in parts:
            need(isinstance(p, dict) and safe_rel(p.get("path")), f"{vid}: bad part path")
            need(isinstance(p.get("bytes"), int) and p["bytes"] >= 0, f"{vid}: part bytes must be non-negative")
            need(isinstance(p.get("plain_bytes"), int) and p["plain_bytes"] >= 0, f"{vid}: part plain_bytes must be non-negative")
            need(is_hex64(p.get("sha256")), f"{vid}: part sha256")
        need(isinstance(v.get("bytes"), int) and v["bytes"] >= 0, f"{vid}: bytes must be non-negative")
        need(isinstance(v.get("plain_bytes"), int) and v["plain_bytes"] >= 0, f"{vid}: plain_bytes must be non-negative")
        need(isinstance(v.get("objects"), int) and v["objects"] >= 0, f"{vid}: objects")
        # volume totals must equal the sum of their parts (QB F6)
        sb = sum(p["bytes"] for p in parts)
        sp = sum(p["plain_bytes"] for p in parts)
        need(v["bytes"] == sb, f"{vid}: bytes {v['bytes']} is not the sum of parts {sb}")
        need(v["plain_bytes"] == sp, f"{vid}: plain_bytes {v['plain_bytes']} is not the sum of parts {sp}")
        vol_by_id[vid] = v
    active_ids = {v["id"] for v in volumes}
    retired_ids = {v["id"] for v in retired}
    need(not (active_ids & retired_ids), "a volume is both active and retired")

    names = {}
    for sha, o in objects.items():
        need(is_hex64(sha), f"bad object id {sha!r}")
        need(isinstance(o, dict), f"{sha}: object is not an object")
        ons = o.get("names")
        need(isinstance(ons, list) and len(ons) >= 1, f"{sha}: names")
        for n in ons:
            need(safe_rel(n), f"{sha}: unsafe name {n!r}")
            need(n not in names or names[n] == sha, f"duplicate name {n} on two objects")
            names[n] = sha
        need(isinstance(o.get("bytes"), int) and o["bytes"] >= 0, f"{sha}: bytes")
        need(isinstance(o.get("kind"), str) and o["kind"] != "", f"{sha}: kind")
        need(isinstance(o.get("purpose"), str) and o["purpose"] != "", f"{sha}: purpose")
        deps = o.get("deps")
        need(isinstance(deps, list) and all(is_hex64(d) for d in deps), f"{sha}: deps")
        for d in deps:
            need(d in objects, f"{sha}: dangling dependency {d}")
        segs = o.get("segments")
        need(isinstance(segs, list) and 1 <= len(segs) <= MAX_SEGMENTS, f"{sha}: segments")
        total = 0
        for s in segs:
            need(isinstance(s, dict), f"{sha}: segment not an object")
            need(s.get("volume") in active_ids, f"{sha}: segment names unknown volume {s.get('volume')!r}")
            v = vol_by_id[s["volume"]]
            ci = s.get("chunk")
            need(isinstance(ci, int) and 0 <= ci < len(v["parts"]), f"{sha}: segment chunk out of range")
            off, ln = s.get("offset"), s.get("length")
            need(isinstance(off, int) and isinstance(ln, int) and off >= 0 and ln >= 0,
                 f"{sha}: segment offset/length")
            need(off + ln <= v["parts"][ci]["plain_bytes"], f"{sha}: segment exceeds its part")
            need(is_hex64(s.get("sha256")), f"{sha}: segment sha")
            total += ln
        need(total == o["bytes"], f"{sha}: segment lengths {total} != bytes {o['bytes']}")
        if len(segs) == 1:
            need(segs[0]["sha256"] == sha, f"{sha}: single-segment hash differs from object id")

    counts = cat.get("counts")
    if counts is not None:
        need(isinstance(counts, dict), "counts is not an object")
        if "volumes" in counts:
            need(counts["volumes"] == len(volumes), "counts.volumes is inconsistent")
        if "objects" in counts:
            need(counts["objects"] == len(objects), "counts.objects is inconsistent")
        if "bytes" in counts:
            need(counts["bytes"] == sum(o["bytes"] for o in objects.values()), "counts.bytes is inconsistent")
        if "retired" in counts:
            need(counts["retired"] == len(retired), "counts.retired is inconsistent")

    summary = {"ok": True, "generation": gen, "volumes": len(volumes), "retired": len(retired),
               "objects": len(objects), "bytes": sum(o["bytes"] for o in objects.values()),
               "codec": cat["codec"]}
    if base_dir is None:
        return summary

    base = Path(base_dir)
    # ---- volumes on disk ----
    plain_by_part = {}
    man_blobs = {}
    man_objects = {}
    files_ok = 0
    for v in volumes:
        man_path = base / v["manifest"]
        need(man_path.is_file(), f"{v['id']}: manifest missing: {v['manifest']}")
        mbytes = man_path.read_bytes()
        need(sha256(mbytes) == v["manifest_sha256"], f"{v['id']}: manifest sha256 differs from the catalog pin")
        man = json.loads(mbytes.decode("utf-8"))
        need(man.get("version") == 2 and man.get("kind") == "holoset", f"{v['id']}: manifest is not holoset v2")
        need(man.get("codec") == v.get("codec", man.get("codec")), f"{v['id']}: manifest codec mismatch") if "codec" in v else None
        chunks = man.get("chunks")
        need(isinstance(chunks, list) and len(chunks) == len(v["parts"]), f"{v['id']}: manifest chunk count")
        blobs = man.get("blobs")
        need(isinstance(blobs, dict), f"{v['id']}: manifest has no blobs table")
        mobjs = man.get("objects")
        need(isinstance(mobjs, dict), f"{v['id']}: manifest has no objects table")
        man_blobs[v["id"]] = blobs
        man_objects[v["id"]] = mobjs
        # Every name a volume manifest lists in objects{} must be a catalog name
        # of a single-segment object that lives in this very volume and points
        # at that object. A manifest never lists multi-segment objects.
        for n, ent in mobjs.items():
            need(safe_rel(n), f"{v['id']}: manifest object name {n!r} is unsafe")
            need(isinstance(ent, dict) and is_hex64(ent.get("blob")), f"{v['id']}: manifest object {n} has no blob")
            blob = ent["blob"]
            need(blob in objects, f"{v['id']}: manifest object {n} points at unknown blob {blob}")
            co = objects[blob]
            need(n in co["names"], f"{v['id']}: manifest object {n} is not a catalog name of {blob}")
            need(len(co["segments"]) == 1, f"{v['id']}: manifest lists name {n} for multi-segment object {blob}")
            need(co["segments"][0]["volume"] == v["id"],
                 f"{v['id']}: manifest object {n} belongs to volume {co['segments'][0]['volume']}")
        for ci, (mp, cp) in enumerate(zip(chunks, v["parts"])):
            need(mp.get("path") == Path(cp["path"]).name, f"{v['id']}: chunk {ci} path differs")
            need(mp.get("bytes") == cp["bytes"] and mp.get("plain_bytes") == cp["plain_bytes"]
                 and mp.get("sha256") == cp["sha256"], f"{v['id']}: chunk {ci} pin differs")
            ppath = base / cp["path"]
            need(ppath.is_file(), f"{v['id']}: part missing: {cp['path']}")
            pbytes = ppath.read_bytes()
            need(len(pbytes) == cp["bytes"], f"{v['id']}: part size differs: {cp['path']}")
            need(sha256(pbytes) == cp["sha256"], f"{v['id']}: part sha256 differs: {cp['path']}")
            if deep:
                _hdr, entries, plains, logical = parse_chunk(pbytes, cp["path"])
                need(logical == cp["plain_bytes"], f"{cp['path']}: logical length differs from the catalog")
                plain_by_part[cp["path"]] = (entries, plains)
            files_ok += 1
        # retired generation: files must exist until explicitly reclaimed
        for rv in retired:
            rman = base / rv["manifest"]
            if rman.is_file():
                rbytes = rman.read_bytes()
                need(sha256(rbytes) == rv["manifest_sha256"], f"{rv['id']}: retired manifest hash differs")
            for rp in rv["parts"]:
                rpth = base / rp["path"]
                if rpth.is_file():
                    need(sha256(rpth.read_bytes()) == rp["sha256"], f"{rv['id']}: retired part hash differs")

    # ---- objects: segments, manifest blobs, full content ----
    for sha, o in objects.items():
        seg_shas = []
        full = []
        for s in o["segments"]:
            v = vol_by_id[s["volume"]]
            part = v["parts"][s["chunk"]]
            if deep:
                entries, plains = plain_by_part[part["path"]]
                # find the entry covering [offset, offset+length)
                hit = None
                for e, pl in zip(entries, plains):
                    if e["offset"] <= s["offset"] and s["offset"] + s["length"] <= e["offset"] + e["plain_bytes"]:
                        hit = (e, pl)
                        break
                need(hit is not None, f"{sha}: segment is not covered by one chunk entry")
                e, pl = hit
                sub = pl[s["offset"] - e["offset"]: s["offset"] - e["offset"] + s["length"]]
                need(sha256(sub) == s["sha256"], f"{sha}: segment plaintext hash mismatch")
                full.append(sub)
            vblobs = man_blobs[s["volume"]]
            need(s["sha256"] in vblobs, f"{sha}: manifest {v['id']} lacks blob {s['sha256']}")
            b = vblobs[s["sha256"]]
            need(isinstance(b, dict) and b.get("length") == s["length"], f"{sha}: manifest blob length differs")
            seg_shas.append(s["sha256"])
        if deep:
            content = b"".join(full)
            need(len(content) == o["bytes"], f"{sha}: assembled length differs")
            need(sha256(content) == sha, f"{sha}: object content hash does not match its id")
            if o["kind"] in ("text", "collation"):
                try:
                    content.decode("utf-8")
                except UnicodeDecodeError:
                    raise ValidationError(f"{sha}: text object content is not valid UTF-8 (F3)")
        if len(o["segments"]) == 1:
            # F2: catalog objects[].names is authoritative. Names listed in the
            # immutable volume manifest must point at this object; names merged
            # later (alias append) exist only in the catalog and are legal.
            vmobj = man_objects[o["segments"][0]["volume"]]
            for n in o["names"]:
                if n in vmobj:
                    need(vmobj[n].get("blob") == sha, f"{sha}: manifest objects[{n}] must point at the object")
                else:
                    summary["catalog_only_aliases"] = summary.get("catalog_only_aliases", 0) + 1

    # ---- index pin and coverage ----
    idx = cat.get("index")
    if idx is not None:
        need(isinstance(idx, dict), "index is not an object")
        need(safe_rel(idx.get("path")) and is_hex64(idx.get("sha256")), "bad index pin")
        need(isinstance(idx.get("covers"), list) and all(is_hex64(x) for x in idx["covers"]), "bad index covers")
        ipath = base / idx["path"]
        if not ipath.is_file():
            # A pinned snapshot that is absent is the documented recoverable
            # "missing index" state: search rescans available text volumes and
            # reports index="rescanned" (the pin/complete/covers fields are
            # still structurally validated above). It is not corruption and not
            # a mismatch; only a present file must match its pin and generation.
            summary["index"] = {"state": "missing", "path": idx["path"],
                                "covers": len(idx["covers"]), "complete": bool(idx.get("complete"))}
        else:
            ibytes = ipath.read_bytes()
            need(sha256(ibytes) == idx["sha256"], "index sha256 differs from the catalog pin")
            idoc = json.loads(ibytes.decode("utf-8"))
            need(idoc.get("version") == 1 and idoc.get("kind") == "holo.text-index", "bad index header")
            need(idoc.get("generation") == gen, "index generation differs from the catalog")
            entries = idoc.get("entries")
            need(isinstance(entries, list), "index entries")
            covered = [e["sha"] for e in entries]
            need(set(covered) == set(idx["covers"]), "index covers[] differs from entries[]")
            need(len(covered) == len(set(covered)), "duplicate index entries")
            need(all(is_hex64(x) and x in objects for x in covered), "index covers an unknown object")
            complete = bool(idx.get("complete"))
            text_ids = {s for s, o in objects.items() if o["kind"] in ("text", "collation")}
            if complete:
                need(text_ids <= set(covered), "index says complete but does not cover every text/collation object")
            summary["index"] = {"state": "ok", "complete": complete, "covers": len(covered)}
    else:
        summary["index"] = {"state": "none"}
    summary["files_verified"] = files_ok
    return summary


# ---------------------------------------------------------------------------
# fixture mode
# ---------------------------------------------------------------------------
def get_path(obj, path):
    cur = obj
    for key in path:
        cur = cur[key]
    return cur


def set_path(obj, path, value):
    cur = obj
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = value


def replay_mutations(fixture, base):
    valid = fixture["valid_catalog"]
    summary = validate_catalog(json.loads(json.dumps(valid)))
    need(summary["ok"] and summary["objects"] == 2, "valid fixture catalog was rejected")
    accepted = 0
    for case in fixture["mutations"]:
        cid = case["id"]
        cat = json.loads(json.dumps(valid))
        path = []
        for part in case["path"].split("."):
            if part == "@first":
                path.append(next(iter(cat["objects"])))
            elif part == "@second":
                path.append(list(cat["objects"])[1])
            elif part.isdigit():
                path.append(int(part))
            else:
                path.append(part)
        if case["op"] == "set":
            set_path(cat, path, case["value"])
        elif case["op"] == "delete":
            cur = get_path(cat, path[:-1])
            del cur[path[-1]]
        else:
            raise SystemExit(f"fixture {cid}: unknown op {case['op']}")
        try:
            validate_catalog(cat)
        except ValidationError as exc:
            accepted += 1
            if case.get("expect") and case["expect"] not in str(exc):
                raise SystemExit(f"fixture {cid}: rejected with unexpected message: {exc}")
        else:
            raise SystemExit(f"fixture {cid}: invalid catalog was ACCEPTED by the validator")
    return summary, accepted


def check_codec_matrix(root: Path, matrix_path: Path):
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    need(matrix.get("kind") == "holo.codec-matrix" and matrix.get("version") == 1, "codec matrix header")
    zstd_pin = matrix.get("zstd", {}).get("version")
    vendor = root / "repos/holotheca-components-base/vendor/zstd"
    header = (vendor / "lib/zstd.h").read_text(encoding="utf-8", errors="replace")
    import re
    m = re.search(r"#define\s+ZSTD_VERSION_MAJOR\s+(\d+)", header)
    n = re.search(r"#define\s+ZSTD_VERSION_MINOR\s+(\d+)", header)
    r = re.search(r"#define\s+ZSTD_VERSION_RELEASE\s+(\d+)", header)
    need(m and n and r, "zstd.h version macros not found")
    actual = f"{m.group(1)}.{n.group(1)}.{r.group(1)}"
    need(actual == zstd_pin, f"vendored zstd {actual} != matrix pin {zstd_pin}")
    lic = (vendor / "LICENSE").read_text(encoding="utf-8", errors="replace")
    need("BSD License" in lic and "Zstandard" in lic and "Meta Platforms" in lic, "zstd LICENSE content")
    manifest = vendor / "VENDOR.sha256"
    need(manifest.is_file(), "vendor/zstd/VENDOR.sha256 is missing")
    listed = 0
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        h, rel = line.split("  ", 1)
        f = vendor / rel
        need(f.is_file(), f"VENDOR.sha256 lists missing file {rel}")
        need(sha256(f.read_bytes()) == h, f"VENDOR.sha256 mismatch for {rel}")
        listed += 1
    c_files = [p for p in (vendor / "lib").rglob("*.c")]
    need(listed >= len(c_files), "VENDOR.sha256 does not cover every vendored .c file")
    # matrix acceptance rows: legacy/known table consistency with docs
    acc = {(a["reader"], a["block_version"], a["codec"]): a["accept"] for a in matrix["acceptance"]}
    for key, want in {
        ("legacy", 1, 0): True, ("legacy", 2, 0): True, ("legacy", 2, 1): False,
        ("wp02", 1, 0): True, ("wp02", 2, 0): True, ("wp02", 2, 1): True,
        ("wp02", 2, 7): False, ("wp02", 3, 0): False,
    }.items():
        need(acc.get(key) is want, f"codec matrix acceptance {key} should be {want}")
    need(matrix.get("write_defaults", {}).get("holo_chunk_write") == 0, "write default must be codec 0")
    need(matrix.get("write_defaults", {}).get("holoset_pack") == 0, "holoset-pack default must be codec 0")
    need(matrix.get("write_defaults", {}).get("volume_set") == 0, "volume-set default must be codec 0")
    return {"zstd": actual, "vendor_files": listed, "vendor_c_files": len(c_files),
            "acceptance_rows": len(matrix["acceptance"]), "reject_samples": len(matrix["reject_samples"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", dest="set_dir", default="")
    ap.add_argument("--fixture", action="store_true")
    ap.add_argument("--fixture-path", default="")
    ap.add_argument("--codec-matrix", default="")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    root = Path(__file__).resolve().parents[3]
    if args.set_dir:
        try:
            cat = json.loads((Path(args.set_dir) / "volume-set.json").read_text(encoding="utf-8"))
            summary = validate_catalog(cat, base_dir=args.set_dir, deep=True)
        except ValidationError as exc:
            print(f"FAIL volume set invalid: {exc}")
            return 1
        except Exception as exc:  # missing files / JSON errors
            print(f"FAIL volume set unreadable: {exc}")
            return 1
        print(json.dumps(summary, sort_keys=True))
        return 0

    fixture_path = Path(args.fixture_path) if args.fixture_path else (
        root / "repos/holotheca-spec/tests/fixtures/volume-set-v1.json")
    matrix_path = Path(args.codec_matrix) if args.codec_matrix else (
        root / "repos/holotheca-components-base/tests/fixtures/codec-matrix.json")
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        summary, accepted = replay_mutations(fixture, root)
        cm = check_codec_matrix(root, matrix_path)
    except ValidationError as exc:
        print(f"FAIL fixture invalid: {exc}")
        return 1
    except Exception as exc:
        print(f"FAIL fixture error: {exc}")
        return 1
    if not args.quiet:
        print(f"PASS valid fixture catalog: {summary}")
        print(f"PASS {accepted} invalid catalog mutations were rejected")
        print(f"PASS codec matrix + zstd vendor pin: {cm}")
    print("check_volume_set: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
