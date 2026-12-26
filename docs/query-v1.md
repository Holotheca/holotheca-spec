# Holotheca read-only SQL and table interface (query v1 draft)

Status: prototype implementation in `holotheca-components-base` (`holo/query.h`)
and wired into `holotheca sql` for single files.  It is an additive component C
API; it does not change plugin ABI 4, Holobundle v1, Store or any file format.

## Sources

The CLI accepts one explicit read-only source and optional attached sources:

```powershell
# Holobundle (the existing Store-directory SQL path is unchanged)
holotheca sql shenbao.holobundle "SELECT COUNT(*) FROM articles"
holotheca sql shenbao.holobundle --lines "SELECT article_id, year FROM articles LIMIT 10 OFFSET 20"
holotheca sql shenbao.holobundle "EXPLAIN SELECT article_id FROM articles WHERE article_id = 'sb-4902497-p001-a001'"

# CSV/TSV: first row is the header, every value is TEXT
holotheca sql recipes.csv "SELECT year, COUNT(*) FROM recipes GROUP BY year"

# JSON array/object or JSON Lines (.jsonl/.ndjson): objects become rows
holotheca sql items.json "SELECT id, name FROM items WHERE active = 1 ORDER BY id"
holotheca sql rows.jsonl --attach a=items.json "SELECT r.label, a.name FROM main.rows r JOIN a.items a ON r.id = a.id"

# Multiple files in one query: primary source gets alias `main`, attached
# sources use their alias.  Both sides may come from different files/formats.
holotheca sql main.holobundle --attach aux=other.holobundle `
  "SELECT a.year, COUNT(*) AS total FROM main.articles a JOIN aux.issues b ON a.issue_id = b.issue_id GROUP BY a.year ORDER BY a.year"

# Store directories (prototype): a Store primary enters the unified engine
# when at least one --attach or --store-unified is given; otherwise the
# existing Store SQL path is unchanged.  Store directories can also be
# attached to file primaries.
holotheca sql data/stores/shenbao-100 --store-unified `
  "SELECT type, COUNT(*) AS n FROM nodes GROUP BY type ORDER BY type"
holotheca sql data/stores/shenbao-100 --attach z=data/stores/anchors `
  "SELECT n.type, COUNT(*) AS n FROM main.nodes n JOIN main.edges e ON n.id = e.src GROUP BY n.type ORDER BY n.type"
holotheca sql items.holobundle --attach s=data/stores/shenbao-100 `
  "SELECT n.id, n.type FROM s.nodes n WHERE n.type = 'issue' ORDER BY n.id LIMIT 5"
```

The Store prototype exposes `nodes(id, type, <props columns...>)` and
`edges(src, label, dst, <edge props columns...>)`.  `--store-unified` makes a
Store directory the primary source of the unified catalog without requiring
an attachment (tables `nodes`/`edges`), and cannot be combined with `--units`
or `--backend`.  A Store primary with attachments uses `main.*` for the Store
tables.  `nodes` property columns are the union of property
keys discovered by scanning the Store at catalog-add time (sorted by key).
A key with any string value is TEXT; otherwise a key with any real value
(alone or mixed with integers) is REAL; integer-only keys are INTEGER.  In
TEXT columns, integer values render as decimal text and real values as
`%.17g`; REAL columns cast integer values to double.  Keys colliding with
`id`/`type`/`src`/`label`/`dst` are named `prop_<key>` with `_` suffixes if
still ambiguous.
Properties whose values are only booleans/arrays/objects are not exposed;
such values in otherwise exposed columns are NULL.  Edge property columns use
the same discovery/type/name rules after the base `src,label,dst` columns;
edge properties use `index/edge_props.jsonl` when present; a writable Store
rebuilds a missing/stale/corrupt edge property index on open, while a read-only
snapshot falls back to scanning if it is unusable.  When a Store has a loaded property index
(`index/props.jsonl`),
equality predicates on `nodes` property columns use it; `nodes.id` uses the
Store id lookup, `nodes.type` uses `index/node_types.jsonl` when loaded (built
by `store-index`; a writable non-lazy Store rebuilds a missing/stale/corrupt
type index on open, while read-only or lazy Stores fall back to scanning), and
`edges.src`/`edges.dst`/`edges.label` equality uses the
Store edge index when `index/edges.idx` is loaded (current v3 stores the
by-label order after by-src/by-dst; v1/v2 caches are rebuilt).  The
derived property/type/edge-property index loaders verify the source digest
and sort out-of-order entry lines before binary-search use.  The
single-candidate probe is only applied
when the match count fits the executor's one-row probe buffer; otherwise the
executor falls back to a full scan, and no index is claimed for unsupported
operators/columns.  REAL columns use the property index's `r` entries and match
JSON INTEGER values with equal numeric value as well; an index without real
entries (for example an older index) falls back to scanning for REAL columns,
and TEXT columns containing real values also scan.  EXPLAIN
reports `access: "store_index"` with plan
`Store index lookup on <table>.<column>` (or `full_scan` when falling back);
when a Store text index is loaded for the queried property, `MATCH`/`PHRASE`/
`NEAR` on that `nodes` text column use the Store text index and report
`access: "store_text"` with plan `Store text index <fn> predicate on
<table>.<column>`; an unusable/degraded/stale index or another column falls
back to the generic row scan.  Rows otherwise scan through HoloStore's
snapshot or lazy readers.  Store tables support optional `--evidence` (see
below). The prototype is aimed at
modest Stores and at cross-source
joins; the pre-existing Store SQL path remains the compatibility path for
directories without attachments.

