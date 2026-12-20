#!/usr/bin/env python3
"""Executable check for A01 / object-refs v1 (docs/object-refs-v1.md).

Reads tests/fixtures/object-refs.json, independently recomputes offsets, UTF-8
boundaries, SHA-256 digests, PNG crops and G01 parity values from the embedded
bytes, then runs every positive and negative case and a built-in discrimination
self-test (tampered digest/offset, renamed volume/path, bad digest, unknown
version, cursor, CURRENT, precision, rect, missing image).

Stdlib only (Python 3.10+; exercised on 3.14).  Does NOT import the fixture
builder or G01's oracle.

Exit codes (verify):
  0  all positive, negative and self-test assertions passed
  1  at least one assertion failed
  2  fixture/structure/internal error (including a deliberately failing probe?)
Probe:
  0  reference resolved (ok/degraded), or rejection matched --expect-error
  2  reference was rejected/unavailable (outcome != ok)
  1  probe argument error / --expect-error mismatch

Usage (from the holotheca-spec repo root):
  python -B tests/check_object_refs.py
  python -B tests/check_object_refs.py --json
  python -B tests/check_object_refs.py probe --ref '<canonical ref json>'
  python -B tests/check_object_refs.py --fixture tests/fixtures/object-refs.json verify
"""
import argparse
import base64
import copy
import hashlib
import json
import re
import struct
import sys
import zlib
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_FIXTURE_CANDIDATES = [
    _HERE / "fixtures" / "object-refs.json",
    _HERE.parent / "tests" / "fixtures" / "object-refs.json",
    Path.cwd() / "tests" / "fixtures" / "object-refs.json",
    Path.cwd() / "repos" / "holotheca-spec" / "tests" / "fixtures" / "object-refs.json",
]
DEFAULT_FIXTURE = next((p for p in _FIXTURE_CANDIDATES if p.exists()), _FIXTURE_CANDIDATES[0])

FORMAT = "holo.object-ref.v1"
FIXTURE_SCHEMA = "holo.object-refs-fixture.v1"
FIXTURE_DERIVATION_SCHEMA = "holo.derivation.v1"

REPO_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
OBJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SNAPSHOT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
GENERATION_RE = re.compile(r"^gen-[0-9]{4,}$")
UNIT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
PART_RE = re.compile(r"^part-[0-9]+$")
CURSOR_OBJ_RE = re.compile(r"^cursor(?:[-_]?[0-9]+)?$", re.IGNORECASE)

ROLE_MEDIA = {
    "ocr-text": "text/plain; charset=utf-8",
    "text-file": "text/plain; charset=utf-8",
    "note": "text/plain; charset=utf-8",
    "region-image": "image/rgb888",
    "page-image": "image/rgb888",
    "enhanced-image": "image/rgb888",
}
TEXT_ROLES = {"ocr-text", "text-file", "note"}
IMAGE_ROLES = {"region-image", "page-image", "enhanced-image"}
PRECISION_ORDER = {"block": 0, "line": 1, "word": 2, "char": 3}

FORBIDDEN_VERSION_KIND = {
    "volume": "VOLUME_NOT_IDENTITY",
    "part": "PART_NOT_IDENTITY",
    "path": "PATH_NOT_IDENTITY",
    "url": "URL_NOT_IDENTITY",
    "cursor": "CURSOR_NOT_IDENTITY",
    "current": "MUTABLE_CURRENT_FORBIDDEN",
    "latest": "MUTABLE_CURRENT_FORBIDDEN",
    "fallback": "MUTABLE_CURRENT_FORBIDDEN",
}
FORBIDDEN_SELECTOR_KIND = {
    "volume": "VOLUME_NOT_IDENTITY",
    "part": "PART_NOT_IDENTITY",
    "path": "PATH_NOT_IDENTITY",
    "url": "URL_NOT_IDENTITY",
    "cursor": "CURSOR_NOT_IDENTITY",
    "current": "MUTABLE_CURRENT_FORBIDDEN",
    "latest": "MUTABLE_CURRENT_FORBIDDEN",
    "fallback": "MUTABLE_CURRENT_FORBIDDEN",
}
CURRENT_TOKENS = {"CURRENT", "FALLBACK", "current", "fallback", "latest", "LATEST", "*"}

TOP_FIELDS = {"format", "repo", "object", "version", "facet", "selector", "check"}
VERSION_FIELDS = {
    "snapshot": {"kind", "id"},
    "generation": {"kind", "unit", "generation"},
}
SELECTOR_FIELDS = {
    "utf8-bytes": {"kind", "start", "end"},
    "rect-px": {"kind", "x", "y", "w", "h", "precision", "space"},
}
FACET_FIELDS = {"role", "media"}
CHECK_FIELDS = {"content_sha256"}


# ---------------------------------------------------------------------------
# Errors and small helpers
# ---------------------------------------------------------------------------
class Reject(Exception):
    """A reference/operation rejection.  `result()` is the machine-readable outcome."""

    def __init__(self, code, message="", *, outcome="rejected", reason=None, **fields):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message
        self.outcome = outcome
        self.reason = reason
        self.fields = fields

    def result(self):
        out = {"outcome": self.outcome, "error": self.code}
        if self.reason is not None:
            out["reason"] = self.reason
        if self.message:
            out["message"] = self.message
        out.update(self.fields)
        return out


class AssertionFail(Exception):
    pass


class FixtureError(Exception):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def no_duplicate_keys(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise FixtureError(f"duplicate JSON key in fixture: {k!r}")
        seen[k] = v
    return seen


def load_fixture(path: Path, ctx_holder=None):
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise FixtureError(f"cannot read fixture {path}: {exc}")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicate_keys)
    except FixtureError:
        raise
    except Exception as exc:
        raise FixtureError(f"fixture is not valid UTF-8 JSON: {exc}")
    if not isinstance(data, dict) or data.get("schema") != FIXTURE_SCHEMA:
        raise FixtureError(f"fixture schema must be {FIXTURE_SCHEMA!r}")
    return data, sha(raw)


def png_decode(data: bytes, where: str):
    """Independent minimal decoder: 8-bit RGB, non-interlaced, filters 0-4."""
    sig = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(sig):
        raise FixtureError(f"{where}: missing PNG signature")
    pos = len(sig)
    ihdr = None
    idat = bytearray()
    seen_iend = False
    while pos < len(data):
        if pos + 8 > len(data):
            raise FixtureError(f"{where}: truncated chunk header")
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        pos += 8
        if pos + length + 4 > len(data):
            raise FixtureError(f"{where}: truncated chunk {tag!r}")
        payload = data[pos:pos + length]
        crc = struct.unpack(">I", data[pos + length:pos + length + 4])[0]
        if crc != (zlib.crc32(tag + payload) & 0xFFFFFFFF):
            raise FixtureError(f"{where}: CRC mismatch in chunk {tag!r}")
        pos += length + 4
        if tag == b"IHDR":
            if ihdr is not None or length != 13:
                raise FixtureError(f"{where}: bad IHDR")
            ihdr = struct.unpack(">IIBBBBB", payload)
        elif tag == b"IDAT":
            idat.extend(payload)
        elif tag == b"IEND":
            seen_iend = True
            break
        elif tag in (b"gAMA", b"cHRM", b"sRGB", b"pHYs", b"tEXt", b"iTXt", b"zTXt", b"tIME"):
            pass  # irrelevant to decoded RGB; permitted
        else:
            raise FixtureError(f"{where}: unsupported chunk {tag!r} in synthetic image")
    if ihdr is None or not idat or not seen_iend:
        raise FixtureError(f"{where}: incomplete PNG")
    width, height, bit_depth, color_type, compression, filter_method, interlace = ihdr
    if bit_depth != 8 or color_type != 2 or compression != 0 or filter_method != 0 or interlace != 0:
        raise FixtureError(f"{where}: unsupported PNG parameters (need 8-bit RGB non-interlaced)")
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as exc:
        raise FixtureError(f"{where}: IDAT zlib error: {exc}")
    stride = width * 3
    if len(raw) != height * (stride + 1):
        raise FixtureError(f"{where}: decoded byte count mismatch")
    out = bytearray(height * stride)
    prev = bytearray(stride)
    bpp = 3
    for y in range(height):
        base = y * (stride + 1)
        ft = raw[base]
        row = bytearray(raw[base + 1:base + 1 + stride])
        if ft == 0:
            pass
        elif ft == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ft == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        else:
            raise FixtureError(f"{where}: unsupported filter type {ft} on row {y}")
        out[y * stride:(y + 1) * stride] = row
        prev = row
    return width, height, bytes(out)


def crop_rgb(width, height, rgb, x, y, w, h):
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
        raise FixtureError(f"crop [{x},{y},{w},{h}] out of {width}x{height}")
    parts = []
    for j in range(h):
        o = ((y + j) * width + x) * 3
        parts.append(rgb[o:o + w * 3])
    return b"".join(parts)


def utf8_boundaries(data: bytes):
    """Positions where a UTF-8 character may start.  Valid text yields exact
    code-point boundaries; invalid bytes are treated as one-byte units so a
    range can still be classified as INVALID_UTF8 rather than as non-boundary."""
    n = len(data)
    b = {0}
    i = 0
    while i < n:
        b0 = data[i]
        if b0 < 0x80:
            i += 1
        elif 0xC2 <= b0 <= 0xDF:
            if i + 1 < n and 0x80 <= data[i + 1] <= 0xBF:
                i += 2
            else:
                i += 1
        elif 0xE0 <= b0 <= 0xEF:
            ok = (i + 2 < n and 0x80 <= data[i + 1] <= 0xBF and 0x80 <= data[i + 2] <= 0xBF
                  and not (b0 == 0xE0 and data[i + 1] < 0xA0)
                  and not (b0 == 0xED and data[i + 1] >= 0xA0))
            i += 3 if ok else 1
        elif 0xF0 <= b0 <= 0xF4:
            ok = (i + 3 < n and all(0x80 <= data[i + k] <= 0xBF for k in (1, 2, 3))
                  and not (b0 == 0xF0 and data[i + 1] < 0x90)
                  and not (b0 == 0xF4 and data[i + 1] >= 0x90))
            i += 4 if ok else 1
        else:
            i += 1
        b.add(i)
    return b


def parse_pages_tsv(data: bytes, where: str):
    header = "page\tdoc\tregion\ttext".encode()
    if data.startswith(b"\xef\xbb\xbf"):
        raise FixtureError(f"{where}: UTF-8 BOM present")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FixtureError(f"{where}: invalid UTF-8: {exc}")
    if not data.endswith(b"\r\n"):
        raise FixtureError(f"{where}: does not end with CRLF")
    body = data[:-2]
    if b"\n" in body.replace(b"\r\n", b"") or b"\r" in body.replace(b"\r\n", b""):
        raise FixtureError(f"{where}: bare CR/LF found")
    raw_lines = body.split(b"\r\n")
    if raw_lines[0] != header:
        raise FixtureError(f"{where}: pages header mismatch")
    lines = []
    pos = len(header) + 2
    for i, raw in enumerate(raw_lines[1:]):
        fields = raw.split(b"\t")
        if len(fields) != 4:
            raise FixtureError(f"{where}: data row {i} has {len(fields)} columns")
        try:
            page = int(fields[0].decode("ascii"))
            doc = fields[1].decode("utf-8")
            region = fields[2].decode("utf-8")
            text = fields[3].decode("utf-8")
        except (UnicodeDecodeError, ValueError) as exc:
            raise FixtureError(f"{where}: row {i} unparsable: {exc}")
        prefix = b"\t".join(fields[:3]) + b"\t"
        start = pos
        text_start = start + len(prefix)
        text_end = text_start + len(fields[3])
        end = text_end + 2
        lines.append({"row": i, "page": page, "doc": doc, "region": region, "text": text,
                      "start": start, "text_start": text_start, "text_end": text_end,
                      "end": end, "prefix_len": len(prefix)})
        pos = end
    if pos != len(data):
        raise FixtureError(f"{where}: layout ends at {pos}, file is {len(data)}")
    return lines


