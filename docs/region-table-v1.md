# 区域表与命中映射 v1（`holo.region-table.v1`）

本规范是 K1《对象与引用契约 v1》（`docs/object-refs-v1.md`）的区域表分册（M4.2 / A03），
补齐 K1 §12.3(2) 的未决项：**区域表的正式 schema**。它定义如何把

> 文本版本（`unit@generation`，可附 snapshot 钉）+ 页码 + `pages.tsv` 逻辑字节空间中的命中
> 区间 `[match_offset, match_offset+len)`（`search.v2` 的 `page` / `line_offset` /
> `match_offset`）

唯一映射到：块级区域 id、区域行跨度 `[line_start, line_end)`、文本列边界、页图坐标系中的
整块矩形 `[x, y, w, h]`、区域裁剪图（`region-image`）与页图引用，以及一套**可区分的状态**。
坐标系、矩形、裁剪摘要、精度与图像可用性语义以 K1 §6 为准；逻辑字节区间以 K1 §5 为准；
错误码名称与默认 outcome 以 K1 §11 为准；本规范只新增区域表格式、映射算法和少量模块级错误码
（§6.2）。ABI 4 不变，不新增数据面 op。

- 规范正文：`repos/holotheca-spec/docs/region-table-v1.md`（本文件）
- JSON Schema：`repos/holotheca-spec/schema/region-table-v1.json`
- 夹具：`repos/holotheca-spec/tests/fixtures/region-table.json`
- 独立校验入口：`repos/holotheca-spec/tests/check_region_table.py`
- 产品实现：`repos/holotheca-components-base/include/holo/region_map.h`、`src/region_map.c`
- 产品测试：`repos/holotheca-components-base/tests/test_region_map.c`（`zig build test` 的
  `region-map-tests`）

本规范**不**表示 G02 盘点缺口已修复，也不改变 A01 的 `object-refs-v1.*` 文件；A02 的
`object_refs.c/h` 是登记与内容身份的唯一实现，A03 只调用其 API（§9）。

---

## 1. 术语与边界

| 术语 | 含义 |
|---|---|
| 文本版本 | 一个 `unit@generation`（例如 `unit-docs@gen-0003`），可选钉一个不可变 snapshot；区域表只描述**一个**文本版本 |
| 逻辑文本字节空间 | 该代 unit 的 `payload/pages.tsv` 解压后原始字节，偏移 0 起算、单位字节（K1 §5.1） |
| 区域行 | `regions[]` 的一项：一个 region id 的块级矩形与它在字节空间中的行跨度 |
| 命中（hit） | `(page, line_offset, match_offset, match_len)`；`line_offset` 是数据行行首（含页号列），`match_offset` 是 needle 首字节，区间半开 `[match_offset, match_offset+match_len)` |
| 页图 | 页面的整图；存储编码为 PNG（G01）或 `raw-rgb888`；**内容身份**是解码后的 RGB888 字节摘要（K1 §6.1） |
| 区域图 | 区域矩形对应的裁剪 RGB888 字节（`region-image` facet 的内容，K1 §6.2）；可由页图裁剪得到，也可作为保留数据单独存放 |
| 保留变体 | `page-preserving`（保留页图，允许个别页缺图）、`text-only`（整棵 unit 无图像字节）、`region-only`（A03 新增：只保留区域裁剪图，不保留页图） |
| 块级精度 | 只有整块矩形；v1 区域表**只有** `block`，不得推断字/词/行框（K1 §6.3） |

一条记录只能属于一个文本版本；同一 unit 的不同代次各有一份区域表（或其内容摘要不同）。
区域表本身是**只读数据**；加载/查询不写文件（§10）。

## 2. 区域表格式 `holo.region-table.v1`

### 2.1 编码与规范形式

- UTF-8、无 BOM、只输出 JSON 对象；拒绝重复键、浮点/指数、尾随字节（使用与 A02 相同的
  `holo-json` 解析器，嵌套深度与节点数受其上限约束）。
- 规范形式（canonical form，写入方 MUST 采用）：键按 Unicode 码点升序、分隔符 `,` 与 `:`
  无空白、非 ASCII 直接 UTF-8、无结尾换行；数字为非负整数、无前导零。夹具中的表对象与
  `check_region_table.py` 重新规范化后的字节一致。
- 读取方 MUST 校验全部闭合字段集（未知字段拒绝，§10）；对空白/键序宽容，但 `check`/表钉
  摘要针对**实际字节**。`table_sha256` 可选钉住区域表的精确字节（§4.4）。
- v1 **不**定义 `regions.tsv` 作为产品文件；G01 的 `regions.tsv` 是合成夹具，按 §8 只读
  导入。

### 2.2 顶层字段（闭合；全部必填，标注可选的除外）

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `format` | string | 常量 `"holo.region-table.v1"` | 其它值 → `TABLE_FORMAT_UNKNOWN`；缺失/非字符串 → `REF_FORMAT_INVALID` |
| `repo` | string | `^[a-z0-9][a-z0-9._-]{0,63}$` | 文本版本所属仓（逻辑名，不是路径/URL/卷名）；URL → `URL_NOT_IDENTITY`、卷/chunk 形态（含 `.chunk`/`.part-`/`.holoset`）→ `VOLUME_NOT_IDENTITY`、路径形态 → `PATH_NOT_IDENTITY`；其它非法 → `REPO_ID_INVALID`（身份守卫见 §2.3/§5.1） |
| `repo_kind` | string | `"local"`（默认）\| `"external"` | 仅用于缺省可用性上下文；外部仓默认离线（§6.3） |
| `text_version` | object | 见 §2.3 | 文本版本钉 |
| `text` | object | 见 §2.4 | 逻辑文本文件声明 |
| `image_retention` | string | `"page-preserving"` \| `"text-only"` \| `"region-only"` | 保留变体；其它值 → `TABLE_CORRUPT` |
| `precision` | string | 常量 `"block"` | 缺失 → `PRECISION_REQUIRED`；未知 → `PRECISION_NOT_AVAILABLE`；`line`/`word`/`char` → `PRECISION_CLAIM_VIOLATION` |
| `no_character_boxes` | boolean | 常量 `true` | `false`/缺失/非布尔分别 → `PRECISION_CLAIM_VIOLATION` / `REF_FIELD_REQUIRED` / `REF_TYPE_INVALID` |
| `coordinate_space` | object | 见 §2.5 | 固定页图坐标空间声明 |
| `page_images` | array | 见 §2.6 | 页图记录；`text-only`/`region-only` 必须为空数组 |
| `region_images` | array | 见 §2.7 | 保留的区域裁剪图记录；可为空；`text-only` 必须为空数组 |
| `regions` | array | 见 §2.8 | 区域行；可为空数组（空表合法，任何命中 → `UNKNOWN_REGION`，不得当"无命中"成功） |

未知顶层字段 → `REF_FIELD_UNKNOWN`；但字段名属于精度声称（`char_box`、`char_boxes`、`bbox`、
`word_box`/`word_boxes`、`line_box`/`line_boxes`、`glyph_box`/`glyph_boxes`、`bounding_box`、
`char_rect`/`char_rects`、`word_rect`/`word_rects`、`line_rect`/`line_rects`、`text_boxes`、
`per_char_boxes` 等）→ `PRECISION_CLAIM_VIOLATION`（K1 §6.3）。同一规则适用于
`regions[]`、`page_images[]`、`region_images[]` 元素。
未知字段判定与键序无关：同一未知/精度声称字段位于首个、中间或末尾键位都得到相同错误码，且
`error` 详情中的字段名为该 JSON 键本身（不得出现释放后读取的垃圾字节；读端对键序宽容）。

### 2.3 `text_version`（闭合）

