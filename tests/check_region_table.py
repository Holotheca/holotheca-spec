#!/usr/bin/env python3
"""Independent checker for docs/region-table-v1.md (holo.region-table.v1, A03).

Usage (from repos/holotheca-spec, or anywhere):
    python -B tests/check_region_table.py [--fixture PATH] [--quiet]

It reads tests/fixtures/region-table.json, which embeds the raw G01 synthetic
bytes (pages.tsv gen-0003/gen-0002, regions.tsv, the seven page PNGs and the
external page PNG/pages.tsv).  Everything is recomputed here with stdlib only:
row offsets, regions, PNG decode + crops, region-only crops, states, and the
hit -> region -> crop mapping per docs/region-table-v1.md.  The fixture's
`expected` block is treated as a claim to verify, never as a fact source.

Exit codes: 0 all checks pass; 1 assertion failure; 2 fixture/structure error.
"""
import base64
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_FIXTURE = HERE / "fixtures" / "region-table.json"

SHA_PAGES3 = "a230edf284886a57558059e0c953ea59e83bff8d3033bf33aa0823b8d45f3a61"
SHA_PAGES2 = "db139376baa6727b497b6d1a47e42c05ec59eeac969223271652d69eb91310ad"
SHA_CROP = "17926ba748952a9595f6a409a217c43919d389c4d83c2100d2d895ea5a86faf4"
SHA_CROP_P07R02 = "634448d0e2b518d4e26d301e0c6e6549a2970727df914414b4243b40a51ef9a2"
SHA_CROP_EXT = "928195d485a4c087d37bb3dcb40d627e58eb6de9723be5b41f175e0bdff8dc91"
SHA_TEXT = "4e15edc147d8e5c3111228b6552b0906cf2ccdd8f1f41fef25a9685529820334"
SHA_JIANGYU = "7bdfde86f6411b561e6f7b0e2215d570436aa6ce36ae7df74e8167616487cc4c"
SHA_EXT_PAGES = "137ca99878498b16427a136b1333265904b9a7de70926c45ef8efbbb92f0cf5a"
SHA_EXT_PNG = "ac6fe7a7bd67a1368bc3ab306dde6db02d88479f9feb52d61be70269cf5d20a2"
SHA_EXT_RGB = "4191f3972375c26063697d308e3995280a954706a604d0ebe6d70e2e8dd5b66a"
SHA_PAGE7_RGB = "5448ee9abf8a0e078285796bf9afa21c1e8c3865cb452895def94fb4de31ef55"

PRECISION_CLAIM_FIELDS = {
    "char_box", "char_boxes", "character_box", "character_boxes", "word_box",
    "word_boxes", "line_box", "line_boxes", "glyph_box", "glyph_boxes", "bbox",
    "bounding_box", "char_rect", "word_rect", "line_rect", "char_rects", "word_rects",
    "line_rects", "text_boxes", "per_char_boxes",
}

class CheckFailure(Exception):
    pass

class FixtureError(Exception):
    pass

checks = {"pass": 0, "fail": 0}
failures = []

def check(name, cond, detail=""):
    if cond:
        checks["pass"] += 1
    else:
        checks["fail"] += 1
        failures.append(f"{name}{(': ' + detail) if detail else ''}")

def check_eq(name, got, want):
    check(name, got == want, f"got {got!r}, want {want!r}")

def check_raises(name, fn, want):
    try:
        fn()
    except CheckFailure as e:
        got = str(e)
        check(name, got == want, f"got {got!r}, want {want!r}")
        return
    check(name, False, f"accepted (want {want!r})")

def check_valid(name, fn):
    try:
        fn()
    except CheckFailure as e:
        check(name, False, f"rejected {e}")
        return
    check(name, True)

def sha(b):
    return hashlib.sha256(b).hexdigest()