`holotheca-zim` maps a `.zim` archive's entries to the same query engine as the
virtual tables `zim_entries`, `zim_links` and `zim_image_refs` (prototype; see
the `holotheca-driver-zim` README).  The optional dynamic driver lets the
unified CLI query a `.zim` or split `.zimaa` primary source directly:
`holotheca sql sample.zim --zim-driver .\holotheca-zim-driver.dll "SELECT ..."`.
Split archives use the official `name.zimaa`, `name.zimab`, ... parts; pass
either the logical `name.zim` (when no regular single-file `name.zim` exists)
or the first part `name.zimaa`; the driver reads the concatenated logical
stream and reports errors for missing middle or empty parts.
With a ZIM driver built with optional search support, `--zim-search QUERY`
(optionally `--zim-search-limit N`, `--zim-search-offset N`,
`--zim-xapian-adapter PATH`) registers a materialized
`zim_search(rank,score,path,title,snippet,entry_index)` table from a
user-supplied, GPL-isolated adapter; no adapter is loaded without this explicit
option.  `--zim-search-offset N` skips the first N adapter hits (default 0,
`offset+limit <= 10000`) and the materialized `rank` remains the absolute
1-based adapter rank (`offset+1` onward).  `entry_index` is NULL for paths not
present in the archive;
rows whose path resolves to an archive entry support `--evidence` with
`source.format="holo.zim.search.v1"`, the archive UUID/package/path/size, the
resolved entry object ID and `primary_key="path"`; ghost hits are rejected
under `--evidence`.  Scores are adapter relevance only.
With `--attach alias=file.zim` (or `alias=file.zimaa`), ZIM tables
(`alias.zim_entries`, etc.) can
also participate as the attached side of a cross-source join against a
Holobundle/CSV primary, or files can be attached to a ZIM primary.  Multiple
ZIM handles are supported; JOIN supports up to three JOINs (four tables) per
statement, and `--evidence` covers single tables as well as two-, three- or
four-table INNER JOINs.
`holotheca-duckdb` exposes each Holobundle table as a streaming DuckDB table
function/view without importing the data (prototype; optional executable).
Optional virtual-table providers (current ZIM driver ABI 2) may implement the
host `prepare` hook and a needed-column mask: `prepare` runs only for tables
referenced by the statement, and for single-table non-evidence queries without
`SELECT *` the host marks columns referenced by projection/WHERE/GROUP
BY/HAVING/ORDER BY/aggregates. Unselected virtual columns may be left empty
and are never observed; evidence, joins and `SELECT *` keep all columns.
The ZIM driver uses this to defer `zim_links`/
`zim_image_refs` HTML extraction until either table is referenced and to avoid
reading cluster offset tables for `zim_entries` queries that omit
`size_bytes`.  Virtual providers may also expose `index_probe` for exact
equality pushdown and `read_row` for non-sequential index candidates; a probe
may report `usable=0` to force a semantics-equivalent scan.  For ZIM,
`zim_entries.entry_index = N` and a `path` value unique across all namespaces
use `virtual_index`; absent paths return zero rows, while a path present in
multiple namespaces falls back to `full_scan`.  An exact one-byte
`namespace = 'C'` predicate uses the sorted directory's contiguous namespace
range as `virtual_index`.  A probe's `count` may exceed its initial one-row
buffer; the host then asks again with `count` rows, and drivers unable to
provide the full candidate set on that second call must leave `usable=0`.
Exact non-negated `IN (literal, ...)` lists use the same probe for each literal;
the host unions and sorts/deduplicates the row indices, or falls back to a
semantics-equivalent scan if any literal cannot be indexed.  For ZIM this makes
`namespace IN ('C','M')`, `path IN (...)`, and `entry_index IN (...)` use
`virtual_index`.  Exact `title` predicates use a lazily built, per-table sorted
in-memory directory title index (bounded to 2,000,000 entries; duplicates
return all matching rows); very large archives or embedded-NUL title values
fall back to scan.  Exact `mime_type` predicates use a separate lazy sorted
MIME index (same 2,000,000-entry bound, including empty redirect MIME strings)
and return every matching row.  Exact `is_redirect = 0/1` and
`redirect_target = '...'` use a lazy redirect index (plain/redirect row lists
and direct target paths sorted for lookup, same entry-count bound).
`archive_uuid = '...'` returns all rows when it equals the archive UUID and an
empty set otherwise.  Exact `object_id = 'holo:zim:<uuid>/<ns>/<path>'` verifies
the UUID prefix and reuses the exact path lookup plus namespace filter; foreign
UUIDs, malformed IDs, and absent paths yield zero rows.
Exact `size_bytes = N` uses a lazy sorted size index built from full entry
metadata (cluster offset tables), bounded to 2,000,000 entries; negative N is
an empty set without building and duplicate sizes return all matching rows.
Providers may additionally expose `range_probe(column, low, low_inclusive,
high, high_inclusive, ...)`; the host collects ANDed integer-literal `<`,
`<=`, `>`, `>=`, and non-negated `BETWEEN low AND high` (both inclusive) bounds
on one column, expands bounded candidate counts with
the same cap/count protocol as equality probes, sorts candidates into scan
order, and falls back to scan when a bound is non-integer or unsupported.  ZIM
uses direct row ranges for `entry_index` and binary searches over its lazy
size index for `size_bytes`; unsupported columns still scan.

### Optional read/decompression counters

For bundle sources, the component library exposes process-wide
`HoloBundleReadStats` counters (`holo_bundle_read_stats_*`).  A successful
block cache miss increments `blocks_loaded`, `block_header_bytes` (24 per
block), `stored_payload_bytes` (compressed payload read), `raw_block_bytes`
(uncompressed block size), and either `raw_blocks` or `compressed_blocks`;
cache hits are counted separately and do not add byte volume.  The CLI and
the optional DuckDB bridge honor `HOLO_SQL_IO_STATS=1` by emitting one
`{"io_stats":{...}}` line to stderr after the query; stdout is unchanged.
Counters are per process, reset by the query hooks, and are diagnostic only.

## Grammar

```
[EXPLAIN] SELECT [DISTINCT] <item>[, ...]
FROM <table> [[AS] alias] [[INNER] JOIN <table> [[AS] alias] ON <expr>]...
[WHERE <expr>]
[GROUP BY <expr>[, ...]]
[HAVING <expr>]
[ORDER BY <expr> [ASC|DESC] [NULLS FIRST|LAST][, ...]]
[LIMIT n [OFFSET m]]
```

* One statement per call; trailing semicolons are accepted.  Any other
  statement, `INSERT/UPDATE/DELETE`, DDL, `ATTACH`, file-reading functions and
  subqueries (`SELECT`/`EXISTS`) are rejected.  There is no SQL-level
  path, network or extension access.
* Expressions: integer/real/`'text'`/`NULL`/`TRUE`/`FALSE` literals, column and
  table-alias references, unary `+ - NOT`, arithmetic `+ - * / %` with SQL
  NULL propagation and integer division, comparisons
  `= != <> < <= > >=`, three-valued `AND/OR/NOT`, `IS [NOT] NULL`,
  `||` string concatenation (NULL propagates; non-text operands convert to text;
  binds tighter than `+`/`-` and looser than `*`/`/`),
  `[NOT] BETWEEN`, `[NOT] IN (...)`, `[NOT] LIKE ... [ESCAPE 'c']` (`%` any
  sequence, `_` one UTF-8 code point, ASCII case-insensitive; ESCAPE must be a
  single UTF-8 character string and makes the following pattern character literal;
  an empty ESCAPE string disables escaping like SQLite),
  `[NOT] GLOB pattern` (case-sensitive shell wildcard match: `*` any sequence,
  `?` one UTF-8 code point, `[abc]` / `[a-z]` / `[^...]` ASCII character
  classes; NULL input or pattern returns NULL),
  `IS [NOT] NULL`, `IS [NOT] TRUE|FALSE|UNKNOWN` (three-valued truth match),
  `IS [NOT] DISTINCT FROM` (null-safe equality/inequality),
  searched
  `CASE WHEN cond THEN value ... [ELSE value] END` and simple
  `CASE operand WHEN value THEN result ... [ELSE fallback] END`
  (short-circuit evaluation; simple form compares operand with each WHEN
  using SQL `=`), and
  `CAST(expr AS INTEGER|TEXT|REAL|NUMERIC|BLOB)` (`BINARY` is a BLOB alias).
  Blob literals use SQL syntax `X'hex digits'` (an even number of hexadecimal
  digits; invalid digits/unterminated/odd length are syntax errors).