```json
{"generation":"gen-0003","kind":"generation","unit":"unit-docs"}
```
或
```json
{"generation":"gen-0003","kind":"snapshot","snapshot":"snap-0003","unit":"unit-docs"}
```

- `kind` ∈ `{"generation","snapshot"}`，其它 → `VERSION_KIND_FORBIDDEN`。
- `unit` 必填，模式 `^[a-z0-9][a-z0-9._-]{0,63}$`，非法 → `UNIT_UNKNOWN`（K1 §11.1）。
- `generation` 必填，`^gen-[0-9]{4,}$` 且 ≤127 字节；`CURRENT`/`FALLBACK`/`latest`（大小写不敏感）
  或 `*` → `MUTABLE_CURRENT_FORBIDDEN`；其它非法 → `GENERATION_ID_INVALID`。
- `kind="generation"`：`snapshot` 不得出现（出现 → `TABLE_CORRUPT`）。
- `kind="snapshot"`：`snapshot` 必填（缺失 → `REF_FIELD_REQUIRED`）；按 K1 §2.2(4) 与 A01/A02 同序守卫：
  可变指针（`CURRENT`/`FALLBACK`/`latest` 大小写不敏感、`*`）→ `MUTABLE_CURRENT_FORBIDDEN`；
  URL 形态 → `URL_NOT_IDENTITY`；路径形态（含 `/`、`\`、`:`、`..` 开头）→ `PATH_NOT_IDENTITY`；
  以 `cursor` 开头（大小写不敏感，如 `cursor-snap`、`Cursor-0001`）→ `CURSOR_NOT_IDENTITY`；
  其余须匹配 `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`，非法 → `SNAPSHOT_ID_INVALID`。
- 查询版本钉匹配规则：`unit` 与 `generation` 必须相等；表钉了 snapshot 时查询也必须给出相同
  snapshot；表未钉 snapshot 时查询不得给出 snapshot；否则 `VERSION_NOT_FOUND`（§5.2）。

### 2.4 `text`（闭合）

| 字段 | 类型 | 约束 |
|---|---|---|
| `source` | string | 常量 `"pages"`（v1 的 `ocr-text` 逻辑空间；其它 → `TABLE_CORRUPT`） |
| `path` | string（可选） | 相对根目录的安全路径（无盘符、无前导 `/`、无 `..`/`.` 段）；仅当调用方未直接给文本字节时读取 |
| `bytes` | integer | 必填，> 0；逻辑文本长度（字节） |
| `sha256` | string | 必填，64 位小写 hex；`sha256(文本字节)` |
| `encoding` | string | 常量 `"utf-8"` |
| `line_ending` | string | 常量 `"crlf"`（K1 §5.1 行布局 `<page>\t<doc>\t<region>\t<text>\r\n`；`lf` → `TABLE_CORRUPT`） |

加载时：实际文本长度必须等于 `bytes`、摘要必须等于 `sha256`，否则 `DIGEST_MISMATCH`
（错代/坏文本）；整份文本必须是合法 UTF-8，否则 `INVALID_UTF8`；每个 `\n` 必须紧邻 `\r`
（每个 `\r` 紧跟 `\n`），否则 `TABLE_CORRUPT`；表头必须恰为 20 字节
`page\tdoc\tregion\ttext` 后接 CRLF；数据行 4 列、`page` 为正整数（无前导零）、`doc`/`region`
匹配标识符模式、`text` 非空；行数 ≥ 1。解析后的每行记录
`line_start`（行首偏移）、`text_start = line_start + 前缀长度`、
`text_end = text_start + len(text)`、`line_end = text_end + 2`。

### 2.5 `coordinate_space`（闭合，全部常量）

```json
{"color":"RGB888","origin":"top-left","unit":"pixel","x_increases":"right","y_increases":"down"}
```

五个键都必须出现且取常量值；缺失 → `REF_FIELD_REQUIRED`，取值不符 → `COORDINATE_SPACE_INVALID`
（K1 §6.1/§6.2），未知字段 → `REF_FIELD_UNKNOWN`，类型错 → `REF_TYPE_INVALID`。v1 **不**在
区域表中支持 `origin`/`unit` 变体、旋转、缩放或变换链（K1 §12.3(7)）。

### 2.6 `page_images[]`（闭合）

```json
{"bytes":5779,"doc":"docB","encoding":"png","height":800,"object":"page-0007",
 "page":7,"path":"payload/images/page-0007.png",
 "rgb_sha256":"5448ee9a…ef55","sha256":"e2dd9863…6072","width":600}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `page` | 是 | 正整数；同一表内唯一；必须出现在文本行中（否则 `TABLE_CORRUPT`） |
| `doc` | 否 | 若给出，必须等于该页所有文本行的 `doc`（否则 `TABLE_CORRUPT`）；长度 ≤63 字节（与 `HoloRegionRow.doc[64]` 及文本列一致） |
| `object` | 否 | 页图对象 id，`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`；缺省 `page-%04d`（page=7 → `page-0007`）。身份守卫（K1 §2.2(4)，先于模式检查）：URL → `URL_NOT_IDENTITY`、chunk/卷名（`.chunk`/`.part-*`/`.holoset`）→ `VOLUME_NOT_IDENTITY`、`part-NNNN` → `PART_NOT_IDENTITY`、游标对象（`cursor`/`cursor-N`/`cursor_N`）→ `CURSOR_NOT_IDENTITY`、路径形态 → `PATH_NOT_IDENTITY`；其余不匹配模式 → `OBJECT_ID_INVALID` |
| `encoding` | 是 | `"png"` \| `"raw-rgb888"` |
| `path` | 是 | 相对安全路径；文件来源模式下位于根目录下 |
| `bytes` | 是 | 存储字节长度（PNG 文件字节数；raw 为 `width*height*3`） |
| `sha256` | 是 | 64 位小写 hex；`sha256(存储字节)`；raw 时必须等于 `rgb_sha256` |
| `rgb_sha256` | 是 | 64 位小写 hex；`sha256(解码后 RGB888 字节)`，即 `page-image` facet 的内容摘要（K1 §6.1） |
| `width` / `height` | 是 | 正整数像素；PNG 解码尺寸必须与之一致；raw 时 `bytes == width*height*3` |

- 记录存在但文件缺失：按缺图处理（`IMAGE_MISSING_PAGE_IMAGE`，§6.4）。
- 文件/解码字节与 `sha256`/`rgb_sha256`/尺寸不一致：`DIGEST_MISMATCH`（文件钉先于 PNG 解码）；
  PNG 本身损坏且其文件摘要未被钉住时才会走到 `IMAGE_DECODE_FAILED`。
- `page_images` 中出现文本里不存在的页 → `TABLE_CORRUPT`；重复 `page` → `TABLE_CORRUPT`；
  `bytes`/`width`/`height` 非正、摘要非 64 位小写 hex 分别 → `TABLE_CORRUPT` /
  `DIGEST_FORMAT_INVALID`。
- 页图矩形范围校验（无溢出比较）：若某页有 `page_images` 记录，则其所有区域必须满足
  `x ≤ width`、`w ≤ width-x`、`y ≤ height`、`h ≤ height-y`（等价 `x+w ≤ width`、`y+h ≤ height`），
  否则 `RECT_OUT_OF_BOUNDS`；`rect` 分量另有 §2.8 的 `2^31-1` 上界，因此 `LLONG_MAX` 等溢出值
  在加载即得 `RECT_OUT_OF_BOUNDS`（不会绕过后在取图时崩溃）。

### 2.7 `region_images[]`（闭合）

可选的"已保留区域裁剪图"声明；`region-only` 变体通常为每个有裁剪的区域给出记录，也可只给
部分区域（未给出的区域在取区域图时报 `REGION_IMAGE_MISSING`）；`page-preserving` 表可借此
在**缺图页**上保留某个区域的裁剪图（§6.5）。