# ---------------------------------------------------------------------------
# Self-contained PNG decoder (8-bit RGB, non-interlaced, filters 0..4)
# ---------------------------------------------------------------------------
def png_decode(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise CheckFailure("IMAGE_DECODE_FAILED")
    pos = 8
    idat = b""
    ihdr = None
    iend = False
    while pos + 12 <= len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + ln]
        crc = struct.unpack(">I", data[pos + 8 + ln:pos + 12 + ln])[0]
        if zlib.crc32(typ + chunk) & 0xFFFFFFFF != crc:
            raise CheckFailure("IMAGE_DECODE_FAILED")
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", chunk)
        elif typ == b"IDAT":
            idat += chunk
        elif typ == b"IEND":
            iend = True
            pos += 12 + ln
            break
        elif typ[0] & 0x20:
            pass
        else:
            raise CheckFailure("IMAGE_DECODE_FAILED")
        pos += 12 + ln
    if not iend or pos != len(data) or ihdr is None or not idat:
        raise CheckFailure("IMAGE_DECODE_FAILED")
    w, h, bd, ct, comp, filt, inter = ihdr
    if (bd, ct, comp, filt, inter) != (8, 2, 0, 0, 0):
        raise CheckFailure("IMAGE_DECODE_FAILED")
    try:
        raw = zlib.decompress(idat)
    except zlib.error:
        raise CheckFailure("IMAGE_DECODE_FAILED")
    stride = w * 3
    if len(raw) != (stride + 1) * h:
        raise CheckFailure("IMAGE_DECODE_FAILED")
    out = bytearray()
    prev = bytearray(stride)
    p = 0
    for _ in range(h):
        f = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if f == 1:
            for i in range(3, stride):
                line[i] = (line[i] + line[i - 3]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                line[i] = (line[i] + (((line[i - 3] if i >= 3 else 0) + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - 3] if i >= 3 else 0
                b = prev[i]
                c = prev[i - 3] if i >= 3 else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        elif f != 0:
            raise CheckFailure("IMAGE_DECODE_FAILED")
        out += line
        prev = line
    return w, h, bytes(out)

# ---------------------------------------------------------------------------
# Raw G01 parsing (independent of the table claims)
# ---------------------------------------------------------------------------
def parse_pages(text, require_crlf=True):
    """Returns rows with byte offsets; raises CheckFailure with K1/A03 codes."""
    if not isinstance(text, (bytes, bytearray)):
        raise FixtureError("pages text must be bytes")
    n = len(text)
    if n < 22:
        raise CheckFailure("TABLE_CORRUPT")
    if require_crlf:
        for i, b in enumerate(text):
            if b == 0x0A and (i == 0 or text[i - 1] != 0x0D):
                raise CheckFailure("TABLE_CORRUPT")
            if b == 0x0D and (i + 1 >= n or text[i + 1] != 0x0A):
                raise CheckFailure("TABLE_CORRUPT")
    try:
        text.decode("utf-8")
    except UnicodeDecodeError:
        raise CheckFailure("INVALID_UTF8")
    rows = []
    pos = 0
    header_seen = False
    while pos < n:
        nl = text.find(b"\r\n", pos)
        line = text[pos:nl] if nl >= 0 else text[pos:]
        if nl < 0:
            raise CheckFailure("TABLE_CORRUPT")
        if not header_seen:
            if line != b"page\tdoc\tregion\ttext":
                raise CheckFailure("TABLE_CORRUPT")
            header_seen = True
        else:
            parts = line.split(b"\t")
            if len(parts) != 4:
                raise CheckFailure("TABLE_CORRUPT")
            try:
                page = int(parts[0].decode("ascii"))
            except Exception:
                raise CheckFailure("TABLE_CORRUPT")
            if parts[0] != str(page).encode("ascii") or page < 1:
                raise CheckFailure("TABLE_CORRUPT")
            doc = parts[1].decode("utf-8")
            region = parts[2].decode("utf-8")
            body = parts[3]
            if not body:
                raise CheckFailure("TABLE_CORRUPT")
            prefix = len(parts[0]) + 1 + len(parts[1]) + 1 + len(parts[2]) + 1
            rows.append({
                "page": page, "doc": doc, "region": region,
                "text": body.decode("utf-8"),
                "line_start": pos, "text_start": pos + prefix,
                "text_end": pos + prefix + len(body),
                "line_end": pos + len(parts[0]) + 1 + len(parts[1]) + 1 + len(parts[2]) + 1 + len(body) + 2,
            })
        pos = nl + 2
    if not header_seen or not rows or pos != n:
        raise CheckFailure("TABLE_CORRUPT")
    for i in range(len(rows) - 1):
        if rows[i]["line_end"] != rows[i + 1]["line_start"]:
            raise CheckFailure("TABLE_CORRUPT")
    if rows[-1]["line_end"] != n:
        raise CheckFailure("TABLE_CORRUPT")
    return rows

def parse_regions_tsv(data):
    rows = []
    for line in data.decode("utf-8").split("\r\n"):
        if not line or line.startswith("region\t"):
            continue
        c = line.split("\t")
        rows.append({
            "region": c[0], "page": int(c[1]), "doc": c[2],
            "line_start": int(c[3]), "line_end": int(c[4]),
            "rect": [int(c[5]), int(c[6]), int(c[7]), int(c[8])],
            "precision": c[9],
        })
    return rows

def crop_of(rgb, page_w, rect):
    x, y, w, h = rect
    out = []
    for j in range(h):
        off = ((y + j) * page_w + x) * 3
        out.append(rgb[off:off + w * 3])
    return b"".join(out)

# ---------------------------------------------------------------------------
# Table validation (docs/region-table-v1.md sections 2, 3, 9)
# ---------------------------------------------------------------------------
TOP_KEYS = {"coordinate_space", "format", "image_retention", "no_character_boxes",
            "page_images", "precision", "region_images", "regions", "repo",
            "repo_kind", "text", "text_version"}
VERSION_KEYS = {"generation", "kind", "snapshot", "unit"}
TEXT_KEYS = {"bytes", "encoding", "line_ending", "path", "sha256", "source"}
COORD_KEYS = {"color", "origin", "unit", "x_increases", "y_increases"}
REGION_KEYS = {"doc", "line_end", "line_start", "page", "precision", "rect", "region"}
PAGE_KEYS = {"bytes", "doc", "encoding", "height", "object", "page", "path", "rgb_sha256",
             "sha256", "width"}
RIMG_KEYS = {"bytes", "encoding", "path", "region", "sha256"}

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)

def check_closed(obj, allowed, what):
    if not isinstance(obj, dict):
        raise CheckFailure("REF_TYPE_INVALID")
    for k in obj:
        if k not in allowed:
            if k in PRECISION_CLAIM_FIELDS:
                raise CheckFailure("PRECISION_CLAIM_VIOLATION")
            raise CheckFailure("REF_FIELD_UNKNOWN")

def validate_table(table, text=None, text_override=None, repo_status=None):
    """Returns nothing; raises CheckFailure(code) on the first violation.
    Order mirrors region_map.c.  `text` is the logical pages.tsv bytes; when
    None, the table's text digest/length is not checked (structural only)."""
    if not isinstance(table, dict):
        raise CheckFailure("REF_TYPE_INVALID")
    if "format" not in table or not isinstance(table.get("format"), str):
        raise CheckFailure("REF_FORMAT_INVALID")
    if table["format"] != "holo.region-table.v1":
        raise CheckFailure("TABLE_FORMAT_UNKNOWN")
    check_closed(table, TOP_KEYS, "table")
    if "repo" not in table or not isinstance(table["repo"], str):
        raise CheckFailure("REF_FIELD_REQUIRED" if "repo" not in table else "REF_TYPE_INVALID")
    repo_err = classify_repo_id(table["repo"])
    if repo_err is not None:
        raise CheckFailure(repo_err)
    repo_kind = table.get("repo_kind", "local")
    if repo_kind not in ("local", "external"):
        raise CheckFailure("TABLE_CORRUPT")
    # text_version
    if "text_version" not in table or not isinstance(table["text_version"], dict):
        raise CheckFailure("REF_FIELD_REQUIRED" if "text_version" not in table else "REF_TYPE_INVALID")
    tv = table["text_version"]
    check_closed(tv, VERSION_KEYS, "text_version")
    kind = tv.get("kind")
    if kind not in ("generation", "snapshot"):
        raise CheckFailure("VERSION_KIND_FORBIDDEN")
    if "unit" not in tv or not isinstance(tv["unit"], str):
        raise CheckFailure("REF_FIELD_REQUIRED" if "unit" not in tv else "REF_TYPE_INVALID")
    if not re_match_lower_ident(tv["unit"], 64):
        raise CheckFailure("UNIT_UNKNOWN")
    if "generation" not in tv or not isinstance(tv["generation"], str):
        raise CheckFailure("REF_FIELD_REQUIRED" if "generation" not in tv else "REF_TYPE_INVALID")
    gen = tv["generation"]
    if is_mutable(gen):
        raise CheckFailure("MUTABLE_CURRENT_FORBIDDEN")
    if not re_match_generation(gen):
        raise CheckFailure("GENERATION_ID_INVALID")
    if kind == "snapshot":
        if "snapshot" not in tv:
            raise CheckFailure("REF_FIELD_REQUIRED")
        snap = tv["snapshot"]
        if not isinstance(snap, str):
            raise CheckFailure("REF_TYPE_INVALID")
        if is_mutable(snap):
            raise CheckFailure("MUTABLE_CURRENT_FORBIDDEN")
        snap_err = classify_snapshot_id(snap)
        if snap_err is not None:
            raise CheckFailure(snap_err)
    elif "snapshot" in tv:
        raise CheckFailure("TABLE_CORRUPT")
    # text decl
    if "text" not in table or not isinstance(table["text"], dict):
        raise CheckFailure("REF_FIELD_REQUIRED" if "text" not in table else "REF_TYPE_INVALID")
    td = table["text"]
    check_closed(td, TEXT_KEYS, "text")
    for req in ("source", "encoding", "line_ending", "bytes", "sha256"):
        if req not in td:
            raise CheckFailure("REF_FIELD_REQUIRED")
    if td["source"] != "pages" or td["encoding"] != "utf-8" or td["line_ending"] != "crlf":
        raise CheckFailure("TABLE_CORRUPT")
    if not is_int(td["bytes"]) or td["bytes"] <= 0:
        raise CheckFailure("TABLE_CORRUPT")
    if not re_match_hex64(td["sha256"]):
        raise CheckFailure("DIGEST_FORMAT_INVALID")
    if "path" in td and not safe_rel_path(td["path"]):
        raise CheckFailure("TABLE_CORRUPT")
    # retention
    if "image_retention" not in table or not isinstance(table["image_retention"], str):
        raise CheckFailure("REF_FIELD_REQUIRED" if "image_retention" not in table else "REF_TYPE_INVALID")
    retention = table["image_retention"]
    if retention not in ("page-preserving", "text-only", "region-only"):
        raise CheckFailure("TABLE_CORRUPT")
    # precision / no_character_boxes
    if "precision" not in table:
        raise CheckFailure("PRECISION_REQUIRED")
    prec = table["precision"]
    if not isinstance(prec, str):
        raise CheckFailure("REF_TYPE_INVALID")
    if prec not in ("block", "line", "word", "char"):
        raise CheckFailure("PRECISION_NOT_AVAILABLE")
    if prec != "block":
        raise CheckFailure("PRECISION_CLAIM_VIOLATION")
    if "no_character_boxes" not in table:
        raise CheckFailure("REF_FIELD_REQUIRED")
    if not isinstance(table["no_character_boxes"], bool):
        raise CheckFailure("REF_TYPE_INVALID")
    if table["no_character_boxes"] is not True:
        raise CheckFailure("PRECISION_CLAIM_VIOLATION")
    # coordinate_space
    if "coordinate_space" not in table:
        raise CheckFailure("REF_FIELD_REQUIRED")
    cs = table["coordinate_space"]
    if not isinstance(cs, dict):
        raise CheckFailure("REF_TYPE_INVALID")
    check_closed(cs, COORD_KEYS, "coordinate_space")
    expect = {"origin": "top-left", "x_increases": "right", "y_increases": "down",
              "unit": "pixel", "color": "RGB888"}
    for k, v in expect.items():
        if k not in cs:
            raise CheckFailure("REF_FIELD_REQUIRED")
        if not isinstance(cs[k], str):
            raise CheckFailure("REF_TYPE_INVALID")
        if cs[k] != v:
            raise CheckFailure("COORDINATE_SPACE_INVALID")
    # regions
    if "regions" not in table or not isinstance(table["regions"], list):
        raise CheckFailure("REF_FIELD_REQUIRED" if "regions" not in table else "REF_TYPE_INVALID")
    regions = []
    for r in table["regions"]:
        if not isinstance(r, dict):
            raise CheckFailure("REF_TYPE_INVALID")
        check_closed(r, REGION_KEYS, "regions[]")
        for req in ("region", "doc", "page", "line_start", "line_end", "rect", "precision"):
            if req not in r:
                if req == "precision":
                    raise CheckFailure("PRECISION_REQUIRED")
                raise CheckFailure("REF_FIELD_REQUIRED")
        if not isinstance(r["region"], str):
            raise CheckFailure("OBJECT_ID_INVALID")
        region_err = classify_object_id(r["region"])
        if region_err is not None:
            raise CheckFailure(region_err)
        if not isinstance(r["doc"], str) or not re_match_ident(r["doc"], 63):
            raise CheckFailure("TABLE_CORRUPT")
        if not is_int(r["page"]) or r["page"] <= 0:
            raise CheckFailure("TABLE_CORRUPT")
        if not is_int(r["line_start"]) or not is_int(r["line_end"]) or r["line_start"] < 0 or r["line_end"] <= r["line_start"]:
            raise CheckFailure("TABLE_CORRUPT")
        rect = r["rect"]
        if not isinstance(rect, list) or len(rect) != 4 or not all(is_int(v) for v in rect):
            raise CheckFailure("RECT_INVALID")
        if rect[0] < 0 or rect[1] < 0 or rect[2] <= 0 or rect[3] <= 0:
            raise CheckFailure("RECT_INVALID")
        if any(v > RECT_MAX for v in rect):
            raise CheckFailure("RECT_OUT_OF_BOUNDS")
        p = r["precision"]
        if not isinstance(p, str):
            raise CheckFailure("REF_TYPE_INVALID")
        if p != "block":
            if p not in ("line", "word", "char"):
                raise CheckFailure("PRECISION_NOT_AVAILABLE")
            raise CheckFailure("PRECISION_CLAIM_VIOLATION")
        regions.append(r)
    ordered = sorted(regions, key=lambda r: (r["line_start"], r["region"]))
    seen = set()
    for i, r in enumerate(ordered):
        if r["region"] in seen:
            raise CheckFailure("TABLE_CORRUPT")
        seen.add(r["region"])
        if i > 0 and ordered[i - 1]["line_end"] > r["line_start"]:
            raise CheckFailure("TABLE_CORRUPT")
    by_id = {r["region"]: r for r in regions}
    # page_images
    if "page_images" not in table or not isinstance(table["page_images"], list):
        raise CheckFailure("REF_FIELD_REQUIRED" if "page_images" not in table else "REF_TYPE_INVALID")
    pages = table["page_images"]
    if retention in ("text-only", "region-only") and pages:
        raise CheckFailure("TABLE_CORRUPT")
    page_by_num = {}
    for pi in pages:
        if not isinstance(pi, dict):
            raise CheckFailure("REF_TYPE_INVALID")
        check_closed(pi, PAGE_KEYS, "page_images[]")
        for req in ("page", "encoding", "path", "bytes", "width", "height", "sha256", "rgb_sha256"):
            if req not in pi:
                raise CheckFailure("REF_FIELD_REQUIRED")
        if not is_int(pi["page"]) or pi["page"] <= 0:
            raise CheckFailure("TABLE_CORRUPT")
        if pi["page"] in page_by_num:
            raise CheckFailure("TABLE_CORRUPT")
        if pi["encoding"] not in ("png", "raw-rgb888"):
            raise CheckFailure("TABLE_CORRUPT")
        if not isinstance(pi["path"], str) or not safe_rel_path(pi["path"]):
            raise CheckFailure("TABLE_CORRUPT")
        if not is_int(pi["bytes"]) or pi["bytes"] <= 0:
            raise CheckFailure("TABLE_CORRUPT")
        if (not is_int(pi["width"]) or not is_int(pi["height"]) or pi["width"] <= 0
                or pi["height"] <= 0 or pi["width"] > 1048576 or pi["height"] > 1048576):
            raise CheckFailure("TABLE_CORRUPT")
        if not re_match_hex64(pi["sha256"]) or not re_match_hex64(pi["rgb_sha256"]):
            raise CheckFailure("DIGEST_FORMAT_INVALID")
        if "doc" in pi and (not isinstance(pi["doc"], str) or not re_match_ident(pi["doc"], 63)):
            raise CheckFailure("TABLE_CORRUPT")
        if "object" in pi:
            if not isinstance(pi["object"], str):
                raise CheckFailure("OBJECT_ID_INVALID")
            obj_err = classify_object_id(pi["object"])
            if obj_err is not None:
                raise CheckFailure(obj_err)
        if pi["encoding"] == "raw-rgb888":
            if pi["bytes"] != pi["width"] * pi["height"] * 3 or pi["sha256"] != pi["rgb_sha256"]:
                raise CheckFailure("TABLE_CORRUPT")
        page_by_num[pi["page"]] = pi
    # region_images
    if "region_images" not in table or not isinstance(table["region_images"], list):
        raise CheckFailure("REF_FIELD_REQUIRED" if "region_images" not in table else "REF_TYPE_INVALID")
    rims = table["region_images"]
    if retention == "text-only" and rims:
        raise CheckFailure("TABLE_CORRUPT")
    rim_by_region = {}
    for ri in rims:
        if not isinstance(ri, dict):
            raise CheckFailure("REF_TYPE_INVALID")
        check_closed(ri, RIMG_KEYS, "region_images[]")
        for req in ("region", "path", "bytes", "sha256"):
            if req not in ri:
                raise CheckFailure("REF_FIELD_REQUIRED")
        if ri.get("encoding", "raw-rgb888") != "raw-rgb888":
            raise CheckFailure("TABLE_CORRUPT")
        if not isinstance(ri["path"], str) or not safe_rel_path(ri["path"]):
            raise CheckFailure("TABLE_CORRUPT")
        if not re_match_hex64(ri["sha256"]):
            raise CheckFailure("DIGEST_FORMAT_INVALID")
        if not is_int(ri["bytes"]) or ri["bytes"] <= 0:
            raise CheckFailure("TABLE_CORRUPT")
        if isinstance(ri["region"], str):
            ri_reg_err = classify_object_id(ri["region"])
            if ri_reg_err is not None and ri_reg_err != "OBJECT_ID_INVALID":
                raise CheckFailure(ri_reg_err)
        if ri["region"] not in by_id:
            raise CheckFailure("TABLE_CORRUPT")
        if ri["region"] in rim_by_region:
            raise CheckFailure("TABLE_CORRUPT")
        r = by_id[ri["region"]]
        pixels = r["rect"][2] * r["rect"][3] * 3
        if pixels > LLONG_MAX or ri["bytes"] != pixels:
            raise CheckFailure("TABLE_CORRUPT")
        rim_by_region[ri["region"]] = ri
    # text bytes and rows
    rows = None
    if text is not None:
        if len(text) != td["bytes"]:
            raise CheckFailure("DIGEST_MISMATCH")
        if sha(text) != td["sha256"]:
            raise CheckFailure("DIGEST_MISMATCH")
        rows = parse_pages(text)
    elif text_override is not None:
        raise FixtureError("internal")
    if rows is not None:
        # page -> doc
        page_doc = {}
        for row in rows:
            if row["page"] in page_doc and page_doc[row["page"]] != row["doc"]:
                raise CheckFailure("TABLE_CORRUPT")
            page_doc[row["page"]] = row["doc"]
        for page, pi in page_by_num.items():
            if page not in page_doc:
                raise CheckFailure("TABLE_CORRUPT")
            if "doc" in pi and pi["doc"] != page_doc[page]:
                raise CheckFailure("TABLE_CORRUPT")
        row_by_start = {row["line_start"]: i for i, row in enumerate(rows)}
        row_by_end = {row["line_end"]: i for i, row in enumerate(rows)}
        for r in regions:
            if r["line_start"] not in row_by_start or r["line_end"] not in row_by_end:
                raise CheckFailure("TABLE_CORRUPT")
            first = row_by_start[r["line_start"]]
            last = row_by_end[r["line_end"]]
            if first > last:
                raise CheckFailure("TABLE_CORRUPT")
            for k in range(first, last + 1):
                row = rows[k]
                if (row["page"] != r["page"] or row["doc"] != r["doc"] or
                        row["region"] != r["region"]):
                    raise CheckFailure("TABLE_CORRUPT")
            if r["page"] in page_by_num:
                pi = page_by_num[r["page"]]
                if r["rect"][0] + r["rect"][2] > pi["width"] or r["rect"][1] + r["rect"][3] > pi["height"]:
                    raise CheckFailure("RECT_OUT_OF_BOUNDS")
                if "doc" in pi and pi["doc"] != r["doc"]:
                    raise CheckFailure("TABLE_CORRUPT")
    return {
        "repo": table["repo"], "repo_kind": repo_kind, "unit": tv["unit"],
        "generation": gen, "snapshot": tv.get("snapshot"), "retention": retention,
        "rows": rows, "regions": regions, "by_id": by_id, "pages": page_by_num,
        "region_images": rim_by_region, "text": td, "text_bytes": text,
    }

def re_match_ident(s, maxlen):
    if not isinstance(s, str) or not (1 <= len(s.encode()) <= maxlen):
        return False
    if not (s[0].isascii() and (s[0].isalnum())):
        return False
    return all(c.isascii() and (c.isalnum() or c in "._-") for c in s)

def re_match_lower_ident(s, maxlen):
    if not isinstance(s, str) or not (1 <= len(s.encode()) <= maxlen):
        return False
    if not (s[0].isascii() and (s[0].islower() or s[0].isdigit())):
        return False
    return all(c.isascii() and (c.islower() or c.isdigit() or c in "._-") for c in s)

def re_match_generation(s):
    return (isinstance(s, str) and 8 <= len(s.encode()) <= 127 and s.startswith("gen-")
            and s[4:].isdigit())

def is_mutable(s):
    if not isinstance(s, str):
        return False
    return s == "*" or s.lower() in ("current", "fallback", "latest")

def re_match_hex64(s):
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)

def safe_rel_path(p):
    if not isinstance(p, str) or not p or len(p) > 511:
        return False
    if p[0] in "/\\" or ":" in p:
        return False
    for seg in p.replace("\\", "/").split("/"):
        if seg in ("", ".", ".."):
            return False
    return True

# ---------------------------------------------------------------------------
# Identity guards (K1 section 2.2(4); same classification/order as A01/A02
# and region_map.c) and numeric bounds
# ---------------------------------------------------------------------------
RECT_MAX = 2147483647              # 2^31 - 1; shared by schema and reader
LLONG_MAX = (1 << 63) - 1

def is_url_text(s):
    if not isinstance(s, str) or len(s) < 4 or not (s[0].isascii() and s[0].isalpha()):
        return False
    for i in range(1, len(s)):
        c = s[i]
        if c == ":":
            return i + 2 < len(s) and s[i + 1] == "/" and s[i + 2] == "/"
        if not (c.isascii() and (c.isalnum() or c in "+.-")):
            return False
    return False

def is_volume_text(s):
    return isinstance(s, str) and (".chunk" in s or ".part-" in s or s.endswith(".holoset"))

def is_part_text(s):
    if not isinstance(s, str) or len(s) < 6 or not s.startswith("part-"):
        return False
    return all("0" <= c <= "9" for c in s[5:])

def is_cursor_text(s):
    if not isinstance(s, str) or len(s) < 6 or s[:6].lower() != "cursor":
        return False
    if len(s) == 6:
        return True
    i = 6
    if s[6] in "-_":
        i = 7
        if len(s) == i:
            return False
    return all("0" <= c <= "9" for c in s[i:])

def is_cursor_prefix(s):
    return isinstance(s, str) and len(s) >= 6 and s[:6].lower() == "cursor"

def has_path_text(s, repo_mode=False):
    if not isinstance(s, str):
        return False
    if any(c in "\\/:" for c in s):
        return True
    if s.startswith(".."):
        return True
    if repo_mode and s.startswith("."):
        return True
    return False

def classify_repo_id(s):
    """Returns None when valid, else the region error code (A02 order)."""
    if is_url_text(s):
        return "URL_NOT_IDENTITY"
    if is_volume_text(s):
        return "VOLUME_NOT_IDENTITY"
    if has_path_text(s, repo_mode=True):
        return "PATH_NOT_IDENTITY"
    if not re_match_lower_ident(s, 64):
        return "REPO_ID_INVALID"
    return None

def classify_object_id(s):
    """None or the identity/object code (A02 classify_object order)."""
    if is_url_text(s):
        return "URL_NOT_IDENTITY"
    if is_volume_text(s):
        return "VOLUME_NOT_IDENTITY"
    if is_part_text(s):
        return "PART_NOT_IDENTITY"
    if is_cursor_text(s):
        return "CURSOR_NOT_IDENTITY"
    if has_path_text(s, repo_mode=False):
        return "PATH_NOT_IDENTITY"
    if not re_match_ident(s, 128):
        return "OBJECT_ID_INVALID"
    return None

def classify_snapshot_id(s):
    """None or the identity/snapshot code (A02 classify_snapshot_id order)."""
    if is_mutable(s):
        return "MUTABLE_CURRENT_FORBIDDEN"
    if is_url_text(s):
        return "URL_NOT_IDENTITY"
    if has_path_text(s, repo_mode=False):
        return "PATH_NOT_IDENTITY"
    if is_cursor_prefix(s):
        return "CURSOR_NOT_IDENTITY"
    if not re_match_ident(s, 128):
        return "SNAPSHOT_ID_INVALID"
    return None

# ---------------------------------------------------------------------------
# Reference locate (docs/region-table-v1.md sections 3, 6)
# ---------------------------------------------------------------------------
def locate(meta, query, sources):
    """Returns a dict: error (None or code), reason, outcome, region, rect,
    matching fields and crop digest.  `sources` carries the image facts."""
    text = meta["text_bytes"]
    rows = meta["rows"]
    regions = meta["regions"]
    repo_kind = meta["repo_kind"]
    retention = meta["retention"]
    repo_status = sources.get("repo_status")
    if repo_status is None:
        repo_status = "offline" if repo_kind == "external" else "mounted"
    def fail(code, reason, outcome):
        return {"error": code, "reason": reason, "outcome": outcome,
                "has_region": False, "crop_sha": None, "crop_bytes": None,
                "page_status": None, "region_image_source": None}
    # 1. parameter/version syntax
    q_unit = query.get("unit", meta["unit"])
    q_gen = query.get("generation", meta["generation"])
    q_snap = query.get("snapshot")
    if not re_match_lower_ident(q_unit, 64):
        return fail("UNIT_UNKNOWN", "unit_unknown", "rejected")
    if is_mutable(q_gen):
        return fail("MUTABLE_CURRENT_FORBIDDEN", "mutable_current_forbidden", "rejected")
    if not re_match_generation(q_gen):
        return fail("GENERATION_ID_INVALID", "generation_id_invalid", "rejected")
    if q_snap is not None:
        snap_err = classify_snapshot_id(q_snap)
        if snap_err is not None:
            reasons = {"MUTABLE_CURRENT_FORBIDDEN": "mutable_current_forbidden",
                       "CURSOR_NOT_IDENTITY": "cursor_not_identity",
                       "PATH_NOT_IDENTITY": "path_not_identity",
                       "URL_NOT_IDENTITY": "url_not_identity",
                       "SNAPSHOT_ID_INVALID": "snapshot_id_invalid"}
            return fail(snap_err, reasons.get(snap_err, ""), "rejected")
    # 2. precision
    wanted_prec = query.get("precision", "block")
    if wanted_prec not in ("block", "line", "word", "char"):
        return fail("PRECISION_NOT_AVAILABLE", "precision_not_available", "rejected")
    if wanted_prec != "block":
        return fail("PRECISION_NOT_AVAILABLE", "precision_not_available", "rejected")
    # 3. repo availability
    if repo_status == "offline":
        if repo_kind == "external":
            return fail("EXTERNAL_REPO_OFFLINE", "external_repo_offline", "unavailable")
        return fail("REPO_NOT_MOUNTED", "repo_not_mounted", "unavailable")
    if repo_status == "unmounted":
        return fail("REPO_NOT_MOUNTED", "repo_not_mounted", "unavailable")
    # 4. version pin
    if q_unit != meta["unit"] or q_gen != meta["generation"]:
        return fail("VERSION_NOT_FOUND", "version_not_found", "rejected")
    if meta["snapshot"] is not None:
        if q_snap != meta["snapshot"]:
            return fail("VERSION_NOT_FOUND", "version_not_found", "rejected")
    elif q_snap is not None:
        return fail("VERSION_NOT_FOUND", "version_not_found", "rejected")
    # 5. text sha pin
    if query.get("text_sha256") is not None:
        pin = query["text_sha256"]
        if not re_match_hex64(pin):
            return fail("DIGEST_FORMAT_INVALID", "digest_format_invalid", "rejected")
        if pin != meta["text"]["sha256"]:
            return fail("DIGEST_MISMATCH", "digest_mismatch", "rejected")
    # 6. hit shape
    page = query["page"]
    line = query["line_offset"]
    moff = query["match_offset"]
    mlen = query["match_len"]
    if page <= 0 or line < 0 or moff < 0 or mlen <= 0 or line > moff:
        return fail("BYTE_RANGE_INVALID", "byte_range_invalid", "rejected")
    if moff > len(text) or mlen > len(text) - moff:
        return fail("BYTE_RANGE_OUT_OF_BOUNDS", "byte_range_out_of_bounds", "rejected")
    # 7. page known
    if not any(r["page"] == page for r in rows):
        return fail("PAGE_UNKNOWN", "page_unknown", "rejected")
    # 8. row head
    hit = next((r for r in rows if r["line_start"] == line), None)
    if hit is None:
        return fail("HIT_MISMATCH", "offset_mismatch", "rejected")
    base = {"has_hit": True, "page": page, "line_offset": line, "match_offset": moff,
            "match_len": mlen, "row_start": hit["line_start"], "row_end": hit["line_end"],
            "text_start": hit["text_start"], "text_end": hit["text_end"], "doc": hit["doc"]}
    # 9. page match
    if hit["page"] != page:
        d = dict(base); d.update(fail("HIT_MISMATCH", "page_mismatch", "rejected")); return d
    # 10. text column
    if moff < hit["text_start"] or moff + mlen > hit["text_end"]:
        d = dict(base); d.update(fail("HIT_MISMATCH", "offset_mismatch", "rejected")); return d
    # 11. UTF-8 boundaries
    def boundary(off):
        return off == 0 or off == len(text) or (text[off] & 0xC0) != 0x80
    if not boundary(moff) or not boundary(moff + mlen):
        d = dict(base); d.update(fail("BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "byte_range_not_on_char_boundary", "rejected")); return d
    # 12. needle pin
    needle = query.get("needle")
    if needle is not None:
        nb = needle.encode("utf-8")
        if len(nb) != mlen or text[moff:moff + mlen] != nb:
            d = dict(base); d.update(fail("HIT_MISMATCH", "search_mismatch", "rejected")); return d
    # 13. unique region
    cand = [r for r in regions
            if r["line_start"] <= line and r["line_start"] <= moff and moff + mlen <= r["line_end"]]
    if len(cand) == 0:
        d = dict(base); d.update(fail("UNKNOWN_REGION", "unknown_region", "rejected")); return d
    if len(cand) > 1:
        d = dict(base); d.update(fail("UNKNOWN_REGION", "ambiguous_region", "rejected")); return d
    region = cand[0]
    if region["page"] != hit["page"] or region["doc"] != hit["doc"] or region["region"] != hit["region"]:
        d = dict(base); d.update(fail("TABLE_CORRUPT", "table_text_inconsistent", "rejected")); return d
    if query.get("region") is not None and query["region"] != region["region"]:
        d = dict(base); d.update(fail("REGION_MISMATCH", "region_mismatch", "rejected")); return d
    # region text
    row_by_start = {r["line_start"]: i for i, r in enumerate(rows)}
    row_by_end = {r["line_end"]: i for i, r in enumerate(rows)}
    first = row_by_start[region["line_start"]]
    last = row_by_end[region["line_end"]]
    region_text = "\n".join(rows[k]["text"] for k in range(first, last + 1)).encode("utf-8")
    d = dict(base)
    d.update({
        "error": None, "reason": "", "outcome": "ok", "has_region": True,
        "region": region["region"], "rect": region["rect"],
        "line_start": region["line_start"], "line_end": region["line_end"],
        "text_col_start": rows[first]["text_start"], "text_col_end": rows[last]["text_end"],
        "region_text_sha256": sha(region_text), "region_text_bytes": len(region_text),
    })
    want = query.get("want", "mapping")
    if want == "mapping":
        return d
    # Crops available?  The retention variant decides which image bytes exist;
    # a caller cannot inject page images into a text-only/region-only table.
    if retention == "text-only":
        page_rgb_map, stored_map = {}, {}
    elif retention == "region-only":
        page_rgb_map, stored_map = {}, sources.get("stored", {})
    else:
        page_rgb_map = sources.get("page_rgb", {})
        stored_map = sources.get("stored", {})
    page_rgb = page_rgb_map.get(page)
    stored = stored_map.get(region["region"])
    crop = None
    if page_rgb is not None:
        crop = crop_of(page_rgb, sources["page_w"][page], region["rect"])
        if stored is not None and (len(stored) != len(crop) or stored != crop):
            d.update(fail("REGION_IMAGE_MISMATCH", "region_image_mismatch", "rejected"))
            d.update({"has_region": True, "region": region["region"], "rect": region["rect"]})
            return d
    elif stored is not None:
        crop = stored
        if len(crop) != region["rect"][2] * region["rect"][3] * 3:
            d.update(fail("REGION_IMAGE_MISMATCH", "region_image_mismatch", "rejected"))
            return d
    if want == "region-image":
        if crop is not None:
            d["crop_sha"] = sha(crop)
            d["crop_bytes"] = len(crop)
            d["region_image_source"] = "stored-region-image" if (stored is not None and page_rgb is None) else "page-crop"
            if page_rgb is not None:
                d["page_status"] = "available"
            else:
                d["page_status"] = ("missing_page_image" if retention == "page-preserving" else
                                    "page_image_not_retained" if retention == "region-only" else
                                    "text_only_variant")
            return d
        # no crop
        if retention == "text-only":
            d.update(fail("IMAGE_TEXT_ONLY_VARIANT", "text_only_variant", "unavailable"))
            d["page_status"] = "text_only_variant"
        elif retention == "region-only":
            d.update(fail("REGION_IMAGE_MISSING", "missing_region_image", "unavailable"))
            d["page_status"] = "page_image_not_retained"
        else:
            d.update(fail("IMAGE_MISSING_PAGE_IMAGE", "missing_page_image", "unavailable"))
            d["page_status"] = "missing_page_image"
        d.update({"has_region": True, "region": region["region"], "rect": region["rect"]})
        return d
    # want == page-image
    if page_rgb is not None:
        d["page_status"] = "available"
        d["page_rgb_sha256"] = sha(page_rgb)
        d["crop_sha"] = sha(crop)
        return d
    if retention == "text-only":
        code, reason = "IMAGE_TEXT_ONLY_VARIANT", "text_only_variant"
    elif retention == "region-only":
        code, reason = "PAGE_IMAGE_NOT_RETAINED", "page_image_not_retained"
    else:
        code, reason = "IMAGE_MISSING_PAGE_IMAGE", "missing_page_image"
    d.update(fail(code, reason, "unavailable"))
    d["page_status"] = reason
    d.update({"has_region": True, "region": region["region"], "rect": region["rect"]})
    return d

# ---------------------------------------------------------------------------
# Fixture verification
# ---------------------------------------------------------------------------
def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

def main(argv):
    quiet = "--quiet" in argv
    fixture_path = DEFAULT_FIXTURE
    if "--fixture" in argv:
        fixture_path = Path(argv[argv.index("--fixture") + 1])
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        g01 = fixture["g01"]
        exp = g01["expected"]
        tables = fixture["tables"]
        pages3 = base64.b64decode(g01["pages"]["base64"])
        pages2 = base64.b64decode(g01["pages_gen2"]["base64"])
        regions_tsv = base64.b64decode(g01["regions_tsv"]["base64"])
        ext_pages = base64.b64decode(exp["ext"]["pages"]["base64"])
        ext_png = base64.b64decode(exp["ext"]["page_image"]["base64"])
    except Exception as e:
        print(f"FIXTURE ERROR: {e}")
        return 2

    # ---- raw G01 recomputation ----
    check_eq("g01 pages bytes/sha", (len(pages3), sha(pages3)), (771, SHA_PAGES3))
    check_eq("g01 pages gen-0002 sha", sha(pages2), SHA_PAGES2)
    check_eq("g01 regions.tsv sha", sha(regions_tsv),
             "8239474842aca3dc1f8ab01cfffeabae93632a0acedfc5b7499d14da4f10c50b")
    rows = parse_pages(pages3)
    check_eq("g01 rows count", len(rows), 16)
    for got, want in zip(rows, exp["rows"]):
        check_eq(f"row {want['region']} offsets", 
                 (got["page"], got["doc"], got["region"], got["line_start"], got["line_end"],
                  got["text_start"], got["text_end"]),
                 (want["page"], want["doc"], want["region"], want["line_start"],
                  want["line_end"], want["text_start"], want["text_end"]))
        check_eq(f"row {want['region']} text", got["text"], want["text"])
    check_eq("page 7 first row at 520", rows[11]["line_start"], 520)
    check_eq("page 7 line span [520,575)", (rows[11]["line_start"], rows[11]["line_end"]), (520, 575))
    check_eq("page 7 text col [534,573)", (rows[11]["text_start"], rows[11]["text_end"]), (534, 573))
    check_eq("疆域 bytes at [561,567)", pages3[561:567], "疆域".encode("utf-8"))
    check_eq("page 3 line 240/281", (rows[5]["line_start"], rows[5]["text_start"] + 27), (240, 281))
    check_eq("page 4 line 341/355", (rows[7]["line_start"], rows[7]["text_start"]), (341, 355))
    check_eq("page 4 line 295/309", (rows[6]["line_start"], rows[6]["text_start"]), (295, 309))

    rtsv = parse_regions_tsv(regions_tsv)
    check_eq("regions.tsv rows", len(rtsv), 16)
    check_eq("page_preserving regions == regions.tsv", tables["page_preserving"]["regions"], rtsv)

    # page images / crops from raw PNGs
    page_rgb = {}
    page_w = {}
    page_files = {}
    for pg_s, png_info in g01["page_pngs"].items():
        pg = int(pg_s)
        raw = base64.b64decode(png_info["base64"])
        check_eq(f"page {pg} PNG bytes/sha", (len(raw), sha(raw)),
                 (png_info["bytes"], png_info["sha256"]))
        w, h, rgb = png_decode(raw)
        check_eq(f"page {pg} dims/rgb sha", (w, h, sha(rgb)),
                 (png_info["width"], png_info["height"], png_info["rgb_sha256"]))
        page_rgb[pg] = rgb
        page_w[pg] = w
        page_files[pg] = raw
    crops = {}
    for r in rtsv:
        if r["page"] in page_rgb:
            c = crop_of(page_rgb[r["page"]], page_w[r["page"]], r["rect"])
            crops[r["region"]] = c
            check_eq(f"crop {r['region']} sha/bytes", (sha(c), len(c)),
                     (exp["crops"][r["region"]]["sha"], exp["crops"][r["region"]]["bytes"]))
            check_eq(f"crop {r['region']} matches fixture claim",
                     (sha(c), len(c)), (exp["crops"][r["region"]]["sha"], exp["crops"][r["region"]]["bytes"]))
    check_eq("p07r01 crop sha", sha(crops["p07r01"]), SHA_CROP)
    check_eq("p03r02 crop == p07r01 crop", crops["p03r02"], crops["p07r01"])
    check_eq("p07r02 crop sha", sha(crops["p07r02"]), SHA_CROP_P07R02)
    check("p07r01 page image is page 7", crops["p07r01"] == crop_of(page_rgb[7], 600, [120, 100, 97, 289]))

    # external assets
    check_eq("ext pages bytes/sha", (len(ext_pages), sha(ext_pages)), (65, SHA_EXT_PAGES))
    ew, eh, ergb = png_decode(ext_png)
    check_eq("ext png dims/rgb", (ew, eh, sha(ergb)), (400, 320, SHA_EXT_RGB))
    check_eq("ext png file sha", sha(ext_png), SHA_EXT_PNG)
    ext_crop = crop_of(ergb, ew, [80, 120, 200, 120])
    check_eq("ext crop sha", sha(ext_crop), SHA_CROP_EXT)

    # ---- validate every fixture table against raw text ----
    meta = {}
    for name, t in tables.items():
        text = ext_pages if name == "external" else pages3
        try:
            meta[name] = validate_table(t, text=text)
            check(f"table {name}: valid", True)
        except CheckFailure as e:
            check(f"table {name}: valid", False, f"rejected {e}")
            meta[name] = None
    if any(m is None for m in meta.values()):
        report(quiet)
        return 1
    check_eq("retentions", (meta["page_preserving"]["retention"],
                            meta["text_only"]["retention"],
                            meta["region_only"]["retention"]),
             ("page-preserving", "text-only", "region-only"))
    check_eq("snapshot table snapshot", meta["snapshot_kind"]["snapshot"], "snap-0003")
    check_eq("external repo kind", meta["external"]["repo_kind"], "external")
    # canonical form: fixture tables must equal the canonical rebuild of the raw G01 truth
    for name in ("page_preserving", "text_only", "region_only", "snapshot_kind"):
        rebuilt = build_expected_table(name, pages3, rtsv, g01, crops, page_rgb)
        check(f"canonical {name}: table == rebuilt from raw G01", tables[name] == rebuilt,
              "fixture table drifts from raw G01")
        check(f"canonical {name}: canonical bytes stable",
              canonical(tables[name]) == canonical(json.loads(canonical(tables[name]).decode("utf-8"))))
    # external rebuild
    ext_expected = build_expected_ext_table(ext_pages, ext_png, ew, eh, ergb)
    check("canonical external: table == rebuilt", tables["external"] == ext_expected)

    # ---- fixture metadata claims (asserted against raw-recomputed values) ----
    check_eq("expected pages_bytes", exp.get("pages_bytes"), len(pages3))
    check_eq("expected pages_sha256", exp.get("pages_sha256"), sha(pages3))
    check_eq("expected pages_gen2_sha256", exp.get("pages_gen2_sha256"), sha(pages2))
    check_eq("expected regions_tsv_sha256", exp.get("regions_tsv_sha256"),
             sha(regions_tsv))
    check_eq("expected region_count", exp.get("region_count"), len(rtsv))
    check_eq("expected region_count vs row count", len(rtsv), len(rows))
    check_eq("expected content_version", exp.get("content_version"),
             f"{meta['page_preserving']['unit']}@{meta['page_preserving']['generation']}")
    check_eq("expected content_version vs g01", exp.get("content_version"),
             f"{g01.get('unit')}@{g01.get('generation')}")

    # ---- prepare sources for mapping cases ----
    base_sources = {
        "page_rgb": {pg: page_rgb[pg] for pg in page_rgb},
        "page_w": {pg: page_w[pg] for pg in page_w},
        "stored": {r: crops[r] for r in crops},
        "repo_status": "mounted",
    }
    ext_sources = {"page_rgb": {1: ergb}, "page_w": {1: ew}, "stored": {}, "repo_status": "mounted"}
    # page 4 with a retained crop: synthetic bytes as in the C test
    synth4 = bytes(((i * 7 + 3) & 0xFF) for i in range(360 * 96 * 3))
    t4 = json.loads(json.dumps(tables["page_preserving"]))
    t4["region_images"] = [{"bytes": len(synth4), "encoding": "raw-rgb888",
                            "path": "payload/region-images/p04r02.rgb", "region": "p04r02",
                            "sha256": sha(synth4)}]
    meta["page4_stored"] = validate_table(t4, text=pages3)
    src4 = {"page_rgb": {pg: page_rgb[pg] for pg in page_rgb if pg != 4},
            "page_w": {pg: page_w[pg] for pg in page_w if pg != 4},
            "stored": {"p04r02": synth4}, "repo_status": "mounted"}
    # empty / subset tables
    t_empty = json.loads(json.dumps(tables["text_only"]))
    t_empty["regions"] = []
    meta["empty"] = validate_table(t_empty, text=pages3)
    t_sub = json.loads(json.dumps(tables["page_preserving"]))
    t_sub["regions"] = [r for r in t_sub["regions"] if r["region"] == "p07r01"]
    meta["subset"] = validate_table(t_sub, text=pages3)

    # ---- positive hit cases derived from the fixture claim, recomputed from raw ----
    hit_specs = [
        ("page7_520_561", "page_preserving", base_sources),
        ("page3_240_281", "page_preserving", base_sources),
        ("page4_341_355", "page_preserving", base_sources),
        ("page4_295_309", "page_preserving", base_sources),
        ("page7_575_589", "page_preserving", base_sources),
    ]
    for key, tname, src in hit_specs:
        claim = exp["hits"].get(key)
        if not isinstance(claim, dict):
            check(f"hit {key}: claim present", False, "missing hit claim in fixture")
            continue
        g = claim.get
        # derive facts from raw regions.tsv + rows, not from the claim
        row = next((r for r in rows if r["line_start"] == g("line_offset")), None)
        if row is None:
            check(f"hit {key}: raw row for claim", False,
                  f"no raw row at line_offset {g('line_offset')!r}")
            continue
        reg = next(r for r in rtsv if r["region"] == row["region"])
        check_eq(f"hit {key}: region from raw", reg["region"], g("region"))
        check_eq(f"hit {key}: rect from raw", reg["rect"], g("rect"))
        check_eq(f"hit {key}: line span from raw",
                 [reg["line_start"], reg["line_end"]], g("line_span"))
        check_eq(f"hit {key}: text col from raw",
                 [row["text_start"], row["text_end"]], g("text_col"))
        needle = g("needle")
        check_eq(f"hit {key}: needle bytes",
                 pages3[g("match_offset"):g("match_offset") + g("match_len")] if isinstance(
                     g("match_offset"), int) and isinstance(g("match_len"), int) else None,
                 needle.encode("utf-8") if isinstance(needle, str) else None)
        # mapping without image
        q = {"unit": meta[tname]["unit"], "generation": meta[tname]["generation"],
             "page": g("page"), "line_offset": g("line_offset"),
             "match_offset": g("match_offset"), "match_len": g("match_len"),
             "needle": needle, "want": "mapping"}
        r = locate(meta[tname], q, src)
        check_eq(f"hit {key}: mapping ok", r["error"], None)
        check_eq(f"hit {key}: mapped region", r.get("region"), g("region"))
        check_eq(f"hit {key}: mapped rect", r.get("rect"), g("rect"))
        # region text derived from raw rows (never from the claim)
        row_by_start = {x["line_start"]: i for i, x in enumerate(rows)}
        row_by_end = {x["line_end"]: i for i, x in enumerate(rows)}
        first = row_by_start[reg["line_start"]]
        last = row_by_end[reg["line_end"]]
        region_text = "\n".join(rows[k]["text"] for k in range(first, last + 1)).encode("utf-8")
        check_eq(f"hit {key}: region text sha", r.get("region_text_sha256"), sha(region_text))
        check_eq(f"hit {key}: region text sha matches claim", sha(region_text), g("text_sha256"))
        check_eq(f"hit {key}: region text bytes", r.get("region_text_bytes"), len(region_text))
        # region-image
        q["want"] = "region-image"
        r = locate(meta[tname], q, src)
        if g("crop_rgb_sha256") is None:
            check_eq(f"hit {key}: region image error", r["error"], "IMAGE_MISSING_PAGE_IMAGE")
            check_eq(f"hit {key}: region image outcome", r["outcome"], "unavailable")
            check_eq(f"hit {key}: reason", r["reason"], "missing_page_image")
            check_eq(f"hit {key}: mapping still present", r["has_region"], True)
        else:
            check_eq(f"hit {key}: region image ok", r["error"], None)
            check_eq(f"hit {key}: crop sha", r.get("crop_sha"), g("crop_rgb_sha256"))
            check_eq(f"hit {key}: crop bytes", r.get("crop_bytes"), g("crop_bytes"))
        # page-image
        q["want"] = "page-image"
        r = locate(meta[tname], q, src)
        if g("crop_rgb_sha256") is None:
            check_eq(f"hit {key}: page image error", r["error"], "IMAGE_MISSING_PAGE_IMAGE")
        else:
            check_eq(f"hit {key}: page image ok", r["error"], None)
            check_eq(f"hit {key}: page image crop sha", r.get("crop_sha"),
                     g("crop_rgb_sha256"))

    # ---- states ----
    q7 = {"page": 7, "line_offset": 520, "match_offset": 561, "match_len": 6, "needle": "疆域"}
    r = locate(meta["text_only"], dict(q7, want="region-image"), base_sources)
    check_eq("text-only: region image", (r["error"], r["reason"], r["outcome"]),
             ("IMAGE_TEXT_ONLY_VARIANT", "text_only_variant", "unavailable"))
    check_eq("text-only: mapping still reported", r["region"], "p07r01")
    r = locate(meta["text_only"], dict(q7, want="page-image"), base_sources)
    check_eq("text-only: page image", r["error"], "IMAGE_TEXT_ONLY_VARIANT")
    r = locate(meta["text_only"], dict(q7, want="mapping"), base_sources)
    check_eq("text-only: mapping ok", r["error"], None)
    # region-only: sources have no page rgb, only retained crops
    ro_src = {"page_rgb": {}, "page_w": {}, "stored": {r["region"]: crops[r["region"]]
                                                       for r in rtsv if r["region"] in crops},
              "repo_status": "mounted"}
    r = locate(meta["region_only"], dict(q7, want="region-image"), ro_src)
    check_eq("region-only: region image ok", (r["error"], r["region_image_source"]),
             (None, "stored-region-image"))
    check_eq("region-only: crop sha", r["crop_sha"], SHA_CROP)
    check_eq("region-only: page status", r["page_status"], "page_image_not_retained")
    r = locate(meta["region_only"], dict(q7, want="page-image"), ro_src)
    check_eq("region-only: page image", (r["error"], r["reason"], r["outcome"]),
             ("PAGE_IMAGE_NOT_RETAINED", "page_image_not_retained", "unavailable"))
    q4 = {"page": 4, "line_offset": 341, "match_offset": 355, "match_len": 6, "needle": "堤堰",
          "want": "region-image"}
    r = locate(meta["region_only"], q4, ro_src)
    check_eq("region-only: p04r02 missing crop", (r["error"], r["reason"], r["outcome"]),
             ("REGION_IMAGE_MISSING", "missing_region_image", "unavailable"))
    check_eq("region-only: p04r02 page status", r["page_status"], "page_image_not_retained")
    # page-preserving + retained p04r02 crop: page image still missing
    r = locate(meta["page4_stored"], q4, src4)
    check_eq("p04 stored: region image ok", r["error"], None)
    check_eq("p04 stored: crop sha", r["crop_sha"], sha(synth4))
    check_eq("p04 stored: page status", r["page_status"], "missing_page_image")
    # external offline / online
    qe = {"unit": "unit-ext", "generation": "gen-0001", "page": 1, "line_offset": 22,
          "match_offset": 51, "match_len": 12, "needle": "海防图说", "want": "region-image"}
    r = locate(meta["external"], qe, {"page_rgb": {1: ergb}, "page_w": {1: ew}, "stored": {}})
    check_eq("external: default offline", (r["error"], r["reason"], r["outcome"]),
             ("EXTERNAL_REPO_OFFLINE", "external_repo_offline", "unavailable"))
    r = locate(meta["external"], qe, ext_sources)
    check_eq("external: online ok", r["error"], None)
    check_eq("external: region/rect", (r["region"], r["rect"]), ("e01r01", [80, 120, 200, 120]))
    check_eq("external: crop sha", r["crop_sha"], SHA_CROP_EXT)

    # ---- expected.states values (asserted against observed reference results) ----
    st = exp.get("states") if isinstance(exp.get("states"), dict) else {}
    pp_st = st.get("page-preserving") if isinstance(st.get("page-preserving"), dict) else {}
    r = locate(meta["page_preserving"], dict(q7, want="region-image"), base_sources)
    check_eq("state page-preserving page7", r.get("page_status"), pp_st.get("page7"))
    q3 = {"page": 3, "line_offset": 240, "match_offset": 281, "match_len": 6,
          "needle": "疆域", "want": "region-image"}
    r = locate(meta["page_preserving"], q3, base_sources)
    check_eq("state page-preserving page3", r.get("page_status"), pp_st.get("page3"))
    r = locate(meta["page_preserving"], q4, base_sources)
    check_eq("state page-preserving page4", r.get("page_status"), pp_st.get("page4"))
    to_st = st.get("text-only") if isinstance(st.get("text-only"), dict) else {}
    r = locate(meta["text_only"], dict(q7, want="region-image"), base_sources)
    check_eq("state text-only page7", r.get("page_status"), to_st.get("page7"))
    ro_st = st.get("region-only") if isinstance(st.get("region-only"), dict) else {}
    r = locate(meta["region_only"], dict(q7, want="region-image"), ro_src)
    check_eq("state region-only page7",
             "available-from-region-image" if (r.get("error") is None and
                                               r.get("region_image_source") ==
                                               "stored-region-image") else r.get("error"),
             ro_st.get("page7"))
    r = locate(meta["region_only"], dict(q7, want="page-image"), ro_src)
    check_eq("state region-only page_image", r.get("reason"), ro_st.get("page_image"))
    r = locate(meta["region_only"], q4, ro_src)
    check_eq("state region-only p04r02", r.get("reason"), ro_st.get("p04r02"))
    ex_st = st.get("external") if isinstance(st.get("external"), dict) else {}
    r = locate(meta["external"], qe, {"page_rgb": {1: ergb}, "page_w": {1: ew}, "stored": {}})
    check_eq("state external default", r.get("reason"), ex_st.get("default"))
    ex_on = ex_st.get("online") if isinstance(ex_st.get("online"), dict) else {}
    r = locate(meta["external"], qe, ext_sources)
    check_eq("state external online crop sha", r.get("crop_sha"), ex_on.get("crop_rgb_sha256"))
    check_eq("state external online rect", r.get("rect"), ex_on.get("rect"))

    # snapshot table
    qs = dict(q7, want="mapping", snapshot="snap-0003")
    r = locate(meta["snapshot_kind"], qs, base_sources)
    check_eq("snapshot table: matching pin ok", r["error"], None)
    r = locate(meta["snapshot_kind"], dict(q7, want="mapping"), base_sources)
    check_eq("snapshot table: missing pin", r["error"], "VERSION_NOT_FOUND")
    r = locate(meta["snapshot_kind"], dict(q7, want="mapping", snapshot="snap-0004"), base_sources)
    check_eq("snapshot table: wrong pin", r["error"], "VERSION_NOT_FOUND")

    # empty / subset tables
    r = locate(meta["empty"], dict(q7, want="mapping"), base_sources)
    check_eq("empty table: hit -> UNKNOWN_REGION", (r["error"], r["reason"]), ("UNKNOWN_REGION", "unknown_region"))
    r = locate(meta["subset"], {"page": 7, "line_offset": 575, "match_offset": 589, "match_len": 6,
                                "needle": "山川", "want": "mapping"}, base_sources)
    check_eq("subset table: unmapped row", (r["error"], r["reason"]), ("UNKNOWN_REGION", "unknown_region"))
    r = locate(meta["subset"], dict(q7, want="mapping"), base_sources)
    check_eq("subset table: mapped row ok", r["error"], None)

    # ---- hit rejection cases ----
    def q_ok(**kw):
        d = {"page": 7, "line_offset": 520, "match_offset": 561, "match_len": 6,
             "needle": "疆域", "want": "mapping"}
        d.update(kw)
        return d

    rejections = [
        ("version gen-0002", "page_preserving", q_ok(generation="gen-0002"), "VERSION_NOT_FOUND", "version_not_found"),
        ("version wrong unit", "page_preserving", q_ok(unit="unit-other"), "VERSION_NOT_FOUND", "version_not_found"),
        ("text pin gen-0002", "page_preserving", q_ok(text_sha256=SHA_PAGES2), "DIGEST_MISMATCH", "digest_mismatch"),
        ("line_offset 519", "page_preserving", q_ok(line_offset=519, match_offset=560), "HIT_MISMATCH", "offset_mismatch"),
        ("line_offset 521", "page_preserving", q_ok(line_offset=521, match_offset=562), "HIT_MISMATCH", "offset_mismatch"),
        ("match 560", "page_preserving", q_ok(match_offset=560, needle=None), "BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "byte_range_not_on_char_boundary"),
        ("match 562", "page_preserving", q_ok(match_offset=562, needle=None), "BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "byte_range_not_on_char_boundary"),
        ("match len 5", "page_preserving", q_ok(match_len=5, needle=None), "BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "byte_range_not_on_char_boundary"),
        ("match len 7", "page_preserving", q_ok(match_len=7, needle=None), "BYTE_RANGE_NOT_ON_CHAR_BOUNDARY", "byte_range_not_on_char_boundary"),
        ("wrong needle", "page_preserving", q_ok(needle="疆土"), "HIT_MISMATCH", "search_mismatch"),
        ("wrong page 3", "page_preserving", q_ok(page=3), "HIT_MISMATCH", "page_mismatch"),
        ("unknown page 99", "page_preserving", q_ok(page=99), "PAGE_UNKNOWN", "page_unknown"),
        ("wrong region pin", "page_preserving", q_ok(region="p07r02"), "REGION_MISMATCH", "region_mismatch"),
        ("precision line", "page_preserving", q_ok(precision="line"), "PRECISION_NOT_AVAILABLE", "precision_not_available"),
        ("precision char", "page_preserving", q_ok(precision="char"), "PRECISION_NOT_AVAILABLE", "precision_not_available"),
        ("match out of bounds", "page_preserving", q_ok(match_offset=767, match_len=8, needle=None), "BYTE_RANGE_OUT_OF_BOUNDS", "byte_range_out_of_bounds"),
        ("match before text column", "page_preserving", q_ok(match_offset=520, needle=None), "HIT_MISMATCH", "offset_mismatch"),
        ("match ends in CRLF", "page_preserving", q_ok(match_len=13, needle=None), "HIT_MISMATCH", "offset_mismatch"),
    ]
    reject_keys = {
        "version gen-0002": "version_gen2",
        "text pin gen-0002": "text_pin_gen2",
        "line_offset 519": "line_offset_519",
        "line_offset 521": "line_offset_521",
        "match 560": "match_offset_560",
        "match 562": "match_offset_562",
        "match len 5": "match_len_5",
        "match len 7": "match_len_7",
        "wrong needle": "wrong_needle_jiangtu",
        "wrong page 3": "wrong_page_3",
        "unknown page 99": "unknown_page_99",
        "wrong region pin": "wrong_region_pin",
        "precision line": "query_line_precision",
    }
    observed_rejections = {}
    for name, tname, q, code, reason in rejections:
        r = locate(meta[tname], q, base_sources)
        check_eq(f"reject {name}: code", r["error"], code)
        check_eq(f"reject {name}: reason", r["reason"], reason)
        check_eq(f"reject {name}: outcome", r["outcome"], "rejected")
        if name in reject_keys:
            observed_rejections[reject_keys[name]] = (
                str(r["error"]) + "/" + str(r["reason"]) if r["reason"] else str(r["error"]))
    # version syntax
    for name, q, code in [
        ("mutable generation", q_ok(generation="CURRENT"), "MUTABLE_CURRENT_FORBIDDEN"),
        ("bad generation", q_ok(generation="gen-3"), "GENERATION_ID_INVALID"),
        ("snapshot pin on generation table", q_ok(snapshot="snap-0003"), "VERSION_NOT_FOUND"),
        ("cursor snapshot", q_ok(snapshot="cursor-1"), "CURSOR_NOT_IDENTITY"),
        ("cursor snapshot mixed case", q_ok(snapshot="Cursor-snap"), "CURSOR_NOT_IDENTITY"),
        ("path snapshot", q_ok(snapshot="snap/0003"), "PATH_NOT_IDENTITY"),
        ("url snapshot", q_ok(snapshot="http://x"), "URL_NOT_IDENTITY"),
        ("mutable snapshot", q_ok(snapshot="*"), "MUTABLE_CURRENT_FORBIDDEN"),
    ]:
        r = locate(meta["page_preserving"], q, base_sources)
        check_eq(f"reject {name}", r["error"], code)
    check_eq("rejections claim keys",
             set(exp["rejections"]) >= {"line_offset_519", "line_offset_521", "match_offset_560",
                                        "match_offset_562", "wrong_needle_jiangtu", "wrong_page_3",
                                        "unknown_page_99", "wrong_region_pin", "version_gen2",
                                        "text_pin_gen2", "text_gen2_against_table",
                                        "query_line_precision", "empty_table_hit"}, True)

    # gen-0002 text against gen-0003 table: validate_table recomputes digest
    check_raises("gen-0002 bytes vs gen-0003 table", lambda: validate_table(tables["page_preserving"], text=pages2), "DIGEST_MISMATCH")
    observed_rejections["text_gen2_against_table"] = "DIGEST_MISMATCH"
    r = locate(meta["empty"], dict(q7, want="mapping"), base_sources)
    observed_rejections["empty_table_hit"] = "UNKNOWN_REGION" if r["error"] == "UNKNOWN_REGION" else str(r["error"])

    # ---- expected.rejections values (every claim checked against observed) ----
    claims = exp.get("rejections") if isinstance(exp.get("rejections"), dict) else {}
    for key in sorted(claims):
        claim = claims[key]
        got = observed_rejections.get(key)
        check(f"reject claim {key}: observed", got is not None,
              f"no observed result for fixture claim {key!r}")
        if not isinstance(claim, str):
            check(f"reject claim {key}: string", False, f"claim is not a string: {claim!r}")
            continue
        want_code, _sep, want_reason = claim.partition("/")
        got_code, _gsep, got_reason = (got or "").partition("/")
        check_eq(f"reject claim {key}: code", got_code, want_code)
        if want_reason:
            check_eq(f"reject claim {key}: reason", got_reason, want_reason)
    for key in sorted(observed_rejections):
        if key not in claims:
            check(f"reject claim {key}: declared in fixture", False,
                  "observed rejection has no fixture claim")

    # ---- table mutation discrimination self-test ----
    def mutate(fn, text=pages3):
        t = json.loads(json.dumps(tables["page_preserving"]))
        fn(t)
        validate_table(t, text=text)

    def set_region(t, rid, **kw):
        for r in t["regions"]:
            if r["region"] == rid:
                r.update(kw)
                return
        raise FixtureError(rid)

    def del_region_field(t, rid, key):
        for r in t["regions"]:
            if r["region"] == rid:
                del r[key]
                return
        raise FixtureError(rid)

    mutations = [
        ("format v2", lambda: mutate(lambda t: t.update(format="holo.region-table.v2")), "TABLE_FORMAT_UNKNOWN"),
        ("missing format", lambda: mutate(lambda t: t.pop("format")), "REF_FORMAT_INVALID"),
        ("unknown top field", lambda: mutate(lambda t: t.update(mystery=1)), "REF_FIELD_UNKNOWN"),
        ("top char_boxes claim", lambda: mutate(lambda t: t.update(char_boxes=[])), "PRECISION_CLAIM_VIOLATION"),
        ("region bbox claim", lambda: mutate(lambda t: set_region(t, "p07r01", bbox=[1, 2, 3, 4])), "PRECISION_CLAIM_VIOLATION"),
        ("region char_box claim", lambda: mutate(lambda t: set_region(t, "p07r01", char_box=[1, 2, 3, 4])), "PRECISION_CLAIM_VIOLATION"),
        ("region precision line", lambda: mutate(lambda t: set_region(t, "p07r01", precision="line")), "PRECISION_CLAIM_VIOLATION"),
        ("region precision missing", lambda: mutate(lambda t: del_region_field(t, "p07r01", "precision")), "PRECISION_REQUIRED"),
        ("table precision missing", lambda: mutate(lambda t: t.pop("precision")), "PRECISION_REQUIRED"),
        ("table precision char", lambda: mutate(lambda t: t.update(precision="char")), "PRECISION_CLAIM_VIOLATION"),
        ("table precision pixel", lambda: mutate(lambda t: t.update(precision="pixel")), "PRECISION_NOT_AVAILABLE"),
        ("no_character_boxes false", lambda: mutate(lambda t: t.update(no_character_boxes=False)), "PRECISION_CLAIM_VIOLATION"),
        ("coordinate origin", lambda: mutate(lambda t: t["coordinate_space"].update(origin="bottom-left")), "COORDINATE_SPACE_INVALID"),
        ("coordinate unknown field", lambda: mutate(lambda t: t["coordinate_space"].update(space="y-up")), "REF_FIELD_UNKNOWN"),
        ("coordinate missing", lambda: mutate(lambda t: t.pop("coordinate_space")), "REF_FIELD_REQUIRED"),
        ("duplicate region id", lambda: mutate(lambda t: set_region(t, "p07r02", region="p07r01")), "TABLE_CORRUPT"),
        ("overlapping regions", lambda: mutate(lambda t: set_region(t, "p07r02", line_start=570)), "TABLE_CORRUPT"),
        ("region span unaligned", lambda: mutate(lambda t: set_region(t, "p07r01", line_end=576)), "TABLE_CORRUPT"),
        ("region doc mismatch", lambda: mutate(lambda t: set_region(t, "p07r01", doc="docA")), "TABLE_CORRUPT"),
        ("region page mismatch", lambda: mutate(lambda t: set_region(t, "p07r01", page=6)), "TABLE_CORRUPT"),
        ("rect out of bounds", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[120, 100, 600, 289])), "RECT_OUT_OF_BOUNDS"),
        ("rect x LLONG_MAX", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[2**63 - 1, 0, 1, 1])), "RECT_OUT_OF_BOUNDS"),
        ("rect y LLONG_MAX", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[0, 2**63 - 1, 1, 1])), "RECT_OUT_OF_BOUNDS"),
        ("rect w over 2^31-1", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[0, 0, 2147483648, 1])), "RECT_OUT_OF_BOUNDS"),
        ("rect h huge", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[0, 0, 1, 2147483647])), "RECT_OUT_OF_BOUNDS"),
        ("rect w 2^31-1 on 600 page", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[120, 100, 2147483647, 289])), "RECT_OUT_OF_BOUNDS"),
        ("zero-width rect", lambda: mutate(lambda t: set_region(t, "p07r01", rect=[120, 100, 0, 289])), "RECT_INVALID"),
        ("doc 64 bytes", lambda: mutate(lambda t: set_region(t, "p07r01", doc="d" * 64)), "TABLE_CORRUPT"),
        ("repo chunk name", lambda: mutate(lambda t: t.update(repo="repo-src.chunk")), "VOLUME_NOT_IDENTITY"),
        ("repo path", lambda: mutate(lambda t: t.update(repo="repo/src")), "PATH_NOT_IDENTITY"),
        ("repo url", lambda: mutate(lambda t: t.update(repo="http://repo")), "URL_NOT_IDENTITY"),
        ("region chunk name", lambda: mutate(lambda t: set_region(t, "p07r01", region="p07r01.chunk")), "VOLUME_NOT_IDENTITY"),
        ("region holoset name", lambda: mutate(lambda t: set_region(t, "p07r01", region="holoset-0001.holoset")), "VOLUME_NOT_IDENTITY"),
        ("region part name", lambda: mutate(lambda t: set_region(t, "p07r01", region="part-0000")), "PART_NOT_IDENTITY"),
        ("region cursor object", lambda: mutate(lambda t: set_region(t, "p07r01", region="cursor-0001")), "CURSOR_NOT_IDENTITY"),
        ("region invalid pattern", lambda: mutate(lambda t: set_region(t, "p07r01", region="bad region")), "OBJECT_ID_INVALID"),
        ("page object chunk name", lambda: mutate(lambda t: t["page_images"][5].update(object="page-0007.chunk")), "VOLUME_NOT_IDENTITY"),
        ("page object part name", lambda: mutate(lambda t: t["page_images"][5].update(object="part-0000")), "PART_NOT_IDENTITY"),
        ("page object invalid pattern", lambda: mutate(lambda t: t["page_images"][5].update(object="bad object")), "OBJECT_ID_INVALID"),
        ("page doc 64 bytes", lambda: mutate(lambda t: t["page_images"][5].update(doc="d" * 64)), "TABLE_CORRUPT"),
        ("snapshot cursor id", lambda: mutate(lambda t: t["text_version"].update(kind="snapshot", snapshot="cursor-snap")), "CURSOR_NOT_IDENTITY"),
        ("snapshot cursor mixed case", lambda: mutate(lambda t: t["text_version"].update(kind="snapshot", snapshot="Cursor_9")), "CURSOR_NOT_IDENTITY"),
        ("snapshot path id", lambda: mutate(lambda t: t["text_version"].update(kind="snapshot", snapshot="snap/0003")), "PATH_NOT_IDENTITY"),
        ("snapshot url id", lambda: mutate(lambda t: t["text_version"].update(kind="snapshot", snapshot="http://x")), "URL_NOT_IDENTITY"),
        ("snapshot mutable star", lambda: mutate(lambda t: t["text_version"].update(kind="snapshot", snapshot="*")), "MUTABLE_CURRENT_FORBIDDEN"),
        ("text digest mismatch", lambda: mutate(lambda t: t["text"].update(sha256="0" * 64)), "DIGEST_MISMATCH"),
        ("text line_ending lf", lambda: mutate(lambda t: t["text"].update(line_ending="lf")), "TABLE_CORRUPT"),
        ("text-only with page_images", lambda: mutate(lambda t: t.update(image_retention="text-only")), "TABLE_CORRUPT"),
        ("region-only with page_images", lambda: mutate(lambda t: t.update(image_retention="region-only")), "TABLE_CORRUPT"),
        ("region_images unknown region", lambda: mutate(lambda t: t.update(
            image_retention="region-only", page_images=[],
            region_images=[{"region": "ghost", "bytes": 84099, "path": "x.rgb", "sha256": SHA_CROP}])), "TABLE_CORRUPT"),
        ("region_images chunk-name region", lambda: mutate(lambda t: t.update(
            image_retention="region-only", page_images=[],
            region_images=[{"region": "p07r01.chunk", "bytes": 84099, "path": "x.rgb", "sha256": SHA_CROP}])), "VOLUME_NOT_IDENTITY"),
        ("region_images wrong bytes", lambda: mutate(lambda t: t.update(
            image_retention="region-only", page_images=[],
            region_images=[{"region": "p07r01", "bytes": 84098, "path": "x.rgb", "sha256": SHA_CROP}])), "TABLE_CORRUPT"),
        ("page image unsafe path", lambda: mutate(lambda t: t["page_images"][5].update(path="../escape.png")), "TABLE_CORRUPT"),
        ("page image bad digest", lambda: mutate(lambda t: t["page_images"][5].update(rgb_sha256="XYZ")), "DIGEST_FORMAT_INVALID"),
        ("page image page not in text", lambda: mutate(lambda t: t["page_images"][5].update(page=9)), "TABLE_CORRUPT"),
        ("text_version mutable generation", lambda: mutate(lambda t: t["text_version"].update(generation="CURRENT")), "MUTABLE_CURRENT_FORBIDDEN"),
        ("text_version bad generation", lambda: mutate(lambda t: t["text_version"].update(generation="gen-3")), "GENERATION_ID_INVALID"),
        ("text_version bad unit", lambda: mutate(lambda t: t["text_version"].update(unit="Unit Docs")), "UNIT_UNKNOWN"),
        ("text_version snapshot on generation", lambda: mutate(lambda t: t["text_version"].update(snapshot="snap-0003")), "TABLE_CORRUPT"),
        ("snapshot kind missing snapshot", lambda: mutate(lambda t: t["text_version"].update(kind="snapshot")), "REF_FIELD_REQUIRED"),
        ("LF text with matching table", None, "TABLE_CORRUPT"),
        ("non-UTF-8 text with matching table", None, "INVALID_UTF8"),
    ]
    for name, fn, want in mutations:
        if name == "LF text with matching table":
            lf = pages3.replace(b"\r\n", b"\n")
            t = json.loads(json.dumps(tables["page_preserving"]))
            t["text"]["bytes"] = len(lf)
            t["text"]["sha256"] = sha(lf)
            fn = (lambda t=t, lf=lf: (lambda: validate_table(t, text=lf)))()
        elif name == "non-UTF-8 text with matching table":
            bad = bytearray(pages3)
            bad[534] = 0xFF
            bad = bytes(bad)
            t = json.loads(json.dumps(tables["page_preserving"]))
            t["text"]["sha256"] = sha(bad)
            fn = (lambda t=t, bad=bad: (lambda: validate_table(t, text=bad)))()
        check_raises(f"mutate {name}", fn, want)

    # controls: the unmutated tables stay valid (a mutation harness that cannot
    # distinguish would report everything rejected)
    for name in ("page_preserving", "text_only", "region_only", "snapshot_kind"):
        check_valid(f"control {name} valid", lambda n=name: validate_table(tables[n], text=pages3))

    report(quiet)
    return 0 if checks["fail"] == 0 else 1


