# holobundle v1 — native single-file data package

Status: WP08/M02 frozen format. Independent of plugin ABI 4, `.holo`,
`.holoset`, volumes and history. One file contains one primary database and
all corpora/mappings that share it. No SQLite code, sidecar manifest or
extraction directory is needed to read it.

## 1. File layout

All integers are little-endian. Logical offsets are byte offsets in the
uncompressed *logical stream* produced by concatenating block payloads.
Physical offsets are positions in this file.

| Region | Offset | Content |
|---|---|---|
| header | 0 | 4096 bytes; signature, geometry, physical/logical indexes, catalog digest |
| data blocks | 4096 (`data_offset`) | consecutive physical blocks, each 24-byte header + stored payload |
| block table | `block_table_offset` | `block_count` × u64 physical offset of each block header |
| catalog | `catalog_offset` | UTF-8 JSON, `catalog_len` bytes, exact catalog SHA-256 in header/footer |
| footer | `file_size - 64` | 64-byte completion record |

### Header (4096 bytes; unused tail is zero)

| Offset | Size | Field |
|---:|---:|---|
| 0 | 8 | magic `HOLOBN1\0` |
| 8 | 4 | version = 1 |
| 12 | 4 | header size = 4096 |
| 16 | 4 | flags = 0 |
| 20 | 4 | logical block size = 65536 |
| 24 | 8 | total file size |
| 32 | 8 | data offset = 4096 |
| 40 | 8 | block count (nonzero) |
| 48 | 8 | block table physical offset |
| 56 | 8 | catalog physical offset |
| 64 | 8 | catalog length |
| 72 | 32 | SHA-256 of catalog bytes |
| 104 | 32 | SHA-256 of header bytes `[0,104)` |

### Footer (64 bytes)

`HOLOEND1` (8) · total file size (u64) · catalog offset (u64) · catalog length
(u64) · catalog SHA-256 (32). Header, footer, block table and catalog are
redundantly bound; truncation, a missing completion record, or a digest
mismatch is rejected.

## 2. Data blocks

Each block header is 24 bytes:

`HBLK1\0\0\0` (8) · codec u8 (0 raw, 1 zstd) · 3 reserved zero bytes ·
raw_len u32 · stored_len u32 · CRC-32 u32 (IEEE, of raw payload).

`1 <= raw_len <= block_size`; the logical stream is the concatenation of all
raw payloads. A reader maps a logical range through `offset / block_size`,
validates the CRC and decompresses only the touched blocks. Codec 1 must
decompress to exactly `raw_len`. Readers reject unknown codecs and oversized
compressed payloads. The producer uses zstd level 3 only when the stored frame
is smaller than the raw block; otherwise codec 0 is used. Block layout is
deterministic for identical input bytes and zstd version.

## 3. Tables and typed rows

Catalog `tables` is an ordered array. Each table has `name`, `origin`
(`primary:<source-rel>` or `auxiliary:<rel>`), `columns`, `row_count`,
`data_offset` (logical), `data_length`, and `dir_offset` (logical). Each
column has `name`, declared SQLite `type`, `not_null`, `primary_key`.

Rows are stored in observed source table scan order inside the table's
logical data range; consecutive row records are encoded as:

```
u32 value_count
repeat value_count:
  u8 tag
  0 NULL   : no payload
  1 INTEGER: i64
  2 REAL   : IEEE-754 binary64 bits
  3 TEXT   : u32 byte_length + UTF-8 bytes (empty text is length 0)
  4 BLOB   : u32 byte_length + arbitrary bytes
```

NULL is a tag, distinct from empty TEXT/BLOB; SQLite dynamic storage class is
preserved even where it differs from the declared affinity. TEXT is stored as
the exact UTF-8 bytes; invalid UTF-8 sequences use Python surrogate-escape
round-tripping and remain byte-preserving bytes tagged TEXT. Integer width is
exactly 64-bit signed; REAL bits are preserved. BLOB may contain NUL bytes.

`dir_offset` begins a `(row_count + 1)` × u64 little-endian row directory.
Entry 0 is zero, entry i is the relative logical start of row i, and the last
entry equals `data_length`. A point read seeks the two directory entries and
the record range in logical space through the block cache (64 blocks max per
handle). Deep verification checks monotonic directory ends, exact range
coverage, every value boundary/tag and `value_count == column_count`.

## 4. Catalog

UTF-8 JSON with no duplicate keys:

```
{
 "format":"holo.bundle", "version":1, "package_id":"<primary-id>",
 "block_size":65536,
 "source":{"path":"<rel-under-KnowledgeBase>","bytes":N,"sha256":"<64hex>"},
 "corpora":[{"id":"...", "name":"...", "resources":[...],
             "objects":[{"id","kind","table","key","label","layers"}]}],
 "tables":[{...see §3...}],
 "attachments":[{"name","role","logical_offset","length","sha256"}],
 "native_indexes":[]
}
```