```json
{"bytes":84099,"encoding":"raw-rgb888","path":"payload/region-images/p07r01.rgb",
 "region":"p07r01","sha256":"17926ba7…faf4"}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `region` | 是 | 必须是本表 `regions[]` 中存在的 region id；未知 → `TABLE_CORRUPT`；重复 → `TABLE_CORRUPT` |
| `encoding` | 否 | v1 只支持 `"raw-rgb888"`（缺省）；其它 → `TABLE_CORRUPT` |
| `path` | 是 | 相对安全路径；文件内容是裁剪 RGB888 原始字节 |
| `bytes` | 是 | 必须等于区域 `w*h*3`（溢出安全计算；不可表示 → `TABLE_CORRUPT`），否则 `TABLE_CORRUPT` |
| `sha256` | 是 | 64 位小写 hex；`sha256(裁剪 RGB888 字节)`（= `crop_rgb_sha256`） |

加载区域图时：文件缺失 → `REGION_IMAGE_MISSING`（unavailable）；长度或摘要不符 →
`REGION_IMAGE_MISMATCH`（rejected）。若同时在页图可用时发现保留裁剪与页图裁剪不一致 →
`REGION_IMAGE_MISMATCH`。`text-only` 表不得有 `region_images`（→ `TABLE_CORRUPT`）。

### 2.8 `regions[]`（闭合）

```json
{"doc":"docB","line_end":575,"line_start":520,"page":7,"precision":"block",
 "rect":[120,100,97,289],"region":"p07r01"}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `region` | 是 | 对象 id 模式 `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`；全表唯一；重复 → `TABLE_CORRUPT`。身份守卫（K1 §2.2(4)，先于模式检查）：URL → `URL_NOT_IDENTITY`、chunk/卷名（`.chunk`/`.part-*`/`.holoset`）→ `VOLUME_NOT_IDENTITY`、`part-NNNN` → `PART_NOT_IDENTITY`、游标对象（`cursor`/`cursor-N`/`cursor_N`）→ `CURSOR_NOT_IDENTITY`、路径形态 → `PATH_NOT_IDENTITY`；其余不匹配模式 → `OBJECT_ID_INVALID` |
| `page` | 是 | 正整数；与覆盖行的 `page` 一致 |
| `doc` | 是 | 标识符，≤63 字节（`^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$`）；与覆盖行的 `doc` 一致 |
| `line_start` | 是 | 该区域首行行首（字节偏移，含页号列）；必须恰为某数据行的 `line_start` |
| `line_end` | 是 | 末行 CRLF 之后（= 下一行行首或文本长度）；`line_start < line_end`；必须恰为某数据行的 `line_end` |
| `rect` | 是 | `[x,y,w,h]`：`x≥0`、`y≥0`、`w>0`、`h>0` 的整数，且各分量 ≤ **2147483647**（`2^31-1`，可行整数上界，schema `maximum` 与读端同步）；负值/零宽高 → `RECT_INVALID`；分量超过上界或（有页图记录时）`x+w > width`/`y+h > height`（无溢出比较）→ `RECT_OUT_OF_BOUNDS` |
| `precision` | 是 | 常量 `"block"`；缺失 → `PRECISION_REQUIRED`；未知 → `PRECISION_NOT_AVAILABLE`；`line`/`word`/`char` → `PRECISION_CLAIM_VIOLATION` |

一致性（加载时全部校验，失败 → `TABLE_CORRUPT`，除另注）：

1. 区域按 `line_start` 排序后不得重叠：`prev.line_end ≤ cur.line_start`；`[line_start,line_end)`
   必须从某行 `line_start` 开始、到某行 `line_end` 结束，且其间各行连续、`page`/`doc`/`region`
   列均与该区域一致（覆盖行不要求覆盖全部文本行）。
2. 区域文本内容（`ocr-text` facet 的 `content`）= 覆盖行文本列以单个 LF 连接的字节；
   `text_sha256 = sha256(该内容)`；单行区域时就是行文本列。`text_col_start` 为首行
   `text_start`，`text_col_end` 为末行 `text_end`。跨行区域的 LF 连接与原始 CRLF 不同，
   两者摘要不同是预期（K1 §5.1）。
3. 未覆盖的文本行合法，但任何命中落在未覆盖行时 → `UNKNOWN_REGION`（不猜，§5.3）。
4. 区域矩形必须在页图坐标系内（有页图记录时；比较先验 `x/y/w/h` 非负/正与 `≤2^31-1`，再用
   `x>width || w>width-x || y>height || h>height-y` 的溢出安全形式，越界 → `RECT_OUT_OF_BOUNDS`）；
   `page_images` 的 `doc`（若给出）与区域 `doc` 一致；每个 `page` 在文本中只对应一个 `doc`。
   `region_images[].bytes`、`page_images` 的 `width*height*3`、裁剪长度与 `w*h*3` 一律用溢出安全
   乘法/范围检查；不可表示或越界不会进入裁剪/`memcpy` 路径（见 §2.6/§2.7/§4.2）。

## 3. 命中 → 区域映射

### 3.1 输入

- 地图：已加载的区域表 + 逻辑文本字节（直接提供或经根目录 + `text.path` 读取）。
- 查询：版本钉 `(unit, generation, snapshot?)`、可选文本摘要钉 `text_sha256`、命中
  `(page, line_offset, match_offset, match_len≥1)`、可选 `needle`、可选期望 `region`、
  可选请求精度（缺省 `block`）、需求 `want` ∈ `{MAPPING, REGION_IMAGE, PAGE_IMAGE}`。

### 3.2 校验顺序（在首个失败处停止）

1. 参数：`unit`/`generation` 非空；`unit` 模式非法 → `UNIT_UNKNOWN`；`generation` 可变 →
   `MUTABLE_CURRENT_FORBIDDEN`；非法 → `GENERATION_ID_INVALID`；`snapshot` 按 §2.3 同序身份守卫：
   可变 → `MUTABLE_CURRENT_FORBIDDEN`、URL → `URL_NOT_IDENTITY`、路径 → `PATH_NOT_IDENTITY`、
   以 `cursor` 开头（大小写不敏感）→ `CURSOR_NOT_IDENTITY`、其它非法 → `SNAPSHOT_ID_INVALID`
   （守卫先于版本钉查找）。
2. 精度：请求精度未知或细于表声明 → `PRECISION_NOT_AVAILABLE`（错误 outcome=rejected）。
3. 仓可用性：`offline` 且 `repo_kind=external` → `EXTERNAL_REPO_OFFLINE`；其它 offline/
   `unmounted` → `REPO_NOT_MOUNTED`（均 unavailable；不返回映射）。
4. 版本钉：`unit`/`generation` 与 `text_version` 不匹配，或 snapshot 钉规则不符（§2.3）→
   `VERSION_NOT_FOUND`。
5. 文本摘要钉：格式非法 → `DIGEST_FORMAT_INVALID`；与表 `text.sha256` 不符 →
   `DIGEST_MISMATCH`。
6. 命中形状：`page ≤ 0`、`line_offset < 0`、`match_offset < 0`、`match_len ≤ 0`、或
   `line_offset > match_offset` → `BYTE_RANGE_INVALID`；`match_offset+match_len > 文本长度` →
   `BYTE_RANGE_OUT_OF_BOUNDS`（用 64 位避免溢出）。
7. 页存在性：文本行中没有该 `page` → `PAGE_UNKNOWN`。
8. 行首归属：`line_offset` 必须等于某数据行的 `line_start`，否则 `HIT_MISMATCH`
   （`reason=offset_mismatch`）。