def parse_regions_tsv(data: bytes, where: str):
    header = "region\tpage\tdoc\tline_start\tline_end\tx\ty\tw\th\tprecision".encode()
    if data.startswith(b"\xef\xbb\xbf"):
        raise FixtureError(f"{where}: UTF-8 BOM present")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FixtureError(f"{where}: invalid UTF-8: {exc}")
    if not data.endswith(b"\r\n"):
        raise FixtureError(f"{where}: does not end with CRLF")
    body = data[:-2]
    if b"\n" in body.replace(b"\r\n", b"") or b"\r" in body.replace(b"\r\n", b""):
        raise FixtureError(f"{where}: bare CR/LF found")
    raw_lines = body.split(b"\r\n")
    if raw_lines[0] != header:
        raise FixtureError(f"{where}: regions header mismatch")
    rows = []
    seen = set()
    for i, raw in enumerate(raw_lines[1:]):
        fields = raw.decode("utf-8").split("\t")
        if len(fields) != 10:
            raise FixtureError(f"{where}: row {i} has {len(fields)} columns")
        try:
            row = {"region": fields[0], "page": int(fields[1]), "doc": fields[2],
                   "line_start": int(fields[3]), "line_end": int(fields[4]),
                   "x": int(fields[5]), "y": int(fields[6]), "w": int(fields[7]),
                   "h": int(fields[8]), "precision": fields[9]}
        except ValueError as exc:
            raise FixtureError(f"{where}: row {i} non-integer: {exc}")
        if row["region"] in seen:
            raise FixtureError(f"{where}: duplicate region id {row['region']}")
        if row["precision"] not in PRECISION_ORDER:
            raise FixtureError(f"{where}: region {row['region']} unknown precision {row['precision']!r}")
        seen.add(row["region"])
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# World model
# ---------------------------------------------------------------------------
class World:
    def __init__(self, fixture):
        self.fixture = fixture
        self.files = {}
        self.file_sha = {}
        self.repos = fixture["world"]["repos"]
        self.snapshots = fixture["world"]["snapshots"]
        self.objects = fixture["world"]["objects"]
        self.compositions = fixture["world"]["compositions"]
        self.derivations = {d["id"]: d for d in fixture["world"]["derivations"]}
        self.provenance_edges = {e["edge_id"]: e for e in fixture["world"]["provenance_edges"]}
        self.content_store = fixture["world"]["content_store"]
        self.index = fixture["world"]["index"]
        self.structural_nodes = set(fixture["world"]["structural_nodes"])
        self.structural_edges = fixture["world"]["structural_edges"]
        self.read_dependencies = {d["dep_id"]: d for d in fixture["world"]["read_dependencies"]}
        self.registration_attempts = fixture["world"]["registration_attempts"]
        self.incomplete = fixture["world"]["incomplete_registrations"]
        self.reference_catalog = fixture["world"]["reference_catalog"]
        self.plugins = fixture["world"]["plugins"]
        self.scenarios = fixture["scenarios"]
        self._snap_cache = {}
        self._load_sources()

    def _load_sources(self):
        files = self.fixture.get("sources", {}).get("files", {})
        if not files:
            raise FixtureError("fixture has no sources.files")
        for key, meta in files.items():
            if meta.get("encoding") != "base64":
                raise FixtureError(f"source {key}: unsupported encoding")
            try:
                data = base64.b64decode(meta["data"], validate=True)
            except Exception as exc:
                raise FixtureError(f"source {key}: bad base64: {exc}")
            if len(data) != meta.get("bytes"):
                raise FixtureError(f"source {key}: length {len(data)} != declared {meta.get('bytes')}")
            if sha(data) != meta.get("sha256"):
                raise FixtureError(f"source {key}: sha256 mismatch")
            self.files[key] = data
            self.file_sha[key] = meta["sha256"]

    # ----- scenario / repo / snapshot -----
    def scenario(self, name):
        if name is None:
            name = "default"
        if name not in self.scenarios:
            raise FixtureError(f"unknown scenario {name!r}")
        base = {
            "repos": {},
            "mounted": {},
            "missing_deps": [],
            "reclaimed": [],
            "reader_leases": [],
            "writer_locks": [],
            "plugins": {},
        }
        default = self.scenarios.get("default", {})
        merged = self._merge_scenario(base, default)
        if name == "default":
            return merged
        return self._merge_scenario(merged, self.scenarios[name])

    @staticmethod
    def _merge_scenario(base, over):
        out = copy.deepcopy(base)
        for k, v in over.items():
            if k == "repos":
                for repo, ro in v.items():
                    out["repos"].setdefault(repo, {}).update(ro)
            elif k == "mounted":
                out["mounted"].update(v)
            elif k == "plugins":
                for p, po in v.items():
                    out["plugins"].setdefault(p, {}).update(po)
            else:
                out[k] = copy.deepcopy(v)
        return out

    def repo_state(self, scen, repo):
        if repo not in self.repos:
            raise Reject("REPO_UNKNOWN", f"repository {repo!r} is not registered")
        st = copy.deepcopy(self.repos[repo])
        st.update(scen["repos"].get(repo, {}))
        return st

    def ensure_repo(self, scen, repo):
        st = self.repo_state(scen, repo)
        if st.get("kind") == "external" and st.get("status") != "mounted":
            raise Reject("EXTERNAL_REPO_OFFLINE", f"external repository {repo} is {st.get('status')}",
                         outcome="unavailable", reason="external_repo_offline")
        if st.get("status") != "mounted":
            raise Reject("REPO_NOT_MOUNTED", f"repository {repo} is {st.get('status')}",
                         outcome="unavailable", reason="repo_not_mounted")
        return st

    def snapshot_key(self, repo, sid):
        return f"{repo}/{sid}"

    def load_snapshot(self, scen, repo, sid):
        key = self.snapshot_key(repo, sid)
        if key in scen["reclaimed"]:
            raise Reject("VERSION_NOT_RETAINED", f"snapshot {key} was reclaimed",
                         outcome="unavailable", reason="version_not_retained")
        if key not in self.snapshots:
            raise Reject("VERSION_NOT_FOUND", f"snapshot {key} does not exist")
        cached = self._snap_cache.get(key)
        if cached is not None:
            if isinstance(cached, Reject):
                raise cached
            return cached
        sdef = self.snapshots[key]
        try:
            bundle = self._load_snapshot_uncached(scen, repo, sid, sdef)
        except Reject as exc:
            self._snap_cache[key] = exc
            raise
        self._snap_cache[key] = bundle
        return bundle

    def _load_snapshot_uncached(self, scen, repo, sid, sdef):
        srcs = sdef.get("sources", {})
        declared = sdef.get("source_sha256", {})
        pages_bytes = None
        lines = []
        regions = []
        for skey in ("pages", "regions", "note"):
            if skey not in srcs:
                if declared.get(skey) is not None:
                    raise Reject("SNAPSHOT_CORRUPT", f"{repo}/{sid}: declared {skey} source missing")
                continue
            fkey = srcs[skey]
            data = self.files.get(fkey)
            if data is None:
                raise Reject("SNAPSHOT_CORRUPT", f"{repo}/{sid}: source file {fkey} is absent")
            if declared.get(skey) is None or sha(data) != declared.get(skey):
                raise Reject("SNAPSHOT_CORRUPT",
                             f"{repo}/{sid}: source {skey} digest mismatch (declared {declared.get(skey)})")
            if skey == "pages":
                pages_bytes = data
                try:
                    lines = parse_pages_tsv(data, f"{repo}/{sid} pages")
                except FixtureError as exc:
                    raise Reject("SNAPSHOT_CORRUPT", str(exc))
            elif skey == "regions":
                try:
                    regions = parse_regions_tsv(data, f"{repo}/{sid} regions")
                except FixtureError as exc:
                    raise Reject("SNAPSHOT_CORRUPT", str(exc))
        if "pages" in srcs and "regions" in srcs:
            rmap = {r["region"]: r for r in regions}
            for ln in lines:
                r = rmap.get(ln["region"])
                if r is None:
                    raise Reject("SNAPSHOT_CORRUPT", f"{repo}/{sid}: text row {ln['region']} has no region row")
                if r["page"] != ln["page"] or r["doc"] != ln["doc"]:
                    raise Reject("SNAPSHOT_CORRUPT", f"{repo}/{sid}: region {r['region']} page/doc mismatch")
        return {
            "key": self.snapshot_key(repo, sid),
            "repo": repo,
            "id": sid,
            "retention": sdef.get("retention"),
            "units": sdef.get("units", {}),
            "chunks": sdef.get("chunks", []),
            "root": sdef.get("root"),
            "sources": srcs,
            "images": sdef.get("images", {}),
            "pages_bytes": pages_bytes,
            "lines": lines,
            "regions": regions,
            "regions_by_id": {r["region"]: r for r in regions},
            "decoded_images": {},
        }

    def image_for_page(self, bundle, page):
        key = str(page)
        if key not in bundle["images"]:
            if bundle["retention"] == "text-only":
                raise Reject("IMAGE_TEXT_ONLY_VARIANT", f"snapshot {bundle['key']} is text-only; no page images",
                             outcome="unavailable", reason="text_only_variant")
            raise Reject("IMAGE_MISSING_PAGE_IMAGE", f"snapshot {bundle['key']} has no image for page {page}",
                         outcome="unavailable", reason="missing_page_image")
        fkey = bundle["images"][key]
        data = self.files.get(fkey)
        if data is None:
            raise Reject("IMAGE_MISSING_PAGE_IMAGE", f"image source {fkey} is absent",
                         outcome="unavailable", reason="missing_page_image")
        dec = bundle["decoded_images"].get(key)
        if dec is None:
            try:
                w, h, rgb = png_decode(data, fkey)
            except FixtureError as exc:
                raise Reject("SNAPSHOT_CORRUPT", str(exc))
            dec = {"width": w, "height": h, "rgb": rgb, "rgb_sha256": sha(rgb), "file_sha256": sha(data)}
            bundle["decoded_images"][key] = dec
        return dec


# ---------------------------------------------------------------------------
# Structural validation of a reference
# ---------------------------------------------------------------------------
def _classify_repo(v):
    if not isinstance(v, str):
        raise Reject("REF_TYPE_INVALID", "repo must be a string")
    if URL_RE.match(v):
        raise Reject("URL_NOT_IDENTITY", f"URL {v!r} is not a repository identity")
    if ".chunk" in v or ".part-" in v or v.endswith(".holoset"):
        raise Reject("VOLUME_NOT_IDENTITY", f"volume/chunk name {v!r} is not a repository identity")
    if "\\" in v or "/" in v or ":" in v or v.startswith("..") or v.startswith("."):
        raise Reject("PATH_NOT_IDENTITY", f"path {v!r} is not a repository identity")
    if not REPO_RE.match(v):
        raise Reject("REPO_ID_INVALID", f"repository id {v!r} does not match {REPO_RE.pattern}")
    return v


def _classify_object(v):
    if not isinstance(v, str):
        raise Reject("REF_TYPE_INVALID", "object must be a string")
    if URL_RE.match(v):
        raise Reject("URL_NOT_IDENTITY", f"URL {v!r} is not an object identity")
    if ".chunk" in v or v.endswith(".holoset") or ".part-" in v:
        raise Reject("VOLUME_NOT_IDENTITY",
                     f"chunk/volume file name {v!r} is not an object identity")
    if PART_RE.match(v) or ".part-" in v:
        raise Reject("PART_NOT_IDENTITY", f"part name {v!r} is not an object identity")
    if CURSOR_OBJ_RE.match(v):
        raise Reject("CURSOR_NOT_IDENTITY", f"cursor {v!r} is not an object identity")
    if "\\" in v or "/" in v or ":" in v or v.startswith(".."):
        raise Reject("PATH_NOT_IDENTITY", f"path {v!r} is not an object identity")
    if not OBJECT_RE.match(v):
        raise Reject("OBJECT_ID_INVALID", f"object id {v!r} does not match {OBJECT_RE.pattern}")
    return v


def _validate_version(v):
    if not isinstance(v, dict):
        raise Reject("REF_TYPE_INVALID", "version must be an object")
    if "kind" not in v:
        raise Reject("REF_FIELD_REQUIRED", "version.kind is required")
    kind = v["kind"]
    if not isinstance(kind, str):
        raise Reject("REF_TYPE_INVALID", "version.kind must be a string")
    if kind in FORBIDDEN_VERSION_KIND:
        raise Reject(FORBIDDEN_VERSION_KIND[kind], f"version kind {kind!r} is forbidden as identity")
    if kind not in VERSION_FIELDS:
        raise Reject("VERSION_KIND_FORBIDDEN", f"version kind {kind!r} is not supported by v1")
    allowed = VERSION_FIELDS[kind]
    for k in v:
        if k not in allowed:
            raise Reject("REF_FIELD_UNKNOWN", f"unknown version field {k!r}")
    for k in allowed:
        if k not in v:
            raise Reject("REF_FIELD_REQUIRED", f"version.{k} is required")
    if kind == "snapshot":
        sid = v["id"]
        if not isinstance(sid, str):
            raise Reject("REF_TYPE_INVALID", "version.id must be a string")
        if sid == "*" or sid.lower() in ("current", "fallback", "latest"):
            raise Reject("MUTABLE_CURRENT_FORBIDDEN",
                         f"snapshot id {sid!r} is a mutable pointer (CURRENT/FALLBACK/latest/*), not a version")
        if URL_RE.match(sid):
            raise Reject("URL_NOT_IDENTITY", f"URL {sid!r} is not a snapshot identity")
        if "\\" in sid or "/" in sid or ":" in sid or sid.startswith(".."):
            raise Reject("PATH_NOT_IDENTITY", f"path {sid!r} is not a snapshot identity")
        if CURSOR_OBJ_RE.match(sid) or sid.lower().startswith("cursor"):
            raise Reject("CURSOR_NOT_IDENTITY", f"cursor {sid!r} is not a snapshot identity")
        if not SNAPSHOT_RE.match(sid):
            raise Reject("SNAPSHOT_ID_INVALID", f"snapshot id {sid!r} does not match {SNAPSHOT_RE.pattern}")
        return {"kind": "snapshot", "id": sid}
    unit = v["unit"]
    generation = v["generation"]
    if not isinstance(unit, str):
        raise Reject("REF_TYPE_INVALID", "version.unit must be a string")
    if not isinstance(generation, str):
        raise Reject("REF_TYPE_INVALID", "version.generation must be a string")
    if generation in CURRENT_TOKENS or generation.lower() in {"current", "fallback", "latest"}:
        raise Reject("MUTABLE_CURRENT_FORBIDDEN", f"generation {generation!r} is a mutable pointer, not a version")
    if not GENERATION_RE.match(generation):
        raise Reject("GENERATION_ID_INVALID", f"generation {generation!r} must be gen-NNNN")
    if not UNIT_RE.match(unit):
        raise Reject("UNIT_UNKNOWN", f"unit id {unit!r} is invalid")
    return {"kind": "generation", "unit": unit, "generation": generation}