* Scalar functions: `COALESCE`, `IFNULL`, `TYPEOF`, `LOWER`, `UPPER`,
  `JSON_EXTRACT(json_text,path)` / `JSON_VALUE(json_text,path)` (optional
  leading `$`, then `.key`, `[index]` (negative indices count from the end;
  SQLite `$[#-1]` is also accepted and `$[#]` yields NULL) and
  quoted-key steps such as `."quoted key"`, `["quoted key"]` or `['quoted key']`;
  missing keys/indices return NULL,
  scalars keep their SQL type, nested arrays/objects return compact JSON TEXT;
  a final `.*` or `[*]` expands an object/array to a compact JSON array of its
  values as TEXT; invalid JSON or path is an error; `JSON_TYPE(json_text[,path])` (path defaults
  to `$`) returns one
  of `null/true/false/integer/real/text/array/object` or NULL for a missing path,
  and `JSON_ARRAY_LENGTH(json_text[,path])` returns an array length, 0 for an
  existing non-array value, or NULL for a missing path).  `JSON_VALID(json_text)` returns 1 for valid JSON,
  0 for invalid JSON, and NULL for a NULL argument.  `JSON_KEYS(json_text[,path])`
  `JSON_ERROR_POSITION(json_text)` returns 0 for valid JSON, the 1-based
  character position of the first error for invalid JSON, and NULL for NULL;
  `JSON_KEYS(json_text[,path])`
  returns the object's keys as a compact JSON array in source order, or NULL
  for non-objects/missing paths; `JSON_ARRAY(a,...)` and
  `JSON_OBJECT(key,value,...)` build compact JSON TEXT (object keys must be
  TEXT, an odd argument count is an error).  `JSON_QUOTE(value)` wraps a value
  as JSON text (strings quoted and escaped, numbers unchanged, NULL → `null`);
  `JSON_UNQUOTE(text)` removes one JSON string quoting/escaping layer and leaves
  other text unchanged; `JSON_PRETTY(json_text[,indent])` indents nested
  arrays/objects with the given indent text (default four spaces) and keeps
  scalar/empty containers compact; `JSON_PATCH(json_text,patch_json)` applies
  an RFC 7396-style merge patch (object members merge, null removes a member,
  non-object patch values replace the target) and returns compact JSON TEXT;
  `JSON_REMOVE(json_text,path,...)` removes object members/array elements
  left-to-right (`$` removes the root and yields NULL; missing paths leave the
  document unchanged); `JSON(json_text)` validates and minifies JSON and marks
  the result as JSON so JSON_ARRAY/JSON_OBJECT/JSON_SET/JSON_PATCH/JSON_REMOVE
  preserve nested JSON instead of quoting it); JSON_ARRAY/JSON_OBJECT,
  JSON_PATCH/JSON_INSERT/JSON_REPLACE/JSON_SET/JSON_REMOVE, JSON_GROUP_ARRAY/
  JSON_GROUP_OBJECT and JSON_EXTRACT object/array results carry the same JSON
  subtype (JSON_PRETTY returns plain TEXT); `JSON_SET` inserts or replaces at path/value pairs,
  `JSON_INSERT` only adds missing paths, and `JSON_REPLACE` only replaces
  existing paths (missing parent objects/arrays may be created for SET/INSERT;
  array index equal to length appends, a larger index is a no-op; `[#]` is the
  length position, so SET/INSERT append at it while REPLACE leaves it
  unchanged),
  `SUBSTR(str,start[,length])` with a negative length returns the characters
  preceding the start position (SQLite semantics),
  `LENGTH`/`LEN`/`CHAR_LENGTH`/`CHARACTER_LENGTH` (UTF-8 code point count for text,
  bytes for blob), `OCTET_LENGTH` (byte count), `ABS`, `ROUND(x[,digits])` (negative digits round left of the
  decimal point; half-way values round away from zero), `TRIM`/`LTRIM`/`RTRIM` (optional second argument
  is a UTF-8 character set to strip; default strips spaces), `SUBSTR`,
  `LOWER(str)` / `UPPER(str)` (ASCII case conversion, other UTF-8 bytes
  preserved), `REPLACE(str, from, to)`, `INSTR(haystack, needle)` (1-based UTF-8
  character position, 0 if absent), `CHARINDEX(needle, haystack)` (swapped
  argument alias of INSTR), `CEIL`/`CEILING`, `FLOOR`, `SQRT`,
  `POWER`/`POW`, `MOD(a,b)` (integer remainder, zero divisor returns NULL),
  `SIN`, `COS`, `TAN`, `COT`, `SEC`, `CSC`, `ASIN`, `ACOS`, `ATAN`, `ATAN2(y,x)`, `HYPOT(x,y)`,
  `SINH`, `COSH`, `TANH`, `ASINH`, `ACOSH`, `ATANH`, `DEGREES`, `RADIANS`
  (trigonometric/hyperbolic/angle conversion; ASIN/ACOS outside
  [-1,1], ACOSH <1, ATANH outside (-1,1) and zero denominators return NULL),
  `TYPEOF(x)` (`null`/`integer`/`real`/`text`/`blob`),
  `TRUNC(x[,digits])` / `TRUNCATE(x[,digits])` (truncate toward zero; negative
  digits truncate left of the decimal point),
  `UNICODE(str)` / `ASCII(str)` (code point of the first UTF-8 character; empty string→NULL),
  `CHAR(codepoint, ...)` (concatenate UTF-8 characters; invalid/surrogate code
  point or any NULL argument→NULL),
  `QUOTE(x)` (SQL literal text: `NULL`, numeric text, single-quoted text with
  doubled quotes, or `X'hex'` for blobs),
  `PRINTF(format, ...)` / `FORMAT(format, ...)` (format text with
  `%s`/`%z`/`%w`/`%q`/`%Q`/`%d`/`%i`/`%u`/`%r`/`%f`/`%e`/`%E`/`%g`/`%G`/`%x`/`%X`/`%p`/`%o`/`%c`/`%n`/`%%`,
  `-`/`+`/space/`0`/`#` flags, numeric and `*` dynamic width/precision,
  comma grouping for decimal integers and `%f`/`%g` integer parts, and
  SQLite's `!` UTF-8 character-based width/precision for string conversions;
  `%q` doubles single quotes, `%Q` doubles and encloses in single quotes,
  `%w` doubles double quotes; `%#q` adds `\u00xx` escapes for C0 control bytes
  (1..31) and doubles backslashes, while `%#Q` uses that escaping inside
  `unistr('...')` when a control byte is present; NULL yields `(NULL)` for `%q`/`%w`, `NULL` for
  `%Q`, empty text for `%s`/`%z`; string width/precision honors `-` and uses
  bytes without `!`/characters with `!`, with zero-padding flags ignored;
  `%c` uses the first complete UTF-8 character of the value's text form (NULL
  or empty text yields one NUL byte), measures width in characters, and a
  precision above one repeats that character; `%z` is the SQLite string
  conversion, not a `size_t` length modifier (`printf('%zu', 42)` is `42u`);
  `%p` is uppercase hexadecimal (`%#p` prepends lowercase `0x`, with zero-padding
  width applied to the hex digits); `%r` appends the English ordinal suffix
  (`st`/`nd`/`rd`/`th`) and honors sign/width/precision/zero flags; `%n`
  consumes an argument without output; unrecognized conversions stop formatting
  and retain the prefix already emitted (a lone trailing `%` is literal);
  NULL format returns NULL; uppercase `%F`/`%!F` is not a SQLite conversion
  and stops formatting with the already-emitted prefix (like `%b`);
  numeric alternate-form-2 (`%!` on
  `f/e/E/g/G`) forces a decimal point and at least one fractional digit,
  trims trailing fractional zeros, normalizes negative zero, and composes
  with sign/width/zero-padding/comma grouping; host-`printf` differences are
  documented for halfway rounding, >16 significant digits and SQLite's
  26-digit cap on huge fixed-form values; `%b` is not implemented),
  `SQLITE_VERSION()` (returns the SQLite compatibility target string
  `3.54.0`; takes no arguments),
  `HEX(x)` (uppercase hexadecimal of the UTF-8/text bytes; numeric arguments
  are converted to text first; NULL→NULL),
  `UNHEX(hex)` (decode an even-length hexadecimal string to a BLOB; invalid
  digits or odd length is an error; NULL→NULL),
  `ZEROBLOB(n)` (BLOB of n zero bytes; n<0 or NULL→NULL),
  `RANDOMBLOB(n)` (BLOB of n pseudo-random bytes; n<=0 gives empty BLOB;
  non-cryptographic),
  `GREATEST(a,...)` / `LEAST(a,...)` (compare non-NULL values with engine value
  comparison; any NULL argument makes the result NULL),
  `MIN(a,b,...)` / `MAX(a,b,...)` with two or more arguments are scalar
  comparisons (same comparison/NULL semantics as GREATEST/LEAST); with one
  argument they remain aggregates,
  `REPEAT(str, n)` / `REPLICATE(str, n)` (repeat text n times; n<=0 gives an empty string; NULL
  propagates; result size overflow is an error),
  `CONCAT(a,...)` (variadic text concatenation; any NULL argument gives NULL;
  non-text values are converted to text; result size overflow is an error),
  `CONCAT_WS(sep,a,...)` (separator between non-NULL arguments; NULL arguments
  are skipped; NULL separator gives NULL; result size overflow is an error),
  `LPAD(str,len,pad)` / `RPAD(str,len,pad)` (pad on left/right to a UTF-8
  character length; longer strings truncate to the first len characters;
  NULL or negative len gives NULL),
  `LEFT(str,n)` / `RIGHT(str,n)` (first/last n UTF-8 characters; n<=0 gives
  empty text; NULL propagates),
  `SPACE(n)` (n spaces; n<=0 gives empty text), `REVERSE(str)` (reverse UTF-8
  characters by code point),
  `CBRT` (real cube root), `PI()` and `E()` (zero-argument REAL constants),
  `RANDOM()` (zero-argument pseudo-random signed 64-bit INTEGER; not cryptographic),
  `ISNULL(x)` / `NOTNULL(x)` (return 1/0 for x IS NULL / x IS NOT NULL),
  `NVL(x,y)` (returns y when x is NULL, otherwise x),
  `NVL2(x,a,b)` (returns a when x is non-NULL, otherwise b),
  `SQUARE(x)` (returns x*x as REAL; NULL/non-numeric→NULL),
  `LIKELY(x)`, `UNLIKELY(x)`, `LIKELIHOOD(x,p)` (planner-hint compatibility
  functions that return x unchanged),
  `SIGN`, `EXP`, `LN`, `LOG`/`LOG10` (base 10),
  `LOG2` (base 2; non-positive
  logarithm input returns NULL), and `CONTAINS(haystack, needle)` for an exact bytewise
  literal substring.  String functions propagate NULL and treat an empty
  search string per SQLite-like conventions (`REPLACE` returns the original,
  `INSTR` returns 1).
  `IIF(cond, yes, no)` / `IF(cond, yes, no)` lazily evaluate only the selected
  branch, and `NULLIF(a, b)` returns NULL when `a = b` (or `a` is NULL),
  otherwise `a`.
  `CAST ... AS BLOB` converts the value to its text byte representation and
  stores it as a BLOB value (BLOB values print as `{"base64":"..."}`).  Other
  `CAST` targets use SQLite-like coercion: numeric text cast to INTEGER takes its
  leading numeric prefix (or 0 when none), TEXT renders numeric values,
  NUMERIC applies full-string numeric conversion, and NULL stays NULL.