def build_expected_table(name, pages3, rtsv, g01, crops, page_rgb):
    """Rebuild the expected canonical table object from raw G01 truth."""
    retention = {"page_preserving": "page-preserving", "text_only": "text-only",
                 "region_only": "region-only", "snapshot_kind": "page-preserving"}[name]
    page_images = []
    if retention == "page-preserving":
        for pg in (1, 2, 3, 5, 6, 7, 8):
            info = g01["page_pngs"][str(pg)]
            page_images.append({
                "bytes": info["bytes"], "doc": "docA" if pg <= 4 else "docB",
                "encoding": "png", "height": info["height"], "object": f"page-{pg:04d}",
                "page": pg, "path": info["path"], "rgb_sha256": info["rgb_sha256"],
                "sha256": info["sha256"], "width": info["width"],
            })
    region_images = []
    for r in rtsv:
        if retention == "region-only" and r["region"] in crops:
            region_images.append({
                "bytes": len(crops[r["region"]]), "encoding": "raw-rgb888",
                "path": f"payload/region-images/{r['region']}.rgb",
                "region": r["region"], "sha256": sha(crops[r["region"]]),
            })
    tv = {"generation": "gen-0003", "kind": "generation", "unit": "unit-docs"}
    if name == "snapshot_kind":
        tv = {"generation": "gen-0003", "kind": "snapshot", "snapshot": "snap-0003",
              "unit": "unit-docs"}
    return {
        "coordinate_space": {"color": "RGB888", "origin": "top-left", "unit": "pixel",
                             "x_increases": "right", "y_increases": "down"},
        "format": "holo.region-table.v1",
        "image_retention": retention,
        "no_character_boxes": True,
        "page_images": page_images,
        "precision": "block",
        "region_images": region_images,
        "regions": rtsv,
        "repo": "repo-src",
        "repo_kind": "local",
        "text": {"bytes": len(pages3), "encoding": "utf-8", "line_ending": "crlf",
                 "path": "payload/pages.tsv", "sha256": sha(pages3), "source": "pages"},
        "text_version": tv,
    }


