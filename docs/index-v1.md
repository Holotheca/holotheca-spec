# Compressed text index v1 (`holotext-v1`)

Status: frozen specification for WP05/E01. This document is the binary and
semantic contract implemented independently by the C component
(`repos/holotheca-components-base/src/index_*.c`, public API
`include/holo/index.h`) and by the Python checker
(`tests/check_index.py`). The machine-readable shapes are in
`schema/index-v1.json`; the conformance fixture and query/mutation contract
are `tests/fixtures/index-contract.json` and `tests/fixtures/index-v1/store/`.

The index is an **independent, compressed, inverted text index** over the
`nodes.jsonl` property `field` (normally `text`). It coexists with, and never
replaces or mutates, the WP01 legacy text index (`index/text.*`). Bytes of
`nodes.jsonl` are never modified by indexing.

## 1. Terms and constants

| Name | Value |
| --- | --- |
| format | `holotext-v1` |
| version | `1` |
| model | `holo-tokenizer-1` (model_version `1`) |
| mapping | `node-index-to-doc-ordinal-v1` |
| tokenizer | `1` (legacy-compatible tokenizer below) |
| algorithm | `token-posting-v1` |
| registry format | `holotext-mounts-v1`, version `1` |
| index root | `<store>/index/textv1/` |
| registry file | `<store>/index/textv1/mounts.json` |
| generation dir | `<store>/index/textv1/g-NNNN/` (`NNNN` 4+ digits) |
| generation files | `manifest.json`, `vol-NNNN.hidx` |
| key max | 15 bytes (`HOLO_INDEX_TOKEN_MAX = 16` incl. NUL) |
| query token cap | 8 (`HOLO_INDEX_MAX_QUERY_TOKENS`) |
| slice max | 512 MiB; dictionary page max 4 MiB; ≤32 entries/page; ≤65536 pages |

JSON documents are UTF-8, no BOM. Every JSON object in this format has a
**closed key set**: unknown keys, missing required keys and duplicate keys are
corrupt. Integers are JSON integers (no floats, no booleans). All `*_sha256`
and `definition_id` values are 64 lowercase hex digits. `*_hash64` checksums
are FNV-1a 64-bit over the stated byte range:
offset basis `14695981039346656037` (`0xcbf29ce484222325`), prime
`1099511628211` (`0x100000001b3`); empty input → `0xcbf29ce484222325`,
`"a"` → `0xaf63dc4c8601ec8c`, `"foobar"` → `0x85944171f73967e8`.

Integer encodings in binary structures are little-endian. Varints are
unsigned LEB128 (7 bits/byte, low group first, high bit = continuation),
values bounded to 64 bits and at most 10 bytes; writers emit minimal
encodings.

## 2. Tokenizer and offsets (legacy-compatible)

`HoloIndexToken` is a byte string of 1..15 bytes. Input is the UTF-8 bytes of
the property string; offsets are **byte offsets** into that string.

1. An ASCII alphanumeric byte (`0-9`, `A-Z`, `a-z`) starts a run of ASCII
   alphanumerics. The token is the run lowercased (ASCII only), truncated to
   its first 15 bytes; one token is emitted at the run's first byte offset.
   Any other ASCII byte is a separator.
2. Every byte ≥ `0x80` starts a token consisting of that UTF-8 sequence
   (lead byte `C0-DF` → 2 bytes, `E0-EF` → 3, `F0-F7` → 4, otherwise 1),
   truncated to 15 bytes if longer. Each non-ASCII code point is one token —
   including CJK punctuation and full-width space (`U+3000`), which therefore
   are ordinary queryable tokens. Byte offset is the code point's first byte.
3. Text is NUL-terminated in C; a property that is absent, non-string or
   empty yields no tokens. Token position `pos` is the 0-based ordinal of the
   token among all tokens of that document (0, 1, 2, …), not a byte offset.

A query is tokenized with the same rules and **only the first 8 tokens** are
used (`0` tokens → zero hits, status OK). `MATCH` and the scored paths treat
duplicate query tokens as described in §4.