def _validate_facet(facet):
    if not isinstance(facet, dict):
        raise Reject("REF_TYPE_INVALID", "facet must be an object")
    if "role" not in facet:
        raise Reject("REF_FIELD_REQUIRED", "facet.role is required")
    for k in facet:
        if k not in FACET_FIELDS:
            raise Reject("REF_FIELD_UNKNOWN", f"unknown facet field {k!r}")
    role = facet["role"]
    if not isinstance(role, str):
        raise Reject("REF_TYPE_INVALID", "facet.role must be a string")
    if role not in ROLE_MEDIA:
        raise Reject("FACET_ROLE_UNSUPPORTED", f"facet role {role!r} is not supported by v1")
    if "media" in facet:
        media = facet["media"]
        if not isinstance(media, str):
            raise Reject("REF_TYPE_INVALID", "facet.media must be a string")
        if media != ROLE_MEDIA[role]:
            raise Reject("FACET_MEDIA_MISMATCH", f"media {media!r} does not match role {role!r}")
    return role


def _validate_selector(sel):
    if not isinstance(sel, dict):
        raise Reject("REF_TYPE_INVALID", "selector must be an object")
    if "kind" not in sel:
        raise Reject("REF_FIELD_REQUIRED", "selector.kind is required")
    kind = sel["kind"]
    if not isinstance(kind, str):
        raise Reject("REF_TYPE_INVALID", "selector.kind must be a string")
    if kind in FORBIDDEN_SELECTOR_KIND:
        raise Reject(FORBIDDEN_SELECTOR_KIND[kind], f"selector kind {kind!r} is forbidden as identity")
    if kind not in SELECTOR_FIELDS:
        raise Reject("SELECTOR_KIND_UNSUPPORTED", f"selector kind {kind!r} is not supported by v1")
    allowed = SELECTOR_FIELDS[kind]
    for k in sel:
        if k not in allowed:
            raise Reject("REF_FIELD_UNKNOWN", f"unknown selector field {k!r}")
    if kind == "utf8-bytes":
        for k in ("start", "end"):
            if k not in sel:
                raise Reject("REF_FIELD_REQUIRED", f"selector.{k} is required")
            if not is_int(sel[k]):
                raise Reject("REF_TYPE_INVALID", f"selector.{k} must be an integer")
        start, end = sel["start"], sel["end"]
        if start < 0 or end < 0:
            raise Reject("BYTE_RANGE_INVALID", "byte range offsets must be non-negative")
        if start >= end:
            raise Reject("BYTE_RANGE_INVALID", f"byte range [{start},{end}) must satisfy start < end")
        return {"kind": "utf8-bytes", "start": start, "end": end}
    # rect-px
    if "precision" not in sel:
        raise Reject("PRECISION_REQUIRED", "rect-px requires precision")
    for k in ("x", "y", "w", "h"):
        if k not in sel:
            raise Reject("REF_FIELD_REQUIRED", f"selector.{k} is required")
        if not is_int(sel[k]):
            raise Reject("RECT_INVALID", f"selector.{k} must be an integer")
    precision = sel["precision"]
    if not isinstance(precision, str):
        raise Reject("REF_TYPE_INVALID", "selector.precision must be a string")
    if precision not in PRECISION_ORDER:
        raise Reject("PRECISION_NOT_AVAILABLE", f"unknown precision {precision!r}")
    if "space" in sel and sel["space"] != "page-image":
        raise Reject("COORDINATE_SPACE_INVALID", f"unsupported coordinate space {sel['space']!r}")
    x, y, w, h = sel["x"], sel["y"], sel["w"], sel["h"]
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise Reject("RECT_INVALID", f"rect [{x},{y},{w},{h}] must have x,y>=0 and w,h>0")
    return {"kind": "rect-px", "x": x, "y": y, "w": w, "h": h, "precision": precision,
            "space": "page-image"}


def _validate_check(check):
    if not isinstance(check, dict):
        raise Reject("REF_TYPE_INVALID", "check must be an object")
    for k in check:
        if k not in CHECK_FIELDS:
            raise Reject("REF_FIELD_UNKNOWN", f"unknown check field {k!r}")
    if "content_sha256" not in check:
        raise Reject("REF_FIELD_REQUIRED", "check.content_sha256 is required")
    v = check["content_sha256"]
    if not isinstance(v, str) or not HEX64_RE.match(v):
        raise Reject("DIGEST_FORMAT_INVALID", "check.content_sha256 must be 64 lowercase hex")
    return v