9. 页归属：该行 `page` 必须等于查询 `page`，否则 `HIT_MISMATCH`（`reason=page_mismatch`）。
10. 文本列内：`text_start ≤ match_offset` 且 `match_offset+match_len ≤ text_end`，否则
    `HIT_MISMATCH`（`reason=offset_mismatch`）。
11. UTF-8 边界：`match_offset` 与 `match_offset+match_len` 都必须是文本空间的码点边界，否则
    `BYTE_RANGE_NOT_ON_CHAR_BOUNDARY`（K1 §5.3；`match_len` 使区间越过码点中间即此码）。
12. needle 钉（可选）：非法 UTF-8 → `INVALID_UTF8`；长度不等于 `match_len` 或字节不等于
    `text[match_offset:match_offset+match_len)` → `HIT_MISMATCH`（`reason=search_mismatch`）。
13. 区域：在 `regions[]` 中找**唯一**满足
    `line_start ≤ line_offset`、`line_start ≤ match_offset`、
    `match_offset+match_len ≤ line_end` 的区域；0 个 → `UNKNOWN_REGION`（`unknown_region`）；
    >1 个 → `UNKNOWN_REGION`（`ambiguous_region`；正常表在加载时已拒绝重叠，此为防御）。
    区域的 `page`/`doc`/`region` 必须与命中行的三列一致，否则 `TABLE_CORRUPT`
    （`table_text_inconsistent`）。
14. 期望区域（可选）：与映射区域不同 → `REGION_MISMATCH`。
15. 图像需求按 §6.4/§6.5 解析。

命中行一旦在第 8 步找到就回填到结果（`has_hit=1`、`row_start/row_end`、
`text_start/text_end`、`doc`）；区域在第 13 步回填（`has_region=1`）。因此 `unavailable`
或缺图仍能看到映射与文本事实，但不得返回目标图像字节。

### 3.3 `want` 语义

| `want` | 成功条件 | 说明 |
|---|---|---|
| `MAPPING` | 第 1–14 步通过 | 不读图；图像状态为 `not_requested`（0） |
| `REGION_IMAGE` | 区域裁剪图可获得并校验 | 返回 `crop_rgb` 字节与 `crop_rgb_sha256`（= `region-image` 内容摘要）；不含整页地址；可选同时报告页图状态 |
| `PAGE_IMAGE` | 整页图可获得并校验 | 返回 `page_rgb`（解码后 RGB888，长度 `W*H*3`）与 `page_rgb_sha256`；同时给出该区域的裁剪摘要 |

返回码即整体错误码；`outcome` 按 §6.1 映射。成功时 `error=0`、`error_name="OK"`、`reason=""`。

## 4. 图像来源、裁剪与摘要

### 4.1 页图来源

- **文件模式**（未配置 A02 registry）：`page_images[]` 记录 + 根目录；按 `path` 读取文件；
  `encoding=png` 时由 A03 的最小 PNG 解码器（8-bit RGB、非隔行、filter 0–4、zlib/DEFLATE
  stored/fixed/dynamic；校验 chunk CRC 与 Adler-32）解码为 RGB888；`encoding=raw-rgb888`
  直接使用字节。校验 `bytes`、`sha256`、尺寸、`rgb_sha256`；任何不符 → `DIGEST_MISMATCH`。
- **registry 模式**（配置 A02 registry + snapshot）：解析对象 `object`（缺省 `page-%04d`）的
  `page-image` facet：整页取全内容；区域验证/裁剪可带 `rect-px` 选择器（K1 §6.2）由 A02
  裁剪并返回 `selected_sha256`。表声明的 `rgb_sha256`/尺寸仍须与解析结果一致，否则
  `DIGEST_MISMATCH`。registry 模式下不读文件系统；`sha256`（存储文件摘要）仅作元数据保留。
- **外部仓离线**：在映射前返回 `EXTERNAL_REPO_OFFLINE`（unavailable）；不尝试读图。
- 页图文件缺失（记录存在但文件不在）或页在 `page-preserving` 表中无记录 →
  `IMAGE_MISSING_PAGE_IMAGE`（unavailable，见 §6.4）。`text-only` 表无页图记录 →
  取图状态 `IMAGE_TEXT_ONLY_VARIANT`；`region-only` 表无页图记录 → `PAGE_IMAGE_NOT_RETAINED`。

### 4.2 裁剪

区域裁剪字节按 K1 §6.2：对 `j = y..y+h-1` 取 `page_rgb[j*W*3 + x*3 : j*W*3 + (x+w)*3]`
拼接，长度 `w*h*3`；`crop_rgb_sha256 = sha256(crop_rgb)`。A03 与 A02 的 `rect-px` 裁剪结果
必须逐字节一致（测试中两条路径互相核对）。**只有块级矩形**，不存在字/词/行框字段或 API；
不得由块框、文本长度、图像尺寸推算字符矩形。裁剪前再次做无溢出校验：页面 RGB 长度须等于
`page_w*page_h*3`、`x≤page_w`、`w≤page_w-x`、`y≤page_h`、`h≤page_h-y`、`w*h*3` 可表示且可
分配；任一不满足返回 `RECT_OUT_OF_BOUNDS`/`RECT_INVALID`/`DIGEST_MISMATCH`/`OUT_OF_MEMORY`，
不进入 `memcpy`（正常加载/校验已保证这些条件，此为防御层）。

### 4.3 区域图来源与 `region_image_source`

| 来源 | 条件 | `region_image_source` | `region_image_ref` 形式 |
|---|---|---|---|
| 页图裁剪 | 页图可获得，未保留区域图（或 registry 无 `region-image` facet） | `page-crop`（文件/整页解析）或 `registry-page-crop`（A02 `rect-px`） | `<页图相对路径或 object#page-image>#rect-px:x,y,w,h` |
| 保留区域图 | `region_images[]` 记录（文件模式）或 registry `region-image` facet | `stored-region-image` / `registry-region-image` | `<相对路径>` / `<region>#region-image` |

- 保留区域图存在且页图也可获得时，两者必须一致（长度/摘要）；不一致 →
  `REGION_IMAGE_MISMATCH`。
- `region_images[]` 是**可选钉**：保留区域图字节也须匹配记录中的 `sha256`；不符 →
  `REGION_IMAGE_MISMATCH`。

### 4.4 文档与表摘要

- 页面事实：`page_image_sha256`（存储文件摘要，文件模式可用时）、`page_rgb_sha256`、
  `page_width`/`page_height`、`page_image_ref`（文件相对路径或 `<object>#page-image`）。
- 结果含 `content_version = "<unit>@<generation>"`、`text_sha256`（整份逻辑文本摘要）、
  `region_text_sha256`/`region_text_bytes`（区域逻辑文本，LF 连接）。
- 区域表钉：调用方可提供 `table_sha256`（64 位小写 hex）钉住表字节；不符 →
  `DIGEST_MISMATCH`；格式错 → `DIGEST_FORMAT_INVALID`。`map` 暴露 `table_sha256` 供下游记录。
- G01 组合摘要 `content_sha256`（`sha256(canonical_json({"ocr_text":…,"crop_rgb_sha256":…}))`）
  是 G01 组合层口径，A03 不重新定义、不把它当对象身份；A05 可据本模块输出的
  `region_text_sha256` 与 `crop_rgb_sha256` 复算。

## 5. 与 K1 / G01 的对应

### 5.1 K1 条款映射

