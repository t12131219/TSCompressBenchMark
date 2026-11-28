# BaseTSBenchMark Codec 原生输入能力登记与兼容流程

## 1. 文档目的

本文定义 BaseTSBenchMark 在读取统一的类型保真输入之后，如何为每个 codec 登记原生输入能力、执行兼容性匹配、进行必要的显式适配，并分别报告原生 codec 性能、预处理性能和端到端性能。

本文解决的问题不是让所有 codec 强行接受所有数据，而是建立一个可审计的兼容矩阵：

```text
codec × dtype × layout × timestamp × missing policy × transform
```

每个组合必须明确属于以下状态之一：

1. **direct（直接兼容）**：输入无需转换，直接进入原生 codec；
2. **explicit-adaptation（显式适配）**：按配置执行登记过的类型、布局、缺失或时间轴转换；
3. **byte-only（仅字节档）**：codec 只处理原始字节，不理解其中的数值、列、时间或缺失语义；
4. **unsupported（不兼容）**：拒绝运行，并给出可审计的原因。

核心原则是：**不隐式类型转换、不隐式添加或删除时间戳、不隐式补全缺失值，也不把经过适配的结果冒充为 codec 的原生性能。**

本文与以下文档配合使用：

- [多格式类型保真输入设计](1-BaseTSBenchMark_多格式类型保真输入设计.md)：定义文件读取、类型保真、时间轴、表头、类型推断和缺失值处理；
- [建设目标与验收方案](0-BaseTSBenchMark_建设目标与验收方案.md)：定义整体 benchmark 的验收合同和主表口径。

---

## 2. 总体流程

不同格式的文件先由读取层生成 `PreparedInput`，然后与目标 codec 的 `CodecProfile` 匹配。只有匹配结果明确后，才允许创建实际送入 C/C++ codec 的原生输入缓冲区。

```text
文件或逻辑分片组
    + manifest / 显式数据源配置
    ↓
CSV / TXT / NPY 读取器
    ↓
PreparedInput
    ↓
CodecProfile 能力匹配
    ↓
CompatibilityDecision
    ├── direct
    ├── explicit-adaptation
    ├── byte-only
    └── unsupported
    ↓
可选的、已登记的显式转换
    ↓
NativeInput
    ↓
C/C++ encoder / decoder
    ↓
恢复校验、字节账本和性能报告
```

推荐将每次运行拆成以下步骤：

1. 读取源文件并保留原始 dtype、布局、列序、缺失规则和时间轴；
2. 生成 `PreparedInput` 及其来源摘要；
3. 加载目标 codec 的 `CodecProfile`；
4. 进行 dtype、布局、形状、时间轴和缺失语义匹配；
5. 若不直接兼容，只执行 profile 中明确登记的转换；
6. 对转换结果执行范围、精度、长度、顺序和缺失语义检查；
7. 生成 `NativeInput`，再调用原生 encoder/decoder；
8. 分别报告原生 codec、预处理和端到端性能；
9. 记录完整的来源、转换和恢复证据。

---

## 3. Codec 原生输入能力登记表

每个 codec 或 selection 应有一份独立的 `CodecProfile`。不能只登记“支持浮点数”或“支持整数”，而应明确它实际接收的 ABI、布局和语义。

建议的 profile 结构如下：

```text
codec_profile
├── identity
├── selections
├── value_dtypes
├── value_layout
├── shape_constraints
├── timestamp
├── missing_values
├── native_input_bytes
├── allowed_transforms
├── output_semantics
└── quality_contract
```

### 3.1 建议登记字段

| 字段 | 内容 | 示例 |
| --- | --- | --- |
| `codec` | codec 名称及版本 | `gorilla` |
| `selection` | 具体算法选择、变体或压缩级别 | `gorilla-xor2` |
| `value_dtypes` | 原生入口接受的值 dtype | `float64`、`uint16` |
| `value_layout` | 值的组织方式 | `V-only-contiguous`、`T/V-row-wise`、`interleaved`、`raw-byte-span` |
| `shape_constraints` | 行数、变量数、块大小和对齐限制 | `variables=1..N`、`block=512` |
| `timestamp.required` | 是否必须有真实时间轴 | `true` / `false` |
| `timestamp.dtype` | 时间轴原生类型 | `int64` |
| `timestamp.unit` | 时间单位 | `unix_ms` |
| `timestamp.order` | 是否要求递增、严格递增或允许重复 | `strictly-increasing` |
| `missing.semantic` | codec 是否理解缺失语义 | `false` |
| `missing.allowed` | 可接受的缺失形式 | `none`、`NaN-as-value`、`sentinel` |
| `native_input_bytes` | 原生输入的有效字节范围和计量方式 | 值字节、T/V 字节、序列化字节 |
| `allowed_transforms` | 允许的显式转换 | `float32_to_float64` |
| `output_semantics` | 解码后保证的语义 | 数值恢复、位级恢复或仅字节恢复 |
| `quality_contract` | 完整性、截尾拒绝、跨进程恢复等要求 | `exact-roundtrip` |

### 3.2 Profile 不是泛化声明

一个 codec 可能同时有多个 profile。例如 Sprintz 的原生 `uint16` 通道和当前主表中的 f64 位片档，虽然都调用 Sprintz，但二者的输入语义完全不同，必须分别登记、计时和报告。

```text
sprintz-native-u16
sprintz-native-u8
sprintz-f64-bit-slices
```

不能把它们合并成一个“支持整数和浮点”的宽泛结论。

### 3.3 一个 profile 的示例

```json
{
  "codec": "gorilla",
  "selection": "gorilla-xor",
  "value_dtypes": ["float64"],
  "value_layout": "T/V-row-wise",
  "shape_constraints": {
    "variables": 1,
    "rows": ">= 1"
  },
  "timestamp": {
    "required": true,
    "dtype": "int64",
    "unit": "unix_ms",
    "timezone": "UTC",
    "order": "nondecreasing"
  },
  "missing": {
    "semantic": false,
    "allowed": ["none"]
  },
  "allowed_transforms": [
    {
      "name": "float32_to_float64",
      "lossless": true,
      "kind": "numeric-widening"
    }
  ],
  "output_semantics": "exact-value-and-timestamp-recovery"
}
```

---

## 4. `PreparedInput` 与 `NativeInput`

### 4.1 `PreparedInput`

文件解析后不应立即调用 codec，而应生成统一的、保留类型的 `PreparedInput`。其核心结构为：

```text
PreparedInput
├── values
├── value_dtype / per-column dtype
├── shape
├── columns
├── missing_mask / missing metadata
├── time_axis
├── headers
└── provenance
```

例如，带时间戳的 CSV：

```text
date,value_1,value_2
2020-01-01 00:00:00,1.0,2.0
2020-01-01 00:00:01,1.5,2.5
```

可以得到：

```text
values:
    value_1: float64[2] = [1.0, 1.5]
    value_2: float64[2] = [2.0, 2.5]

time_axis:
    int64[2] = [1577836800000, 1577836801000]

columns:
    ["value_1", "value_2"]

header:
    ["date", "value_1", "value_2"]
```