* Aggregates: `COUNT(*)`, `COUNT(expr)`, `SUM`, `TOTAL` (like SUM but returns
  0.0 for no rows), `AVG`, `MIN`, `MAX`,
  `GROUP_CONCAT(expr[,sep])` (separator defaults to comma; text values in input
  order, skipping NULLs); `JSON_GROUP_ARRAY(expr)` (compact JSON array of
  input values in input order; NULL inputs become JSON null, `[]` when there
  are no rows);
  `JSON_GROUP_OBJECT(key,value)` (compact JSON object in input order; NULL
  keys are skipped, NULL values become JSON null, `{}` when there are no
  non-NULL keys; DISTINCT is rejected for this aggregate);
  `DISTINCT` is supported inside aggregates.  `GROUP BY` accepts multiple expressions,
  ordinals or select aliases; `HAVING` is applied before projection/order.
* `DISTINCT`, multi-key `ORDER BY` (ASC/DESC, optional `NULLS FIRST/LAST`),
  `LIMIT`/`OFFSET` (`LIMIT n, m` also accepted).  Without `ORDER BY`, order is
  scan order; a hash-join result follows probe scan order and probe matches'
  build insertion order (not a stable SQL guarantee; use `ORDER BY`).
* `JOIN` is an INNER equi hash join.  At least one equality between the two
  sides of each `ON` is required (composed with `AND`); remaining predicates and
  `WHERE` filters are applied after matching.  **Up to three joins (four
  tables) per statement** are supported: the two-table hash-join stream is
  probed against an in-memory hash table built for each additional table in
  FROM order (the first pair's build can spill when both budget options are
  set; third/fourth-table builds can chunk under an explicit
  `--hash-memory-limit`, including after the first pair spilled).  A final
  `WHERE` conjunct whose highest referenced table is that
  table is pushed before its build; cross-table residuals are evaluated at the
  latest stage that can see all referenced tables).  Self-joins with distinct aliases
  work.  Unqualified column names must be unambiguous across joined tables.
* `EXPLAIN` returns one JSON plan document without scanning rows.  Its
  `access` field is the path actually selected:
  `catalog_row_count` (unfiltered `COUNT(*)` uses the bundle catalog count),
  `hidx1` (native primary-key lookup), `htxt1` (native full-text postings),
  `full_scan` (sequential scan; also the fallback when an index is absent,
  corrupt or exceeds its workspace), or `hash_join` (with build/probe names).

## Values, types and JSON output

Values preserve the bundle's storage classes: NULL, 64-bit INTEGER, IEEE REAL,
TEXT bytes and BLOB bytes.  Column affinity (declared SQLite type) is applied to
comparison operands (for example `integer_column = '1880'` and
`text_column = 1880`), while arithmetic/aggregates coerce numeric text as
SQLite does.

Default output is one compact JSON array followed by a newline; `--lines`
emits one JSON object per line.  The key is the select alias, otherwise the
column name, otherwise the lowercase function/aggregate name (`count`, `sum`,
`avg`, `min`, `max`, `match`) or `expr` for other expressions.

* INTEGER prints as an exact decimal JSON number (full int64 precision).
* REAL prints `%.17g`; NaN/Infinity cannot be represented and fail explicitly.
* TEXT is JSON-escaped byte-for-byte; embedded NUL becomes `\u0000` and remains
  distinct from NULL and empty TEXT.  Bytes that are not valid UTF-8 fail
  explicitly and are never replaced, truncated or converted to NULL.
* BLOB prints as `{"base64":"..."}`, matching `holotheca bundle get`.

Streaming results are written as rows are produced.  If a failure or consumer
cancellation occurs after rows were emitted in normal JSON mode, the CLI
closes the partial output as a valid JSON array (`]`) and still exits
non-zero; it emits nothing if no row had been emitted.  Callers must check the
exit status before treating any output as complete.  A failed stdout write
(for example a closed consumer pipe) stops scanning, releases the cursor, emits
an `sql: output write failed` diagnostic on stderr, and exits non-zero; callers
must never treat partial streamed bytes as a successful result.
`--abort-after N` stops
after N rows with a non-zero exit and releases the cursor; the same option is
also honored by legacy Store SQL (normal JSON and `--lines`).  `N = 0` emits
an empty JSON array in normal mode and zero JSONL lines in `--lines` mode.
EXPLAIN counts as one row.  `LIMIT N` stops scanning as soon as enough rows
are available (unless grouping/ordering requires the full input).

## NULL, grouping and ordering rules

* NULL comparisons are UNKNOWN; `WHERE`/`HAVING` keep only TRUE (`NULL` and
  FALSE are dropped).  `AND/OR/NOT`, `IN`, `BETWEEN` and `LIKE` follow
  three-valued logic; `NOT IN` with a NULL list member yields UNKNOWN when no
  match is found.
* Integer and equal-valued REAL compare numerically; stored type is still
  preserved on output.  NULL sorts before all non-NULL values by default for
  ASC and after them for DESC (SQLite defaults); `NULLS FIRST`/`NULLS LAST`
  override this per order key.