| 本规范 | K1（`object-refs-v1.md`） |
|---|---|
| 逻辑字节空间、行布局、`line_offset`/`match_offset`、唯一区域规则 | §5.1/§5.2 |
| 区间/UTF-8 边界拒绝码 | §5.3 |
| 坐标空间、`[x,y,w,h]`、`[]` 半开、裁剪字节与摘要 | §6.1/§6.2 |
| `block` 为 v1 唯一可用精度、禁止推断字框、`PRECISION_*` | §6.3 |
| 可用/纯文本/缺图/外仓离线/未挂载/版本未保留状态 | §6.4 |
| 错误码名称与默认 outcome | §11.1/§11.2 |
| 对象/facet 内容身份、去重、`region-image`/`page-image`/`ocr-text` | §4.2/§4.3/§8.3 |
| 版本钉 `generation`/`snapshot`、拒绝可变指针 | §2.2 |
| 身份守卫（禁止形态专属码，先于模式/查找）：`CURSOR_NOT_IDENTITY`、`VOLUME_NOT_IDENTITY`、`PART_NOT_IDENTITY`、`PATH_NOT_IDENTITY`、`URL_NOT_IDENTITY`、`MUTABLE_CURRENT_FORBIDDEN` | §2.2(2)/§2.2(4) |

K1 中 `VERSION_MISMATCH` 不是错误码（G01 oracle 的本地口径）：错误代次在本规范落为
`VERSION_NOT_FOUND`（版本钉不符）或 `DIGEST_MISMATCH`（文本字节/摘要不符）；G01 的
`OFFSET_MISMATCH`/`SEARCH_MISMATCH` 落为 `HIT_MISMATCH`（`reason` 区分
`offset_mismatch`/`search_mismatch`）或 `BYTE_RANGE_NOT_ON_CHAR_BOUNDARY`；
`TEXT_MISMATCH` 落为 `DIGEST_MISMATCH`；`REGION_TABLE_MISMATCH`/`REGION_OUT_OF_RANGE`
落为 `TABLE_CORRUPT`/`UNKNOWN_REGION`；`CROP_DIGEST_MISMATCH` 落为 `REGION_IMAGE_MISMATCH`
或 `DIGEST_MISMATCH`（页图）。

### 5.2 G01 对照值（可公开）

G01 样本：`repo-src` / `unit-docs@gen-0003`，`pages.tsv` 771 B、
`sha256=a230edf284886a57558059e0c953ea59e83bff8d3033bf33aa0823b8d45f3a61`；16 个块级区域；
7 张 600×800 PNG（page 4 缺图）；`regions.tsv` `sha256=8239474842aca3dc1f8ab01cfffeabae93632a0acedfc5b7499d14da4f10c50b`。

| 命中 | 行/区域 | 文本列 | 区域矩形 | 裁剪摘要 / 状态 |
|---|---|---|---|---|
| page 7，`line_offset=520`，`match_offset=561`，needle `疆域`（`[561,567)`） | 行 `[520,575)`，区域 `p07r01`（docB） | `[534,573)` | `[120,100,97,289]` | 84099 B，`crop_rgb_sha256=17926ba748952a9595f6a409a217c43919d389c4d83c2100d2d895ea5a86faf4`；区域文本 `4e15edc1…0334`；page 7 文件 `e2dd9863…6072`、RGB `5448ee9a…ef55` |
| page 3，`line_offset=240`，`match_offset=281`，needle `疆域` | 行 `[240,295)`，区域 `p03r02`（docA） | `[254,293)` | `[120,200,97,289]` | 同一裁剪摘要 `17926ba7…faf4`；同一区域文本摘要；page 3 文件 `d0ea948b…23bd`、RGB `2b22d7f6…aa3a` |
| page 4，`line_offset=341`，`match_offset=355`，needle `堤堰` | 行 `[341,387)`，区域 `p04r02`（docA） | `[355,385)` | `[60,210,360,96]` | 页图缺失：取区域图/页图 → `IMAGE_MISSING_PAGE_IMAGE`（unavailable）；映射仍成功；区域文本 `01ed8cd5…79ab` |
| page 4，`line_offset=295`，`match_offset=309`，needle `民风` | 行 `[295,341)`，区域 `p04r01` | `[309,339)` | `[60,80,360,96]` | `IMAGE_MISSING_PAGE_IMAGE`；区域文本 `101b20ee…0d9d` |
| page 7，`line_offset=575`，`match_offset=589`，needle `山川` | 行 `[575,621)`，区域 `p07r02` | `[589,619)` | `[60,430,360,96]` | 103680 B，`crop_rgb_sha256=634448d0…9a2` |
| 外仓 `repo-ext` / `unit-ext@gen-0001` page 1，`line_offset=22`，`match_offset=51`，needle `海防图说`（`[51,63)`） | 行 `[22,65)`，区域 `e01r01`（docX） | `[36,63)` | `[80,120,200,120]` | 离线 → `EXTERNAL_REPO_OFFLINE`；在线（`repo_status=mounted`）→ 72000 B，`928195d4…dc91`；页图 400×320 文件 `ac6fe7a7…20a2`、RGB `4191f397…b66a`；`pages.tsv` 65 B `137ca998…cf5a` |

`gen-0002`（旧 OCR 代，`pages.tsv` 771 B、`sha256=db139376…10ad`，两处 `疆域`→`疆土`）：
用 gen-0002 作为版本钉 → `VERSION_NOT_FOUND`；把 gen-0002 文本字节配 gen-0003 表/钉 →
`DIGEST_MISMATCH`；在 gen-0003 文本上以 `match_offset=561` 匹配 `疆土` → `HIT_MISMATCH`
（`search_mismatch`）。

### 5.3 状态对照（G01 保留变体）

| 变体 | page 7 `REGION_IMAGE` | page 4 `REGION_IMAGE` | 备注 |
|---|---|---|---|
| `page-preserving` | 成功，`page-crop`，摘要 `17926ba7…faf4` | `IMAGE_MISSING_PAGE_IMAGE` | page 4 无 PNG 记录 |
| `text-only` | `IMAGE_TEXT_ONLY_VARIANT`（`text_only_variant`） | `IMAGE_TEXT_ONLY_VARIANT` | 整表无图；映射/文本正常 |
| `region-only` | 成功，`stored-region-image`，摘要同上；页图状态 `PAGE_IMAGE_NOT_RETAINED` | `REGION_IMAGE_MISSING`（`missing_region_image`）；页图状态 `PAGE_IMAGE_NOT_RETAINED` | 与缺图页区分 |
| `page-preserving` + `p04r02` 保留裁剪 | — | 成功（`stored-region-image`），页图状态仍为 `missing_page_image` | "页图缺失但区域图已存" |

## 6. 状态与错误码

### 6.1 outcome 映射

- `ok`：`HOLO_REGION_OK`（0）。
- `unavailable`：K1 §11.1 默认 unavailable 的 7 码（本模块用到 `REPO_NOT_MOUNTED`、
  `EXTERNAL_REPO_OFFLINE`、`VERSION_NOT_RETAINED`、`IMAGE_TEXT_ONLY_VARIANT`、
  `IMAGE_MISSING_PAGE_IMAGE`）以及 A03 新增的 `PAGE_IMAGE_NOT_RETAINED`（119）、
  `REGION_IMAGE_MISSING`（120）。unavailable 不是"空集/成功"；映射字段可保留，但目标字节
  不得返回。
- `rejected`：其余全部（含 `HIT_MISMATCH`、`UNKNOWN_REGION`、`VERSION_NOT_FOUND`、
  `DIGEST_MISMATCH`、`PRECISION_*`、`TABLE_*`、`REGION_IMAGE_MISMATCH` 等）。

### 6.2 模块级错误码（非 K1 码；K1 码保持 K1 数值/名称）