`PreparedInput` 保留的是统一的访问方式，不是将所有值统一成同一个 dtype。`int8`、`int16`、`uint64`、`float32` 和 `float64` 仍然是不同的 typed 缓冲区；异质列应独立保存。

### 4.2 `NativeInput`

`NativeInput` 是经过兼容性决策后，真正传给 C/C++ 适配层的输入。它必须附带：

- 源输入身份和摘要；
- 原生 dtype 与布局；
- 时间轴处理结果；
- 缺失处理结果；
- 所有显式转换及其精度结论；
- 原生输入的字节数和摘要；
- 与 profile 的绑定关系。

`NativeInput` 不应通过临时落盘文件传递。优先在内存中创建连续缓冲区，避免产生不必要的中间文件；若某个原生 API 只能接收文件，则必须把文件封装、文件头、目录和字节计量明确登记到该 profile 中。

---

## 5. 兼容性匹配

### 5.1 匹配输入

匹配至少检查以下维度：

```text
PreparedInput
    + CodecProfile
    + 显式运行配置
    ↓
CompatibilityDecision
```

检查内容包括：

- dtype、位宽、符号性和字节序；
- 行数、变量数、内存布局和交错方式；
- 时间轴是否存在、类型、单位、时区、精度和单调性；
- 缺失值的表示、哨兵和 NaN 语义；
- codec 是否要求单变量或允许多变量；
- codec 是否要求固定块长度、对齐或外部长度信息；
- 输入转换是否已在 `allowed_transforms` 中登记。

### 5.2 匹配结果示例

需要显式扩宽时：

```json
{
  "status": "explicit-adaptation-required",
  "source_dtype": "float32",
  "native_dtype": "float64",
  "transform": "float32_to_float64",
  "lossless": true,
  "timestamp_action": "preserve",
  "missing_action": "reject",
  "reason": "codec profile accepts only float64 values"
}
```

不满足真实时间轴要求时：

```json
{
  "status": "incompatible",
  "reason": "codec requires a real timestamp axis, but input is V-only",
  "suggested_actions": [
    "bind an explicitly supplied external time axis",
    "use a V-only codec profile if one exists"
  ]
}
```

仅字节档时：

```json
{
  "status": "byte-only",
  "source_dtype": "uint64",
  "serialization": "little-endian-C-contiguous",
  "semantic_guarantee": "byte-exact recovery only"
}
```

### 5.3 不兼容时必须拒绝

以下行为均不允许：

```text
uint64 → float64 → codec
V-only → 自动添加行号时间戳
带时间戳 → codec 不支持时自动删除而不记账
NaN / 整数哨兵 → 自动填 0
多列 → 自动改变列序或静默丢列
```

如果用户需要这些行为，应在配置中显式声明，并产生一个新的适配 profile 或运行变体。

---

## 6. 显式适配与计时边界

### 6.1 允许的转换

可以登记的转换包括：

```text
float32 → float64
float16 → float64
uint16 → uint8
f64 数值 → f64 原始位片
T/V → V-only
V-only + 外部轴 → T/V
typed buffer → 明确的小端字节视图
```

每项转换都必须说明：

- 转换名称和实现；
- 源 dtype、目标 dtype 和布局；
- 是否无损；
- 范围、精度和溢出检查；
- 是否改变缺失语义；
- 是否改变时间轴；
- 是否进入原生 codec 计时；
- 是否创建独立的性能档位。

### 6.2 计时边界

通常应遵循：

```text
文件读取、格式解析、类型推断、类型转换、缺失补全、时间轴添加/删除
    不计入“原生 codec 性能”

已准备好的原生输入缓冲区
    → C/C++ encoder
    → 原生输出
    计入“原生 codec 性能”
```

这不表示预处理没有价值，而是要单独报告它。若 benchmark 还需要衡量实际应用吞吐，应增加端到端档位，而不是把三种耗时混在一个带宽数字中。

### 6.3 转换证据

每次显式适配至少记录：

```text
source_dtype
native_dtype
source_shape
native_shape
source_layout
native_layout
timestamp_mode
missing_policy
conversion
conversion_lossless
source_values_sha256
native_input_sha256
source_bytes
native_input_bytes
```

若转换有损，还应记录：

```text
range_check
rounded_values
overflow_count
precision_loss_count
changed_missing_count
```

---

## 7. 三层性能报告

### 7.1 原生 codec 性能

```text
Prepared native input
    → native encode/decode
```

该指标表示在原生输入已经准备好的情况下，C/C++ codec 的编码和解码吞吐。不能包含 CSV/NPY 解析、类型转换或缺失补全。

### 7.2 预处理性能

```text
源输入
    → dtype 转换
    → 缺失值处理
    → 时间轴处理
    → NativeInput
```

该指标用于反映把真实数据整理成 codec 所需格式的开销。

### 7.3 端到端性能

```text
文件读取
    → 类型推断
    → 表头处理
    → 缺失处理
    → 时间轴处理
    → codec
    → 恢复和校验
```

端到端吞吐反映实际使用路径，但不能命名为“原生 codec 性能”。结果表中建议同时保留：

| 指标 | 是否包含文件读取 | 是否包含适配 | 主要含义 |
| --- | --- | --- | --- |
| `native_codec` | 否 | 否或仅包含已固定的原生 ABI 准备 | codec 本体能力 |
| `preprocess` | 否 | 是 | 输入整理成本 |
| `end_to_end` | 是 | 是 | 实际应用吞吐 |

---

## 8. Sprintz 的登记与匹配示例

Sprintz 当前至少需要区分两个输入语义档位。

### 8.1 原生整数档

适合真正的整数通道，例如 `uint8` 和 `uint16`：

```json
{
  "codec": "sprintz",
  "selection": "native-u16",
  "value_dtypes": ["uint16"],
  "value_layout": "interleaved-integer-channels",
  "timestamp": {
    "required": false,
    "action": "drop-only-when-explicit"
  },
  "missing": {
    "semantic": false,
    "allowed": ["none"]
  },
  "shape_constraints": {
    "variables": ">= 1"
  }
}
```

这表示 Sprintz 看到的是实际的 `uint16` 数值，而不是浮点数的字节或位片。

### 8.2 当前主表的 f64 位片档

当前 BaseBench 的 Sprintz 主表档不是“Sprintz 理解 f64 数值”，而是：

```text
float64 数值
    → 8 个原始字节
    → 4 × uint16 位片
    → Sprintz
```

这是位级无损编码，但 Sprintz 只理解整数通道，不理解原始浮点值。两个档位必须分开计量：

| 档位 | Sprintz 看到的内容 | 语义 |
| --- | --- | --- |
| 原生整数档 | 真正的 `uint8` / `uint16` 值 | 数值整数通道 |
| f64 位片档 | binary64 的原始位模式 | 字节/位模式压缩 |

不能把两种档位的压缩率、带宽和查询结论合并成一组“Sprintz 浮点性能”。

### 8.3 缺失值