def validate_ref(ref):
    if not isinstance(ref, dict):
        raise Reject("REF_TYPE_INVALID", "reference must be a JSON object")
    if "format" not in ref:
        raise Reject("REF_FORMAT_INVALID", "format is required")
    fmt = ref["format"]
    if not isinstance(fmt, str):
        raise Reject("REF_FORMAT_INVALID", "format must be a string")
    if fmt != FORMAT:
        raise Reject("UNKNOWN_REF_VERSION", f"unsupported reference format {fmt!r}")
    for k in ("repo", "object", "version"):
        if k not in ref:
            raise Reject("REF_FIELD_REQUIRED", f"{k} is required")
    # identity classification first (forbidden forms beat unknown-field checks)
    repo = _classify_repo(ref["repo"])
    obj = _classify_object(ref["object"])
    version = _validate_version(ref["version"])
    for k in ref:
        if k not in TOP_FIELDS:
            raise Reject("REF_FIELD_UNKNOWN", f"unknown reference field {k!r}")
    facet_role = None
    if "facet" in ref:
        facet_role = _validate_facet(ref["facet"])
    selector = None
    if "selector" in ref:
        selector = _validate_selector(ref["selector"])
    check = None
    if "check" in ref:
        check = _validate_check(ref["check"])
    return {"repo": repo, "object": obj, "version": version, "facet": facet_role,
            "selector": selector, "check": check}


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------
class Resolver:
    def __init__(self, world: World, scenario_name="default", plugin_calls=None):
        self.world = world
        self.scenario_name = scenario_name
        self.scen = world.scenario(scenario_name)
        self.plugin_calls = plugin_calls if plugin_calls is not None else []

    # -- public -----------------------------------------------------------
    def resolve(self, raw_ref):
        base = {}
        if isinstance(raw_ref, dict):
            for k in ("repo", "object"):
                if isinstance(raw_ref.get(k), str):
                    base[k] = raw_ref[k]
            v = raw_ref.get("version")
            if isinstance(v, dict) and isinstance(v.get("kind"), str) and v["kind"] in VERSION_FIELDS:
                base["version"] = v
        try:
            ref = validate_ref(raw_ref)
            out = self._resolve(ref)
            out["outcome"] = "ok"
            out["repo"] = ref["repo"]
            out["object"] = ref["object"]
            out["ref_version"] = copy.deepcopy(ref["version"])
            return out
        except Reject as exc:
            res = exc.result()
            res.update({k: v for k, v in base.items() if k not in res})
            return res

    # -- internals --------------------------------------------------------
    def _repo_context(self, repo):
        st = self.world.ensure_repo(self.scen, repo)
        return st

    def _resolve(self, ref):
        w = self.world
        repo = ref["repo"]
        obj_id = ref["object"]
        st = self._repo_context(repo)
        repo_root = st.get("root")
        current = st.get("current")
        # ---- version pin ----
        v = ref["version"]
        if v["kind"] == "snapshot":
            bundle = w.load_snapshot(self.scen, repo, v["id"])
            resolved_snapshot = v["id"]
        else:
            mounted = self.scen["mounted"].get(repo)
            if mounted is None:
                raise Reject("VERSION_NOT_FOUND", f"repository {repo} has no mounted snapshot for a generation pin")
            bundle = w.load_snapshot(self.scen, repo, mounted)
            unit = v["unit"]
            if unit not in bundle["units"]:
                raise Reject("UNIT_UNKNOWN", f"unit {unit!r} is not present in mounted snapshot {mounted!r}")
            if bundle["units"][unit]["generation"] != v["generation"]:
                raise Reject("VERSION_NOT_FOUND",
                             f"mounted snapshot {mounted!r} has {unit}@{bundle['units'][unit]['generation']}, "
                             f"not {v['generation']}")
            resolved_snapshot = mounted
        # ---- object ----
        repo_objs = w.objects.get(repo, {})
        if obj_id not in repo_objs:
            raise Reject("OBJECT_NOT_FOUND", f"object {obj_id!r} is not registered in repository {repo}")
        obj = repo_objs[obj_id]
        unit = obj.get("unit")
        if unit is not None:
            if unit not in bundle["units"]:
                raise Reject("OBJECT_NOT_IN_VERSION",
                             f"unit {unit!r} is not part of snapshot {resolved_snapshot!r}")
            resolved_generation = bundle["units"][unit]["generation"]
        else:
            resolved_generation = None
        if "introduced" in obj and resolved_snapshot not in obj["introduced"]:
            raise Reject("OBJECT_NOT_IN_VERSION",
                         f"object {obj_id!r} is not present in snapshot {resolved_snapshot!r}")
        # ---- facet ----
        role = ref["facet"]
        if role is None:
            role = obj.get("default_facet")
            if role is None:
                facets = obj.get("facets", {})
                if len(facets) == 1:
                    role = next(iter(facets))
                else:
                    raise Reject("FACET_REQUIRED",
                                 f"object {obj_id!r} has multiple facets and no default")
        if role not in obj.get("facets", {}):
            raise Reject("FACET_NOT_FOUND", f"facet {role!r} is not present on object {obj_id!r}")
        fdecl = obj["facets"][role]
        common = {"unit": unit, "resolved_snapshot": resolved_snapshot,
                  "resolved_generation": resolved_generation, "facet": role,
                  "repo_root": repo_root, "current_snapshot": current,
                  "chunk_layout": list(bundle["chunks"])}
        # ---- required read dependencies (fixture model: missing_deps) ----
        self._check_missing_deps(repo, unit, obj_id, role)
        # ---- facet content ----
        try:
            facet = self._facet_content(bundle, repo, obj, obj_id, role, fdecl)
        except Reject as exc:
            exc.fields.setdefault("repo", repo)
            exc.fields.setdefault("object", obj_id)
            exc.fields.setdefault("facet", role)
            exc.fields.setdefault("resolved_snapshot", resolved_snapshot)
            exc.fields.setdefault("resolved_generation", resolved_generation)
            exc.fields.setdefault("unit", unit)
            exc.fields.setdefault("repo_root", repo_root)
            exc.fields.setdefault("current_snapshot", current)
            raise
        # ---- selector ----
        sel = ref["selector"]
        content = facet["content"]
        content_sha = facet["content_sha256"]
        selected = content
        selected_sha = content_sha
        selected_text = None
        selector_used = None
        range_ = None
        rect = facet.get("rect")
        precision = facet.get("precision")
        crop_bytes = facet.get("crop_bytes")
        page_size = facet.get("page_size")
        mapping = {k: facet.get(k) for k in ("page", "doc", "region", "line_offset",
                                             "line_span", "text_column")}
        if sel is None:
            if role in TEXT_ROLES:
                try:
                    selected_text = content.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise Reject("INVALID_UTF8", f"facet content is not valid UTF-8: {exc}")
        elif sel["kind"] == "utf8-bytes":
            if role not in TEXT_ROLES or facet.get("space_bytes") is None:
                raise Reject("SELECTOR_NOT_ALLOWED_FOR_FACET",
                             f"utf8-bytes is not allowed on facet {role!r}")
            space = facet["space_bytes"]
            span = facet["span"]
            start, end = sel["start"], sel["end"]
            if end > len(space):
                raise Reject("BYTE_RANGE_OUT_OF_BOUNDS",
                             f"byte range [{start},{end}) exceeds byte space length {len(space)}")
            if start < span[0] or end > span[1]:
                raise Reject("BYTE_RANGE_OUTSIDE_OBJECT",
                             f"byte range [{start},{end}) is outside object span [{span[0]},{span[1]})")
            bounds = utf8_boundaries(space)
            if start not in bounds or end not in bounds:
                raise Reject("BYTE_RANGE_NOT_ON_CHAR_BOUNDARY",
                             f"byte range [{start},{end}) is not on UTF-8 code-point boundaries")
            selected = space[start:end]
            try:
                selected_text = selected.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise Reject("INVALID_UTF8", f"selected bytes are not valid UTF-8: {exc}")
            selected_sha = sha(selected)
            range_ = [start, end]
            selector_used = {"kind": "utf8-bytes", "start": start, "end": end}
            # page/line/region ownership from the logical byte space
            if facet.get("space_kind") == "pages":
                line = None
                for ln in bundle["lines"]:
                    if ln["start"] <= start < ln["end"]:
                        line = ln
                        break
                if line is None:
                    raise Reject("SNAPSHOT_CORRUPT", f"byte offset {start} is not inside any text row")
                mapping = {"page": line["page"], "doc": line["doc"], "region": line["region"],
                           "line_offset": line["start"], "line_span": [line["start"], line["end"]],
                           "text_column": [line["text_start"], line["text_end"]]}
                if line["text_start"] <= start and end <= line["text_end"]:
                    mapping["match_offset"] = start
                    mapping["match_end_offset"] = end
                else:
                    mapping["match_offset"] = None
                    mapping["match_end_offset"] = None
            else:
                mapping = {k: None for k in ("page", "doc", "region", "line_offset",
                                             "line_span", "text_column")}
                mapping["match_offset"] = None
                mapping["match_end_offset"] = None
        else:  # rect-px
            if role != "page-image":
                raise Reject("SELECTOR_NOT_ALLOWED_FOR_FACET",
                             f"rect-px is only allowed on page-image facets, not {role!r}")
            x, y, wd, ht = sel["x"], sel["y"], sel["w"], sel["h"]
            W, H = facet["page_size"]
            if x + wd > W or y + ht > H:
                raise Reject("RECT_OUT_OF_BOUNDS",
                             f"rect [{x},{y},{wd},{ht}] is outside page image {W}x{H}")
            available = facet.get("precision_available", "block")
            if PRECISION_ORDER[sel["precision"]] > PRECISION_ORDER.get(available, 0):
                raise Reject("PRECISION_NOT_AVAILABLE",
                             f"requested precision {sel['precision']!r} is finer than available {available!r}; "
                             "block-only OCR boxes must not be used to claim or infer char/word/line boxes")
            selected = crop_rgb(W, H, facet["rgb"], x, y, wd, ht)
            selected_sha = sha(selected)
            rect = [x, y, wd, ht]
            precision = sel["precision"]
            crop_bytes = len(selected)
            selector_used = {"kind": "rect-px", "x": x, "y": y, "w": wd, "h": ht,
                             "precision": sel["precision"]}
        # ---- digest pin ----
        if ref["check"] is not None and ref["check"] != selected_sha:
            raise Reject("DIGEST_MISMATCH",
                         f"check.content_sha256 {ref['check']} != selected bytes digest {selected_sha}")
        if sel is None and range_ is None:
            selected_sha = selected_sha
        out = {
            "repo": repo,
            "object": obj_id,
            "facet": role,
            "content_sha256": content_sha,
            "selected_sha256": selected_sha,
            "selected_bytes": len(selected),
            "space": facet.get("space"),
            "range": range_,
            "selector": selector_used,
            "rect": rect,
            "precision": precision,
            "crop_bytes": crop_bytes,
            "page_size": page_size,
            "promoted_from": facet.get("promoted_from"),
            "missing_optional": [],
        }
        out.update(common)
        out.update(mapping)
        if selected_text is not None:
            out["selected_text"] = selected_text
        return out

    def _check_missing_deps(self, repo, unit, obj_id, role):
        for dep_id in self.scen.get("missing_deps", []):
            dep = self.world.read_dependencies.get(dep_id)
            if dep is None:
                continue
            if dep.get("repo") == repo and (dep.get("unit") is None or dep.get("unit") == unit):
                raise Reject("REQUIRED_DEPENDENCY_MISSING",
                             f"required read dependency {dep_id} is unavailable",
                             outcome="unavailable", reason="required_dependency_missing",
                             **{"repo": repo, "object": obj_id, "facet": role, "dep_id": dep_id})

    # -- facet content ----------------------------------------------------
    def _facet_content(self, bundle, repo, obj, obj_id, role, fdecl):
        w = self.world
        pages = bundle["pages_bytes"]
        if role == "text-file":
            if pages is None:
                raise Reject("SNAPSHOT_CORRUPT", "snapshot has no pages text source")
            return {"content": pages, "content_sha256": sha(pages), "space": {"kind": "pages",
                    "unit": obj.get("unit"), "source": "pages"}, "space_bytes": pages,
                    "space_kind": "pages", "span": (0, len(pages))}
        if role == "ocr-text":
            region = fdecl.get("region")
            if region is None and fdecl.get("from"):
                region = obj.get("promoted_from", {}).get("object")
                origin = w.objects.get(repo, {}).get(region)
                if origin is not None and "region" in origin:
                    region = origin["region"]
            if region is None:
                raise Reject("SNAPSHOT_CORRUPT", f"object {obj_id!r} has no region mapping")
            return self._region_text(bundle, obj, region, fdecl, obj_id)
        if role == "note":
            src = fdecl.get("source")
            data = w.files.get(src)
            if data is None:
                raise Reject("SNAPSHOT_CORRUPT", f"note source {src!r} is absent from fixture")
            return {"content": data, "content_sha256": sha(data),
                    "space": {"kind": "self", "object": obj_id, "facet": "note"},
                    "space_bytes": data, "space_kind": "self", "span": (0, len(data))}
        if role == "region-image":
            region = fdecl.get("region") or obj.get("region")
            rrow = bundle["regions_by_id"].get(region)
            if rrow is None:
                raise Reject("SNAPSHOT_CORRUPT", f"region {region!r} is absent from region table")
            dec = w.image_for_page(bundle, rrow["page"])
            img = crop_rgb(dec["width"], dec["height"], dec["rgb"], rrow["x"], rrow["y"], rrow["w"], rrow["h"])
            return {"content": img, "content_sha256": sha(img), "space": None,
                    "space_bytes": None, "space_kind": None,
                    "rect": [rrow["x"], rrow["y"], rrow["w"], rrow["h"]],
                    "precision": rrow["precision"],
                    "crop_bytes": len(img), "page_size": [dec["width"], dec["height"]],
                    "page": rrow["page"], "doc": rrow["doc"], "region": rrow["region"]}
        if role == "page-image":
            page = fdecl.get("page", obj.get("page"))
            dec = w.image_for_page(bundle, page)
            return {"content": dec["rgb"], "content_sha256": dec["rgb_sha256"], "space": None,
                    "space_bytes": None, "space_kind": None,
                    "rect": None, "precision": fdecl.get("precision", "block"),
                    "precision_available": fdecl.get("precision", "block"),
                    "page_size": [dec["width"], dec["height"]],
                    "page": page, "doc": None, "region": None,
                    "rgb": dec["rgb"], "decoded": dec}
        if role == "enhanced-image":
            inc = obj.get("incomplete")
            if inc:
                raise Reject("INCOMPLETE_DERIVATION_RECORD",
                             f"object {obj_id!r} is a leftover of failed registration {inc.get('attempt_id')}")
            did = fdecl.get("derivation")
            rec = w.derivations.get(did)
            if rec is None:
                raise Reject("INCOMPLETE_DERIVATION_RECORD",
                             f"object {obj_id!r} has no committed derivation record ({did!r})")
            output = rec.get("output", {})
            src = output.get("source")
            data = w.files.get(src)
            if data is None:
                raise Reject("INCOMPLETE_DERIVATION_RECORD", f"derivation {did!r} output bytes are absent")
            if sha(data) != output.get("content_sha256"):
                raise Reject("INCOMPLETE_DERIVATION_RECORD", f"derivation {did!r} output digest mismatch")
            committed = [a for a in w.registration_attempts
                         if a.get("outcome") == "committed" and did in a.get("derivations", [])]
            if not committed or obj_id not in committed[0].get("objects", []):
                raise Reject("INCOMPLETE_DERIVATION_RECORD",
                             f"derivation {did!r} is not visible in a committed registration attempt")
            return {"content": data, "content_sha256": sha(data), "space": None,
                    "space_bytes": None, "space_kind": None,
                    "rect": None, "precision": "block",
                    "crop_bytes": None, "page_size": None,
                    "page": None, "doc": None, "region": None,
                    "width": output.get("width"), "height": output.get("height")}
        raise Reject("FACET_NOT_FOUND", f"unsupported facet role {role!r}")

    def _region_text(self, bundle, obj, region, fdecl, obj_id):
        rows = [ln for ln in bundle["lines"] if ln["region"] == region]
        rrow = bundle["regions_by_id"].get(region)
        if not rows or rrow is None:
            raise Reject("SNAPSHOT_CORRUPT", f"region {region!r} has no matching rows in pages.tsv")
        if rrow["line_start"] != rows[0]["start"] or rrow["line_end"] != rows[-1]["end"]:
            raise Reject("SNAPSHOT_CORRUPT",
                         f"region {region!r} span [{rrow['line_start']},{rrow['line_end']}) disagrees with pages.tsv")
        text = "\n".join(r["text"] for r in rows)
        content = text.encode("utf-8")
        out = {"content": content, "content_sha256": sha(content),
               "space": {"kind": "pages", "unit": obj.get("unit"), "source": "pages"},
               "space_bytes": bundle["pages_bytes"], "space_kind": "pages",
               "span": (rows[0]["start"], rows[-1]["end"]),
               "page": rrow["page"], "doc": rrow["doc"], "region": rrow["region"],
               "line_offset": rows[0]["start"],
               "line_span": [rows[0]["start"], rows[-1]["end"]],
               "text_column": [rows[0]["text_start"], rows[0]["text_end"]]}
        if obj.get("promoted_from"):
            out["promoted_from"] = copy.deepcopy(obj["promoted_from"])
        return out


# ---------------------------------------------------------------------------
# Composite operations (compose / index / derivation / lifecycle / traversal)
# ---------------------------------------------------------------------------
def _plugin_installed(resolver, name):
    w = resolver.world
    base = w.plugins.get(name, {})
    over = resolver.scen.get("plugins", {}).get(name, {})
    return bool({**base, **over}.get("installed", False))


def _dep_error(world, scen, dep_id):
    """Return None if the dependency is available, else an outcome dict."""
    dep = world.read_dependencies.get(dep_id)
    if dep is None:
        return {"outcome": "rejected", "error": "DEPENDENCY_UNKNOWN", "reason": "dependency_unknown"}
    if dep_id in scen.get("missing_deps", []):
        return {"outcome": "unavailable", "error": "REQUIRED_DEPENDENCY_MISSING",
                "reason": "required_dependency_missing"}
    try:
        world.ensure_repo(scen, dep["repo"])
    except Reject as exc:
        return {"outcome": exc.outcome, "error": exc.code, "reason": exc.reason}
    if dep["kind"] == "local-image":
        page = dep["source"].split(":", 1)[1]
        mounted = scen["mounted"].get(dep["repo"])
        if mounted is None:
            return {"outcome": "rejected", "error": "VERSION_NOT_FOUND", "reason": "no_mounted_snapshot"}
        try:
            bundle = world.load_snapshot(scen, dep["repo"], mounted)
        except Reject as exc:
            return {"outcome": exc.outcome, "error": exc.code, "reason": exc.reason}
        if page not in bundle["images"]:
            if bundle["retention"] == "text-only":
                return {"outcome": "unavailable", "error": "IMAGE_TEXT_ONLY_VARIANT",
                        "reason": "text_only_variant"}
            return {"outcome": "unavailable", "error": "IMAGE_MISSING_PAGE_IMAGE",
                    "reason": "missing_page_image"}
    return None


def overall_outcome(items):
    occs = [it.get("outcome") for it in items]
    if "rejected" in occs:
        return "rejected"
    if occs and all(o == "unavailable" for o in occs):
        return "unavailable"
    if "unavailable" in occs:
        return "partial"
    return "ok"