| 数值 | 名称（`holo_region_error_name`） | outcome | 触发 |
|---:|---|---|---|
| 1–64 中本模块所用者 | K1 §11.1 原码/原名 | 按 K1 | 见 §3.2、§5、§10；含身份码 8 `PATH_NOT_IDENTITY`、9 `URL_NOT_IDENTITY`、10 `VOLUME_NOT_IDENTITY`、11 `PART_NOT_IDENTITY`、12 `CURSOR_NOT_IDENTITY`、13 `MUTABLE_CURRENT_FORBIDDEN`、14 `VERSION_KIND_FORBIDDEN`、15 `GENERATION_ID_INVALID`、16 `SNAPSHOT_ID_INVALID`、6 `REPO_ID_INVALID`、7 `OBJECT_ID_INVALID` |
| 110 | `TABLE_FORMAT_UNKNOWN` | rejected | `format` 非 `holo.region-table.v1` |
| 111 | `TABLE_CORRUPT` | rejected | 区域表结构/语义不一致（重复区域、重叠、行不对齐、页/文档不一致、保留变体与图像声明冲突、非法 JSON/行布局等） |
| 112 | `IO_ERROR` | rejected | 读表/文本/图像文件失败（非"文件缺失"的可判定情形） |
| 113 | `INVALID_ARGUMENT` | rejected | 空参数、缺少文本来源、registry 无 snapshot、非法 `repo_status` 等 |
| 114 | `OUT_OF_MEMORY` | rejected | 分配失败 |
| 115 | `HIT_MISMATCH` | rejected | 命中的 `line_offset`/`page`/列内范围/needle 与文本不一致；`reason` 为 `offset_mismatch`/`page_mismatch`/`search_mismatch` |
| 116 | `UNKNOWN_REGION` | rejected | 命中不落在任何区域（空表/未覆盖行/表缺失）或（防御）不唯一；`reason` 为 `unknown_region`/`ambiguous_region` |
| 117 | `REGION_MISMATCH` | rejected | 调用方期望的 region id 与映射结果不同 |
| 118 | `PAGE_UNKNOWN` | rejected | 查询页不在文本/区域表中 |
| 119 | `PAGE_IMAGE_NOT_RETAINED` | **unavailable** | `region-only` 保留变体取页图（`page_image_not_retained`）；与 `missing_page_image` 区分 |
| 120 | `REGION_IMAGE_MISSING` | **unavailable** | `region-only`（或缺图页无保留裁剪）下该区域未保留裁剪图（`missing_region_image`） |
| 121 | `REGION_IMAGE_MISMATCH` | rejected | 保留区域图与表钉/页图裁剪/长度不一致（`region_image_mismatch`） |
| 122 | `IMAGE_DECODE_FAILED` | rejected | PNG 字节损坏（CRC/结构/zlib/DEFLATE/过滤/尺寸），且文件摘要未被表钉先行拦下 |
| 123 | `UNSUPPORTED_PHASE` | rejected | 保留值；A03 入口不返回 |
| 130–135 | `REGISTRY_FORMAT_UNKNOWN` / `REGISTRY_CORRUPT` / `REGISTRY_IO` / `REGISTRATION_CONFLICT` / `REGISTRY_NOT_FOUND` / `REGISTRY_UNSUPPORTED` | rejected | A02 模块码 100–107 的翻译：**100→130、101→131、102→112（`IO_ERROR`）、103→113（`INVALID_ARGUMENT`）、104→133、105→134、106→114（`OUT_OF_MEMORY`）、107→135**；A02 的 K1 码 1–64 原值透传（含 8–12 身份码） |

`holo_region_error_from_objref()` 给出该翻译；`holo_region_error_outcome()` 给出 outcome。
A02 的 `REGISTRY_CORRUPT`/`IO` 等从不以 A02 原始码返回给 A03 调用方。

**模块码 134 的复用（已登记）**：只读访问器 `holo_region_map_row`（下标越界）与
`holo_region_map_find_region`（区域不存在）返回 `134 REGISTRY_NOT_FOUND`。这是本模块沿用
A02 区段数值的既有模块码约定（非 K1 码），**不表示** A02 registry 出错；调用方按
"未找到/越界" 处理。该码在头文件 `region_map.h` 的 `row`/`find_region` 注释与本表登记。

### 6.3 可用性上下文

`repo_status` ∈ `{"mounted","offline","unmounted"}`；未给出时：`repo_kind=external` → `offline`，
`local` → `mounted`。`offline` + `external` → `EXTERNAL_REPO_OFFLINE`；其它 `offline` 或
`unmounted` → `REPO_NOT_MOUNTED`。外部仓在线可用 `repo_status="mounted"` 表示（G01
`--with-ext` 等价物；不涉及真实网络）。`VERSION_NOT_RETAINED` 由 registry 解析透传
（A02 snapshot `reclaimed`）。

### 6.4 `REGION_IMAGE` 的状态决策

1. 若保留区域图可加载/解析（`region_images[]` 记录或 registry `region-image` facet）：
   - 校验摘要/长度；若页图也可获得则两者必须一致；失败 → `REGION_IMAGE_MISMATCH`。
   - 成功：区域图状态 available；页图状态独立报告：可获得则 available；否则按保留变体给出
     `missing_page_image`（page-preserving）/`text_only_variant`（text-only）/
     `page_image_not_retained`（region-only）；整体 **ok**（请求的区域图已满足）。
   - **声明了保留区域图但文件不可用**（`region_images[]` 记录存在而文件缺失/读失败/长度或摘要
     不符）：不回落页图裁剪；整体错误为 `REGION_IMAGE_MISSING`(120) / `IO_ERROR`(112) /
     `REGION_IMAGE_MISMATCH`(121)；`region_image_state=unavailable` 且
     `region_image_error`/`region_image_reason` 同步置位；页图状态独立报告——`region-only`
     下为 `PAGE_IMAGE_NOT_RETAINED`(119)/`page_image_not_retained`，`page-preserving` 下探测
     页图实际可用性（available 或相应不可用码）。**不会**把两种状态留在 `not_requested`。
2. 否则（无保留区域图）：
   - 页图可获得 → 裁剪（`page-crop`/`registry-page-crop`），整体 ok；
   - 页图不可获得 → 按变体：
     - `text-only` → `IMAGE_TEXT_ONLY_VARIANT`（region 与 page 错误同码）；
      - `region-only` → `REGION_IMAGE_MISSING`（region 错误 120/missing_region_image；page 错误
        119/page_image_not_retained；两者状态均为 unavailable）；
      - `page-preserving` → `IMAGE_MISSING_PAGE_IMAGE`（region 与 page 同码 46）。
   - 页图读取/解码的**非可用性**错误（`DIGEST_MISMATCH`、`IMAGE_DECODE_FAILED`、`IO_ERROR`）
     原样作为整体错误返回（rejected）。

**消费提醒（A05/J01）**：`want=REGION_IMAGE` 且保留裁剪/页图裁剪满足时整体可为 `ok`，而页图缺失/
未保留只在 `page_image_state` + `page_image_error` + `page_image_reason` 单列（45/46/119）；
下游必须同时检查这三个字段，不能只看整体 `outcome`（见 §11）。

### 6.5 `PAGE_IMAGE` 的状态决策

页图可获得 → 返回整页 RGB 并计算区域裁剪（`page-crop`）；否则页图错误按 §6.4(2) 报为整体
错误，region 状态同码置 unavailable；`region-only` → `PAGE_IMAGE_NOT_RETAINED`；
`text-only` → `IMAGE_TEXT_ONLY_VARIANT`；缺图页 → `IMAGE_MISSING_PAGE_IMAGE`。

### 6.6 结果字段（C API 摘要）