Sprintz 不应默认解释缺失语义。例如 `uint16` 最大值 `65535` 在 clean 文件中可能是合法值，在 missing 文件中才可能是缺失哨兵。

可以建立三个明确 profile：

```text
sprintz-raw-integer
    将哨兵当普通整数编码

sprintz-missing-rejected
    遇到缺失直接拒绝

sprintz-imputed
    先按配置补全，再编码
```

如果启用补全：

```text
uint16 missing
    → 线性插值 / 邻值复制 / 零填充
    → uint16
    → Sprintz
```

必须记录补全规则，并明确恢复值是补全值，不是原始缺失观测值。

### 8.4 时间戳

Sprintz V-only profile 不应自动接收时间轴。带时间戳输入只有在配置明确设置 `timestamp_mode: "drop"` 后，才能只将值列送入 Sprintz；结果应报告为 **V-only Sprintz**，时间轴不计入 `B_in`。

如果要让 Sprintz 同时处理时间和值，必须新增独立的 `Sprintz-T/V-byte` 或其他明确布局 profile，登记时间戳类型、值类型、交错方式和字节计量口径。

### 8.5 原生整数通道查询

在 #18–21 的 typed 配置中设置 `sprintz_query: "auto"`、`"scalar"` 或 `"simd"`，使 `run-typed` 调用 C++ `Codec::query`。查询返回每个原生无符号整数通道的计数、和及最大值。经过量化或位片转换的通道结果按转换后的表示解释。未设置该选项时只运行编解码。