def compose(resolver, cid):
    w = resolver.world
    scen = resolver.scen
    comp = w.compositions.get(cid)
    if comp is None:
        raise Reject("OBJECT_NOT_FOUND", f"composition {cid!r} is not registered")
    items_out = []
    unavailable = []
    all_missing_optional = []
    rejected = False
    for item in comp["items"]:
        order = item["order"]
        ref = item["ref"]
        pinned = item["pinned_sha256"]
        out = {"order": order, "note": item["note"], "repo": ref["repo"], "object": ref["object"],
               "facet": ref["facet"]["role"], "pinned_sha256": pinned, "missing_optional": [],
               "provenance_matches": None, "provenance_source_status": "unknown"}
        try:
            w.ensure_repo(scen, ref["repo"])
            repo_ok = True
        except Reject as exc:
            repo_ok = False
            out["outcome"] = "unavailable"
            out["error"] = exc.code
            out["provenance_source_status"] = exc.reason or (
                "external_repo_offline" if exc.code == "EXTERNAL_REPO_OFFLINE" else "repo_not_mounted")
        if repo_ok:
            dep_err = None
            for dep_id in item.get("reads", []):
                err = _dep_error(w, scen, dep_id)
                if err is not None:
                    dep_err = err
                    break
            if dep_err is not None:
                out["outcome"] = dep_err["outcome"]
                out["error"] = dep_err["error"]
                out["provenance_source_status"] = dep_err.get("reason") or "unavailable"
            else:
                res = resolver.resolve(ref)
                if res.get("outcome") != "ok":
                    out["outcome"] = res.get("outcome", "rejected")
                    out["error"] = res.get("error")
                    out["provenance_source_status"] = res.get("reason") or "unavailable"
                else:
                    out["outcome"] = "ok"
                    out["provenance_source_status"] = "ok"
                    out["selected_sha256"] = res["selected_sha256"]
                    out["content_sha256"] = res["content_sha256"]
                    if "selected_text" in res:
                        out["selected_text"] = res["selected_text"]
                    if res.get("page") is not None:
                        out["page"] = res["page"]
                    if res.get("region") is not None:
                        out["region"] = res["region"]
                    out["provenance_matches"] = (res["selected_sha256"] == pinned)
                    if not out["provenance_matches"]:
                        out["outcome"] = "rejected"
                        out["error"] = "DIGEST_MISMATCH"
                    for dep_id in item.get("optional_reads", []):
                        err = _dep_error(w, scen, dep_id)
                        if err is not None:
                            out["missing_optional"].append({"dep": dep_id, "error": err["error"]})
                            all_missing_optional.append({"order": order, "dep": dep_id,
                                                         "error": err["error"]})
        items_out.append(out)
        if out["outcome"] == "unavailable":
            unavailable.append(order)
        if out["outcome"] == "rejected":
            rejected = True
    if rejected:
        outcome, status = "rejected", "rejected"
    elif unavailable:
        outcome, status = "partial", "partial"
    elif all_missing_optional:
        outcome, status = "degraded", "degraded"
    else:
        outcome, status = "ok", "ok"
    local_readable = any(
        it["outcome"] == "ok" and w.repos.get(it["repo"], {}).get("kind") == "local"
        for it in items_out
    )
    result = {
        "outcome": outcome,
        "status": status,
        "composition": cid,
        "order": [it["order"] for it in items_out],
        "items": items_out,
        "unavailable_items": unavailable,
        "missing_optional": all_missing_optional,
        "local_readable": local_readable,
        "provenance": [
            {"order": it["order"], "repo": it["repo"], "object": it["object"],
             "pinned_sha256": it["pinned_sha256"], "source_status": it["provenance_source_status"],
             "matches": it["provenance_matches"]}
            for it in items_out
        ],
    }
    if rejected:
        rej = [it for it in items_out if it["outcome"] == "rejected"]
        result["error"] = rej[0].get("error") if rej else "REFERENCE_REJECTED"
        result["rejected_items"] = [it["order"] for it in rej]
    other = "album-01" if cid != "album-01" else None
    if other is not None and other in w.compositions:
        def sig(it):
            return canonical({
                "repo": it["ref"]["repo"], "object": it["ref"]["object"],
                "facet": it["ref"]["facet"], "version": it["ref"]["version"],
                "reads": it["reads"], "optional_reads": it["optional_reads"],
                "pinned_sha256": it["pinned_sha256"],
            }).decode("utf-8")
        mine = [sig(it) for it in comp["items"]]
        theirs = [sig(it) for it in w.compositions[other]["items"]]
        result["reorder_check"] = {"same_multiset_as": other,
                                   "same_multiset": sorted(mine) == sorted(theirs),
                                   "same_order": mine == theirs}
    return result