`HoloRegionResult`：`outcome`/`error`/`error_name`/`error_detail`/`reason`；文本版本身份
（`repo`/`unit`/`generation`/`snapshot`/`content_version`/`text_sha256`）；命中
（`has_hit`/`page`/`line_offset`/`match_offset`/`match_len`/`row_start`/`row_end`/
`text_start`/`text_end`/`doc`）；区域（`has_region`/`region`/`line_start`/`line_end`/
`text_col_start`/`text_col_end`/`rect_*`/`coordinate_space`/`precision`/
`requested_precision`/`region_text_sha256`/`region_text_bytes`）；页图状态
（`page_image_state` ∈ `{not_requested, available, unavailable}`、`page_image_error`、
`page_image_reason`、`page_image_ref`、`page_image_sha256`、`page_rgb_sha256`、`page_width`、
`page_height`、`page_rgb`/`page_rgb_len`）；区域图状态（`region_image_state`、
`region_image_error`、`region_image_reason`、`region_image_source`、`region_image_ref`、
`crop_rgb_sha256`、`crop_bytes`、`crop_rgb`/`crop_rgb_len`）。返回的字节缓冲由调用方
`holo_region_result_clear()` 释放；修改它们不影响地图。**结果不包含任何字/词/行框字段。**

## 7. 与 G01 `regions.tsv` 的只读对应

G01 的 `payload/regions.tsv`（表头 `region\tpage\tdoc\tline_start\tline_end\tx\ty\tw\th\tprecision`，
UTF-8、CRLF、16 行）是合成夹具，不是产品格式。其到 `holo.region-table.v1` 的只读映射：

- 每行 → `regions[]` 一项：`region`/`page`/`doc`/`line_start`/`line_end`/`rect=[x,y,w,h]`/`precision`；
  `precision` 恒 `block`。
- `image_retention` 由样本变体给出（`page-preserving` / `text-only`；`region-only` 为 A03
  构造的对照变体）；`page_images` 由样本的页图文件清单与 `unit.json.checksums` 给出
  （page 4 缺图 → 不列）；`text` 由 `pages.tsv` 给出；`text_version` 由 `unit.json` 的
  `id`/`generation`/`source_repo` 给出；`coordinate_space` 取 G01 声明；`precision=block`、
  `no_character_boxes=true` 取 `unit.json.unit_policy`。
- `oracle.py` 的 `OFFSET_MISMATCH`/`SEARCH_MISMATCH`/`VERSION_MISMATCH` 与 K1/A03 错误码的
  对应见 §5.1。
- `tests/check_region_table.py` 从夹具内嵌的 G01 原始字节（`pages.tsv`、`regions.tsv`、7 张
  PNG）独立重算行偏移、区域矩形、裁剪摘要与状态，再与夹具声明的表/case 逐项比对，不把
  `expected.*` 当作事实来源。checker 的 "逐项比对" 覆盖：夹具表 5 张（含规范化重建）、
  `expected` 的元数据（`pages_sha256`/`pages_gen2_sha256`/`pages_bytes`/`regions_tsv_sha256`/
  `region_count`/`content_version`）、正例 `hits`（映射/矩形/文本列/摘要/裁剪/页图/状态）、
  `states`（page-preserving/text-only/region-only/external 的可用性值）、`rejections` 的
  **全部 15 个名字与期望值**（`CODE` 或 `CODE/reason`，由 checker 实际运行参考实现后比对）。
  篡改上述任一值或表/裁剪/原始字节都应得到干净断言失败（exit 1）而非 traceback（exit 2）。

## 8. A02 registry 复用与登记

`holo_region_map_register_objects(map, reg, snapshot)` 把区域表内容登记进 A02 对象登记
（`object_refs.h`），不另建存储：

- **区域对象**：`object = region`，`kind = "region"`，`unit`/`generation` = 文本版本；
  facet：`ocr-text`（content = 区域逻辑文本；`space = "pages"`、`space_bytes` = 整份
  `pages.tsv`；`span = [line_start, line_end)`；`page`/`doc`/`region`/`line_offset=line_start`）
  + 当裁剪可获得时 `region-image`（content = 裁剪 RGB888；`width`/`height` = 矩形 w/h；
  `precision=block`；`page`/`doc`/`region`）。
- **页图对象**：`object = page_images[].object`（缺省 `page-%04d`），`kind="page-image"`，
  仅当页图字节可获得时登记；facet `page-image`（content = 整页 RGB888；`width`/`height`；
  `precision=block`；`page`/`doc`）。缺图页不登记页对象。
- 每个对象带显式 `introduced=[snapshot]`，因此 A02 校验该 snapshot 把 `unit` 映射到本表的
  `generation`；snapshot 缺失或映射到其它代次 → 首个对象登记即失败（`INVALID_ARGUMENT`
  113 / `VERSION_NOT_FOUND` 等），**不产生部分对象/空间/blob**（首个对象失败时）。后续对象
  失败时按 A02 的逐对象原子性保留先前对象（A02 文档边界，非整表事务）。
- 内容寻址与去重沿用 A02：G01 `page-preserving` 表登记后为 23 个对象、1 个共享逻辑空间、
  37 条 facet binding、36 个 blob；`p03r02` 与 `p07r01` 的 `region-image` 共享 1 个
  `17926ba7…` blob（binding_count=2、object_count=2），二者的 `ocr-text` 共享 1 个
  `4e15edc1…` blob；`stored_copies=1`。`region-only` 为 16 对象/29 blob/30 binding；
  `text-only` 为 16 对象/16 blob/16 binding；缺图页 + 保留裁剪为 23 对象/37 blob/38 binding。
- 登记后可继续用 A02 解析 K1 引用：`region-image` facet → 裁剪字节；
  `page-image` + `rect-px` → 同一裁剪字节；`ocr-text` + `utf8-bytes [561,567)` →
  `疆域`（`selected_sha256=7bdfde86…cc4c`，`content_sha256=4e15edc1…0334`）。
- 以 registry 为图像来源打开地图（`registry` + `registry_snapshot`，不设根目录）时，结果与
  文件模式逐字节一致（摘要相同）；`region-only`/`text-only`/缺图页的状态只由保留变体与
  registry 中对象/facet 的存在性决定（§6.4）。

## 9. 版本兼容与拒绝矩阵

| 项 | v1 支持 | 拒绝 |
|---|---|---|
| 表格式 | `holo.region-table.v1` | 其它 → `TABLE_FORMAT_UNKNOWN`；缺失 → `REF_FORMAT_INVALID` |
| 文本版本 | 一个 `unit@generation`；可选 snapshot 钉 | 不一致 → `VERSION_NOT_FOUND`；可变指针 → `MUTABLE_CURRENT_FORBIDDEN` |
| 文本 | UTF-8、CRLF、`source=pages` | LF/裸 CR → `TABLE_CORRUPT`；非 UTF-8 → `INVALID_UTF8`；长度/摘要不符 → `DIGEST_MISMATCH` |
| 区域 | 块级矩形、行对齐、不重叠、唯一映射 | 重复/重叠/未对齐/列不一致 → `TABLE_CORRUPT`；无区域 → `UNKNOWN_REGION` |
| 精度 | `block`；`no_character_boxes=true` | 更细/更细声称 → `PRECISION_CLAIM_VIOLATION`；请求更细 → `PRECISION_NOT_AVAILABLE`；缺失 → `PRECISION_REQUIRED` |
| 坐标 | 固定左上/右/下/像素/RGB888 | 其它 → `COORDINATE_SPACE_INVALID` |
| 页图 | PNG（8-bit RGB、非隔行）或 raw-rgb888 | 其它 PNG 类型/隔行 → `IMAGE_DECODE_FAILED`；尺寸/摘要不符 → `DIGEST_MISMATCH` |
| 区域图 | `region_images[]` raw-rgb888 或 registry `region-image` | 其它编码 → `TABLE_CORRUPT`；缺失 → `REGION_IMAGE_MISSING`；不符 → `REGION_IMAGE_MISMATCH` |
| 身份形态（K1 §2.2(4)） | 逻辑 id：`repo`、`snapshot`、`regions[].region`、`page_images[].object` | 快照 `cursor*`（大小写不敏感）→ `CURSOR_NOT_IDENTITY`；对象/区域/页对象 `*.chunk`/`*.holoset`/`*.part-*` → `VOLUME_NOT_IDENTITY`；`part-NNNN` → `PART_NOT_IDENTITY`；游标对象/URL/路径/可变指针 → 各自专属码；均先于模式与查找 |
| 矩形上界 | 各分量 ≤ `2^31-1`；有页图时 `x+w≤W`、`y+h≤H`（无溢出比较） | 超上界/越界 → `RECT_OUT_OF_BOUNDS`；负/零 → `RECT_INVALID`；不会进入裁剪/`memcpy` |
| 保留变体 | `page-preserving`/`text-only`/`region-only` | 其它 → `TABLE_CORRUPT`；`text-only` 声明图像 → `TABLE_CORRUPT`；`region-only` 声明页图 → `TABLE_CORRUPT` |
| 旧格式 | G01 `regions.tsv` 只读导入（§7） | 不作为产品表直接加载；必须转换为 v1 |
| 变换链 | 不支持（K1 §12.3(7)） | 不定义旋转/缩放/裁边字段；出现即未知字段或精度/表错误 |
| 未知字段 | 无（闭合） | `REF_FIELD_UNKNOWN`；精度声称字段 → `PRECISION_CLAIM_VIOLATION` |

