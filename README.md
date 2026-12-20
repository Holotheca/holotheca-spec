# holotheca-spec

The single source of truth for Holotheca's C ABI and on-disk schemas.

## Contents

- `include/holotheca/plugin.h` — the plugin ABI (stable C contract; the version
  is `HOLOTHECA_PLUGIN_ABI`, currently 3)
- `schema/plugin-manifest-v1.json` — plugin manifest JSON Schema
- `schema/unit-manifest-v1.json` — unit manifest JSON Schema
- `schema/object-refs-v1.json` — stable object reference JSON Schema
  (`holo.object-ref.v1`), strict and closed
- `schema/region-table-v1.json` — region table JSON Schema
  (`holo.region-table.v1`), strict and closed; block-only precision (A03)
- `docs/unit-format-v1.md` — unit 磁盘格式、校验规则与 `.holo` 归档规范
- `docs/conformance-levels-v1.md` — unit 一致性等级 L0–L5 及各等级检查方式
- `docs/abi-v2.md` — 插件 ABI v2（历史）：符号、结构体布局、所有权、错误码、档位
- `docs/abi-v3.md` — 插件 ABI v3：新增 `read_at`，HoloHostApi 32 → 40 字节
- `docs/abi-v4.md` — 插件 ABI v4（契约已固定，B1 起实现）：`file_size`、
  `HoloCall.cursor`、`HoloResult.cursor/flags/reserved`、分块续取状态表、
  错误映射、`search.v2` 分块编码
- `docs/ops-v1.md` — 数据面 op 的二进制布局（get_page / filter / probe / read）
- `docs/search-v2.md` — `search.v2` 的字段、语义与冻结样例（实现随 ABI 4）
- `docs/object-refs-v1.md` — 对象与引用契约 v1（K1）：四种身份（仓库/对象/内容摘要/
  快照）、`holo.object-ref.v1` 规范引用与拒绝规则、Node/Facet 与索引去重、逻辑
  UTF-8 字节区间、图像坐标系/矩形/裁剪摘要与块级精度、来源边与读取依赖、外部导入与
  插件单次调用、旧数据映射、所有权/生命周期/失败原子性、错误码与状态枚举、兼容矩阵
- `tests/test_abi.c` — compile-time ABI layout assertions (`zig build test`)
- `tests/fixtures/object-refs.json` — self-contained synthetic fixture for
  `object-refs-v1` (30 positive cases, 96 negative cases, G01 parity values; 30
  positives include two repos/same content, one object/two versions, move/repack,
  facet↔promoted node, UTF-8 ranges, block rects/crops, text-only/missing-image/
  external-offline states, composition/provenance/read-dependency separation,
  import/plugin dedup and atomicity; negatives include forbidden-identity guards
  for snapshot `CURRENT`/`FALLBACK`/`latest`/`*` and chunk/volume object names,
  identity-vs-unknown-field precedence, selector `origin` as an unknown field,
  facet-required, unknown dependency and `max_nodes` budget cases)
- `tests/check_object_refs.py` — executable checker for that fixture (stdlib only):
  independently recomputes offsets, UTF-8 boundaries, SHA-256, PNG crops and G01
  parity; also contains a built-in discrimination self-test (49 checks: 9 controls
  + 40 variants covering tamper/offset/volume/chunk/path/digest/version/cursor/
  CURRENT/unknown-field/facet-required/precision/rect/missing-image cases)
- `docs/region-table-v1.md` — 区域表与命中映射 v1（A03，补齐 K1 §12.3(2)）：区域表
  格式、文本版本/行跨度/文本列、块级矩形与裁剪摘要、页图与区域图（含 `region-only`
  仅区域图保留）、命中→区域唯一映射、状态/错误码、A02 登记复用、G01 对照、
  版本兼容与拒绝矩阵
- `tests/fixtures/region-table.json` — self-contained A03 fixture: G01 bytes
  (`pages.tsv` gen-0003/gen-0002, 7 page PNGs, external page PNG/pages.tsv),
  canonical `page-preserving` / `text-only` / `region-only` / snapshot /
  external tables and the recomputed hit/crop/state expectations
- `tests/check_region_table.py` — executable checker for that fixture (stdlib
  only): independently recomputes row offsets, regions, PNG decode/crops,
  region-only crops and states from the embedded G01 bytes; runs the mapping
  cases and a table-mutation discrimination self-test (exit 0/1/2)

- `docs/index-v1.md` — WP05 compressed text index v1 (`holotext-v1`): legacy-compatible tokenizer and byte offsets, logical postings, MATCH/PHRASE/NEAR/scored query semantics, definition and identity canonicalization, manifest/registry/volume binary layout with FNV-1a checksums and checks, source freshness/fingerprint, mount binding/switch/rollback/concurrency rules, backend selection and degraded-answer matrix, failure hooks and limits
- `schema/index-v1.json` — JSON Schema (2020-12) for the closed `manifest.json` and `mounts.json` shapes
- `tests/fixtures/index-contract.json` + `tests/fixtures/index-v1/store/` — byte-golden tiny index (3 nodes, 1 volume, 8 postings), tokenizer vectors, 33 query contracts and 33 negative mutation descriptions
- `tests/check_index.py` — independent stdlib checker for that contract (does not use the C code): strict JSON, identity/definition recomputation, source digest/fingerprint, header/dictionary/directory/page hashes, per-slice head/full checksums, full decode compared item-by-item with a Python re-tokenization of `nodes.jsonl`, independent query evaluator, and a mutation self-test (`--store DIR [--decode]`, `--self-test`)

## Tests

```powershell
zig build test                              # ABI layout assertions (unchanged)
python -B tests/check_object_refs.py        # object-refs v1 fixture + self-test
python -B tests/check_region_table.py       # region-table v1 fixture + self-test (A03)
python -B tests/check_index.py              # WP05 index-v1 fixture: decode + 33 queries
python -B tests/check_index.py --self-test  # fixture + 33 negative mutations (34 checks)
python -B tests/check_index.py --store <dir> [--decode]
```

`check_object_refs.py` exit codes: `0` pass, `1` assertion failure, `2` fixture/
structure error. `probe --ref '<json>'` evaluates a single reference (exit `0`
resolved, `2` rejected/unavailable); add `--expect-error CODE` to assert a specific
rejection. See `docs/object-refs-v1.md` §13 and `tests/fixtures/object-refs.json`.

## Rules

- ABI changes are versioned (`HOLOTHECA_PLUGIN_ABI`); breaking changes bump it.
- No Rust/Zig/C++ types cross the ABI. Only C types, pointers and lengths.
- Plugins export `holotheca_plugin_abi_version`, `holotheca_plugin_describe`
  and `holotheca_plugin_call`.
- The data plane is binary (op id + byte buffers); JSON is control-plane only.
- Object references are control-plane JSON (`object-refs-v1.md`); they do not
  change the ABI or add data-plane ops.

## License

Code and headers: Apache-2.0 (`LICENSE-APACHE`).
Specification prose and schemas: CC BY 4.0.