`native_indexes` is optional metadata for derived indexes stored in the same
logical stream (the empty array means none). A `kind:"primary_key",
encoding:"hidx1", key_type:"text"|"integer"` descriptor names `table`, `column`,
`entry_count`, `logical_offset`, `length`, `entries_start`, and `sha256`.
The logical blob starts with 24 bytes: magic `HIDX1\0\0\0`, u32 version=1,
u32 kind=1, u64 entry count. Then `(entry_count+1)` little-endian u64 offsets
relative to `entries_start`, followed by that many entries. TEXT entries are
`[u32 key_len][UTF-8 key bytes][u64 zero_based_row_index]`, sorted by unsigned
bytewise UTF-8 key order (ties by row index). INTEGER entries are a signed
little-endian i64 key followed by u64 row index (16 bytes), sorted signed
numeric (ties by row index). Index bytes use normal bundle
blocks, CRCs and decompression. The index is derived acceleration only:
readers must still read rows/values from table blocks, and a missing index or
key is not an empty table or scan result. This first index is exact primary-key
lookup. Native full-text phrase indexes use the separate
`kind:"fulltext", encoding:"htxt1"` descriptor specified in §7.

Files sharing one primary database (currently `tcm-formulas` and
`tcm-disease`) are one package with both corpus entries. Metadata is retained
inside the file: `_meta/schema.json` (full source schema, indexes, relations,
row counts), `_meta/corpora.json` (complete mapping), raw corpus/mapping YAML,
and provenance JSON files. These are ordinary attachments addressed in the
same logical stream; `_meta` names are reserved for producer metadata.

## 5. Derived SQLite objects and attachments

SQLite FTS virtual tables and their `_data/_idx/_docsize/_config/_content`
shadow tables are derived, not copied as SQLite pages. Their destination is a
native package index on packages whose source declares FTS5 (17 packages in
the current corpus); six packages with no source FTS declaration retain only
`hidx1`. `bundle search` remains a separate literal UTF-8 substring scan over
stored values, including tables without htxt1. `bundle text` is the
token-based phrase query using htxt1 with the equivalent scan fallback in
§7. `sqlite_stat1`,
`sqlite_sequence` and other `sqlite_*` bookkeeping are not semantic rows and
are omitted. View SQL is retained in `_meta/schema.json`; views are not
materialized.

`sinica/sncacFtp.csv` is retained byte-for-byte as attachment
`attachments/sinica/sncacFtp.csv`. The javbus crawler log table is retained as
auxiliary table `crawl_log` inside `javbus.holobundle`, with origin
`auxiliary:javbus/crawl_log.sqlite3`; it is operational data, not a knowledge
corpus. Acquisition/audit JSON files are provenance attachments. Repository
scripts, caches, `.git` and SQLite `-wal/-shm/-journal` files are not data.

## 6. Verification and errors

Opening rejects bad magic/version/geometry, checksum failures, invalid
catalog JSON, footer mismatches, non-increasing physical block offsets,
unknown codecs, bad block CRCs and malformed table/attachment metadata. Deep
verify additionally reads every block, decompresses and CRC-checks it, checks
every directory entry and decodes every row, and reads/hashes every attachment.
Readers never create sibling files and never write the package.

## 7. Native full-text index `htxt1`

### 7.1 Descriptor and blob framing

A full-text descriptor in `native_indexes` has
`kind:"fulltext", encoding:"htxt1", table, column, logical_offset, length,
sha256, doc_count, term_count, token_count`. `length>=40`, counts are
non-negative integers, and `sha256` is the digest of the complete uncompressed
logical blob. The blob lives in the normal bundle logical block stream and is
read through blocks/CRCs; no sidecar is created. All integers below are
little-endian.

The descriptor is bound to the table and column it names: both must exist in
the catalog, and the table's actual row count must equal `doc_count` (NULL and
non-TEXT rows are counted). Deep verification and native query reject a
descriptor that names a missing table or column, or whose `doc_count` differs
from the table row count; a rejected index is never trusted for native hits.

| offset | type | header field |
|---:|---|---|
| 0 | 8 bytes | magic `HTXT1\0\0\0` |
| 8 | u32 | version `1` |
| 12 | u32 | flags `0` |
| 16 | u64 | `doc_count` = source table row count (including NULL/non-TEXT rows) |
| 24 | u64 | `term_count` = distinct token dictionary size |
| 32 | u64 | `postings_base` = absolute byte offset where posting slices begin |

Immediately after the header is `(term_count+1)` u64 offsets relative to
`dict_start=40+(term_count+1)*8`. Offset zero is zero; entry starts are
strictly increasing; the final offset equals `postings_base-dict_start`.
Dictionary entries occupy `[dict_start, postings_base)`. Each entry is
`[u16 term_len][term_len UTF-8 token bytes][u64 post_off][u32 doc_count]
[u32 occ_count][u32 posting_len]`, totaling `22+term_len` bytes. Terms are
unique and sorted by unsigned bytewise comparison. `post_off` is relative to
`postings_base`; the writer emits slices consecutively and every posting
range must lie inside the blob. `occ_count` is the sum of frequencies in the
slice. The descriptor's `token_count` field is the total of all dictionary
occurrence counts for this column.