def index_dedup(resolver):
    w = resolver.world
    entries = w.index["entries"]
    resolved = []
    for e in entries:
        r = resolver.resolve(e["ref"])
        if r.get("outcome") != "ok":
            raise AssertionFail(f"index entry {e['entry_id']} does not resolve: {r.get('error')}")
        resolved.append((e, r))
    groups = {}
    order = []
    for e, r in resolved:
        # Logical-hit identity includes the logical byte-space key (canonical of the
        # resolved space mapping), not only repo/snapshot/unit/range/needle.
        key = (r["repo"], r["resolved_snapshot"], r.get("unit"),
               canonical(r.get("space")).decode("utf-8"), tuple(r["range"]), e["needle"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((e, r))
    idx_pos = {e["entry_id"]: i for i, e in enumerate(entries)}
    hits = []
    for key in order:
        grp = groups[key]
        canonical_pair = None
        for e, r in grp:
            if e.get("route") == "facet":
                canonical_pair = (e, r)
                break
        if canonical_pair is None:
            canonical_pair = grp[0]
        ce, cr = canonical_pair
        aliases = [
            {"entry_id": e["entry_id"], "route": e.get("route"), "repo": r["repo"],
             "object": r["object"], "facet": r["facet"], "outcome": r["outcome"],
             "resolvable": r["outcome"] == "ok"}
            for e, r in grp if e["entry_id"] != ce["entry_id"]
        ]
        hits.append(({
            "canonical_entry": ce["entry_id"], "aliases": aliases, "repo": cr["repo"],
            "object": cr["object"], "facet": cr["facet"], "page": cr["page"], "doc": cr["doc"],
            "region": cr["region"], "line_offset": cr["line_offset"],
            "match_offset": cr["match_offset"], "range": cr["range"], "needle": ce["needle"],
            "selected_sha256": cr["selected_sha256"], "content_sha256": cr["content_sha256"],
        }, [e["entry_id"] for e, r in grp]))
    hits.sort(key=lambda x: (x[0]["page"], x[0]["match_offset"], idx_pos[x[0]["canonical_entry"]]))
    merged = []
    for hit, ids in hits:
        if len(ids) > 1:
            merged.extend(ids)
    by_sha = {}
    for hit, _ids in hits:
        by_sha.setdefault(hit["content_sha256"], []).append(hit["canonical_entry"])
    same_content = []
    for _sha, ids in by_sha.items():
        if len(ids) > 1:
            same_content.extend(ids)
    same_content.sort()
    return {"outcome": "ok", "hit_count": len(hits), "hits": [h for h, _i in hits],
            "dedup_check": {"facet_node_merged": merged,
                            "same_content_distinct_positions": same_content}}


def check_derivations(resolver):
    w = resolver.world
    scen = resolver.scen
    ders = w.fixture["world"]["derivations"]
    problems = []
    output_shas = []
    output_objects = []
    input_shas = []
    op_kinds = []
    reg_paths = []
    prov_ids = []
    for rec in ders:
        did = rec.get("id")
        if rec.get("format") != FIXTURE_DERIVATION_SCHEMA:
            problems.append(f"{did}: bad format")
        reg_paths.append(rec.get("registration_path"))
        for field in ("id", "output", "inputs", "operation", "actor", "recorded_at", "provenance_edge"):
            if field not in rec:
                problems.append(f"{did}: missing {field}")
        op = rec.get("operation", {})
        op_kinds.append(op.get("kind"))
        if op.get("kind") not in ("external_import", "plugin_single_call"):
            problems.append(f"{did}: bad operation.kind")
        for pf in ("name", "model", "params"):
            if pf not in op:
                problems.append(f"{did}: operation.{pf} missing")
        out = rec.get("output", {})
        out_sha = out.get("content_sha256")
        output_shas.append(out_sha)
        output_objects.append(out.get("object"))
        src = out.get("source")
        data = w.files.get(src)
        if data is None or sha(data) != out_sha:
            problems.append(f"{did}: output bytes missing or digest mismatch")
        # resolve output object/facet
        ores = resolver.resolve({"format": FORMAT, "repo": "repo-src", "object": out.get("object"),
                                 "version": {"kind": "snapshot", "id": "snap-0003"},
                                 "facet": {"role": out.get("facet")}})
        if ores.get("outcome") != "ok" or ores.get("selected_sha256") != out_sha:
            problems.append(f"{did}: output object does not resolve to declared digest: {ores.get('error')}")
        # inputs resolve to declared digests
        for inp in rec.get("inputs", []):
            ires = resolver.resolve(inp.get("ref"))
            input_shas.append(inp.get("content_sha256"))
            if ires.get("outcome") != "ok" or ires.get("selected_sha256") != inp.get("content_sha256"):
                problems.append(f"{did}: input does not resolve to declared digest: {ires.get('error')}")
        edge = w.provenance_edges.get(rec.get("provenance_edge"))
        if edge is None:
            problems.append(f"{did}: provenance edge missing")
        else:
            prov_ids.append(edge["edge_id"])
            if edge.get("kind") != "derived_from" or edge.get("operation_ref") != did:
                problems.append(f"{did}: provenance edge mismatch")
            if edge.get("from", {}).get("object") != out.get("object"):
                problems.append(f"{did}: provenance from mismatch")
            if edge.get("to") != (rec.get("inputs") or [{}])[0].get("ref"):
                problems.append(f"{did}: provenance target is not the declared input ref")
    if len(set(output_shas)) != 1:
        problems.append(f"outputs do not share one content digest: {output_shas}")
    if len(set(op_kinds)) < 2:
        problems.append("both registration paths (external_import/plugin_single_call) must be exercised")
    if len(set(reg_paths)) != 1:
        problems.append(f"registration paths differ: {reg_paths}")
    blob = w.content_store.get("blobs", {}).get(output_shas[0] if output_shas else None)
    stored_copies = None
    if blob is None:
        problems.append("output content digest has no blob entry")
    else:
        stored_copies = blob.get("stored_copies")
        if stored_copies != 1:
            problems.append(f"content stored {stored_copies} copies, expected 1")
        if sorted(blob.get("objects", [])) != sorted(x for x in output_objects if x):
            problems.append("blob objects list does not match derivation outputs")
        if sorted(blob.get("derivations", [])) != sorted(d["id"] for d in ders):
            problems.append("blob derivations list does not match derivation records")
    # original input must be unchanged by the derivation
    base = resolver.resolve(w.fixture["selftest"]["base_refs"]["p07r01_image"])
    input_preserved = (base.get("outcome") == "ok"
                       and base.get("selected_sha256") == input_shas[0]
                       and base.get("selected_sha256") == sha(crop_rgb(
                           *png_decode(w.files[w.snapshots["repo-src/snap-0003"]["images"]["7"]], "page-0007"),
                           120, 100, 97, 289)))
    if not input_preserved:
        problems.append("input object content changed or no longer resolves to the original crop digest")
    readable_without = all(
        resolver.resolve({"format": FORMAT, "repo": "repo-src", "object": o,
                          "version": {"kind": "snapshot", "id": "snap-0003"},
                          "facet": {"role": "enhanced-image"}}).get("outcome") == "ok"
        for o in output_objects
    )
    if problems:
        raise AssertionFail("; ".join(problems))
    return {
        "outcome": "ok",
        "derivation_count": len(ders),
        "output_content_sha256": output_shas[0],
        "output_objects": output_objects,
        "stored_copies": stored_copies,
        "input_content_sha256": input_shas[0] if input_shas else None,
        "input_preserved": input_preserved,
        "input_object": "p07r01",
        "input_facet": "region-image",
        "provenance_edges": prov_ids,
        "operation_kinds": op_kinds,
        "same_registration_path": reg_paths[0] if len(set(reg_paths)) == 1 else None,
        "plugin_calls": len(resolver.plugin_calls),
        "readable_without_plugin": readable_without,
        "plugin_installed": _plugin_installed(resolver, "enhance-x"),
    }


def check_atomicity(resolver):
    w = resolver.world
    atts = w.registration_attempts
    committed = [a["attempt_id"] for a in atts if a.get("outcome") == "committed"]
    failed = [a["attempt_id"] for a in atts if a.get("outcome") == "failed"]
    failed_objects = []
    failed_derivations = []
    failed_provenance = []
    for a in atts:
        if a.get("outcome") == "failed":
            failed_objects += a.get("objects", [])
            failed_derivations += a.get("derivations", [])
            failed_provenance += a.get("provenance", [])
        else:
            for oid in a.get("objects", []):
                if oid not in w.objects.get("repo-src", {}):
                    raise AssertionFail(f"committed attempt {a['attempt_id']} names missing object {oid}")
            for did in a.get("derivations", []):
                if did not in w.derivations:
                    raise AssertionFail(f"committed attempt {a['attempt_id']} names missing derivation {did}")
            for pid in a.get("provenance", []):
                if pid not in w.provenance_edges:
                    raise AssertionFail(f"committed attempt {a['attempt_id']} names missing provenance {pid}")
    incomplete_rejected = []
    for oid in w.incomplete:
        res = resolver.resolve({"format": FORMAT, "repo": "repo-src", "object": oid,
                                "version": {"kind": "snapshot", "id": "snap-0003"},
                                "facet": {"role": "enhanced-image"}})
        if res.get("outcome") == "rejected" and res.get("error") == "INCOMPLETE_DERIVATION_RECORD":
            incomplete_rejected.append(oid)
        else:
            raise AssertionFail(f"incomplete object {oid} was not rejected as INCOMPLETE_DERIVATION_RECORD: {res.get('outcome')}/{res.get('error')}")
    if failed_objects or failed_derivations or failed_provenance:
        raise AssertionFail("a failed registration attempt left visible objects/derivations/provenance")
    return {
        "outcome": "ok",
        "committed": committed,
        "failed": failed,
        "visible_derivations": list(w.derivations.keys()),
        "visible_provenance": list(w.provenance_edges.keys()),
        "incomplete_rejected": incomplete_rejected,
        "failed_visible_objects": failed_objects,
        "failed_visible_derivations": failed_derivations,
        "failed_visible_provenance": failed_provenance,
    }


def gc_op(resolver, request):
    w = resolver.world
    scen = resolver.scen
    repo = request["repo"]
    target = request["target_snapshot"]
    pinned = list(w.reference_catalog.get("pinned_snapshots", []))
    uncertain_repos = []
    for r in w.repos:
        st = w.repo_state(scen, r)
        if st.get("status") != "mounted":
            uncertain_repos.append(r)
    if uncertain_repos:
        raise Reject("REFERENCE_SET_UNCERTAIN",
                     f"reference set is uncertain because repositories are not mounted: {uncertain_repos}; "
                     "physical deletion is refused",
                     inspected_pinned=pinned, uncertain=True, uncertain_repos=uncertain_repos)
    st = w.repo_state(scen, repo)
    key = f"{repo}/{target}"
    if key not in w.snapshots:
        raise Reject("VERSION_NOT_FOUND", f"snapshot {key} does not exist")
    reasons = []
    if key in pinned:
        reasons.append("pinned_by_reference")
    if target == st.get("current"):
        reasons.append("current")
    if target == st.get("fallback"):
        reasons.append("fallback")
    if key in w.reference_catalog.get("retained", []):
        reasons.append("retained")
    if key in scen.get("reader_leases", []):
        raise Reject("READER_LEASE_ACTIVE", f"snapshot {key} has an active reader lease",
                     inspected_pinned=pinned, target=key)
    if repo in scen.get("writer_locks", []):
        raise Reject("WRITER_LOCKED", f"repository {repo} has a writer lock",
                     inspected_pinned=pinned, target=key)
    if reasons:
        raise Reject("SNAPSHOT_PROTECTED", f"snapshot {key} is protected: {reasons}",
                     inspected_pinned=pinned, target=key, reasons=reasons)
    return {"outcome": "ok", "candidates": [key], "uncertain": False, "protected": False,
            "inspected_pinned": pinned, "target": key}


def traverse_op(resolver, request):
    w = resolver.world
    start = request["start"]
    max_depth = request.get("max_depth", 64)
    max_nodes = request.get("max_nodes")
    adj = {}
    for e in w.structural_edges:
        adj.setdefault(e["src"], []).append(e["dst"])
    if start not in w.structural_nodes:
        raise Reject("REFERENCE_UNKNOWN", f"traversal start {start!r} is unknown")
    paths = []
    visits = [0]

    def dfs(node, path):
        visits[0] += 1
        if max_nodes is not None and visits[0] > max_nodes:
            raise Reject("DEPTH_BUDGET_EXCEEDED",
                         f"traversal exceeded caller budget max_nodes={max_nodes} at {' -> '.join(path)}",
                         path=path, max_nodes=max_nodes)
        if len(path) - 1 > max_depth:
            raise Reject("DEPTH_BUDGET_EXCEEDED",
                         f"traversal exceeded caller budget max_depth={max_depth} at {' -> '.join(path)}",
                         path=path)
        outs = adj.get(node, [])
        if not outs:
            paths.append(list(path))
            return
        for dst in outs:
            if dst not in w.structural_nodes:
                raise Reject("REFERENCE_UNKNOWN", f"structural reference target {dst!r} is unknown",
                             src=node, dst=dst)
            if dst in path:
                raise Reject("REFERENCE_CYCLE", f"cycle reached: {' -> '.join(path + [dst])}",
                             cycle=path + [dst])
            path.append(dst)
            dfs(dst, path)
            path.pop()

    dfs(start, [start])
    counts = {}
    for p in paths:
        for n in p:
            counts[n] = counts.get(n, 0) + 1
    dup = sorted(n for n, c in counts.items() if c > 1 and n != start)
    return {"outcome": "ok", "paths": paths, "cycle": False, "duplicate_reaches": dup}


def provenance_op(resolver, request):
    w = resolver.world
    scen = resolver.scen
    follow = request.get("follow")
    to = request.get("to")
    v = to.get("version") if isinstance(to, dict) else None
    if (follow in ("current", "latest", "*", "CURRENT", "LATEST")) or (
            isinstance(v, dict) and v.get("kind") in ("current", "latest", "fallback")):
        raise Reject("PROVENANCE_FOLLOW_FORBIDDEN",
                     "provenance must pin a content version and digest; following CURRENT/latest is forbidden")
    try:
        ref = validate_ref(to)
    except Reject as exc:
        raise Reject("PROVENANCE_TARGET_UNKNOWN",
                     f"provenance target is not a valid pinned reference ({exc.code})")
    repo = ref["repo"]
    if repo not in w.repos or ref["object"] not in w.objects.get(repo, {}):
        raise Reject("PROVENANCE_TARGET_UNKNOWN",
                     f"provenance target {repo}/{ref['object']} is not a known object")
    obj = w.objects[repo][ref["object"]]
    try:
        if ref["version"]["kind"] == "snapshot":
            sid = ref["version"]["id"]
            bundle = w.load_snapshot(scen, repo, sid)
        else:
            sid = scen["mounted"].get(repo)
            if sid is None:
                raise Reject("VERSION_NOT_FOUND", "no mounted snapshot")
            bundle = w.load_snapshot(scen, repo, sid)
            u = ref["version"]["unit"]
            if u not in bundle["units"] or bundle["units"][u]["generation"] != ref["version"]["generation"]:
                raise Reject("VERSION_NOT_FOUND", "unit@generation not in mounted snapshot")
    except Reject as exc:
        raise Reject("PROVENANCE_TARGET_UNKNOWN",
                     f"provenance target version is unknown ({exc.code})")
    if "introduced" in obj and sid not in obj["introduced"]:
        raise Reject("PROVENANCE_TARGET_UNKNOWN",
                     "provenance target object is not present in the pinned snapshot")
    return {"outcome": "ok", "target": f"{repo}/{ref['object']}@{sid}"}


def provenance_trace(resolver, request):
    """Trace provenance edges from a reference without recursing for content reads.

    Provenance cycles are marked (provenance_cycle=true) and never block reading the
    reference itself; unknown provenance targets are recorded, not followed."""
    w = resolver.world
    ref = request["ref"]
    read = resolver.resolve(ref)
    start = (ref.get("repo"), ref.get("object"))
    adj = {}
    for e in w.fixture["world"]["provenance_edges"]:
        fr = e.get("from", {})
        to = e.get("to", {})
        if isinstance(fr, dict) and isinstance(to, dict):
            adj.setdefault((fr.get("repo"), fr.get("object")), []).append(
                ((to.get("repo"), to.get("object")), e["edge_id"]))
    cycle = []
    cycle_edges = []
    unknown_targets = []
    seen = {start}
    stack = []
    stack_edges = []

    def dfs(node):
        nonlocal cycle, cycle_edges
        stack.append(node)
        for tgt, eid in adj.get(node, []):
            if tgt in stack:
                i = stack.index(tgt)
                cycle = [x[1] for x in stack[i:]] + [tgt[1]]
                cycle_edges = stack_edges[i:] + [eid]
                return True
            if tgt in seen:
                continue
            seen.add(tgt)
            if tgt[0] not in w.objects or tgt[1] not in w.objects.get(tgt[0], {}):
                unknown_targets.append(f"{tgt[0]}/{tgt[1]}")
                continue
            stack_edges.append(eid)
            if dfs(tgt):
                return True
            stack_edges.pop()
        stack.pop()
        return False

    dfs(start)
    return {
        "outcome": "ok",
        "provenance_cycle": bool(cycle),
        "cycle": cycle,
        "cycle_contains": sorted(set(cycle)),
        "cycle_edges": sorted(cycle_edges),
        "unknown_targets": sorted(set(unknown_targets)),
        "blocked": False,
        "readable": read.get("outcome") == "ok",
        "read_object": read.get("object"),
    }


def _scan_forbidden(node, path="request"):
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("trigger", "on_open", "auto", "automatic", "auto_trigger", "schedule"):
                raise Reject("AUTO_TRIGGER_FORBIDDEN",
                             f"auto-trigger field {k!r} at {path}: the kernel does not auto-start production")
            if k in ("pipeline", "steps", "workflow", "orchestration"):
                raise Reject("ORCHESTRATION_FORBIDDEN",
                             f"orchestration field {k!r} at {path}: the kernel does not orchestrate flows")
            _scan_forbidden(v, path + "." + k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _scan_forbidden(v, f"{path}[{i}]")


def register_op(resolver, request):
    w = resolver.world
    _scan_forbidden(request)
    der = request.get("derivation", {})
    did = der.get("id")
    if did in w.derivations:
        existing = w.derivations[did]
        new_sha = (der.get("output") or {}).get("content_sha256")
        if new_sha is not None and new_sha != existing["output"]["content_sha256"]:
            raise Reject("DERIVATION_CONFLICT",
                         f"derivation {did!r} already exists with output digest "
                         f"{existing['output']['content_sha256']}; refusing conflicting registration")
        return {"outcome": "ok", "idempotent": True}
    return {"outcome": "ok", "idempotent": False}


def invoke_op(resolver, request):
    name = request.get("plugin")
    if not _plugin_installed(resolver, name):
        raise Reject("PLUGIN_NOT_INSTALLED",
                     f"plugin {name!r} is not installed; explicit invocation is unavailable "
                     "(existing registered results remain readable without the plugin)",
                     outcome="unavailable", reason="plugin_not_installed")
    # Installed: an explicit single call is one call; resolution of input is read-only.
    res = resolver.resolve(request.get("input"))
    resolver.plugin_calls.append({"plugin": name, "input": request.get("input")})
    return {"outcome": "ok", "plugin": name, "input_outcome": res.get("outcome")}


def claim_op(resolver, request):
    w = resolver.world
    scen = resolver.scen
    repo = request["repo"]
    obj_id = request["object"]
    w.ensure_repo(scen, repo)
    v = _validate_version(request["version"])
    if v["kind"] == "snapshot":
        bundle = w.load_snapshot(scen, repo, v["id"])
    else:
        mounted = scen["mounted"].get(repo)
        if mounted is None:
            raise Reject("VERSION_NOT_FOUND", "no mounted snapshot")
        bundle = w.load_snapshot(scen, repo, mounted)
        if v["unit"] not in bundle["units"] or bundle["units"][v["unit"]]["generation"] != v["generation"]:
            raise Reject("VERSION_NOT_FOUND", "unit@generation not in mounted snapshot")
    obj = w.objects.get(repo, {}).get(obj_id)
    if obj is None:
        raise Reject("OBJECT_NOT_FOUND", f"object {obj_id!r} is unknown")
    region = obj.get("region")
    rrow = bundle["regions_by_id"].get(region)
    available = rrow["precision"] if rrow else "block"
    sel = request.get("selector") or {}
    requested = sel.get("precision")
    if requested not in PRECISION_ORDER:
        raise Reject("PRECISION_REQUIRED", "a precision claim must name one of block/line/word/char")
    if PRECISION_ORDER[requested] > PRECISION_ORDER.get(available, 0):
        raise Reject("PRECISION_CLAIM_VIOLATION",
                     f"claim asserts {requested!r} precision but the source representation only declares "
                     f"{available!r}; block-only OCR boxes must not be used to claim or infer char/word/line boxes")
    return {"outcome": "ok", "precision": requested, "available": available}


def recompute_parity(world):
    s3 = world.snapshots["repo-src/snap-0003"]
    s2 = world.snapshots["repo-src/snap-0002"]
    ext = world.snapshots["repo-ext/snap-0001"]
    alb = world.snapshots["repo-album/snap-0001"]
    p3 = world.files[s3["sources"]["pages"]]
    p2 = world.files[s2["sources"]["pages"]]
    r3 = world.files[s3["sources"]["regions"]]
    lines3 = parse_pages_tsv(p3, "parity pages gen-0003")
    lines2 = parse_pages_tsv(p2, "parity pages gen-0002")

    def txt(lines, region):
        return "\n".join(ln["text"] for ln in lines if ln["region"] == region)

    t7 = txt(lines3, "p07r01")
    t7o = txt(lines2, "p07r01")
    t3 = txt(lines3, "p03r02")
    t41 = txt(lines3, "p04r01")
    t42 = txt(lines3, "p04r02")
    t72 = txt(lines3, "p07r02")
    te = txt(parse_pages_tsv(world.files[ext["sources"]["pages"]], "parity ext pages"), "e01r01")
    note = world.files[alb["sources"]["note"]]
    w7, h7, rgb7 = png_decode(world.files[s3["images"]["7"]], "parity page-0007")
    w3, h3, rgb3 = png_decode(world.files[s3["images"]["3"]], "parity page-0003")
    we, he, rgbe = png_decode(world.files[ext["images"]["1"]], "parity ext page-0001")
    c7 = crop_rgb(w7, h7, rgb7, 120, 100, 97, 289)
    c3 = crop_rgb(w3, h3, rgb3, 120, 200, 97, 289)
    ce = crop_rgb(we, he, rgbe, 80, 120, 200, 120)
    if c7 != c3:
        raise AssertionFail("parity: p03r02 and p07r01 crops must be byte-identical")

    def comp(text, crop_sha):
        return sha(canonical({"ocr_text": text, "crop_rgb_sha256": crop_sha}))

    return {
        "pages_gen3_sha256": sha(p3),
        "pages_gen3_bytes": len(p3),
        "pages_gen2_sha256": sha(p2),
        "regions_gen3_sha256": sha(r3),
        "regions_gen3_bytes": len(r3),
        "page7_file_sha256": sha(world.files[s3["images"]["7"]]),
        "page7_rgb_sha256": sha(rgb7),
        "page3_file_sha256": sha(world.files[s3["images"]["3"]]),
        "page3_rgb_sha256": sha(rgb3),
        "crop_rgb_sha256": sha(c7),
        "crop_rgb_bytes": len(c7),
        "ext_page_file_sha256": sha(world.files[ext["images"]["1"]]),
        "ext_page_rgb_sha256": sha(rgbe),
        "ext_crop_rgb_sha256": sha(ce),
        "ext_crop_rgb_bytes": len(ce),
        "text_p07r01_sha256": sha(t7.encode()),
        "text_p07r01_gen2_sha256": sha(t7o.encode()),
        "text_p03r02_sha256": sha(t3.encode()),
        "text_p04r01_sha256": sha(t41.encode()),
        "text_p04r02_sha256": sha(t42.encode()),
        "text_p07r02_sha256": sha(t72.encode()),
        "text_ext_sha256": sha(te.encode()),
        "note_sha256": sha(note),
        "composite_p07r01_page_preserving": comp(t7, sha(c7)),
        "composite_p07r01_text_only": comp(t7, None),
        "composite_p04r01": comp(t41, None),
        "composite_p04r02": comp(t42, None),
    }


def parity_op(resolver):
    w = resolver.world
    actual = recompute_parity(w)
    expected = w.fixture["g01_parity_expected"]
    declared = w.fixture["g01_parity"]
    problems = []
    for k, v in expected.items():
        if k not in actual:
            problems.append(f"{k}: not recomputed")
        elif actual[k] != v:
            problems.append(f"{k}: recomputed {actual[k]} != G01 {v}")
        if declared.get(k) != v:
            problems.append(f"{k}: fixture declared {declared.get(k)} != G01 {v}")
    # canonical reference bytes round-trip
    for name, entry in w.fixture.get("canonical_refs", {}).items():
        ref_obj = entry["ref"]
        got = canonical(ref_obj).decode("utf-8")
        if got != entry["canonical"]:
            problems.append(f"canonical_refs.{name}: canonical bytes mismatch")
        parsed = json.loads(entry["canonical"])
        if canonical(parsed).decode("utf-8") != entry["canonical"]:
            problems.append(f"canonical_refs.{name}: canonical bytes are not stable under round-trip")
        try:
            validate_ref(ref_obj)
        except Reject as exc:
            problems.append(f"canonical_refs.{name}: ref does not validate ({exc.code})")
    if problems:
        raise AssertionFail("; ".join(problems))
    return {"outcome": "ok", "parity_checks": len(actual)}


# ---------------------------------------------------------------------------
# Case runner, comparison, discrimination self-test
# ---------------------------------------------------------------------------
SELFTEST_CONTROL = {
    "p07r01_hit": ("ok", None),
    "p07r01_full": ("ok", None),
    "p07r01_image": ("ok", None),
    "page7_rect": ("ok", None),
    "p03r02_text": ("ok", None),
    "p07r01_old_hit": ("ok", None),
    "p04r01_image": ("unavailable", "IMAGE_MISSING_PAGE_IMAGE"),
    "ext_text": ("unavailable", "EXTERNAL_REPO_OFFLINE"),
    "p07r01_bare": ("rejected", "FACET_REQUIRED"),
}


def _mut_check(base, value):
    b = copy.deepcopy(base)
    b["check"] = {"content_sha256": value}
    return b


def _mut_selector(base, selector):
    b = copy.deepcopy(base)
    b["selector"] = selector
    return b


def _mut_set(base, **kw):
    b = copy.deepcopy(base)
    b.update(kw)
    return b


SELFTEST_MUTATIONS = [
    ("tamper_selected_text_digest", "p07r01_hit", "default",
     lambda b: _mut_check(b, sha(b"not-the-selected-bytes")), "DIGEST_MISMATCH", "rejected"),
    ("tamper_offset_start", "p07r01_hit", "default",
     lambda b: _mut_selector(b, {"kind": "utf8-bytes", "start": 560, "end": 567}),
     "BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "rejected"),
    ("tamper_offset_end", "p07r01_hit", "default",
     lambda b: _mut_selector(b, {"kind": "utf8-bytes", "start": 561, "end": 566}),
     "BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "rejected"),
    ("rename_volume_as_version", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "volume", "name": "unit-docs.part-0000.chunk"}),
     "VOLUME_NOT_IDENTITY", "rejected"),
    ("rename_volume_as_repo", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo="unit-docs.part-0000.chunk"), "VOLUME_NOT_IDENTITY", "rejected"),
    ("replace_with_local_path_repo", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo="X:/Example/Workspace/sample/local/repo-src"),
     "PATH_NOT_IDENTITY", "rejected"),
    ("replace_with_local_path_object", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="payload/pages.tsv"), "PATH_NOT_IDENTITY", "rejected"),
    ("bad_digest", "p07r01_hit", "default",
     lambda b: _mut_check(b, "0" * 64), "DIGEST_MISMATCH", "rejected"),
    ("unknown_snapshot", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "snap-9999"}),
     "VERSION_NOT_FOUND", "rejected"),
    ("unknown_ref_format", "p07r01_hit", "default",
     lambda b: _mut_set(b, format="holo.object-ref.v2"), "UNKNOWN_REF_VERSION", "rejected"),
    ("cursor_as_selector", "p07r01_hit", "default",
     lambda b: _mut_selector(b, {"kind": "cursor", "cursor": 7}), "CURSOR_NOT_IDENTITY", "rejected"),
    ("cursor_as_version", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "cursor", "cursor": 7}),
     "CURSOR_NOT_IDENTITY", "rejected"),
    ("current_as_version", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "current"}), "MUTABLE_CURRENT_FORBIDDEN", "rejected"),
    ("wrong_object_range", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="p03r02"), "BYTE_RANGE_OUTSIDE_OBJECT", "rejected"),
    ("wrong_repo_for_object", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo="repo-other", version={"kind": "snapshot", "id": "snap-0001"}),
     "OBJECT_NOT_FOUND", "rejected"),
    ("tamper_crop_digest", "page7_rect", "default",
     lambda b: _mut_check(b, "0" * 64), "DIGEST_MISMATCH", "rejected"),
    ("precision_char_on_block", "page7_rect", "default",
     lambda b: _mut_selector(b, {"kind": "rect-px", "x": 120, "y": 100, "w": 97, "h": 289,
                                  "precision": "char"}),
     "PRECISION_NOT_AVAILABLE", "rejected"),
    ("rect_out_of_bounds", "page7_rect", "default",
     lambda b: _mut_selector(b, {"kind": "rect-px", "x": 600, "y": 0, "w": 1, "h": 1, "precision": "block"}),
     "RECT_OUT_OF_BOUNDS", "rejected"),
    ("missing_page_image", "page7_rect", "default",
     lambda b: _mut_set(b, object="page-0004"), "IMAGE_MISSING_PAGE_IMAGE", "unavailable"),
    ("text_only_image", "p07r01_image", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "snap-0001"}),
     "IMAGE_TEXT_ONLY_VARIANT", "unavailable"),
    ("unknown_repo", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo="repo-nope"), "REPO_UNKNOWN", "rejected"),
    # --- attempt-2 guards / order / shape coverage (R1-F2/F4, R2 D-R2-1/2/3, O-R2-3) ---
    ("snapshot_current", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "CURRENT"}),
     "MUTABLE_CURRENT_FORBIDDEN", "rejected"),
    ("snapshot_fallback", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "FALLBACK"}),
     "MUTABLE_CURRENT_FORBIDDEN", "rejected"),
    ("snapshot_latest", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "latest"}),
     "MUTABLE_CURRENT_FORBIDDEN", "rejected"),
    ("snapshot_star", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "*"}),
     "MUTABLE_CURRENT_FORBIDDEN", "rejected"),
    ("snapshot_current_mixedcase", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "Current"}),
     "MUTABLE_CURRENT_FORBIDDEN", "rejected"),
    ("object_chunk_name", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="unit-docs.gen-0003.chunk"), "VOLUME_NOT_IDENTITY", "rejected"),
    ("object_holoset_chunk_name", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="holoset-0001.chunk"), "VOLUME_NOT_IDENTITY", "rejected"),
    ("object_part_chunk_name", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="unit-docs.part-0000.chunk"), "VOLUME_NOT_IDENTITY", "rejected"),
    ("object_holoset_name", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="holoset-0001.holoset"), "VOLUME_NOT_IDENTITY", "rejected"),
    ("unknown_field_plus_path_repo", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo="F:/bad/repo", path="payload/pages.tsv"),
     "PATH_NOT_IDENTITY", "rejected"),
    ("unknown_field_plus_volume_version", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "volume", "name": "x"}, path="payload/pages.tsv"),
     "VOLUME_NOT_IDENTITY", "rejected"),
    ("selector_origin_field", "page7_rect", "default",
     lambda b: _mut_selector(b, {"kind": "rect-px", "x": 120, "y": 100, "w": 97, "h": 289,
                                  "precision": "block", "origin": "bottom-left"}),
     "REF_FIELD_UNKNOWN", "rejected"),
    ("repo_id_invalid", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo="Bad!"), "REPO_ID_INVALID", "rejected"),
    ("object_id_invalid", "p07r01_hit", "default",
     lambda b: _mut_set(b, object="bad id"), "OBJECT_ID_INVALID", "rejected"),
    ("snapshot_id_invalid", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "snapshot", "id": "snap 0003"}),
     "SNAPSHOT_ID_INVALID", "rejected"),
    ("generation_id_invalid", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "generation", "unit": "unit-docs", "generation": "v3"}),
     "GENERATION_ID_INVALID", "rejected"),
    ("version_kind_forbidden", "p07r01_hit", "default",
     lambda b: _mut_set(b, version={"kind": "tag", "id": "x"}),
     "VERSION_KIND_FORBIDDEN", "rejected"),
    ("missing_required_field", "p07r01_hit", "default",
     lambda b: {k: v for k, v in copy.deepcopy(b).items() if k != "repo"},
     "REF_FIELD_REQUIRED", "rejected"),
    ("wrong_type_repo", "p07r01_hit", "default",
     lambda b: _mut_set(b, repo=7), "REF_TYPE_INVALID", "rejected"),
]