## 3. Logical postings

Documents are node ordinals `0..doc_count-1` in `nodes.jsonl` order (blank
lines skipped; nodes without the field still occupy an ordinal). A generation
is split into contiguous segments: segment `i` owns docs
`[doc_first, doc_first+doc_count)`; the first segment starts at 0 and the
segments cover `doc_count` without gaps or overlap. Every segment carries its
own dictionary and postings; the merged generation contains no duplicate
tokens across segments (the merger fuses equal keys).

For each `(segment, token)` the postings are the token's occurrences in the
segment's documents:

* **groups**: one record per document containing the token, strictly
  increasing in document and holding `freq` (total occurrences in that doc).
* **offset**: the byte offset of the token's *first* occurrence in that doc
  (one per group, non-decreasing across groups only if the text is, so no
  ordering is assumed).
* **positions**: the token ordinals of every occurrence, strictly increasing
  within a group, `sum(freq)` entries.

Totals: `postings` = total occurrences in the generation; `tokens` = sum over
segments of that segment's dictionary entry count (a token present in two
segments counts twice in `tokens` and in `manifest.tokens`).

## 4. Query semantics

`total_docs` is `doc_count` (every node), and
`idf(t) = ln(1 + total_docs / docs_with(t))`, where `docs_with(t)` is the
number of documents containing token `t`; values use IEEE-754 doubles and the
natural logarithm, within the engine's build/platform math (tolerance 1e-9
for contract comparisons).

* **MATCH (`--mode and`)** — all distinct query tokens must occur in the doc
  (duplicates add no requirement). Hits are ascending node ordinals; the
  offset is the first byte offset of the **first query token** in that doc;
  no scores. Empty intersection → zero hits.
* **SCORE (`--mode score`, scored-AND reference)** — the scored window query
  with an unbounded gap (below); for the common case where query token 0
  occurs before the others this is the intersection of all distinct tokens
  with `offset = first offset of query token 0`. Each query token position
  (duplicates included) contributes `tf(t, doc) * idf(t)` to the score, where
  `tf` is the total occurrences of `t` in the doc.
* **PHRASE (`--mode phrase`, gap 0)** — there must be an occurrence position
  `p` of query token 0 such that for every `t ≥ 1` token `q[t]` has an
  occurrence at position `p + t` (each query position is matched
  separately). The first such `p` in ascending order determines the hit
  offset: the byte offset of query token 0 at `p`. A single-token query
  matches every doc containing the token at its first offset. Score as in
  SCORE (all query token positions, full-document `tf`).
* **NEAR (`--mode near --gap K`, K ≥ 1)** — for each occurrence `p0` of
  query token 0, scan tokens `t = 1..` in order: take the first occurrence of
  `q[t]` at position `≥ window_low`; if none, this `p0` fails; extend
  `window_low = min(window_low, p)`, `window_high = max(window_high, p)`; if
  `window_high - window_low + 1 > K`, this `p0` fails. The first `p0` passing
  all tokens matches; offset is its byte offset. Single-token NEAR behaves
  like single-token PHRASE. Score as in SCORE.

Results are always written in ascending hit order; `offsets[i]` and
`scores[i]` correspond to `hits[i]`. Status semantics: a verified index or
legacy index answers `ok`; a direct scan answers `degraded` with complete,
identical results; failure to allocate answers `failed` and the count must
not be treated as a result.

Worked example (golden fixture: docs `"Alpha beta alpha"`, `"beta gamma"`,
`"中 國 中"`): `PHRASE "alpha beta"` → hit doc 0, offset 0, score
`2*ln4 + ln2.5 = 3.688879454…`; `PHRASE "beta alpha"` → doc 0, offset 6
(beta at byte 6, alpha at position 2); `PHRASE "alpha alpha"` → none (the
two alphas are at positions 0 and 2); `NEAR "alpha beta" gap 1` → none,
gap 2 → doc 0 offset 0; `SCORE "alpha alpha"` → doc 0, offset 0, score
`4*ln4 = 5.545177444…`.