* Grouping uses canonical NULL-safe keys, so NULL is one group (unlike the old
  Store-only engine which skipped NULL group keys).  `COUNT(*)` counts rows;
  other aggregates ignore NULL.  `SUM` without non-NULL input is NULL, `COUNT`
  is 0; a global aggregate over an empty table returns one row, while
  `GROUP BY` over an empty table returns no rows.  Integer `SUM` overflow is
  an explicit error.
* `COUNT(*)` over one table with no WHERE/GROUP/HAVING/JOIN reads only the
  catalog `row_count` (verified by bundle metadata; use `bundle verify` for a
  deep data check).  Every filtered count/evaluation applies the predicate to
  actual decoded rows.

## Native index integration

For a single-table bundle query, top-level AND conjuncts are inspected:

* `column = literal` on a column with a native `hidx1` primary-key index uses
  that index after checking the descriptor digest and key/type binding.
  The index is verified to completeness for blobs up to 256 MiB; a damaged or
  oversized index falls back to an equivalent full scan.
* `MATCH(column,'q')`, `PHRASE(column,'q')`, `NEAR(column,'q',k)` on a
  column with a native `htxt1` full-text index use postings via bounded block
  reads (whole small indexes are digest-checked; very large blobs are read
  through the logical block/CRC reader).  `MATCH` is token AND, `PHRASE`
  requires consecutive ordered tokens (overlaps included), `NEAR` requires all
  query tokens to fit in a token-position window of size `k`.  Tokenization is
  the WP05/htxt1 byte-aware tokenizer (ASCII alnum runs lowercased and capped
  at 15 bytes, each non-ASCII code point one token, offsets by byte).
  Missing/corrupt/oversized indexes or over-cap postings fall back to the same
  tokenizer over row values; semantics are preserved and the fallback is
  reported as `full_scan` in EXPLAIN.
* `CONTAINS(column, 'text')` and `LIKE` are literal scans, distinct from
  token-based MATCH/PHRASE/NEAR.  They are never answered by the full-text
  index.
* `EXPLAIN` shows the actual access path.  Store-directory SQL continues to
  use its existing property/text/edge/type-index planner; a type equality
  reports `access: "type_index"` when `index/node_types.jsonl` is loaded.

## Phrase previews and counts (v0.4.0)

Use `PHRASE` in the filter to retain full-text index selection. The following
scalar functions operate on the original text of each result. They use the
same tokenizer and 15-byte ASCII token limit as `PHRASE`.

```sql
SELECT article_id, SNIPPET(content, '康熙字典', 12) AS excerpt,
       PHRASE_COUNT(content, '康熙字典') AS hits
FROM articles WHERE PHRASE(content, '康熙字典') LIMIT 5
```

* `SNIPPET(text, phrase [, radius])` brackets the first match and includes up
  to `radius` Unicode code points on each side. The radius defaults to 24 and
  accepts integers from 0 to 4096. An ellipsis marks each truncated edge.
  A missing match returns NULL. The full matched span is always included.
* `HIGHLIGHT(text, phrase)` returns the full text with matches in square
  brackets. Overlapping spans share brackets. Adjacent spans remain separate.
  A missing match returns the text unchanged.
* `PHRASE_COUNT(text, phrase)` counts all matches, including overlaps, and
  returns zero if there are none. For example, `PHRASE_COUNT('人人人','人人')`
  returns 2 while `HIGHLIGHT('人人人','人人')` returns `[人人人]`.

Both operands must be TEXT. A NULL argument yields NULL. A non-NULL phrase
without tokens is an error. Original case and separators are preserved, so
`SNIPPET('a New-York map','new york')` returns `a [New-York] map`.
Markers are plain text and existing brackets are left intact. For machine
verification, use `--evidence` with a matching `WHERE PHRASE(...)` predicate.
Its byte ranges refer to the original column. These scalar functions alone
do not add evidence ranges. They tokenize the entire value on each call,
even when the requested excerpt is short.

## BM25 ranking

`BM25(column, 'query')` is a corpus-level projection for a single-table
Holobundle query over one TEXT column.  It is rejected with a clear error
outside a top-level SELECT projection, with JOIN/GROUP BY/HAVING/DISTINCT or
aggregates, or for a non-Holobundle/non-TEXT table.  Its statistics (`N`,
`avgdl`, per-term `df`) are computed by the executor over the complete fixed
column before WHERE, LIMIT or OFFSET, so a filtered/limited result has the
same scores as the full result.  The default parameters are `k1=1.2`,
`b=0.75` with natural logarithms; duplicate query terms are scored once;
terms missing from the document contribute zero.  `N` counts non-NULL rows
including empty text, and NULL rows have a NULL score.  When `N == 0` or the
whole column has zero tokens the result set is empty.

```sql
SELECT id, BM25(body, '上海') AS score FROM docs ORDER BY score DESC
```

With a BM25 projection and no ORDER BY, results are ordered by `score DESC`
and then by primary-key columns ASC (row index when there is no primary key).
An explicit ORDER BY overrides display ordering; primary-key columns are
still appended as the stable tie-break before the input row ordinal.  The
T01 baseline computes statistics with a bounded full scan, has no derived
cache (`cache_hit=false`) and never writes the bundle.  `EXPLAIN` reports
`rank_access:"bm25_scan"`, `stats_scope`, `analysis_id`,
`analysis_digest`, `elapsed_ms`, `cache_hit`, `candidate_count` (null until
execution), `k1`, `b`, and a `bm25` object with `N`, `dl_sum`,
`avg_docs_len` and the `df` map of distinct query terms.

`MATCH_ANY(column, 'query')` is an additive boolean predicate (it uses the
same syntax validation as MATCH) that is true when at least one distinct
query token occurs.  The `holotheca search text` command uses it for its
default OR candidate set and `MATCH` for `--all-terms`.

```powershell
holotheca search text sample.holobundle --table docs --column body `
  --query "上海" --rank bm25 --top 10 --evidence
```

`search text` reuses the same executor ordering.  In T01 it supports a single
Holobundle, `--rank bm25`, profile `original` (other profiles return
capability unavailable until T02), `--top`, `--all-terms`, `--lines` and
`--evidence`.  With `--evidence` the row's evidence is
`holo.query.evidence.v2`: it adds `source.repo`, `analysis`
(`holo.analysis.v1:original` and its sha256 digest), `score`
(`channel`, `value`, `rank`), `hits` (`returned`, `total`, `truncated`,
`range_cap`), per-range `hit_kind` plus the aligned `hit_kinds` array, and
`integrity`.  Legacy `--evidence` v1 output is byte-for-byte unchanged.

## Unicode analysis profiles

`holo/text_analysis.h` exposes selectable analysis profiles over valid UTF-8:
`original` (identity mapping; legacy htxt1 byte tokenization remains the
default query path), `nfc` (Unicode NFC, case-sensitive) and `compat` (NFKC,
full default case folding, then NFC).  The data is frozen at Unicode 16.0.0
from CPython 3.14.8 `unicodedata`; each profile has a canonical config JSON
digest (`sha256:19b6909f…` / `sha256:6091a863…` / `sha256:e9a40dfd…`).
`holo_text_analyze` returns analyzed UTF-8 plus per-code-point original byte
intervals; `holo_text_map_range` maps analysis byte ranges back to merged
original ranges with `EXACT`, `ENCLOSING` or `NONCONTIGUOUS` flags.  Empty
input is valid; embedded U+0000 maps normally; invalid UTF-8 is rejected
with `invalid UTF-8 at byte N`.

`unicode-words-v1` treats CJK/kana/Hangul/Bopomofo word code points as
single tokens (combining marks attach), other L/N/M code points as maximal
runs, and all other categories as separators.  New profiles compare complete
token values rather than the legacy 15-byte prefix, so `Straße` matches
`STRASSE` and `ﬁ` matches `fi` only under `compat`.  NFC does not enable
width/case folding (`ＡＢＣ` does not match `abc`).

The unified query surfaces accept a text profile additively:

```powershell
holotheca search text sample.holobundle --table docs --column body `
  --query "abc" --profile compat --rank bm25 --top 10 --evidence
holotheca sql sample.holobundle --text-profile nfc `
  "SELECT id, HIGHLIGHT(body,'é') AS h FROM docs WHERE PHRASE(body,'é')"