def build_expected_ext_table(ext_pages, ext_png, ew, eh, ergb):
    return {
        "coordinate_space": {"color": "RGB888", "origin": "top-left", "unit": "pixel",
                             "x_increases": "right", "y_increases": "down"},
        "format": "holo.region-table.v1",
        "image_retention": "page-preserving",
        "no_character_boxes": True,
        "page_images": [{
            "bytes": len(ext_png), "doc": "docX", "encoding": "png", "height": eh,
            "object": "page-0001", "page": 1, "path": "payload/images/page-0001.png",
            "rgb_sha256": sha(ergb), "sha256": sha(ext_png), "width": ew,
        }],
        "precision": "block",
        "region_images": [],
        "regions": [{"doc": "docX", "line_end": 65, "line_start": 22, "page": 1,
                     "precision": "block", "rect": [80, 120, 200, 120], "region": "e01r01"}],
        "repo": "repo-ext",
        "repo_kind": "external",
        "text": {"bytes": len(ext_pages), "encoding": "utf-8", "line_ending": "crlf",
                 "path": "payload/pages.tsv", "sha256": sha(ext_pages), "source": "pages"},
        "text_version": {"generation": "gen-0001", "kind": "generation", "unit": "unit-ext"},
    }


def report(quiet):
    total = checks["pass"] + checks["fail"]
    for f in failures:
        print(f"FAIL {f}")
    if not quiet:
        print(f"region-table checks: {checks['pass']} passed, {checks['fail']} failed")
    else:
        print(f"region-table checks: {checks['pass']}/{total} passed")
    if checks["fail"]:
        print(f"REGION_TABLE CHECK: FAILED ({checks['fail']} of {total})")
    else:
        print(f"REGION_TABLE CHECK: OK ({total} checks)")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except FixtureError as e:
        print(f"FIXTURE ERROR: {e}")
        sys.exit(2)
    except Exception as e:  # pragma: no cover - defensive
        print(f"CHECKER ERROR: {type(e).__name__}: {e}")
        sys.exit(2)