### 7.2 Tokenization, positions, offsets and lengths

Tokenization uses WP05 `holo_index_tokenize_all` semantics:

- A maximal ASCII alphanumeric run is one token. The dictionary term is its
  first at most 15 bytes lowercased. Occurrence `length` is the full original
  run length in bytes. Digits are alphanumeric. Other ASCII punctuation and
  whitespace produce no token and do not increment position.
- Each non-ASCII UTF-8 code point is one token with its exact UTF-8 bytes.
  Non-ASCII punctuation is also a token.
- `position` is the zero-based ordinal in the complete token stream of the
  value. `offset` is the byte offset of token start in the UTF-8 value.
- Only TEXT values contribute tokens. NULL and non-TEXT contribute none;
  empty TEXT contributes none. `token_count` in the descriptor is the sum of
  emitted occurrences.

### 7.3 Posting slice

Postings encode documents in strictly increasing zero-based table row order.
Initialize `prev_doc=prev_pos=prev_off=0`. For each document with `freq>0`:
varint `doc_delta` (`row +=`, first from zero), varint `freq`, then for each
occurrence varint `pos_delta` (`pos +=`), varint `off_delta` (`off +=`), and
varint `length`. Varints are unsigned minimal LEB128 (seven payload bits,
high-bit continuation) bounded to 64 bits. Positions and offsets strictly
increase within a document. The slice consumes exactly `posting_len` bytes,
produces the declared document count and exact `occ_count`. Descriptor
`doc_count` is table row count, not the number of matching documents.
Non-minimal encodings (a multi-byte value whose final group is zero, such as
`81 00` or `80 00`) are invalid, as are truncated and overflowing encodings;
this applies to every field: document delta, frequency, position delta, offset
delta and length. Every document id must be below `doc_count`.

### 7.4 Phrase query and results

Tokenize the query with the same WP05 tokenizer. Empty/whitespace-only input
is invalid (nonzero explicit error), not match-all. Every query token must
occur in order at consecutive token positions in one document: token indices
`i, i+1, ... i+q-1` equal the query tokens. ASCII matching is case-insensitive
via lowercase tokens; ASCII separators between tokens are ignored.
Non-ASCII characters, including punctuation, are tokens and cannot be
skipped. All starts match, including overlaps when the phrase has repeated
structure. Output is ordered by row ascending then occurrence position.
Each hit carries zero-based `row_index`, `byte_start` of the first token, and
`byte_end = last_token_offset + last_token_length` using the last token's
full original run length. The span can include ignored separators: it is a
token-phrase span, not a claim that raw bytes equal the query. `--limit N`
keeps the first N ordered hits; N=0 gives `[]`. A valid phrase with no hits,
including absent dictionary terms, yields JSON `[]`, exit 0.

Native hits carry `access:"native_fulltext", index:"htxt1"`. `bundle search`
remains a distinct literal-byte substring scan, not the phrase definition.

### 7.5 Integrity, bounded reads and degraded fallback

Deep verification checks SHA-256, header counts, section/dictionary geometry
and sorted unique terms, posting varint termination, declared document and
occurrence counts, row bounds, token total and descriptors. The independent
checker also compares each occurrence term, offset, length and position
against decoded source bytes. Small queries may load the whole blob and
check its digest; large queries use bounded reads for the header, binary
search dictionary entries and only required posting slices with block CRCs.
Workspace limits may reject extraordinarily frequent postings rather than
expand unbounded memory.

HTXT1 varints are minimal unsigned LEB128 in the product decoder and the
independent checker alike; non-minimal, truncated and overflowing encodings
are rejected. Deep verification binds each descriptor to the existing table
and column and to that table's real row count, and rejects document ids that
fall outside it. A native query applies the same binding and row bound, so it
never emits a hit for a row that does not exist; when the bound fails it uses
the explicit scan fallback below (or fails clearly if the named table/column
cannot be addressed).

If the index is absent, corrupt, exceeds the query workspace, or otherwise
cannot answer, `bundle text` may scan the target column. The scan MUST apply
§7.2–7.4 exactly: ASCII case/long-run token cap and full endpoint length,
ignored ASCII separators, non-ASCII tokens, ordered consecutive positions,
overlaps, exact byte endpoints, row order, `--limit`, absent-term `[]`, and
invalid-query errors. Fallback hits are marked `access:"scan_fallback",
index:"htxt1", degraded:true`, with stderr naming the fallback reason. A
semantic mismatch must never become a successful silent empty result. If
source decoding fails or the query is invalid, return nonzero with no
successful result. Fallback never modifies the package.