```

For `nfc`/`compat`, MATCH/PHRASE/NEAR, BM25 statistics/scoring,
SNIPPET/HIGHLIGHT/PHRASE_COUNT and evidence ranges all use the same profile
and return original-byte ranges.  The legacy htxt1 native index is skipped
when a new profile is selected; `EXPLAIN` reports `full_scan` and the detail
`htxt1 index skipped: analysis profile mismatch`.  Evidence v2 analysis
fields carry the selected profile name, id `holo.analysis.v1:<profile>` and
its config digest.  No derived cache/index exists for new profiles yet.

## Traditional/simplified canonicalisation

`holotheca search text ... --transform tradsimpl --dict <tsv>` and
`holotheca sql ... --transform tradsimpl --dict <tsv>` apply a local
`holo.tradsimpl.v1` TSV dictionary to both documents and queries before
tokenization.  Rules are matched left-to-right with longest phrase first,
then single-character rules; unmatched text is copied unchanged.  `t2s`/`both`
rules are applied, `s2t` rules are ignored (no unconditional one-to-many
expansion).  The dictionary SHA-256 is reported as `rules_digest`; evidence
v2 adds `analysis.transform:"tradsimpl"` and the combined analysis digest
includes the transform config.  Missing dictionary resource is a capability
error (`E_CAPABILITY_UNAVAILABLE`), never silent off.  Only a small sample
dictionary fixture is bundled; full regional conversion is not claimed.

## Fuzzy edit-distance retrieval

`LEVENSHTEIN(a,b)` is a read-only SQL scalar over Unicode code points
(insert/delete/substitute cost 1; NULL propagates; 4096-code-point and
4,000,000-cell budgets; `--text-profile nfc|compat` normalizes arguments).
`MATCH_FUZZY(col,'query',threshold)` and `FUZZY_DISTANCE(col,'query',
threshold)` compare complete analyzed tokens with threshold 0, 1 or 2.
`holotheca search text ... --fuzzy 0|1|2` is opt-in (off by default), uses
length-difference pruning, banded DP and early termination, and orders by
distance asc, BM25 score desc, primary key asc.  Candidate matching is
exhaustive (no top-k truncation).  Evidence v2 ranges keep original bytes
with `hit_kind:"fuzzy"`; the distance is available through the `fdist`
projection.  Use `--max-rows` or `--timeout-ms` to bound a text search. To accept
incomplete output, pass `--allow-partial` and check `partial` before
consuming the results. Edit-distance limits can still fail the query.

## Federated multi-source search

`holotheca search sources <manifest.json> --query Q` reads an explicit
`holo.sources.v1` manifest (`sources.schema.json`: repo, package, relative
path, table, column, key, catalog_sha256, file_size).  Each Holobundle source
is opened read-only, bound to its expected package/catalog/file identity, and
scanned; global N/dl_sum/df are accumulated over all participating sources and
BM25 scoring is applied once globally.  Results keep repo/package/path/
catalog digest/table/column/key/row_index/text provenance; `--group-by-content`
returns one row with a complete `sources` list.  `snapshot_id` binds source
versions, query and configuration; `--page-token`/`--offset` provide stable
paging.  Missing/bad sources fail the call by default; `--allow-partial`
lists excluded sources/reasons and marks `partial:true` (no valid source
still fails).  `--profile`, `--dict` and `--fuzzy` apply per source.  Use
`--cache-dir <directory>` to cache completed sources by content identity.
A partial response has a null snapshot ID. Discard its offset and any
earlier token when restarting. A failed paging request distinguishes
cancellation, exhausted work, timeout and an incomplete source set.
A configured step limit alone does not indicate exhaustion. Discard older
tokens and offsets when upgrading to the v5 snapshot format in v0.4.1.
Source caches now use version 3 and are rebuilt on demand.

For multi-source and native synonym searches, `row_index` is the zero-based
position in the source table. Skipping a NULL value does not renumber later
rows. This also applies to grouped source references and cached results.
Native synonym search returns each distinct contributing rule ID as a
separate JSON string in `rule_ids`. Punctuation is part of the ID.
Equivalent alternatives retain the highest applicable weight.

## Memory and known prototype limits

* A single row result buffer must hold one JSON object (CLI allocates 16 MiB
  per row); larger rows fail with an explicit "output buffer is too small".
* Projection is evaluated only for selected columns, but Holobundle's row-wise
  record still decompresses all blocks touched by a scan; there is no columnar
  cache yet.  CSV/TSV is loaded into the existing `HoloTable` row index.
* JSON/JSONL is a prototype in-memory provider: the column set is the union of
  object keys; null/bool/integer/string/real map to NULL/INTEGER/INTEGER/TEXT/
  REAL (a column with any INTEGER and REAL values is declared REAL).  Nested
  arrays/objects are exposed as TEXT containing compact JSON with object key
  order preserved.  Files over 512 MiB, more than 4096 columns or strings over
  1 MiB are rejected explicitly.  JSON numbers with a fraction or exponent use
  IEEE-754 double precision; non-finite overflow is rejected.
* Small-window `ORDER BY ... LIMIT n` keeps only the best `offset+limit` rows
  (top-N) in memory instead of materializing the whole result.  A
  non-`DISTINCT` unbounded `ORDER BY` (including aggregated `ORDER BY`) uses
  an external merge sort: rows are
  buffered as sort keys plus already formatted JSON up to a byte budget
  (default 64 MiB, `--memory-limit BYTES` / `HoloQueryOptions.memory_limit_bytes`)
  and, when the budget is exceeded, sorted runs are spilled to an explicit
  `--temp-dir DIR` / `temp_dir` and k-way merged with a bounded heap.  Without a
  temp directory an overflow is an explicit error suggesting top-N `LIMIT` or a
  spill directory; no implicit temp location is used.  Run files are removed
  when the cursor closes (including cancellation/errors); a hard process kill
  can leave `holosort-*.tmp` files in that directory.
  When more than 128 runs accumulate, groups of up to 128 runs are first merged
  into larger runs in additional bounded passes, so the final k-way merge opens
  at most 128 run files at once (avoiding OS open-file limits for very small
  memory budgets or millions of rows).  The sort result is
  produced as JSON strings, so optional evidence envelopes survive spilling.
  Aggregated non-`DISTINCT` result rows are also sent through this bounded
  sorter (small results stay in its in-memory buffer; GROUP BY hash state
  itself is in memory unless partitioned spill is enabled as described below).
  A large top-N window whose estimated row count
  exceeds `max(4096, budget/128)` falls back to the external sorter; smaller
  windows keep the in-memory top-N buffer.  `DISTINCT` ordering without a
  temp directory and aggregate-internal `DISTINCT` sets remain in-memory only.
  A `SELECT DISTINCT ...` (aggregated or non-aggregated) without `--evidence`,
  when an explicit `--temp-dir` is supplied, uses the bounded external sorter
  and deduplicates adjacent
  identical JSON rows while emitting: with no `ORDER BY` the sort keys are all
  projected values (output is then sorted by projected values rather than scan
  order); with `ORDER BY`, every order item must resolve to a projected output
  column and the sorter keys are the requested order keys followed by all
  projected values as a tie-break, so the requested order is preserved and
  duplicates are adjacent.  `OFFSET`/`LIMIT` apply after deduplication.
  Without a temp dir, with evidence, or with a non-projected ORDER BY
  expression, the in-memory key-set path and its hash budget remain.  For an
  aggregated `SELECT DISTINCT`, only the result ordering/deduplication uses
  the external sorter; its GROUP BY hash state stays in memory because the
  partitioned GROUP BY input spill path is not combined with result DISTINCT.
  Typed batches are rejected for externally sorted queries (use `next`/`run`).
  `COUNT(*)` and other aggregate-only queries stream into their hash state
  without materializing input rows.
* `--hash-memory-limit BYTES` (`HoloQueryOptions.hash_memory_limit_bytes`,
  default 256 MiB) adds an explicit resource budget for in-memory hash state:
  GROUP BY group records (key bytes, representative column values, aggregate
  state shells and per-group overhead), DISTINCT result deduplication keys,
  and in-memory JOIN hash-build entries (row values, key bytes, per-entry
  overhead; the first pair's build side and all tail-table build sides).
  Crossing the budget without a spill directory fails the query for group,
  dedup and first-pair state; third/fourth-table builds can instead use bounded
  chunk replay (each tail chunk rebuilds a spilled first JOIN from source).
  Partitioned GROUP BY spill is enabled only when **both** a non-zero
  `hash_memory_limit_bytes` (`--hash-memory-limit`) and an explicit
  `temp_dir` (`--temp-dir`) are supplied for a GROUP BY query.  Input rows are
  evaluated once into typed records (group key, representative output values,
  aggregate arguments/separators preserved with their runtime types) and
  written to `hologrp-*.tmp` files in that directory.  The first pass still
  uses the in-memory hash table; on overflow the partial groups are discarded
  and the recorded inputs are partitioned by a mixed hash of the group key.
  One partition is replayed at a time; a partition that still exceeds the
  budget is hash-split again (up to 12 recursive splits).  A budget too small
  for one group, or a partition that still cannot fit, is an explicit resource
  error.  While a joined input is being scanned, JOIN hash-build entries remain
  resident and count against the shared budget.  When that input is exhausted
  for a spilled GROUP BY, the join state is released before group partitions
  are replayed.  If a JOIN partition build needs the budget while GROUP BY
  state is already resident, the GROUP BY path drops its in-memory groups to
  its already recorded spill, so the JOIN partition can be split/retried and
  both spills can cooperate.  Each partition's
  completed groups are emitted through the bounded external sorter even without
  `ORDER BY`, so a large group result is not accumulated in memory; as with
  other external-sort paths typed batches are rejected, and without `ORDER BY`
  the group emission order is unspecified.  Spill files are removed on close,
  error and cancellation; a hard process kill can leave `hologrp-*.tmp` files.
  `SELECT DISTINCT` over grouped output disables this grouped-input spill path
  (its result deduplication may still use the external sorter), and
  aggregate-internal DISTINCT sets are individually bounded but not spilled.
  The accounting is approximate: it covers group hash records and DISTINCT
  result key sets; each aggregate function's internal `DISTINCT` set is also
  individually bounded by the same value (key bytes + 24 bytes per key), but
  those sets are not summed into one shared counter with group records.
  Aggregate-state growth beyond the per-group shell (for example a very large
  `GROUP_CONCAT`) is not fully charged to the shared budget.  Top-N/order
  buffers use `--memory-limit`/`--temp-dir`.  It is independent of the
  sort-memory budget.
* Hash JOIN builds the smaller estimated side in memory for the first pair and
  builds each later table's hash side in memory; other join shapes
  (non-equi-only, more than four tables, outer joins) are rejected.
  JOIN-side candidate pushdown applies to the first pair's probe and build
  sides and to each later table's build side; residual filters are still
  applied.  A single-table primary-key equality or non-negated primary-key
  `IN (literal, ...)` `WHERE` conjunct with a usable native HIDX1 index reads
  only the union of its candidate rows (duplicates removed); a single-table
  `MATCH`/`PHRASE`/`NEAR` full-text conjunct with a usable native HTXT1 index
  reads only its posting candidate rows (exact same token semantics as a
  single-table full-text scan).  `EXPLAIN` appends the relevant
  `hidx1 primary-key index` or `htxt1 full-text index` `(N candidate rows)`
  build/probe detail; without a usable index the normal scan fallback is used.
  When **both** `--hash-memory-limit` and `--temp-dir` are supplied for the
  first two-table JOIN stage of a two- to four-table INNER JOIN without
  `--evidence` (aggregated or not), the first pair also supports partitioned
  build/probe spill.  The build scan still attempts the
  in-memory hash table while recording `(hash,row_index)` pairs in
  `holsonj-*.tmp`; on budget overflow the partial table is discarded, build
  row indices are partitioned by a mixed hash of the join key at depth 0,
  probe candidate row indices are routed to the matching partitions, and each
  partition pair is rebuilt from the original table rows one at a time.  A
  pair that still exceeds the budget is split again by deeper hash bits (up to
  12 splits).  If a split cannot separate a partition further (one child gets
  all remaining build rows, or the depth limit is reached), the executor falls
  back to bounded build chunks: it fills one hash table with as many build
  rows as fit, scans the probe partition for that chunk, clears the table, and
  continues with the remaining build rows, re-reading the probe partition once
  per chunk.  Skewed keys therefore complete correctly at the cost of repeated
  probe scans; at least one build row must fit in the budget.  Only row
  indices and hashes are stored, never a copy of the
  row data; files are removed on success, error and cancellation (a hard kill
  can leave `holsonj-*.tmp`).  Without `ORDER BY`, a spilled join's row order
  is unspecified.  A grouped JOIN can combine this with the partitioned
  GROUP BY path: the shared hash budget is split between resident
  join entries and group state; if a join partition needs the budget, group
  state falls back to its recorded spool first, and the join state is released
  when the joined input ends before group partitions are replayed.
  For three-/four-table joins the first JOIN stage uses the spill path above.
  In addition, when an explicit `--hash-memory-limit` is set (with or without
  `--temp-dir`), the third table's build is processed in bounded chunks:
  after one chunk's probe stream ends, the chunk hash is cleared, the first
  JOIN is rebuilt, and the third-table chunk continues from its next build
  row.  The fourth table's build uses the same bounded-chunk mechanism; each
  fourth-table chunk replays the entire third-table pipeline from its first
  chunk, so repeated work is the product of the two chunk counts.  This chunk
  replay can also follow a spilled first JOIN: exhausting the first-pair stream
  discards the spill partitions and rebuilds that JOIN from source for the next
  tail chunk, so spill work repeats per tail chunk.  `--evidence` joins remain
  fully in memory and continue to use only the in-memory hash build path.  A
  `GROUP BY` query can combine tail-table chunk replay with partitioned GROUP BY
  spill when `--temp-dir` is supplied; both share the same budget.
* Evidence/source-trace output is available as an opt-in JSON envelope for
  single-table non-aggregated Holobundle/CSV/TSV/JSON/JSONL queries and
  evidence-capable ZIM virtual tables, and for non-aggregated two- or
  four-table INNER JOINs using those sources; see below.

## Optional verifiable evidence output

`--evidence` (C API: `holo_query_open_ex(..., HOLO_QUERY_OPEN_EVIDENCE, ...)`
or `holo_query_run_ex`) wraps each JSON result row without changing the default
output:

```json
{"row": {"article_id": "...", "year": 1880},
 "evidence": {
   "kind": "holo.query.evidence.v1",
   "source": {"format": "holo.bundle.v1", "package_id": "shenbao",
              "catalog_sha256": "<64 hex>", "file_size": 4217037526},
   "table": "articles", "row_index": 2590, "row_record_bytes": 751,
   "row_sha256": "<SHA-256 of the raw v1 record bytes>",
   "primary_key": {"column": "article_id", "value": "..."},
   "matched_ranges": [{"column": "content", "byte_start": 96, "byte_end": 108,
                       "unit": "utf8_bytes"}],
   "access": {"path": "htxt1", "index": "htxt1"},
   "assertions": ["row_exists", "row_sha256_of_raw_record_bytes",
                  "projected_values_from_row",
                  "matched_ranges_from_row_value_tokens"],
   "limits": ["page_and_region_mapping_not_asserted",
              "similarity_is_not_provenance", "..."]}}
