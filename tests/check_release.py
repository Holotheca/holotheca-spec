#!/usr/bin/env python3
"""Independent checker for Holotheca current-snapshot releases (WP04/D19).

Protocol: docs/release-v1.md. Does not use the C component implementation: it
parses release.json / volume-set.json / volume manifests / HOLOCHN1 chunks
itself (reusing check_volume_set.py for the volume-set layer, which includes
an independent stdlib zstd decoder) and checks every pin, digest, entry and
the strict physical file allowlist.

Usage:
  python -B -X utf8 repos/holotheca-spec/tests/check_release.py --release <dir>
  python -B -X utf8 repos/holotheca-spec/tests/check_release.py --release <dir> --self-test
"""
import argparse
import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_volume_set import validate_catalog, ValidationError  # noqa: E402

WARNING = "user files may embed their own history; repository export cannot remove it"
IMAGE_SUFFIX = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def need(cond, msg):
    if not cond:
        raise ValidationError(msg)


def hex64(x):
    return isinstance(x, str) and len(x) == 64 and all(c in "0123456789abcdef" for c in x)


def token(x):
    return (isinstance(x, str) and 1 <= len(x) <= 128 and x[0].isalnum()
            and all(c.isalnum() or c in "._-" for c in x))


def safe_rel(p):
    if not isinstance(p, str) or not (1 <= len(p) <= 255):
        return False
    if p.startswith("/") or p.endswith("/") or "\\" in p or ":" in p:
        return False
    parts = p.split("/")
    return all(part not in ("", ".", "..") for part in parts) and all(ord(c) >= 32 and c != "\x7f" for c in p)


def is_image_like(path):
    low = path.lower()
    return low.endswith(IMAGE_SUFFIX) or low.startswith("images/") or low.startswith("image/")


def is_composition_like(path):
    low = path.lower()
    return (low.startswith("compositions/") or low.startswith("composition/")
            or low.endswith(".composition.json") or low.endswith("/composition.json")
            or low.endswith("/compositions.json") or low in ("composition.json", "compositions.json"))


def snapshot_digest(entries):
    h = hashlib.sha256()
    for e in sorted(entries, key=lambda x: x["path"]):
        h.update(f"{e['path']}\t{e['blob']}\t{e['size']}\t{e['kind']}\n".encode("utf-8"))
    return h.hexdigest()