## 10. 只读、所有权与不确定性

- 打开地图只读表与文本；定位只读图像/registry；均不写文件；`holo_region_locate` 对
  `const HoloRegionMap *` 生效。返回字节归调用方，清理函数只释放结果。
- 地图在打开后不可变，可被多个读调用复用；`register_objects` 是唯一写入入口且只写调用方
  传入的 A02 registry。
- 与同一文本版本绑定的区域表摘要应被下游记录（`table_sha256`），以便索引/缓存判定新鲜度；
  本模块不维护可变 `CURRENT` 指针。
- **文件读取上限（已披露）**：表文件（`table_path`）、`text.path`、页图文件与保留区域图文件均经
  同一读取器，单文件上限 **64 MiB**（`read_file_bytes`；含 `text` 直接字节外的文件来源）。超过
  上限按 `IO_ERROR`(112) 拒绝，错误详情为 `... exceeds the 64 MiB per-file read limit`；G01
  规模（表 ~10 KB、文本 771 B、页图 ≤5,779 B、裁剪 ≤103,680 B）远低于上限。**不是**静默截断。
- **只读访问器未找到码**：`holo_region_map_row` 越界、`holo_region_map_find_region` 不存在返回
  `134 REGISTRY_NOT_FOUND`（模块码复用，见 §6.2；非 A02 registry 错误）。
- **页图状态与整体 outcome 分离**：`want=REGION_IMAGE` 且区域裁剪满足时整体可为 `ok`；页图缺失
  (46)/未保留(119)/纯文本(45) 在 `page_image_state`/`page_image_error`/`page_image_reason`
  单列。A05/J01 必须同时检查这三个字段（不能只看整体 `outcome`）；`want=PAGE_IMAGE` 才把页图
  不可用作为整体 unavailable。`region-only` 下保留区域图文件缺失时整体 120，且
  `region_image_state=unavailable`(120)、`page_image_state=unavailable`(119)。
- 未决/限制（不隐藏）：字/词/行级框需要新的版式/OCR 数据源与 v2 表（v1 只有 `block`）；
  几何变换链（旋转/缩放/裁边）留给 A05/后续 ADR；一个表只覆盖一个 `unit@generation`，
  多 unit 需多表；非 `pages` 文本空间、灰度/alpha/隔行 PNG、PDF 解码不在 v1；区域图 v1
  仅 raw-rgb888（PNG 编码区域图留待 v2，或经 registry 存储解码后的 RGB888）；
  `pages.tsv` 文本行若含额外列（>4）按损坏拒绝；跨行区域只支持 LF 连接内容，原始字节
  摘要须用 K1 `utf8-bytes` 选择器在整份文本上取；外仓在线仅以 `repo_status=mounted` 表示，
  不涉及真实网络与认证；`repo`/`snapshot`/对象 id 的身份守卫在 A03 表加载与查询入参即执行
  （与 A01/A02 同码同序），不把禁止形态留到 A02 登记才失败；PNG 仅 8-bit RGB、非隔行、
  filter 0–4，无超时/压缩炸弹配额（解码输出尺寸上限 2^20×2^20，受 64 MiB 文件上限与分配
  失败保护）。

## 11. 下游 A05 与 J01 消费

- **A05（导入/单次调用/派生）**：从 `holo_region_locate` 取得区域/矩形/裁剪摘要与可选的
  区域图字节，作为 `region-image`/`derived image` 的输入；登记派生对象时复用 A02
  `register_object`/`promote`/`derive` 路径（A05 范围），输入版本钉用 `content_version`、
  `table_sha256`、`region_text_sha256`、`crop_rgb_sha256` 固定；输出对象不得覆盖输入区域
  对象或区域表。仅区域图/缺图页/纯文本状态按 `outcome`/`error`/`reason` 原样传播，不得把
  `unavailable` 渲染成空集。**A05 必须同时检查 `page_image_state`/`page_image_error`/
  `page_image_reason`**：`want=REGION_IMAGE` 成功（overall `ok`）时页图仍可能为 46/119/45，
  不能由整体 `ok` 推断页图可用；`region-only` 保留区域图文件缺失时整体 120 且两状态均
  unavailable。
- **J01/QA**：以 G01 真值 + 本规范 + `check_region_table.py` + `test_region_map` 为对照：
  page 7 520/561 → `p07r01` `[120,100,97,289]` → `17926ba7…faf4`；重复区同摘要；缺图页
  文本可查、取图明确不可用；纯文本与仅区域图状态区分；块框不推断字框。
- **视图/编辑**：只能在块级矩形上高亮；不得把"裁剪图恰好包含这些字"当作字级定位；需要
  字级定位时必须换用声明了相应精度的新区域表/新数据源。
- **回退**：v1 写入失败/撤销不得破坏已发布的表与对象；registry 登记逐对象原子（A02）；
  区域表本身只读，回退等价于选用旧表字节（`table_sha256` 钉）。v2 出现前，v1 读者必须
  拒绝未知 `format`，不得把新表当旧表读。

## 12. 实际路径、测试入口与建议差异

| 角色 | 卡片/建议路径 | 实际路径（相对工作区根） |
|---|---|---|
| 区域表规范 | `docs/region-table-v1.md`（spec 仓） | `repos/holotheca-spec/docs/region-table-v1.md` |
| JSON Schema | `schema/region-table-v1.json` | `repos/holotheca-spec/schema/region-table-v1.json` |
| 夹具 | `tests/fixtures/region-table.json` | `repos/holotheca-spec/tests/fixtures/region-table.json` |
| 独立校验器 | （按需） | `repos/holotheca-spec/tests/check_region_table.py` |
| C 模块/头 | components-base 区域映射模块 | `repos/holotheca-components-base/src/region_map.c`、`include/holo/region_map.h` |
| 测试入口 | `components-base/tests/test_region_map.c` | `repos/holotheca-components-base/tests/test_region_map.c`（实际仓库前缀 `repos/`；与卡一致） |
| 构建 | `zig build test` | `components-base/build.zig` 注册 `region-map-tests`；`core/cli` 源清单各加 `src/region_map.c`（H-A03） |

校验入口：

```powershell
# spec 夹具 + 独立重算 + 甄别自测
python -B tests/check_region_table.py            # cwd = repos/holotheca-spec；exit 0 通过
# 产品测试（隔离缓存）
zig build test
```

`check_region_table.py` 退出码：`0` 全部通过；`1` 断言失败；`2` 夹具/结构错误。