## 5. Identity and `definition_id`

`definition_id = hex(sha256(field_utf8 || 0x00 || decimal(tokenizer) || 0x00 || algorithm_utf8))`.
For `field="text"`, tokenizer 1, `token-posting-v1`:
`ff2ab8a3bb907ed93f916a9f67e7f5c8c3fc4faa2525228648760f3fc1a604c5`.
For `field="title"`: `70f37bae6703c98b941d50263c8275daa1b2dd2161d22c4852230a7314f53526`.

`identity_sha256` binds a generation to its semantic content. Canonical input
is a byte string built from a length-prefixed field `lp(x) = u32le(len(x)) ||
x` for UTF-8 text `x`, with integers represented as decimal ASCII strings:

```
"HOLOIDX1"
lp(format) lp(version) lp(model) lp(model_version) lp(mapping) lp(field)
lp(tokenizer) lp(algorithm) lp(definition_id) lp(content_sha256)
lp(doc_count) lp(postings) lp(tokens)
for each segment in manifest order:
  lp("seg") lp(sha256) lp(bytes) lp(doc_first) lp(doc_count) lp(postings) lp(tokens)
```

`identity_sha256 = hex(sha256(input))`. Excluded on purpose: physical file
names (a volume may be renamed in its manifest without changing identity),
generation directory names, `created_utc`, `generator`, source size/mtime and
sample fingerprint. Included: everything that changes query results or
source binding. A mount accepts an index only when its registry binding
(`format, version, model, model_version, mapping, field, tokenizer,
algorithm, definition_id, identity_sha256`) equals the manifest's.

## 6. Files

### 6.1 `mounts.json`

Closed keys: `format` (`holotext-mounts-v1`), `version` (`1`), `next_gen`
(integer ≥ 1, strictly greater than every generation number named by `dir`
or `previous`), `active` (a mount name or `""`), `mounts` (array, ≤256).
Each mount has closed keys: `name` (`[A-Za-z0-9._-]{1,32}`, unique), `dir`
(`g-NNNN`), `previous` (`""` or `g-NNNN` ≠ `dir`), `field`, `model`,
`model_version`, `mapping`, `format`, `version`, `tokenizer`, `algorithm`,
`definition_id`, `identity_sha256`, `created_utc` (string). Two mounts must
not name the same `dir`. If the registry or `active` is absent/empty the
store has no usable new index (`no_index`). A registry or binding mismatch is
reported as `corrupt`/`mismatch`, never silently used.

### 6.2 `manifest.json`

Closed keys: `format`, `version`, `model`, `model_version`, `mapping`,
`field`, `tokenizer`, `algorithm`, `definition_id`, `content_sha256`,
`doc_count`, `postings`, `tokens`, `source`, `segments`, `identity_sha256`,
`created_utc`, `generator`.

* `content_sha256` is the SHA-256 of the `nodes.jsonl` bytes at build time.
* `source`: closed keys `size` (bytes), `mtime_ns` (informational build-time
  mtime), `sample_sha256` (the fast fingerprint of §7).