def validate_release(release_dir):
    base = Path(release_dir)
    need(base.is_dir(), f"release directory missing: {base}")
    try:
        doc = json.loads((base / "release.json").read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValidationError(f"release.json unreadable: {exc}")
    need(isinstance(doc, dict), "release.json root is not an object")
    required = {"format", "release_format", "name", "version", "edition", "created_at",
                "source", "snapshot", "entries", "set", "volumes", "index",
                "complete", "standalone", "capabilities", "warnings"}
    need(set(doc) == required, f"release.json top-level keys differ: {sorted(set(doc) ^ required)}")
    need(doc["format"] == "holo.release.v1" and doc["release_format"] == 1, "bad release header")
    need(token(doc["name"]) and token(doc["version"]), "bad name/version token")
    edition = doc["edition"]
    need(edition in ("standalone", "reference"), "bad edition")
    need(isinstance(doc["created_at"], str) and 20 <= len(doc["created_at"]) <= 32, "bad created_at")
    src = doc["source"]
    need(isinstance(src, dict) and set(src) == {"history_mode", "commit", "repo_id"}, "bad source")
    need(src["history_mode"] in ("full", "light", "none"), "bad source.history_mode")
    need(isinstance(src["commit"], str) and src["commit"].startswith("c-") and src["commit"][2:].isdigit(), "bad source.commit")
    need(isinstance(src["repo_id"], str) and 1 <= len(src["repo_id"]) <= 200, "bad source.repo_id")
    entries = doc["entries"]
    need(isinstance(entries, list) and 1 <= len(entries) <= 512, "bad entries array")
    paths = []
    for i, e in enumerate(entries):
        need(isinstance(e, dict), f"entry {i} is not an object")
        allowed = {"path", "blob", "size", "kind", "store", "state", "reason"}
        need(set(e) <= allowed and {"path", "blob", "size", "kind", "store", "state"} <= set(e),
             f"entry {i} keys invalid")
        need(safe_rel(e["path"]), f"entry {i} unsafe path {e.get('path')!r}")
        need(hex64(e["blob"]), f"entry {i} bad blob")
        need(isinstance(e["size"], int) and not isinstance(e["size"], bool) and 0 <= e["size"] <= 64 * 1024 * 1024,
             f"entry {i} bad size")
        need(e["kind"] in ("text", "binary"), f"entry {i} bad kind")
        need(e["store"] in ("repo", "pool"), f"entry {i} bad store")
        need(e["state"] in ("included", "external", "missing"), f"entry {i} bad state")
        if e["state"] != "included":
            need(e.get("reason") in ("shared_pool_reference", "offline", "corrupt",
                                     "trimmed_or_unavailable", "locked", "unavailable"),
                 f"entry {i} non-included entry needs a valid reason")
        else:
            need("reason" not in e, f"entry {i} included entry must not carry a reason")
        if e["state"] == "external":
            need(edition == "reference" and e["store"] == "pool", f"entry {i}: external only for pool in reference edition")
        if e["state"] == "missing":
            need(edition == "reference", f"entry {i}: standalone release lists a missing entry")
        paths.append(e["path"])
    need(paths == sorted(paths) and len(set(paths)) == len(paths), "entries are not strictly sorted/unique")
    # snapshot stats/digest
    included = [e for e in entries if e["state"] == "included"]
    external = [e for e in entries if e["state"] == "external"]
    missing = [e for e in entries if e["state"] == "missing"]
    seen, unique_bytes, unique_included = set(), 0, set()
    for e in entries:
        if e["blob"] not in seen:
            seen.add(e["blob"])
            unique_bytes += e["size"]
        if e["state"] == "included":
            unique_included.add(e["blob"])
    snap = doc["snapshot"]
    need(isinstance(snap, dict) and set(snap) == {
        "digest", "objects", "bytes", "unique_blobs", "unique_bytes",
        "included_objects", "included_bytes", "external_objects", "missing_objects"}, "bad snapshot object")
    need(snap["digest"] == snapshot_digest(entries), "snapshot.digest mismatch")
    for key, val in (("objects", len(entries)), ("bytes", sum(e["size"] for e in entries)),
                     ("unique_blobs", len(seen)), ("unique_bytes", unique_bytes),
                     ("included_objects", len(included)), ("included_bytes", sum(e["size"] for e in included)),
                     ("external_objects", len(external)), ("missing_objects", len(missing))):
        need(snap[key] == val and isinstance(snap[key], int), f"snapshot.{key} mismatch")
    complete = not external and not missing
    standalone = edition == "standalone" and complete
    need(isinstance(doc["complete"], bool) and doc["complete"] == complete, "complete flag contradicts entries")
    need(isinstance(doc["standalone"], bool) and doc["standalone"] == standalone, "standalone flag contradicts edition/entries")
    need(edition != "standalone" or complete, "standalone release is not complete")
    caps = {"read": bool(included), "search": any(e["kind"] == "text" for e in included),
            "image": any(e["kind"] == "binary" and is_image_like(e["path"]) for e in included),
            "composition": any(is_composition_like(e["path"]) for e in included),
            "independent": standalone}
    need(doc["capabilities"] == caps, "capabilities contradict entries/edition")
    need(isinstance(doc["warnings"], list) and all(isinstance(w, str) for w in doc["warnings"])
         and WARNING in doc["warnings"], "warnings must contain the embedded-history warning")

    # catalog
    setpin = doc["set"]
    need(isinstance(setpin, dict) and set(setpin) == {"path", "sha256", "generation", "volumes", "objects", "bytes"},
         "bad set pin")
    need(setpin["path"] == "volume-set.json", "set.path must be volume-set.json")
    cat_bytes = (base / "volume-set.json").read_bytes()
    need(sha256(cat_bytes) == setpin["sha256"], "volume-set.json sha256 differs from release set pin")
    cat = json.loads(cat_bytes.decode("utf-8"))
    summary = validate_catalog(cat, base_dir=str(base), deep=True)
    need(cat["generation"] == setpin["generation"], "set.generation mismatch")
    need(len(cat["volumes"]) == setpin["volumes"], "set.volumes mismatch")
    need(len(cat["objects"]) == setpin["objects"] == len(unique_included), "set.objects mismatch")
    need(sum(e["size"] for e in included) == setpin["bytes"], "set.bytes mismatch")

    # release.volumes vs catalog.volumes
    rv, cv = doc["volumes"], cat["volumes"]
    need(isinstance(rv, list) and len(rv) == len(cv), "release volumes count differs from catalog")
    for i, (a, b) in enumerate(zip(rv, cv)):
        need(isinstance(a, dict) and set(a) == {"id", "manifest", "manifest_sha256", "parts"}, f"release volume {i} keys")
        need(a["id"] == b["id"] and a["manifest"] == b["manifest"] and
             a["manifest_sha256"] == b["manifest_sha256"], f"volume {i} pin differs from catalog")
        need(isinstance(a["parts"], list) and len(a["parts"]) == len(b["parts"]), f"volume {i} parts count")
        for j, (pa, pb) in enumerate(zip(a["parts"], b["parts"])):
            need(isinstance(pa, dict) and set(pa) == {"path", "bytes", "plain_bytes", "sha256"}, f"volume {i} part {j} keys")
            for k in ("path", "bytes", "plain_bytes", "sha256"):
                need(pa[k] == pb[k], f"volume {i} part {j} {k} differs from catalog")
            pfull = base / pa["path"]
            need(pfull.is_file() and sha256(pfull.read_bytes()) == pa["sha256"], f"part {pa['path']} pin mismatch")
    idx = doc["index"]
    need(isinstance(idx, dict) and set(idx) == {"path", "sha256"}, "bad index pin")
    need(idx["path"] == cat["index"]["path"] and idx["sha256"] == cat["index"]["sha256"], "index pin differs from catalog")
    need((base / idx["path"]).is_file(), "index file missing")
    need(sha256((base / idx["path"]).read_bytes()) == idx["sha256"], "index pin mismatch")

    # catalog objects <-> included entries (one name per included entry, no extras)
    cat_names = {}
    for sha, obj in cat["objects"].items():
        for nm in obj["names"]:
            need(nm not in cat_names, f"catalog name duplicated: {nm}")
            cat_names[nm] = (sha, obj["bytes"])
    inc_names = {e["path"]: (e["blob"], e["size"]) for e in included}
    need(cat_names == inc_names, "catalog object names do not match included entries")

    # physical allowlist
    allowed_files = {"release.json", "volume-set.json"}
    for v in rv:
        allowed_files.add(v["manifest"])
        for p in v["parts"]:
            allowed_files.add(p["path"])
    allowed_files.add(idx["path"])
    allowed_dirs = {"volumes", "index"}
    for f in allowed_files:
        parts = f.split("/")
        for k in range(1, len(parts)):
            allowed_dirs.add("/".join(parts[:k]))
    actual_files, actual_dirs = set(), set()
    for root, dirs, files in os.walk(base):
        for d in dirs:
            actual_dirs.add((Path(root) / d).relative_to(base).as_posix())
        for f in files:
            actual_files.add((Path(root) / f).relative_to(base).as_posix())
    need(actual_files <= allowed_files and actual_dirs <= allowed_dirs,
         f"unexpected physical entries: {sorted((actual_files | actual_dirs) - (allowed_files | allowed_dirs))}")
    need(actual_files == allowed_files, f"missing physical files: {sorted(allowed_files - actual_files)}")
    # T41: the writer always emits the structural directories volumes/ and
    # index/ (even when empty for a 0-included reference release). They are
    # required, and a same-named regular file is rejected above as an
    # unexpected file (T36). Require the exact typed directory set.
    need(actual_dirs == allowed_dirs,
         f"missing physical directories: {sorted(allowed_dirs - actual_dirs)}")

    return {"ok": True, "name": doc["name"], "version": doc["version"], "edition": edition,
            "complete": complete, "standalone": standalone, "digest": snap["digest"],
            "objects": len(entries), "included_objects": len(included),
            "external_objects": len(external), "missing_objects": len(missing),
            "bytes": snap["bytes"], "files_verified": summary.get("files_verified"),
            "volumes": len(cv), "index": summary.get("index")}


def mutate_and_reject(src: Path, label, fn):
    with tempfile.TemporaryDirectory(prefix="holo-release-mut-") as td:
        dst = Path(td) / "rel"
        shutil.copytree(src, dst)
        fn(dst)
        try:
            validate_release(dst)
        except (ValidationError, ValueError, KeyError, FileNotFoundError, json.JSONDecodeError):
            return
        raise AssertionError(f"mutation accepted: {label}")


def edit_json(path: Path, fn):
    d = json.loads(path.read_text(encoding="utf-8"))
    fn(d)
    path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def selftest(src: Path):
    saved = json.loads((src / "release.json").read_text(encoding="utf-8"))
    def set_entry(d, **kw):
        d["entries"][0].update(kw)
    def volumes_as_file(dst):
        shutil.rmtree(dst / "volumes")
        (dst / "volumes").write_text("not-a-directory", encoding="ascii")
    def index_as_file(dst):
        shutil.rmtree(dst / "index")
        (dst / "index").write_text("not-a-directory", encoding="ascii")

    muts = {
        "name": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("name", "bad name")),
        "digest": lambda dst: edit_json(dst / "release.json", lambda d: d["snapshot"].__setitem__("digest", "0" * 64)),
        "entry-size": lambda dst: edit_json(dst / "release.json", lambda d: set_entry(d, size=d["entries"][0]["size"] + 1)),
        "entry-blob": lambda dst: edit_json(dst / "release.json", lambda d: set_entry(d, blob="0" * 64)),
        "entry-state": lambda dst: edit_json(dst / "release.json", lambda d: set_entry(d, state="external", reason="shared_pool_reference")),
        "entry-path-unsafe": lambda dst: edit_json(dst / "release.json", lambda d: set_entry(d, path="../escape")),
        "entries-order": lambda dst: edit_json(dst / "release.json", lambda d: d["entries"].reverse()),
        "complete-flag": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("complete", not d["complete"])),
        "standalone-flag": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("standalone", not d["standalone"])),
        "cap-search": lambda dst: edit_json(dst / "release.json", lambda d: d["capabilities"].__setitem__("search", not d["capabilities"]["search"])),
        "warnings": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("warnings", ["none"])),
        "unknown-top": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("extra", 1)),
        "release-format": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("release_format", 2)),
        "set-sha": lambda dst: edit_json(dst / "release.json", lambda d: d["set"].__setitem__("sha256", "0" * 64)),
        "set-objects": lambda dst: edit_json(dst / "release.json", lambda d: d["set"].__setitem__("objects", d["set"]["objects"] + 1)),
        "volume-manifest-sha": lambda dst: edit_json(dst / "release.json", lambda d: d["volumes"][0].__setitem__("manifest_sha256", "0" * 64)),
        "index-sha": lambda dst: edit_json(dst / "release.json", lambda d: d["index"].__setitem__("sha256", "0" * 64)),
        "catalog-sha": lambda dst: (dst / "volume-set.json").write_bytes((dst / "volume-set.json").read_bytes() + b"\n"),
        "extra-file": lambda dst: (dst / "leftover.txt").write_text("old", encoding="ascii"),
        "extra-index": lambda dst: (dst / "index" / "text-index.g9999.json").write_text("{}", encoding="ascii"),
        "warnings-nonstring": lambda dst: edit_json(dst / "release.json", lambda d: d["warnings"].append(123)),
        "entries-empty": lambda dst: edit_json(dst / "release.json", lambda d: d.__setitem__("entries", [])),
        "volumes-as-file": volumes_as_file,
        "index-as-file": index_as_file,
        "missing-volumes-dir": lambda dst: shutil.rmtree(dst / "volumes"),
        "missing-index-dir": lambda dst: shutil.rmtree(dst / "index"),
        "lock-file": lambda dst: (dst / "volume-set.lock").write_text("pid=1\n", encoding="ascii"),
        "part-flip": lambda dst: (lambda p: p.write_bytes(p.read_bytes()[:-1] + bytes([p.read_bytes()[-1] ^ 1])))(dst / saved["volumes"][0]["parts"][0]["path"]),
        "manifest-flip": lambda dst: (lambda p: p.write_bytes(p.read_bytes() + b" "))(dst / saved["volumes"][0]["manifest"]),
        "index-flip": lambda dst: (lambda p: p.write_bytes(p.read_bytes() + b" "))(dst / saved["index"]["path"]),
    }
    for label, fn in muts.items():
        mutate_and_reject(src, label, fn)
    print(f"PASS check_release self-test: {len(muts)}/{len(muts)} mutations rejected")
    return len(muts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", required=True)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    try:
        summary = validate_release(args.release)
        if args.self_test:
            selftest(Path(args.release))
    except (ValidationError, ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(f"FAIL release invalid: {exc}")
        return 1
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