```

* `source` identifies the actual file read: the package id from its catalog,
  the SHA-256 of the raw catalog bytes bound by the header/footer, and the
  file size.  It is a content identity, not a remote/repository origin claim.
* `row_index` is the zero-based physical row in the bundle table; the primary
  key is included when declared (the first component for composite keys in
  this draft).  `row_sha256` hashes exactly the decoded raw row record bytes
  reported by `row_record_bytes`, so an independent reader can recompute it.
* `matched_ranges` lists spans found by re-tokenizing actual row values for
  positive top-level `MATCH`, `PHRASE` and `NEAR` conjuncts whose predicate
  was true for this row.  Offsets are zero-based UTF-8 byte offsets into the
  column's stored TEXT value; `end` is exclusive.  MATCH reports first
  occurrence per distinct query token (up to the range cap); PHRASE reports
  each consecutive token occurrence; NEAR reports covering token windows.
  `CONTAINS`/`LIKE` are literal scans and produce no token ranges.  Ranges
  under `NOT`/`OR` and after the 32-range cap are not reported.
* `access.path` is the path actually used (`hidx1`, `htxt1`, `full_scan`, ...);
  `access.index` names the native index or is `null`.
* `assertions` are the facts the envelope claims and the implementation can
  verify from the row read.  `limits` are deliberately not asserted: page or
  image region mapping, similarity/relevance as original provenance, or
  absence of content based on an index miss.  Derived relations and
  cross-repository identities are reserved for later evidence versions; absent
  fields mean unknown, never inferred.
* Evidence-capable virtual tables (the optional ZIM driver registers all three
  ZIM tables) use the same `holo.query.evidence.v1` envelope with a
  driver-specific `source.format` (`holo.zim.entry.v1`, `holo.zim.link.v1`,
  `holo.zim.image_ref.v1`), archive `package_id` and UUID `snapshot`,
  `file_path`/`file_size`, `table`, `object_id`, `relation_type`
  (`hyperlink`/`embedded_resource`/`external_reference`/`image_reference` or
  null), and a string `primary_key` (`path` for entries, `link_index` for
  derived link/image rows).  For split archives `file_path` is the first
  actual `*.zimaa` part and `file_size` is the concatenated archive size.
  Their `row_sha256` uses
  `"row_hash_basis":"canonical_row_values_v1"`: SHA-256 over the table row's
  values serialized by the engine (each value is prefixed by a 4-byte
  little-endian serialized length; null=0x00; int=0x01+int64 LE; non-integral
  real=0x02+double LE; text=0x03+u64 LE length+bytes; blob=0x04+u64 LE
  length+bytes).  This is verifiable from the row values, not a claim about
  raw archive content bytes, hence `source_content_digest_not_asserted` in
  `limits`; `matched_ranges` is empty for virtual tables.
* CSV/TSV single-table queries also support `--evidence`.  The envelope uses
  `source.format` `"holo.csv.v1"` or `"holo.tsv.v1"`, `package_id` = file base
  name, `snapshot` = SHA-256 of the entire source file bytes, actual
  `file_path`, `file_size`, and `table` = table name.  `row_index` is the
  zero-based data-row index (header excluded), `object_id` is
  `"holo:delimited:<file_sha256>#row/<row_index>"`, `row_record_bytes` is the
  raw delimited row byte length (line terminator excluded) and `row_sha256`
  hashes exactly those raw row bytes with
  `"row_hash_basis":"raw_row_bytes"`.  CSV has no declared primary key, so
  `primary_key` is `null`; `relation_type` is `null`; `matched_ranges` is
  empty.  Assertions name `row_sha256_of_raw_row_bytes`.
* JSON/JSONL single-table queries also support `--evidence`.  `source.format`
  is `"holo.json.v1"` or `"holo.jsonl.v1"`; `package_id` is the file base name;
  `snapshot` is the SHA-256 of the entire source file bytes; `file_path` and
  `file_size` describe the actual file.  `row_index` is the zero-based row
  index in the JSON array (or the zero-based non-empty JSONL object ordinal),
  `object_id` is `"holo:json:<file_sha256>#row/<row_index>"`, `primary_key`
  and `relation_type` are `null`, and `row_sha256` uses
  `"row_hash_basis":"canonical_row_values_v1"` over all table row values
  (same canonical serialization as virtual tables).  `matched_ranges` is
  empty; assertions name `row_sha256_of_canonical_row_values`.
* Store tables (`nodes`/`edges`) support `--evidence`.  `source.format` is
  `"holo.store.nodes.v1"` or `"holo.store.edges.v1"`, `package_id` is
  `"holo:store:<nodes_sha256>"`, and `snapshot` is the full SHA-256 of the
  corresponding table file: `nodes.jsonl` for `nodes`, `edges.jsonl` for
  `edges` (the SHA-256 of the empty byte sequence when a Store has no
  `edges.jsonl`).  `file_path` is the Store directory and `table` is
  `nodes`/`edges`.  `nodes` rows use
  `primary_key={"column":"id","value":<id>}` and
  `object_id="holo:store:<nodes_sha256>/nodes/<id>"`; `edges` rows use
  `object_id="holo:store:<edges_sha256>/edges/<row_index>"` with
  `primary_key=null`.  `row_sha256` uses `canonical_row_values_v1` over all
  exposed table values; `matched_ranges` is empty and `source_content_digest_not_asserted`
  remains in `limits` (raw Store content/evidence of omitted OTHER props is
  not hashed here).
* Evidence is opt-in and currently limited to a non-aggregated single-table
  query over a Holobundle, CSV/TSV, JSON/JSONL, Store `nodes`/`edges` or an
  evidence-capable virtual table, or two/three/four-table INNER JOIN between
  such sources (no GROUP BY, HAVING,
  aggregate, EXPLAIN, or DISTINCT on a JOIN; virtual tables without an
  evidence hook are not supported).  Unsupported shapes are rejected at
  open with a clear error.  `--lines` emits one envelope per line;
  `--abort-after` and the terminal `]`/non-zero-exit rules are unchanged.
  Typed batches stay typed; evidence affects JSON presentation only.
* For a JOIN the outer envelope is
  `{"row": <projected joined row>, "evidence": {"kind":
  "holo.query.evidence.v1", "query_shape": "inner_join", "sides": [...],
  "access": {"path": "hash_join", "index": null}, "assertions": [...],
  "limits": [...]}}`.  `sides` has one object per joined table in FROM order; each is
  the same single-table envelope containing that side's full source row and
  its own source identity, primary key/object ID, `row_sha256` and hash basis
  (raw record, raw CSV row, canonical JSON/virtual values, or ZIM virtual
  object).  The outer assertions include `sides_from_join_inputs`,
  `sides_hashed_against_their_own_source_basis` and
  `projected_values_from_joined_row`; limits include
  `join_evidence_has_no_single_row_primary_key` and
  `join_fulltext_ranges_not_reported` (side `matched_ranges` stay empty for a
  JOIN).  Join combination envelopes survive external `ORDER BY` spilling.