* `segments`: array in doc order; each entry closed keys `file`, `sha256`
  (of the full volume file), `bytes`, `doc_first`, `doc_count`, `postings`,
  `tokens`. `file` is a safe relative basename ending `.hidx` (no `/`, `\`,
  `:`, `..`); uniqueness and existence are required. Volumes of a freshly
  built generation are named `vol-NNNN.hidx` in order; the name is not part
  of identity, so renaming the file and updating the manifest keeps the
  index valid and mountable.
* Checks: segments contiguous from 0 and covering `doc_count`; sums of
  segment `postings`/`tokens` equal manifest totals; `definition_id` and
  `identity_sha256` recompute exactly; `doc_count` equals the node count of
  the source; `tokens` values equal the segment dictionaries.
* A freshly built empty store (zero nodes) has `doc_count = postings =
  tokens = 0` and no segments; opening it answers zero hits.

### 6.3 Volume file (`vol-NNNN.hidx`)

```
[0..127]    header (128 bytes)
[dict_offset .. +dict_bytes)   dictionary pages
[dir_offset  .. +dir_bytes)    directory
[postings_offset .. +postings_bytes)  posting slices
dict_offset = 128; dir_offset = dict_offset+dict_bytes;
postings_offset = dir_offset+dir_bytes; file_bytes = postings_offset+postings_bytes.
```

Header layout (all little-endian):

| offset | size | field |
| --- | --- | --- |
| 0x00 | 8 | magic `HOLOIDX1` |
| 0x08 | u32 | version = 1 |
| 0x0c | u32 | header_bytes = 128 |
| 0x10 | u32 | doc_first |
| 0x14 | u32 | doc_count |
| 0x18 | u32 | token_count |
| 0x1c | u32 | flags = 0 |
| 0x20 | u64 | file_bytes |
| 0x28 | u64 | dict_offset = 128 |
| 0x30 | u64 | dict_bytes |
| 0x38 | u64 | dict_hash64 = FNV-1a over dictionary bytes |
| 0x40 | u64 | dir_offset |
| 0x48 | u64 | dir_bytes |
| 0x50 | u64 | dir_hash64 = FNV-1a over directory bytes |
| 0x58 | u64 | postings_offset |
| 0x60 | u64 | postings_bytes |
| 0x68 | u64 | postings_count (occurrences) |
| 0x70 | u64 | groups_count |
| 0x78 | u64 | header_hash64 = FNV-1a over header bytes 0x00..0x77 |

**Dictionary pages** are tightly packed in increasing key order, ≤32 entries
per page (≤65536 pages, page ≤4 MiB):

```
u16 count
repeat count:
  u8 key_len (1..15), key[key_len]
  u32 groups, u32 occ, u32 group_bytes, u32 offset_bytes, u32 pos_bytes,
  u64 slice_offset, u64 head_hash64, u64 slice_hash64
u64 page_hash64 = FNV-1a over all preceding page bytes
```

Keys are globally strictly increasing by unsigned byte comparison (shorter
prefix first).

**Directory**: one entry per dictionary page, in page order:

```
u64 page_offset, u32 page_bytes, u16 entries, u8 first_len, first_key[first_len]
```

Pages are tightly packed; `first_key` equals the page's first key; entries
sum to `token_count`; page sizes in the directory equal actual parsed pages.

**Posting slices** are stored in dictionary order, contiguous from
offset 0 and covering `postings_bytes`. For a token, its slice is
`group_bytes || offset_bytes || pos_bytes`:

* group stream: for each group `(u32 doc_delta, u32 freq)` as varints.
  First group: `doc = doc_first + doc_delta - 1` (delta ≥ 1, so doc ≥
  doc_first). Later groups: `doc = prev_doc + doc_delta` (delta ≥ 1, so
  strictly increasing). `doc < doc_first + doc_count`; `freq ≥ 1`.
* offset stream: one varint per group — first byte offset of the token in
  that doc.
* position stream: for every group, `freq` varints: first occurrence
  `pos = delta - 1` (delta ≥ 1); later occurrences `pos = prev_pos + delta`
  (delta ≥ 1, strictly increasing). `pos` is the token ordinal in the doc.

Streams must be consumed exactly; `sum(freq)` must equal the entry's `occ`.
`head_hash64 = FNV-1a(group || offset)` and `slice_hash64 = FNV-1a(group ||
offset || positions)`. A reader may use the head-only fast path for MATCH
(positions are not needed) and MUST verify the full slice hash before
PHRASE/NEAR/score use positions; `index verify --deep` hashes and decodes
every slice of every segment. Any mismatch, truncation, overflow or
inconsistent count invalidates the affected generation (corrupt) — it never
degrades to an empty OK result.

Limits: slice ≤ 512 MiB; volume file and counts must fit in their declared
widths; overflow while building/merging is an error, never silent wrap.

## 7. Source freshness and fingerprint

The index is valid for the source only while `nodes.jsonl` still matches:
size must equal `source.size`; the fast fingerprint must equal
`source.sample_sha256`; on a fast-path mismatch the full file SHA-256 is
compared with `content_sha256`; open also checks the node count equals
`doc_count`. If any check proves the content changed or the file is missing,
the generation is **stale** (`stale`, or `source_missing` for a missing
file), never used for answers. `mtime_ns` is recorded informationally and is
not authoritative: a touched file with identical bytes and size remains
valid after the full-hash check. `verify`, `mount` and any full-source check
always hash all bytes.

Fingerprint of a file of size `S`:

* `S ≤ 131072` (2×64 KiB): SHA-256 of the whole file.
* otherwise: SHA-256 of, in order, the first 65536 bytes; for `i = 1..12`,
  the 8192 bytes at offset `floor(S*i/13)` when `offset + 8192 ≤ S`; and the
  last 65536 bytes.

Legacy parsed `.meta/.bin` text indexes are unchanged; freshness of that
format follows its own contract.

## 8. Build, merge, staging and publication

`holo_index_build(store, opts, stats, err)`:

1. Reads and tokenizes `nodes.jsonl` once into memory; captures source size,
   mtime, fingerprint and content SHA-256. Build never writes under `data/`
   or to `nodes.jsonl`.
2. Streams documents into raw slices (`g-NNNN.staging-<pid>/raw-NNNN.hidx`),
   flushing when accumulated postings reach `slice_postings` (default
   8,000,000; option/env `HOLO_INDEX_SLICE_POSTINGS`; nonzero at the end).
   Raw slices already have the final on-disk volume format.
3. While more than `target_segments` (default 8, range 1..256) slices
   remain, merges groups of up to `fanin` (default 16, range 2..64) slices
   into `mrgPP-NNNN.hidx`: each token's existing slices are re-delta-encoded
   into one group stream and copy offsets/positions; dictionaries are fused
   and sorted; equal keys never appear in two final segments. `merge_passes`
   records rounds, `merge_seconds` their wall time (approximate accounting
   for the bench).
4. Writes the staged `manifest.json`, then **verifies the staged generation
   before publishing** (manifest, identity, coverage, full source SHA,
   segment SHA-256 and deep decoding of every posting unless deep verify is
   disabled for the pre-publish check; verify-before-switch is mandatory and
   can be exercised with `HOLO_INDEX_FAIL=verify` which corrupts the staged
   volume so publication is refused).
5. Allocates `g-<next_gen>` under `index/textv1/`. If `name` already exists
   its previous generation is remembered as `previous` (old directory
   preserved, never overwritten). Publication is: rename staging directory
   into place (`g-NNNN`) → write `mounts.json.tmp-<pid>` and atomically
   replace `mounts.json`. `activate=false` keeps the current `active` (or,
   for a first mount with no active, leaves it unselected unless mounted
   with activate). `next_gen` increments. `created_utc` and `generator`
   (`holotheca-index-v1`) are informational.

Failure modes (exposed for tests via `HOLO_INDEX_FAIL=space|cancel|swap|
verify|unknown`):

* `space` — simulated out-of-space while writing/merging; returns an error
  naming out of space.
* `cancel` — simulated cancellation mid-build; returns an error naming
  cancellation.
* `verify` — staged volume is corrupted before verification; verification
  fails, nothing is published.
* `swap` — failure at the final registry replacement; the new generation is
  removed, registry untouched.
* unknown value — argument error.

In every failure the staging directory and all its raw/merged volumes are
removed, `mounts.json` and every existing generation (bytes and manifest)
stay bit-identical, and the previous active generation continues to answer.
The failure reports its scratch-disk `temp_peak_bytes` and `raw_slices` so
tests and benchmarks can account for temporary space. `temp_peak_bytes` is
the maximum of bytes of the staging tree observed at slice flush, merge-pass
and pre-publish points.

After success, `stats` reports `raw_slices`, `merge_passes`, `final_segments`,
`doc_count`, `postings`, `tokens`, `index_bytes` (manifest + volumes on
disk), `temp_peak_bytes`, `elapsed_seconds` (whole build incl. merge/verify/
publish) and `merge_seconds`, plus generation and identity.

## 9. Mounts, switching, rollback

* `holo_index_mount(store, from_dir, expect, name, activate, out, err)`:
  `from_dir` is a self-contained instance directory (`manifest.json` +
  volumes). The incoming index is fully validated against the **target**
  store's `nodes.jsonl` (full SHA-256) and the expected binding (fields not
  specified default to field `text`, model `holo-tokenizer-1` v1, mapping
  `node-index-to-doc-ordinal-v1`; format/version/tokenizer/algorithm are the
  v1 constants). Any mismatch (field/model/version/mapping/definition/
  identity), tampered manifest/volume, or source content mismatch is
  rejected before anything is written: the error contains `rejected
  (<status>)` and the cause, and no generation directory or registry entry
  is created. On success the instance is adopted in place when it already
  is the computed generation path of this store, or copied to the next
  generation (`g-<next_gen>`); replacing an existing mount name records the
  old dir as `previous`; the old generation directory is preserved.
* `holo_index_activate(store, name)`: sets `active` to an existing mount.
* `holo_index_unmount(store, name)`: removes the registry entry only; its
  generation directory stays on disk (re-mountable / recoverable). Unmounting
  the active mount clears `active`; the store then reports no usable new
  index and falls back per §10.
* `holo_index_rollback(store, name?)`: switches the named (default: active)
  mount back to its `previous` generation (`dir ↔ previous`), after
  validating that previous generation's manifest/binding/identity and source.
  Generation directories are never deleted or rewritten by rollback; a
  corrupt active generation can therefore be rolled back to a verified
  previous one.
* Concurrent old readers: each opened `HoloIndex` pins its generation
  directory path and open file handles; publication only renames a fresh
  staging directory and atomically replaces `mounts.json`. An old reader
  finished its query on the generation it opened even while a new
  generation is built, switched and published; old readers never see new
  nodes. New opens observe the new registry. This was verified with a
  threaded reader during a switch (`test_index_mount.c`).
* Multiple models may coexist as separate mounts (e.g. `--model
  cjk-bigram-1 --name alt`). They are built/verified/mounted/stored
  structurally, but **this engine only answers from `holo-tokenizer-1` v1**:
  opening an unsupported model/mapping/tokenizer/algorithm for querying is
  rejected (mismatch / unsupported, "not supported by this engine"); the
  store auto path reports it unusable and falls back to legacy/scan rather
  than misinterpreting it. Use a matching engine/model implementation to
  query it.

## 10. Store backend selection and degraded answers

`holo_store_match_ex` / `holo_store_match_phrase_ex` accept a backend:
`AUTO` (default), `SCAN`, `LEGACY`, `V1` (`HOLO_TEXT_BACKEND_*`;
`--backend` / `--source`). `holo_store_open` probes the new index at open
(registry → active mount → manifest/identity → source freshness) without
loading postings; the new index's state is one of `ok`, `no_index`,
`missing_segment`, `corrupt`, `stale`, `source_missing`, `mismatch`,
`unsupported`, `io`, `oom`, `badarg`.

| backend | new index usable | legacy index usable | answer | status |
| --- | --- | --- | --- | --- |
| auto | yes | either | new (v1) | `ok` |
| auto | no/missing/corrupt/stale/mismatch | yes | legacy index | `ok`, reason explains why the new index was skipped |
| auto | no | no | direct scan | `degraded`, reason explains |
| v1 | yes | either | new (v1) | `ok` |
| v1 | no | either | direct scan (never legacy) | `degraded` |
| legacy | either | yes | legacy index | `ok` |
| legacy | either | no | direct scan | `degraded` |
| scan | either | either | direct scan | `degraded` |

If the v1 fast path fails mid-query (corrupt slice, bad checksum, I/O), the
index is marked corrupt and auto may complete from legacy or scan; the
answer is never an empty OK. OOM while answering returns `failed` with count
0 and a reason saying the count is not a result. `holo_store_has_text_index`
is true only when the selected backend has a usable index;
`holo_store_text_index_state` is `valid` when v1 is usable (under AUTO) or
legacy is valid with no newer unusable v1 (migration-in-progress semantics:
stale/corrupt new index + valid legacy reports overall `valid` with
`DEGRADED` queries and an explanatory reason). `holo_store_index_v1_*`
and `holo_store_last_query_*` expose details. SQL `EXPLAIN` appends
`"text":{"state":"valid|degraded","source":"v1|legacy|scan","v1_state":…,
"backend":…}` when the statement has a text MATCH; the CLI prints a
`sql: degraded: …` stderr line when a statement completes via scan.

Validation is lazy for the data region: opening validates registry, manifest,
identity, source freshness, headers and the directory; dictionary page
checksums are verified when a page is read during token lookup and slice
checksums when a slice is read (MATCH may read only the checksummed group+
offset head; PHRASE/NEAR/score read and hash the full slice). `index verify
--deep` hashes and decodes every slice. Consequently `EXPLAIN` of a MATCH
statement, which performs no lookup, reports the pre-query state (a page
corrupted after publication is reported `corrupt`/degraded as soon as a
query touches that page, e.g. via `index query`/`store-query`/SQL execution).

## 11. Conformance, fixture and checker

`tests/fixtures/index-v1/store/` is a byte-golden tiny index (3 nodes,
1 segment, 8 postings, 5 dictionary entries; identity
`eebabb0d020a6d8b73aa1f0a7bdae9859dd7ea9568c65647cea7f47539760b00`, volume
`vol-0000.hidx` 429 bytes / SHA-256
`7d918c55c127d8f278a1eccd8a8a92b30acab2192c2b2e388cebf5635f5a4bad`; manifest
857 bytes). `tests/fixtures/index-contract.json` records: golden file
hashes/sizes, the canonical identity values, tokenizer golden vectors, 33
query contracts (`and`, `phrase`, `near`, `score`; hits/offsets/scores,
order, duplicates, cross-script/CJK, gaps and non-adjacent positions) and 33
negative mutation descriptions.

`python -B -X utf8 tests/check_index.py` validates the fixture end-to-end
independently of the C code: strict JSON, closed keys, identity and
definition recomputation, source digest/fingerprint, header/dictionary/
directory hashes, per-slice head and full checksums, full decode versus a
Python re-tokenization of the source nodes, and all query contracts.
`--self-test` repeats the fixture plus 33 mutations (each applied to a fresh
copy; expected error category/reason prefix) — 34 checks. `--store DIR
[--decode]` validates any live store (the `--decode` pass itemizes every
slice and re-tokenizes the source; use it for fixtures/small stores, and
`holotheca index verify --deep` for multi-gigabyte stores).

C tests: `repos/holotheca-components-base/tests/test_index_{codec,reader,
merge,mount}.c` cover E02–E05; `holotheca index …` / `store-query` / `sql
--backend` cover E06; `repos/holotheca-conformance/tests/index-parity.ps1`
and `bench-full.ps1` cover parity and the full-corpus benchmark.

## 12. Out of scope / known boundaries

* No ranking, BM25, phrase slop scoring or tokenizer model changes in v1;
  duplicate query tokens in scored modes contribute per occurrence (§4).
* Non-ASCII punctuation/full-width space are tokens by the legacy tokenizer;
  no stop-word list or Unicode normalization is applied.
* The fingerprint is a fast freshness hint, not a cryptographic boundary;
  authoritative checks hash the whole source.
* Volume physical names, generation names, timestamps and generator strings
  are not identity. Concurrent writers are serialized by the caller (tests
  do not claim multi-process build locking beyond the atomic registry swap;
  a failed swap leaves the old registry authoritative).
* An index directory is relocatable across stores/environments with the same
  `nodes.jsonl` content and compatible binding: copy only the instance
  directory (manifest + volumes), mount it, and the binding/source are
  revalidated. The registry `created_utc` and source `mtime_ns` are not
  compared across environments.