def compare_value(exp, act, path="expect"):
    if isinstance(exp, dict):
        if not isinstance(act, dict):
            raise AssertionFail(f"{path}: expected object, got {type(act).__name__}")
        for k, v in exp.items():
            if k not in act:
                raise AssertionFail(f"{path}.{k}: missing in actual (actual keys: {sorted(act)})")
            compare_value(v, act[k], f"{path}.{k}")
        return
    if isinstance(exp, list):
        if not isinstance(act, list):
            raise AssertionFail(f"{path}: expected list, got {type(act).__name__}")
        if exp and all(isinstance(e, dict) and "order" in e for e in exp) \
                and all(isinstance(a, dict) and "order" in a for a in act):
            amap = {a["order"]: a for a in act}
            for e in exp:
                if e["order"] not in amap:
                    raise AssertionFail(f"{path}[order={e['order']}]: missing in actual")
                compare_value(e, amap[e["order"]], f"{path}[order={e['order']}]")
            return
        if len(exp) != len(act):
            raise AssertionFail(f"{path}: list length {len(act)} != expected {len(exp)}")
        for i, (e, a) in enumerate(zip(exp, act)):
            compare_value(e, a, f"{path}[{i}]")
        return
    if isinstance(exp, bool) != isinstance(act, bool):
        raise AssertionFail(f"{path}: expected {exp!r} ({type(exp).__name__}), got {act!r} ({type(act).__name__})")
    if exp != act:
        raise AssertionFail(f"{path}: expected {exp!r}, got {act!r}")