显式请求 SIMD 需要 generic 编码路径。`check-typed` 在构建前拒绝 SIMD 与 lowdim 的组合，包括 `auto` 编码路径按通道数实际选择 lowdim 的情形。运行结果分别记录请求和实际使用的查询后端、查询耗时及编解码耗时。带 Huff0 的变体在原生查询时间内解包。示例见[两套 CSV 的查询复验](Other/03-原版对照样本与复验方法.md#sprintz-typed-query)。

---

## 9. Gorilla 的登记与匹配示例

### 9.1 原生 T/V 输入

Gorilla 的典型原生输入是：

```text
int64 timestamp + float64 value
```

推荐登记为：

```json
{
  "codec": "gorilla",
  "selection": "xor",
  "value_dtypes": ["float64"],
  "value_layout": "T/V-row-wise",
  "timestamp": {
    "required": true,
    "dtype": "int64",
    "unit": "unix_ms",
    "timezone": "UTC",
    "order": "nondecreasing"
  },
  "missing": {
    "semantic": false,
    "allowed": ["none"]
  },
  "allowed_transforms": ["float32_to_float64", "float16_to_float64"]
}
```

实际输入可表示为：

```text
(T0, V0), (T1, V1), (T2, V2)
```

### 9.2 `float32` 和 `float16`

若原生 Gorilla 入口只接受 `float64`，可显式登记：

```text
float32 → float64
float16 → float64
```

这是数值扩宽，通常可以无损表示源值，但它不是保留原始 `float32` 或 `float16` 字节。结果应标注为：

```text
Gorilla / f32-widened-to-f64
Gorilla / f16-widened-to-f64
```

不能与 `Gorilla / native-f64` 混为同一性能档。

### 9.3 缺失值

当值列出现 `NaN` 时，必须根据 profile 处理：

- profile 明确允许把 NaN 当作值的位模式：按位模式编码；
- profile 不允许 NaN：拒绝；
- 用户显式选择补全：先补全，再转 f64，再送 Gorilla。

例如：

```text
T0, 1.0
T1, NaN
T2, 3.0
```

线性补全后可以变为：

```text
T0, 1.0
T1, 2.0
T2, 3.0
```

恢复出的 `2.0` 是补全值，不是原始观测值，报告中必须保留这个区别。

### 9.4 时间轴检查

Gorilla 需要真实时间轴时，应检查：

- V-only 输入是否显式绑定外部轴；
- 时间戳能否表示为 `int64` Unix ms；
- 是否存在重复、倒序或不规则时间；
- 时区是否明确；
- 从更高精度时间转换到毫秒时是否丢失信息；
- 是否使用真实轴、外部轴或合成轴。

V-only 输入不能自动用行号伪造真实时间戳。带时间戳输入若显式删除时间轴后再运行，只能进入 V-only profile，不能继续声称使用 Gorilla 的 T/V profile。

---

## 10. ELF 的登记与匹配示例

### 10.1 原生输入

ELF 当前主要可登记为 V-only binary64 输入，并按固定数量的值进行块处理：

```json
{
  "codec": "elf",
  "selection": "default",
  "value_dtypes": ["float64"],
  "value_layout": "V-only-contiguous",
  "shape_constraints": {
    "block_values": 512
  },
  "timestamp": {
    "required": false
  },
  "missing": {
    "semantic": false,
    "allowed": ["none"],
    "NaN": "reject"
  },
  "special_values": [
    "positive_zero",
    "negative_zero",
    "infinity",
    "subnormal"
  ],
  "allowed_transforms": ["float32_to_float64"]
}
```

### 10.2 其他 dtype

`float32 → float64` 可以是无损扩宽，但结果实际测量的是 f64 原生入口，必须标为：

```text
ELF / float32-widened-to-f64
```

不能写成 `ELF / native-float32`，除非源工程确实提供 f32 原生入口。

对于整数：

```text
int8 / int16 / int32 → float64
int64 → float64
```

均不能默认发生。尤其 `int64` 大于 `2^53` 的整数可能无法由 f64 精确表示。若确实需要测试，必须：

1. 在 profile 中显式登记 `int64_to_float64`；
2. 对所有值进行精确可表示性检查；
3. 发现不可精确表示时拒绝；
4. 记录转换是否无损。

例如：

```text
int64 = 9007199254740993
```

转为 f64 后可能变成 `9007199254740992`，因此不能进入无损 ELF profile。

### 10.3 缺失值和时间轴

ELF 的 NaN 拒绝路径意味着：

```text
missing float → NaN
```

不能直接进入正向编码。可选处理只有：

- 拒绝；
- 显式补全；
- 源工程明确支持时，将 NaN 作为特殊值编码。

默认不把 NaN 自动转换成 0。

ELF 是 V-only codec。带时间戳输入必须显式执行 `drop` 后才能进入当前 profile；如果需要保留时间轴，应新增 T/V profile 或将时间轴作为单独的字节流编码。

---

## 11. LZ4 的登记与匹配示例

LZ4 在 BaseTSBenchMark 中属于字节 codec，而不是数值语义 codec。它不理解输入是整数、浮点数、时间戳还是缺失值。

### 11.1 原生输入能力

可以登记为：

```json
{
  "codec": "lz4",
  "selection": "frame-or-block",
  "value_dtypes": ["any-supported-typed-buffer"],
  "value_layout": "raw-byte-span",
  "timestamp": {
    "required": false
  },
  "missing": {
    "semantic": false,
    "mode": "raw-bytes-only"
  },
  "block_limit": 65536,
  "output_semantics": "byte-exact-recovery"
}
```

对 `int16[rows, 4]`，合法路径是：

```text
int16 typed buffer
    → 明确的小端、C-contiguous 字节视图
    → LZ4
```

报告必须按实际字节档区分：

```text
LZ4 / raw-int16-le
LZ4 / raw-f32-le
LZ4 / raw-f64-le
LZ4 / raw-T/V-le
```

不能只写“LZ4 压缩数据集”，因为不同 dtype、布局和时间轴序列化方式会产生不同的字节流。

### 11.2 时间戳布局

带时间戳输入可以建立两个互不混淆的 profile。

**V-only 字节档：**

```text
删除 time_axis
    → 只序列化 values
    → LZ4
```

**T/V 字节档：**

```text
[timestamp_0][value_0]
[timestamp_1][value_1]
...
```

或者采用分离数组：

```text
timestamp array
value array
```

交错布局和分离数组的压缩输出可能完全不同，必须作为不同 profile，明确字节顺序、字段宽度、列序和目录信息。

### 11.3 缺失值

对 LZ4 来说，`uint16 = 65535` 只是两个字节；它是不是缺失，只能由上层 manifest 和 `PreparedInput` 解释。逐字节恢复不等于恢复了缺失语义。

启用补全时：

```text
原始 typed values
    → 缺失补全
    → 按目标 dtype 序列化为小端字节
    → LZ4
```

报告应至少记录：

```text
preprocessing = linear_imputation
codec_input = int16-little-endian-bytes
```

### 11.4 LZ4 的格式边界

如果某条 LZ4/LZSSE 路线使用 raw block 和外部长度信息，还应登记：

- block logical length；
- compressed length；
- raw/compressed 标记；
- 外部 block directory；
- 是否属于完整自描述 frame；
- 解码是否依赖外部元数据。

仅凭外部长度才能解码的字节块，不能直接称为完全自描述的原生 frame。

---

## 12. 推荐兼容矩阵

可为每个 selection 生成如下登记表：

| Codec | 输入 dtype | 布局 | 时间轴 | 缺失 | 允许转换 | 结果档位 |
| --- | --- | --- | --- | --- | --- | --- |
| Sprintz | `uint8` / `uint16` | 整数通道 | 不支持 | raw / reject / impute | 显式位片或类型转换 | 原生整数档 |
| Sprintz | `float64` | `4×uint16` 位片 | 不支持 | NaN 作为位模式或拒绝 | f64 → 位片 | 当前主表档 |
| Gorilla | `float64` | T/V row-wise | 必需 | 按 profile | f32 → f64 可选 | 原生 T/V |
| ELF | `float64` | V-only contiguous | 不需要 | NaN 拒绝 | f32 → f64 可选 | 原生 V-only |
| LZ4 | 任意 typed bytes | raw byte span | 可序列化 | 无数值语义 | typed → LE bytes | 字节档 |

建议将兼容矩阵拆成两个层次：

1. **静态能力矩阵**：由 codec profile 声明，说明源工程和适配层允许什么；
2. **运行决策矩阵**：由具体 `PreparedInput`、配置和数据内容计算，说明本次运行为什么 direct、adaptation 或 unsupported。

同一个 codec profile 对不同数据文件可能产生不同结果，例如 `int64 → float64` 在小整数输入上可以无损，在包含 `9007199254740993` 时则必须拒绝。

---

## 13. 配置示例

### 13.1 Sprintz 原生 `uint16`

```json
{
  "input_mode": "typed",
  "data_file": "datasets/codec-input-fixtures-v2/uint16-4var-clean-05mb.npy",
  "codec": "sprintz",
  "dtype_policy": "manifest",
  "timestamp_mode": "drop",
  "missing_policy": "reject",
  "layout": "uint16-interleaved",
  "profile": "sprintz-native-u16"
}
```

### 13.2 Gorilla T/V

```json
{
  "input_mode": "typed",
  "data_file": "datasets/codec-input-fixtures-v2-with-timestamp/float32-1var-clean-05mb.npy",
  "codec": "gorilla",
  "dtype_policy": "manifest",
  "dtype_transform": "float32_to_float64",
  "timestamp_mode": "keep",
  "missing_policy": "reject",
  "profile": "gorilla-t-int64ms-v-f64"
}
```

### 13.3 ELF 显式补全

```json
{
  "input_mode": "typed",
  "data_file": "datasets/codec-input-fixtures-v2/float64-1var-missing-05mb.npy",
  "codec": "elf",
  "timestamp_mode": "drop",
  "missing_policy": {
    "mode": "impute",
    "method": "linear"
  },
  "profile": "elf-v-f64-linear-imputed"
}
```

### 13.4 LZ4 原始字节

```json
{
  "input_mode": "typed",
  "data_file": "datasets/codec-input-fixtures-v2/uint64-4var-clean-05mb.npy",
  "codec": "lz4",
  "timestamp_mode": "drop",
  "missing_policy": "raw",
  "byte_serialization": "little-endian-c",
  "profile": "lz4-raw-u64-le"
}
```

配置中的 `dtype_transform`、`timestamp_mode`、`missing_policy` 和 `byte_serialization` 均是显式合同，不是读取器或 codec 适配层的默认隐式行为。

---

## 14. 验收和审计要求

对每个新增 profile，至少应验证以下内容：

### 14.1 输入能力验证

- 直接支持的 dtype、位宽、符号性和字节序；
- 单变量、多变量和列布局；
- 最小长度、块边界和空输入行为；
- 时间轴存在、缺失、重复、倒序和精度转换；
- clean 数据与 missing 数据的哨兵区别；
- NaN、负零、无穷、极值和次正规数；
- profile 声明的 ABI 与实际 C/C++ 入口一致。

### 14.2 显式转换验证

- 转换名称与配置一致；
- 转换前后源值和目标值摘要可复现；
- 无损转换确实逐值或逐位可验证；
- 有损转换能够记录变化数量和原因；
- 整数到浮点的精度边界已检查；
- 补全位置、方法和前后摘要已记录；
- 时间轴添加、删除或转换均有来源和对齐记录。

### 14.3 原生恢复验证

- encode/decode 在同一进程和独立进程中均可恢复；
- 恢复值、恢复字节或恢复 T/V 对按 profile 的语义逐项核对；
- 截尾、错误头、错误长度、错误字典或错误时间轴能够拒绝；
- 输出帧的所有元数据都能解释；
- `B_in`、`B_out`、压缩比和编码/解码带宽使用同一 profile 的计量口径。

### 14.4 报告标签

主表或结果文件必须能够区分：

```text
read-success
native-compatible
explicit-adaptation
byte-only
unsupported
```

并进一步标记：

```text
source_dtype
native_dtype
source_layout
native_layout
timestamp_mode
missing_policy
conversion_lossless
semantic_guarantee
```

读取成功不等于 codec 兼容；字节级恢复成功也不等于数值或缺失语义恢复成功。

---

## 15. 最重要的原则

### 15.1 不隐式类型转换

不能出现：

```text
uint64 → float64 → codec
```

除非配置明确要求、profile 允许，并且通过精度检查。

### 15.2 不隐式添加或删除时间戳

不能因为 codec 不支持时间戳就自动删除，也不能因为 codec 需要时间戳就自动使用行号伪造。

### 15.3 不隐式补缺失

默认应保持源数据：

```text
missing_policy = preserve
```

只有显式设置：

```text
missing_policy = impute
```

才执行线性插值、邻值复制或零填充。

### 15.4 类型兼容和算法性能分开

例如：

```text
float32 → float64 → Gorilla
```

可以测量，但结果必须标为：

```text
Gorilla / f32-widened-to-f64
```

不能与：

```text
Gorilla / native-f64
```

混为同一个性能结果。

### 15.5 目标是可审计的兼容矩阵

最终目标不是让每个 codec 都支持所有输入，而是让每个输入与每个 codec 的关系都可解释：

```text
codec × dtype × layout × timestamp × missing policy × transform
    → direct / explicit-adaptation / byte-only / unsupported
```

这样既可以逐步扩大真实数据集和 dtype 覆盖，又不会把经过类型转换、时间轴处理或缺失值补全的结果误报为某个 codec 的原生性能。

---

## 16. 反例：Sprintz 的浮点输入转换不能仅凭原生 C++ API 推断

本节以 Sprintz 为反例，说明当源数据 dtype 与 codec 原生入口不一致、而转换方式又可能显著影响数值语义时，BaseBench 应如何确定默认转换方式。

这里的“反例”不是指 Sprintz 的转换方式不能使用，也不是指 BaseBench 必须拒绝这类输入，而是指：**不能在没有审核源仓库的情况下，凭经验把 float 直接转换成某种整数，或者把自定义位片方案称为 Sprintz 原生浮点支持。**

### 16.1 审核依据

本次 Sprintz 原仓库审核使用了：

```text
源码镜像：/tmp/sprintz-source
检出 commit：a056cdb67d049669875ab5487359aca99ae873ea
提交日期：2021-01-09
```

审核时应同时保留实际来源仓库、commit、文件路径和相关代码范围。上述临时源码目录只用于本次审核，不应作为 BaseBench 运行时依赖。

### 16.2 原生 C++ 入口的真实能力

Sprintz 原生 C++ 接口接收的是整数指针，而不是浮点指针。典型入口包括：

```cpp
sprintz_compress_delta_8b(const uint8_t* src, ...)
sprintz_compress_delta_16b(const uint16_t* src, ...)
sprintz_compress_xff_8b(const uint8_t* src, ...)
sprintz_compress_xff_16b(const uint16_t* src, ...)
```

源工程中没有面向 `float*` 或 `double*` 的 Sprintz 原生接口。因此，Sprintz 内核本身并不理解浮点数；当原始数据是 float 时，float 到整数的处理发生在 codec 外部的 Python 数据预处理层。

这意味着以下说法不等价：

```text
Sprintz 原生支持 float
Sprintz 的外部 benchmark 流程可以先把 float 转成整数，再调用 Sprintz
```

前者不成立，后者可以成立，但必须把转换单独登记和计量。

---

### 16.3 原仓库官方 benchmark 的量化路径

源仓库的 README 将 Sprintz 描述为面向多变量整数时间序列，并要求先将数据量化到 8-bit 或 16-bit 整数。相关实现位于：

```text
/tmp/sprintz-source/python/datasets/compress_bench.py
```

其 `_quantize()` 的数学意图大致为：

```text
x_shifted = x - min(x)
x_norm    = x_shifted / max(1, max(x_shifted))
q         = (x_norm * integer_max).astype(integer_dtype)
```

其中：

- `min` 按变量列计算；
- 目标类型可以是 `uint8` 或 `uint16`；
- `integer_max` 通常为 `255` 或 `65535`；
- 中间计算会转为 `float32`；
- 最后通过整数 cast 得到压缩器输入。

概念上的流程为：

```text
float
  → 每列减去最小值
  → 转 float32
  → 归一化到大致 [0, 1]
  → 乘以 255 或 65535
  → 转 uint8 / uint16
  → Sprintz
```

这是**有损数值量化**，不是以下两种转换：

```text
float64 原始位模式 → 无损位片
float32 → float64 的无损 widening
```

例如：

```text
原始 float：[-1.0, 0.0, 1.0]
量化 uint16：[0, 32767, 65535]
```

如果没有保存每个变量的 `min`、`max`、`offset`、`scale` 等参数，量化后的 `uint16` 无法精确恢复原始浮点值。源仓库的 `write_dataset()` 主要通过：

```python
store_mat.tofile(path)
```

将处理后的数组写入 `.dat`，该函数本身并未完整保存每列的反量化参数。因此，原仓库 benchmark 中的浮点输入应理解为：

```text
float → 外部量化 → uint8 / uint16 → Sprintz
```

而不是：

```text
float → Sprintz C++ 内核内部自动处理
```

#### BaseBench 的登记要求

如果要复刻原仓库 benchmark，BaseBench 可以登记一个候选 profile，但应补齐源仓库旧 benchmark 未完整保存的参数：

```text
每列 original_min / original_max
每列 offset / scale
source_dtype
native_dtype
rounding / cast 规则
clip 规则
是否可反量化
```

该 profile 的 `lossless` 必须为 `false`，除非对特定数据集和明确误差合同完成了可逆性证明。

---

### 16.4 量化后的 delta / zigzag 处理

源仓库的 `write_dataset()` 在量化后还可能执行 delta 和 zigzag：

```python
if delta_encode:
    store_mat = store_mat.astype(np.int32)
    store_mat[1:, :] = store_mat[1:, :] - store_mat[:-1, :]

if zigzag_encode:
    store_mat = compress.zigzag_encode(store_mat)
```

因此，某些实验的实际流程可能是：

```text
float
  → uint8 / uint16
  → delta
  → zigzag
  → Sprintz 或其他整数 codec
```

原仓库实验脚本的默认配置中同时打开了 `delta_encode` 和 `zigzag_encode`，并生成 `uint8`、`uint16` 数据档。因此不能只登记：

```text
Sprintz supports uint8 / uint16
```

还应区分：

```text
raw uint8 / uint16

delta-coded signed integer stream

zigzag-coded uint8 / uint16 stream
```

delta 和 zigzag 是否属于 codec 输入的一部分，必须由 profile 明确声明。否则会把“预处理后的整数流”误报成“原始整数流的 Sprintz 性能”。

---

### 16.5 运行时 `quantize()` 不是可逆适配器

源仓库的另一个路径位于：

```text
/tmp/sprintz-source/python/compress.py
```

其中 `quantize(X, nbits=16, minval=None, maxval=None)` 的概念流程为：

```text
float
  → 减去最小值
  → 乘 scale
  → clip 到 unsigned_max
  → 减去有符号整数中点
  → int8 / int16
```

在 `sprintz_packed_size()` 中，当输入元素宽度大于 2 字节时，代码会把输入视为“基本上是 float”，并调用该 `quantize()`；之后若存在负值，还可能进行 zigzag。

这条路径应被标记为：

```text
runtime quantization for packed-size estimation
```

而不是：

```text
reversible float-to-integer codec adapter
```

原因包括：

1. `sprintz_packed_size()` 主要计算压缩大小，而不是提供完整编解码；
2. 运行时 `quantize()` 没有返回或保存 offset/scale；
3. 其 scale 采用 `65535 / maxval` 形式，不等价于通常的 `(max - min)` min-max 量化；
4. 对负数、非零最小值或正负混合数据，映射结果可能不符合通常意义的 min-max 量化；
5. 没有完整的反量化参数和恢复合同。

因此，BaseBench 不应直接照搬该函数作为通用的、可审计的类型适配方式。若需复刻其压缩大小估计实验，应单独登记一个“历史估计兼容档”，并明确其不提供原始浮点恢复保证。

---

### 16.6 更完整的 `dfquantize2` 路径也不能自动称为 Sprintz 原生支持

源仓库还包含：

```text
/tmp/sprintz-source/python/dfquantize2.py
/tmp/sprintz-source/python/codec.py
```

其中 `dfquantize2.py` 的 `QuantizeParams` 会保存或推导：

```text
dtype
offset
scale
orig_dtype
allfinite
```

其概念流程为：

```text
原始值
  → offset = min(x)
  → 根据精度推导 scale
  → round
  → 选择 uint8 / uint16 / uint32 / uint64
  → 保存量化参数
```

反量化时再执行：

```text
integer → 原始数值类型
x = x / scale + offset
```

这比没有参数保存的量化路径更适合作为“显式适配 + 参数保存 + 解码恢复”的候选实现，但它仍然是通用 dataframe 量化器，不是 Sprintz C++ 内核的原生 float 接口。

此外，源码中的 `lossless_base10` 不能直接理解为任意 IEEE754 浮点的 bit-exact 无损。其逻辑是根据十进制位数选择 scale，并通过误差阈值（例如最大误差小于 `.01`）判断是否满足条件。因此在 BaseBench 中更准确的标记应为：

```text
conditional-lossless-under-error-contract
```

或：

```text
approximately-reversible-decimal-quantization
```

不能无条件标记为 `bit-exact-lossless`。

---

### 16.7 当前 f64 位片方案与官方量化方案不同

当前 BaseBench 可能使用以下方案：

```text
float64
  → 8 个原始字节
  → 4 × uint16
  → Sprintz
```

这与 Sprintz 原仓库的官方 benchmark 路径不同。

| 路径 | 处理过程 | 性质 |
| --- | --- | --- |
| 原 Sprintz benchmark | float → 每列归一化 → uint8 / uint16 → 可选 delta / zigzag → Sprintz | 有损数值量化 |
| 当前 BaseBench f64 位片方案 | float64 bit pattern → 4 × uint16 → Sprintz | IEEE754 位模式的无损整数化表示 |

当前位片方案可以保留，但必须标记为：

```text
explicit-adaptation
float64-bitpattern-to-4xu16
```

不能标记为：

```text
Sprintz native float64
```

因为 Sprintz 原生内核看到的仍然只是 `uint16` 数值通道，并不知道这些数值是浮点位模式的一部分。

---

### 16.8 Sprintz 的候选 profile

#### A. 原生整数档

这是最接近 Sprintz C++ API 的 profile：

```json
{
  "codec": "sprintz",
  "profile": "sprintz-native-u8",
  "input_dtype": ["uint8"],
  "layout": "row-major-interleaved",
  "timestamp": "not-supported",
  "missing": "not-supported",
  "transform": null,
  "semantic": "integer-value"
}
```

```json
{
  "codec": "sprintz",
  "profile": "sprintz-native-u16",
  "input_dtype": ["uint16"],
  "layout": "row-major-interleaved",
  "timestamp": "not-supported",
  "missing": "not-supported",
  "transform": null,
  "semantic": "integer-value"
}
```

#### B. 原仓库风格的 float 量化档

```json
{
  "codec": "sprintz",
  "profile": "sprintz-benchmark-f32-to-u16",
  "source_dtype": ["float32", "float64"],
  "native_dtype": "uint16",
  "transform": "per-channel-minmax-quantization",
  "quantization": {
    "min_subtract": true,
    "normalize": true,
    "scale": 65535,
    "rounding": "cast-truncation",
    "lossless": false,
    "store_parameters": true
  },
  "timestamp": "drop-before-codec",
  "missing": "reject",
  "timing": {
    "quantization": "preprocessing",
    "sprintz": "native"
  }
}
```

若要与历史脚本逐行为一致，应记录其实际 cast、clip、delta 和 zigzag 规则；若要构建新的 BaseBench 默认方式，则建议保留量化参数并提供可审计的反量化路径，不直接复制历史实现的参数缺失问题。

#### C. 当前 f64 位片档

```json
{
  "codec": "sprintz",
  "profile": "sprintz-f64-bitpattern-4xu16",
  "source_dtype": "float64",
  "native_dtype": "uint16",
  "native_shape": "N x 4",
  "transform": "float64-bit-pattern-split",
  "lossless": true,
  "semantic": "raw-bit-pattern",
  "missing": "NaN-preserved-as-bit-pattern",
  "timestamp": "drop-before-codec"
}
```

这个 profile 可以用于位级恢复测试，但必须明确这是 BaseBench 上层的 bit-preserving adapter，而不是 Sprintz 原生 float 支持。

---

## 17. 输入转换不明朗时的优先级规则

Sprintz 反例说明：当 `PreparedInput` 的 dtype 不能直接匹配 codec 原生入口，且不同转换方式会造成不同程度的信息丢失、语义变化或结果不可逆时，转换方案不能只由 BaseBench 开发者自行发明。应遵循以下优先级。

### 17.1 先定位当前算法自己的原生仓库

`/home/fzg/PycharmProjects/Selected_Compression_Rewrite/Source` 不是只存放 Sprintz 的目录，而是每个已选算法对应的原生来源仓库集合。对任意算法，都必须先根据 selection、算法名称、来源登记和构建 target，定位该算法自己的原生仓库：

```text
/home/fzg/PycharmProjects/Selected_Compression_Rewrite/Source/<algorithm-native-repository>
```

实际目录名不一定与 codec 展示名完全相同，因此不能简单按字符串拼接；应结合来源清单、README、CMake target、源码入口和版本信息确认绑定关系。

对算法 `A`，正确的查找范围是：

```text
算法 A 的对应原生仓库
    → A 自己的原生输入准备 / 官方 benchmark / 示例 / 数据预处理
    → A 的同名重写或参考实现
    → BaseBench 已有候选转换或新建通用适配器
```

而不是：

```text
看到任何算法需要类型转换
    → 直接去 Sprintz 仓库寻找转换方式
```

Sprintz 只是本文用于说明规则的反例。对于 Gorilla、ELF、LZ4、FPC 或其他 codec，仍然必须先从它们各自在 `Source` 下登记的对应原生仓库开始：如果该算法的原生仓库已经提供了输入转换方式，应优先采用该原生方式；只有在没有可用原生方式，或用户明确选择 BaseBench 适配方式时，才可以参考 BaseBench 中已经登记的其他候选转换（包括 Sprintz 的候选转换），并为当前算法重新完成适用性审核、参数登记和验证。

### 17.2 第一优先级：使用该算法原生仓库提供的方式

定位到当前算法自己的原生仓库后，在该仓库中查找其**原生输入准备方式、官方 benchmark、示例脚本、数据预处理脚本、README、测试和调用样例**。这里的“原生方式”包括源码已经提供的适配入口或官方示例明确采用的预处理流程；不要求每一种转换都必须由单独的 benchmark 文档描述。

例如：

```text
算法 A
  → Source/算法 A 对应原生仓库
  → 官方输入准备方法
  → A 的 CodecProfile 候选
```

如果原生仓库提供了可用的输入转换方式：

1. 复核其源码位置、commit 和调用路径；
2. 确认该转换确实属于当前算法的原生输入合同或官方输入准备方式，而不是其他算法的通用工具；
3. 将转换实现引入 BaseBench 的适配层，保持与 codec 原生实现解耦；
4. 为该转换建立候选 profile；
5. 将该原生/官方转换标记为该 codec 对该输入类型的**默认转换方式**；
6. 记录转换是否有损、是否可逆、是否需要额外参数，以及参数是否进入输出帧或独立收据；
7. 对官方实现中的缺陷或歧义进行修复性复刻，而不是无条件逐行复制。

Sprintz 的对应结论是：

```text
官方原生入口：uint8 / uint16
官方 benchmark 浮点路径：外部量化为 uint8 / uint16，之后可选 delta / zigzag
```

因此，如果目标是复刻 Sprintz 官方 benchmark，`per-channel-minmax-quantization` 应优先于 BaseBench 自行设计的 f64 位片方案作为默认候选；但它必须标记为有损量化，不能标记为原生 float 或 bit-exact。

### 17.3 第二优先级：查找同名算法的其他来源仓库或重写

如果**当前算法自己的原生仓库**中没有可用的原生转换方式，应继续在同一目录：

```text
/home/fzg/PycharmProjects/Selected_Compression_Rewrite/Source
```

中查找该算法的其他同名仓库、重写版本、参考实现或配套 benchmark。这里的“同名算法”可能有多个实现，不能因为 API 名称相同就直接认为它们的输入合同相同；每个候选实现都要独立审核其 dtype、布局、时间轴和误差合同。

如果找到可复用的转换方式：

1. 记录具体仓库、版本、文件和调用路径；
2. 审核其 dtype、布局、时间轴、缺失值和量化参数；
3. 将其引入为 BaseBench 的候选适配 profile；
4. 通过独立恢复和边界测试确认转换语义；
5. 将该方式标记为该 codec 的默认转换方式，但注明其来源是“同名实现参考”，而非当前主来源仓库的官方合同；
6. 如果不同同名实现给出不同转换方式，应保留多个候选 profile，不得静默选择其中一个。

例如，在 Sprintz 这一反例中，Sprintz 原生仓库内的 `dfquantize2.py` 路径可以作为“带 offset/scale 参数的显式量化”候选，但不能因此宣称 Sprintz C++ 原生支持 float。它应单独标记为：

```text
same-native-repository utility / explicit quantization adapter
```

对于其他算法，不能在存在该算法原生转换方式时绕过原生方式；如果需要使用 BaseBench 的通用或候选转换，可以参考已登记的 Sprintz 转换实现，但必须重新检查该转换是否适合当前算法的输入 ABI、布局、范围、误差合同和恢复语义，不能仅因为名称相似就直接当作当前算法的默认方式。

并单独报告其恢复误差和参数账本。

### 17.4 第三优先级：使用 BaseBench 已有或新建的适配方式

如果当前算法的原生仓库和同名算法来源都没有明确的转换方式，才进入 BaseBench 适配层。此时应先检查 BaseBench 是否已经登记了可复用的候选转换：

1. 如果存在适用的候选转换，可以复用其实现或数学方法；
2. 需要按照当前算法的 ABI、dtype、布局、块大小、范围、误差合同和恢复语义重新审核；
3. 为当前算法建立独立的 profile；
4. 将该方式标记为 `basebench-candidate-reuse`，并可将其设为当前算法该输入场景的默认 BaseBench 转换方式；
5. 如果没有合适的既有候选，才创建新的 BaseBench 通用适配器，并标记为 `basebench-default-adaptation`。

可参考的 BaseBench 候选包括：

- `float32 → float64` 的无损数值扩宽；
- 经过范围检查的整数到浮点转换；
- 明确的小端 typed buffer 序列化；
- 保存参数的显式线性量化；
- IEEE754 原始位模式拆分；
- 显式添加或删除时间轴。

因此，Sprintz 中登记的按列量化、参数保存或位模式拆分可以作为其他 codec 的候选参考，但不是自动适用。若目标算法存在自己的原生转换方式，则仍应优先使用原生方式；只有用户明确选择 BaseBench 适配档，或原生来源不存在时，才进入这里的候选复用流程。

使用 BaseBench 适配方式时，结果中必须记录：

```text
source evidence = none / native-source-not-applicable
conversion origin = basebench-candidate-reuse / basebench-generic
candidate_source = <existing BaseBench profile, if any>
not claimed as algorithm-native input preparation
```

BaseBench 适配方式可以用于建立覆盖、测试兼容性或测量某种应用路径，但不能自动改写为该算法原生仓库的官方转换方式。

---

## 18. “默认转换方式”不是“唯一转换方式”

按上述优先级确定默认方式后，仍然可以保留其他候选方式进行对照。例如 Sprintz 可以同时登记：

| profile | 来源 | 性质 | 是否默认 |
| --- | --- | --- | --- |
| `sprintz-native-u8` | Sprintz C++ API | 原生整数输入 | 是（对应原生 uint8） |
| `sprintz-native-u16` | Sprintz C++ API | 原生整数输入 | 是（对应原生 uint16） |
| `sprintz-benchmark-f32-to-u16` | Sprintz 官方 benchmark | 有损量化 | 是（复刻官方浮点 benchmark 时） |
| `sprintz-f64-bitpattern-4xu16` | BaseBench 适配器 | 位级无损，但非数值语义 | 否 |
| `sprintz-runtime-quantize` | Sprintz Python 历史工具 | 压缩大小估计，参数不完整 | 否，不作为通用可逆适配 |
| `sprintz-dfquantize2` | 同仓库通用量化工具 | 条件可逆/近似可逆 | 否，需独立误差合同 |

“默认”表示在没有用户另行指定 profile 时优先采用的已审核候选，不表示其他候选被删除，也不表示所有输入都可以使用该默认方式。

---

## 19. 默认转换决策流程

当目标 codec 原生输入与 `PreparedInput` 不匹配时，执行以下流程：

```text
PreparedInput dtype/layout
    ↓
是否存在原生 direct profile？
    ├── 是 → direct
    └── 否
         ↓
当前算法自己的原生仓库是否提供转换方式？
    ├── 是 → 引入为候选，作为该输入场景的默认方式
    └── 否
         ↓
同名算法的其他来源仓库是否提供转换方式？
    ├── 是 → 引入为候选，作为该输入场景的默认方式，并注明参考来源
    └── 否
         ↓
BaseBench 是否已有适用的候选转换？
    ├── 是 → 复用并按当前算法重新审核，标记 basebench-candidate-reuse
    └── 否 → 创建 BaseBench 通用适配器，标记 basebench-default-adaptation
         ↓
不宣称为算法原生输入方式；如用户显式指定 BaseBench 候选，则记录为显式覆盖
```

在每个分支都需要继续检查：

```text
是否有损？
是否可逆？
是否需要 offset / scale / schema？
是否改变 dtype？
是否改变布局？
是否改变时间轴？
是否改变缺失语义？
是否改变 B_in 或性能口径？
```

### 19.1 原生方式优先，BaseBench 候选方式可复用

转换选择的优先顺序应理解为：

```text
当前算法原生仓库提供的转换
    > 当前算法同名实现提供的转换
    > 已登记的 BaseBench 候选转换
    > BaseBench 通用新适配
```

这里的“优先”表示默认选择顺序，不表示 BaseBench 候选转换只能服务于原算法。例如，Sprintz 的按列量化、参数保存、位模式拆分等方式可以作为 BaseBench 中的候选转换库，供其他算法在缺少原生转换时参考；如果用户明确指定，也可以作为非原生的显式适配档使用。但复用时必须：

1. 先确认目标 codec 的原生输入 ABI 没有更合适的官方转换；
2. 检查候选转换输出是否满足目标 codec 的 dtype、布局、块大小和边界要求；
3. 重新确认转换后的数据语义是否适合目标算法，而不是只复用名称；
4. 为目标算法建立独立 profile，记录候选来源、适用性结论和验证结果；
5. 将结果标记为 `basebench-candidate-reuse`，而不是目标算法的原生转换；
6. 若该候选转换经过目标算法专门修改，应同时记录 `derived_from` 和修改内容。

例如，某个 codec 的原生仓库没有 float→整数转换，而 BaseBench 已经登记了 Sprintz 的显式量化器，则可以将其作为候选参考；但只有在完成目标 codec 的 ABI、误差、恢复和性能边界验证后，才能把它用于该 codec。若目标 codec 自己的原生仓库随后提供了官方转换，则应将该原生转换恢复为默认方式，BaseBench 候选仍可保留为对照 profile。

如果官方转换方式本身存在实现缺陷，应区分两种模式：

```text
source-reproduction
    尽量复刻官方历史行为，用于可比性

corrected-adaptation
    保留官方数学意图，但修复明显的实现问题，用于新的 BaseBench 运行
```

两种模式都必须记录版本和差异，不能用修正版结果冒充逐行复刻结果。

---

## 20. Sprintz 反例中的实现注意事项

Sprintz 原仓库 `_quantize()` 审核还暴露了两个实现层面的问题：

1. `mat -= min` 可能原地修改传入数组；
2. `max(1, np.max(..., keepdims=True))` 对多列二维数组在部分 NumPy/Python 组合下可能触发 ndarray truth-value ambiguity。

因此，BaseBench 若要引入该转换，应当：

- 复制输入或使用只读视图，避免修改 `PreparedInput` 的源缓冲区；
- 将按列的最小值、最大值、scale 和 offset 显式计算；
- 对每列分别执行范围、NaN、无穷和空列检查；
- 明确采用截断、四舍五入或其他舍入规则；
- 对目标整数范围执行显式 clip 或拒绝；
- 不直接复制有歧义的 Python/NumPy 表达式；
- 通过独立的量化—反量化测试确认误差合同；
- 将历史复刻模式与修正版模式分开计量。

这体现了“优先采用来源仓库转换方式”和“不能照搬明显缺陷”之间的关系：**继承来源语义，不继承无法审计的实现错误。**

---

## 21. 转换优先级的审计字段

每次运行的结果收据中，建议增加以下字段：

```json
{
  "conversion_resolution": {
    "status": "explicit-adaptation",
    "priority": 1,
    "source_kind": "official-source-repository",
    "algorithm": "sprintz",
    "native_repository_binding": "algorithm-specific",
    "source_repository": "/home/fzg/PycharmProjects/Selected_Compression_Rewrite/Source/sprintz",
    "source_commit": "a056cdb67d049669875ab5487359aca99ae873ea",
    "source_files": [
      "python/datasets/compress_bench.py"
    ],
    "candidate_source": null,
    "profile": "sprintz-benchmark-f32-to-u16",
    "default_for": "official-sprintz-float-benchmark",
    "lossless": false,
    "parameters_saved": true,
    "not_native_float_api": true
  }
}
```

当使用同名算法参考实现时，`priority` 应为 `2`，并把 `source_kind` 标为 `same-name-reference`；当复用已有 BaseBench 候选时，`priority` 应为 `3`，把 `source_kind` 标为 `basebench-candidate-reuse`，并记录 `candidate_source`；当新建 BaseBench 通用方式时，同样为 `priority = 3`，但把 `source_kind` 标为 `basebench-generic`。

建议至少同时记录：

```text
source_dtype
native_dtype
source_layout
native_layout
conversion_name
conversion_priority
conversion_origin
source_repository
source_commit
source_files
candidate_source
lossless / approximately_reversible / lossy
parameters_saved
parameter_digest
source_values_sha256
native_input_sha256
```

这样可以明确回答：

> 当前 codec 使用的是原生输入、来源仓库官方转换、同名实现参考转换，还是 BaseBench 自己提供的通用转换？

---

## 22. 反例得出的最终规则

Sprintz 反例可以归纳为：

```text
direct:
    uint8 / uint16

priority-1 explicit-adaptation:
    float32 / float64
      → 来源仓库官方 benchmark 的按列量化
      → uint8 / uint16
      → 可选 delta / zigzag

priority-2 explicit-adaptation:
    找到的同名算法量化器
      → 保存 qparams
      → 单独验证恢复误差

priority-3 explicit-adaptation:
    已登记的 BaseBench 候选转换（可复用）
      → 标记 basebench-candidate-reuse

priority-3 explicit-adaptation:
    BaseBench 新建通用适配器
      → 标记 basebench-default-adaptation

byte / bit adapter:
    float64
      → IEEE754 bit pattern
      → 4 × uint16

unsupported:
    raw float32 / float64 直接传给 Sprintz 原生 C++ 接口
```

该规则不是 Sprintz 特例，而是 BaseBench 处理所有 codec 的通用流程：对每个算法，先从 `/home/fzg/PycharmProjects/Selected_Compression_Rewrite/Source` 中该算法绑定的原生仓库恢复输入准备方式；若不存在，再查找同名算法的其他来源；两者都不存在时，使用 BaseBench 已登记的候选转换或新建通用适配方式。原生方式是默认优先项，BaseBench 候选方式不是被禁止的方式，而是需要重新审核、独立登记并明确标记为非原生适配的候选方式。