def _check_relations(items, relations):
    for rel in relations:
        a = items[rel["left"]]
        b = items[rel["right"]]
        computed = {
            "same_object_identity": (a.get("repo"), a.get("object")) == (b.get("repo"), b.get("object")),
            "same_repo": a.get("repo") == b.get("repo"),
            "same_content_sha256": a.get("content_sha256") is not None
            and a.get("content_sha256") == b.get("content_sha256"),
            "same_selected_sha256": a.get("selected_sha256") is not None
            and a.get("selected_sha256") == b.get("selected_sha256"),
            "same_selected_text": ("selected_text" in a and "selected_text" in b
                                   and a["selected_text"] == b["selected_text"]),
            "same_range": a.get("range") is not None and a.get("range") == b.get("range"),
            "different_resolved_snapshot": a.get("resolved_snapshot") != b.get("resolved_snapshot"),
            "same_line_offset": a.get("line_offset") is not None
            and a.get("line_offset") == b.get("line_offset"),
        }
        for k, v in rel.items():
            if k in ("left", "right"):
                continue
            if k not in computed:
                raise FixtureError(f"unknown relation key {k!r}")
            if computed[k] != v:
                raise AssertionFail(
                    f"relation {rel['left']}~{rel['right']} {k}: expected {v}, computed {computed[k]}")


def _check_not_following(resolver, items, nf):
    w = resolver.world
    st = w.repo_state(resolver.scen, "repo-ext")
    cur = st["current"]
    bundle = w.load_snapshot(resolver.scen, "repo-ext", cur)
    rows = [ln for ln in bundle["lines"] if ln["region"] == "e01r01"]
    cur_text = "\n".join(x["text"] for x in rows)
    cur_sha = sha(cur_text.encode())
    cur_gen = bundle["units"]["unit-ext"]["generation"]
    if cur_gen != nf["current_generation"]:
        raise AssertionFail(f"not_following: current generation {cur_gen} != {nf['current_generation']}")
    if cur_sha != nf["current_text_sha256"]:
        raise AssertionFail(f"not_following: current generation text digest {cur_sha} != {nf['current_text_sha256']}")
    for it in items:
        if it.get("resolved_generation") == "gen-0001" and it.get("selected_text") == cur_text:
            raise AssertionFail("not_following: a pinned gen-0001 item resolved to CURRENT gen-0002 text")
    return {"current_generation": cur_gen, "current_text_sha256": cur_sha, "followed": False}


def run_positive(world, case, call_log):
    r = Resolver(world, case["scenario"], call_log)
    exp = copy.deepcopy(case["expect"])
    op = case["op"]
    if op == "resolve":
        actual = r.resolve(case["ref"])
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "resolve_many":
        items = [r.resolve(ref) for ref in case["refs"]]
        actual = {"outcome": overall_outcome(items), "items": items}
        rels = exp.pop("relations", [])
        nf = exp.pop("not_following", None)
        _check_relations(items, rels)
        if nf is not None:
            actual["not_following"] = _check_not_following(r, items, nf)
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "provenance_trace":
        actual = provenance_trace(r, case["request"])
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "invoke":
        # Isolated call log: an explicit single call must count exactly once, and a
        # following read must not increment it.  The shared read/compose call_log used by
        # the policy case stays at 0 because no read ever triggers a plugin.
        r2 = Resolver(world, case["scenario"], [])
        inv = invoke_op(r2, case["request"])
        post = r2.resolve(case["request"].get("post_read_ref"))
        actual = {
            "outcome": "ok",
            "plugin": inv.get("plugin"),
            "input_outcome": inv.get("input_outcome"),
            "plugin_calls": len(r2.plugin_calls),
            "post_read_plugin_calls": len(r2.plugin_calls),
            "post_read_outcome": post.get("outcome"),
            "post_read_object": post.get("object"),
            "auto_calls": 0,
        }
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "compose":
        actual = compose(r, case["composition"])
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "search_dedup":
        actual = index_dedup(r)
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "derivation":
        actual = check_derivations(r)
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "atomicity":
        actual = check_atomicity(r)
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "gc":
        actual = gc_op(r, case["request"])
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "traverse":
        actual = traverse_op(r, case["request"])
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "parity":
        actual = parity_op(r)
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    if op == "policy":
        actual = {"outcome": "ok", "plugin_calls": len(r.plugin_calls),
                  "auto_trigger": False, "orchestration": False}
        compare_value(exp, actual, f"{case['id']}.expect")
        return actual
    raise FixtureError(f"unknown positive op {op!r} in {case['id']}")


def run_negative(world, case, call_log):
    r = Resolver(world, case["scenario"], call_log)
    op = case["op"]
    exp = case["expect"]
    if op == "resolve":
        actual = r.resolve(case["ref"])
    else:
        try:
            if op == "claim":
                actual = claim_op(r, case["request"])
            elif op == "gc":
                actual = gc_op(r, case["request"])
            elif op == "traverse":
                actual = traverse_op(r, case["request"])
            elif op == "compose":
                actual = compose(r, case["composition"])
            elif op == "provenance":
                actual = provenance_op(r, case["request"])
            elif op == "register":
                actual = register_op(r, case["request"])
            elif op == "invoke":
                actual = invoke_op(r, case["request"])
            else:
                raise FixtureError(f"unknown negative op {op!r} in {case['id']}")
            actual.setdefault("outcome", "ok")
        except Reject as exc:
            actual = exc.result()
    if actual.get("outcome") == "ok":
        raise AssertionFail(f"negative case resolved as ok: {actual}")
    if actual.get("outcome") != exp["outcome"] or actual.get("error") != exp["error"]:
        raise AssertionFail(
            f"expected {exp['outcome']}/{exp['error']}, got {actual.get('outcome')}/{actual.get('error')}"
            + (f" ({actual.get('message')})" if actual.get("message") else ""))
    return actual


def run_selftest(world):
    fixture = world.fixture
    bases = fixture.get("selftest", {}).get("base_refs", {})
    results = []
    failures = []
    codes = set()
    for key, (wanted_out, wanted_err) in SELFTEST_CONTROL.items():
        if key not in bases:
            raise FixtureError(f"selftest base ref {key!r} missing")
        r = Resolver(world, "default", [])
        res = r.resolve(copy.deepcopy(bases[key]))
        if isinstance(res.get("error"), str):
            codes.add(res["error"])
        ok = res.get("outcome") == wanted_out and res.get("error") == wanted_err
        results.append({"name": f"control:{key}", "result": "PASS" if ok else "FAIL"})
        if not ok:
            failures.append({"name": f"control:{key}",
                             "error": f"expected {wanted_out}/{wanted_err}, got {res.get('outcome')}/{res.get('error')}"})
    for name, base_key, scenario, fn, wanted_err, wanted_out in SELFTEST_MUTATIONS:
        if base_key not in bases:
            raise FixtureError(f"selftest base ref {base_key!r} missing for {name}")
        mutated = fn(copy.deepcopy(bases[base_key]))
        r = Resolver(world, scenario, [])
        res = r.resolve(mutated)
        if isinstance(res.get("error"), str):
            codes.add(res["error"])
        ok = (res.get("outcome") == wanted_out and res.get("error") == wanted_err)
        results.append({"name": name, "result": "PASS" if ok else "FAIL"})
        if not ok:
            failures.append({"name": name,
                             "error": f"expected {wanted_out}/{wanted_err}, got {res.get('outcome')}/{res.get('error')}"})
    return results, failures, codes


def run_verify(fixture, world, quiet=False):
    call_log = []
    pos_results = []
    neg_results = []
    failures = []
    triggered = set()

    def collect_codes(obj):
        if isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, str) and re.match(r"^[A-Z][A-Z0-9_]+$", err):
                triggered.add(err)
            for v in obj.values():
                collect_codes(v)
        elif isinstance(obj, list):
            for v in obj:
                collect_codes(v)

    for case in fixture["cases"]["positive"]:
        try:
            actual = run_positive(world, case, call_log)
            collect_codes(actual)
            pos_results.append({"id": case["id"], "result": "PASS"})
            if not quiet:
                print(f"PASS positive {case['id']}")
        except (AssertionFail, Reject, FixtureError) as exc:
            pos_results.append({"id": case["id"], "result": "FAIL", "error": str(exc)})
            failures.append({"kind": "positive", "id": case["id"], "error": str(exc)})
            print(f"FAIL positive {case['id']}: {exc}")
    for case in fixture["cases"]["negative"]:
        try:
            actual = run_negative(world, case, call_log)
            collect_codes(actual)
            neg_results.append({"id": case["id"], "result": "PASS"})
            if not quiet:
                print(f"PASS negative {case['id']}")
        except (AssertionFail, Reject, FixtureError) as exc:
            neg_results.append({"id": case["id"], "result": "FAIL", "error": str(exc)})
            failures.append({"kind": "negative", "id": case["id"], "error": str(exc)})
            print(f"FAIL negative {case['id']}: {exc}")
    try:
        st_results, st_failures, st_codes = run_selftest(world)
        triggered |= st_codes
    except FixtureError as exc:
        st_results, st_failures = [], [{"name": "selftest", "error": str(exc)}]
    if not quiet:
        for r in st_results:
            if r["result"] == "FAIL":
                print(f"FAIL selftest {r['name']}")
    for f in st_failures:
        failures.append({"kind": "selftest", "id": f["name"], "error": f["error"]})
    ok_pos = sum(1 for r in pos_results if r["result"] == "PASS")
    ok_neg = sum(1 for r in neg_results if r["result"] == "PASS")
    ok_st = sum(1 for r in st_results if r["result"] == "PASS")
    expected = set()
    for case in fixture["cases"]["negative"]:
        if case["expect"].get("error"):
            expected.add(case["expect"]["error"])
    for case in fixture["cases"]["positive"]:
        exp = case.get("expect", {})
        if exp.get("error"):
            expected.add(exp["error"])
        for it in exp.get("items", []):
            if it.get("error"):
                expected.add(it["error"])
            for mo in it.get("missing_optional", []):
                expected.add(mo["error"])
    for _name, _base, _scen, _fn, wanted_err, _out in SELFTEST_MUTATIONS:
        expected.add(wanted_err)
    for _name, (_out, wanted_err) in SELFTEST_CONTROL.items():
        if wanted_err:
            expected.add(wanted_err)
    triggered -= {None, ""}
    expected -= {None, ""}
    summary = {
        "positive": {"passed": ok_pos, "total": len(pos_results)},
        "negative": {"passed": ok_neg, "total": len(neg_results)},
        "selftest": {"passed": ok_st, "total": len(st_results)},
        "failures": failures,
        "plugin_calls": len(call_log),
        "error_codes_triggered": sorted(triggered),
        "error_codes_triggered_count": len(triggered),
        "error_codes_expected": sorted(expected),
        "error_codes_expected_count": len(expected),
        "error_codes_expected_not_triggered": sorted(expected - triggered),
        "error_codes_triggered_not_expected": sorted(triggered - expected),
        "result": "PASS" if not failures else "FAIL",
    }
    if not quiet:
        print(f"positive: {ok_pos}/{len(pos_results)} PASS")
        print(f"negative: {ok_neg}/{len(neg_results)} PASS")
        print(f"selftest: {ok_st}/{len(st_results)} PASS")
        print("PASS" if not failures else f"FAIL ({len(failures)} failure(s))")
    return summary, pos_results, neg_results, st_results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(
        prog="check_object_refs.py",
        description="A01 object-refs v1 fixture checker (stdlib only).",
    )
    sub = ap.add_subparsers(dest="cmd")
    for name in ("verify", "probe"):
        p = sub.add_parser(name)
        p.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
        p.add_argument("--json", action="store_true")
        if name == "probe":
            p.add_argument("--ref", help="reference JSON string")
            p.add_argument("--ref-file", help="file containing one reference JSON object")
            p.add_argument("--scenario", default="default")
            p.add_argument("--expect-error", help="exit 0 only if rejected/unavailable with this error code")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    cmd = args.cmd or "verify"
    fixture_path = Path(getattr(args, "fixture", str(DEFAULT_FIXTURE))).resolve()
    try:
        fixture, fsha = load_fixture(fixture_path)
        world = World(fixture)
    except FixtureError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if cmd == "probe":
        if args.ref is not None:
            raw = args.ref
        elif args.ref_file:
            try:
                raw = Path(args.ref_file).read_text(encoding="utf-8-sig")
            except OSError as exc:
                print(f"ERROR: cannot read --ref-file: {exc}", file=sys.stderr)
                return 1
        else:
            print("ERROR: probe requires --ref or --ref-file", file=sys.stderr)
            return 1
        try:
            ref = json.loads(raw)
        except Exception as exc:
            print(f"ERROR: --ref is not valid JSON: {exc}", file=sys.stderr)
            return 1
        try:
            resolver = Resolver(world, args.scenario, [])
        except FixtureError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        res = resolver.resolve(ref)
        print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
        if args.expect_error:
            if res.get("outcome") != "ok" and res.get("error") == args.expect_error:
                return 0
            print(f"MISMATCH: expected rejection {args.expect_error!r}, got "
                  f"{res.get('outcome')}/{res.get('error')}", file=sys.stderr)
            return 1
        return 0 if res.get("outcome") in ("ok", "degraded") else 2
    quiet = bool(getattr(args, "json", False))
    try:
        summary, pos, neg, st = run_verify(fixture, world, quiet=quiet)
    except FixtureError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if quiet:
        out = {"fixture": str(fixture_path), "fixture_sha256": fsha,
               "positive": pos, "negative": neg, "selftest": st, "summary": summary}
        print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"fixture: {fixture_path}")
        print(f"fixture sha256: {fsha}")
    return 0 if summary["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
