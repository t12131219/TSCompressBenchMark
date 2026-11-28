# BaseTSBenchMark Source 原生输入契约与适配实现指导

## 1. 目标与适用范围

当前部分选版在统一窗口读取后、调用 C/C++ codec 前，使用了 `Selected_Compression_Rewrite` 或 `Unique_Selected_Compression_Rewrite` 中的输入限制。这些限制可能来自重写版 ABI、统一封装或适配器，Source 原版并不一定具有相同的限制。典型情况是 #14 NeaTS 与 #15 LeaTS 共用 `configured_encode()` 的整数范围检查，导致 Source 可以接受的整数在进入原生核心前被拒绝。

本文件规定后续输入接入工作的依据和实施方式：

1. **Source 决定原生输入行为。** 以 `Source` 中实际可执行的入口、调用顺序、数据转换、参数和恢复方式确定每个选版的输入契约。
2. **BaseTSBenchMark 保留统一 typed 输入。** CSV、TXT、NPY 和用户自有数据先生成类型保真的 `PreparedInput`，再按照选版自己的 Source 契约进行适配。
3. **正式运行仍由 C/C++ 完成。** Source 中的 Java、Python、Rust 或其他语言实现用于读取原版行为、产生对照结果和核对兼容性；正式压缩、解压、查询、训练和模型处理由 BaseTSBenchMark 中该选版的 C/C++ 实现执行。
4. **Selected 和 Unique 不再定义输入限制。** 它们可以作为历史重写代码、C/C++实现片段和构建材料，但其中只有重写版特有的范围检查、列数限制、隐式转换或固定块长，不得自动进入 BaseTSBenchMark 的公开兼容流程。

这里的“绕过”指绕过 Selected/Unique 的**输入接入限制和统一检查**。如果 C/C++ 实现仍使用其代码，必须先按照 Source 重新整理适配层和输入检查；不能只删除 Python 层的拒绝，然后把同一拒绝留在 C/C++ 入口中。

本文件的验收目标有三个层次，每个选版、每个操作分别记录：

1. **输入行为一致。** 在同一个原始窗口和 codec 调用之前，BaseTSBenchMark 执行 Source 原版实际需要的平移、缩放、量化、布局、训练或状态初始化，并保存可逆参数；不使用重写版额外限制替代 Source 输入处理。
2. **算法行为一致。** 将 BaseTSBenchMark 的 C/C++实现与 Source 的原生实现逐项比较，覆盖编码、解码、输出时机、块结束、状态续写、查询、模型和恢复质量。发现差异时按 Source 行为修正 BaseTSBenchMark，并保留差异的具体位置和复验结果。
3. **双向码流互通。** 对 Source 原生输入流程和 BaseTSBenchMark 按 Source 契约准备的输入流程分别进行 Source 与 BaseTSBenchMark 的双向码流测试。输入准备正确和压缩载荷正确需要分别通过。

“输入行为一致”不要求 Source 与 BaseTSBenchMark 的内部缓冲区具有相同的实现形式；要求它们在同一原始值、相同参数和相同状态下得到等价的 codec 输入，并按照 Source 声明的质量目标恢复结果。位级无损输入逐位比较；Source 本身具有观测误差的输入记录原始域误差和位级一致性。

## 2. 新的输入处理顺序

每个选版应采用下面的顺序。Source 的处理方式在 `source_contract` 中登记，BaseTSBenchMark 的 C/C++ 适配器实现该契约。

```text
用户 CSV/TXT/NPY 或内置数据清单
    → typed reader 保留 dtype、列顺序、缺失信息和时间轴
    → 选版 source_contract 检查
    → 选版 C/C++ source adapter
       ├─ Source 要求的可逆平移、量化、重排或序列化
       ├─ Source 要求的训练、字典或模型准备
       └─ Source 的 batch 或 stream 输入会话
    → 选版 C/C++ codec
    → 选版 C/C++ 解码、查询或分层恢复
    → 逆适配恢复 Source 输入对应的原始值和表结构
    → 质量、字节和时间检查
```

`check-typed` 只检查以下内容：

- 用户文件是否能按照声明读取；
- Source 原版是否接受该 dtype、形状、时间轴、缺失语义和操作；
- Source 需要的可逆适配是否具有明确参数和可恢复的元数据；
- BaseTSBenchMark 的 C/C++ 入口是否已经实现该 Source 契约；
- 参数、窗口、块状态、模型、字典和设备要求是否满足。

`check-typed` 不应执行只存在于重写版的统一范围检查。`run-typed` 必须复用同一个判定结果，先完成 Source 契约规定的 C/C++ 适配，再调用 codec。输入读取成功不表示兼容；重写版 C/C++ 直接拒绝也不表示 Source 原生拒绝。两者应分别记录。

## 3. 每个选版必须登记的 Source 输入契约

建议在 `basebench` 的选版登记中增加结构化 `source_contract`。登记内容应能让脚本在运行前生成配置，并让结果文件解释每一次转换。

| 字段 | 内容 |
|---|---|
| `source_identity` | Source 仓库、相对路径、commit 或本地冻结版本、入口函数和变体编号。若只有快照，记录快照身份。 |
| `operations` | 编码、解码、查询、范围读取、点查、训练、模型准备、渐进恢复、流式 `push/pop/finish/reset` 等。编码和解码分别登记。 |
| `input_domain` | dtype、位宽、有符号性、有限值要求、NaN/±0 处理、整数范围、列数、列布局、是否允许空输入和尾块。范围必须来自 Source 调用实际检查或算法所需的数学条件。 |
| `time_axis` | 无时间轴、隐式样本轴、Source 原生时间轴、独立时间轴、时间单位、是否允许不规则/重复/倒序时间，以及时间轴是否进入压缩载荷。 |
| `missing` | Source 是否接受缺失值、如何表示、是否需要先补全、补全是否是 Source 方法的一部分。Python 通用补全不能被写成算法自身功能。 |
| `column_mode` | 单列、多个独立列、同步多列、交错通道、相邻二元坐标或真正的跨列模型。不能用“支持多变量”代替具体组织方式。 |
| `preprocess` | Source 原版在 codec 前执行的平移、缩放、量化、转置、排序、分段、字节排列或模型训练。每项写明是否可逆、参数来源和计时归属。 |
| `stream_batch` | `batch`、`stream` 或两者；每次接收的单位；状态是否跨块保留；首次输出时机；是否需要 `finish`；重置和恢复边界。 |
| `decode_dependencies` | 仅凭帧恢复，或需要长度、列目录、时间轴、模型、字典、码本及外部 schema。所需旁数据的交付和复用规则必须明确。 |
| `quality` | 位级无损、数值无损、有严格误差界、观测误差、固定码率、固定位精度或其他质量目标。 |
| `rewrite_delta` | Selected/Unique 与 Source 的输入、转换、状态、输出和错误行为差异。只有确认属于 Source 的行为，才迁移到公开输入流程。 |
| `native_status` | `direct`、`adapter_required`、`cxx_gap`、`source_unavailable` 或 `verified`。未完成 C/C++适配的操作不得进入正式性能结果。 |
| `behavior_contract` | Source 的输出时机、结束语义、块边界、跨块状态、首个可恢复结果、查询结果和恢复层级。`stream` 不仅表示可以分次输入，还要记录何时产生输出。 |
| `wire_contract` | Source 原生帧、逐值传输片段、结束标记、长度字段、模型/字典旁数据及可互解范围。记录哪些字段属于原生载荷，哪些字段属于 BaseTSBenchMark 外层记录。 |
| `comparison_plan` | 输入等价检查、Source 写/C++读、C++写/Source读、确定性字节比较或状态比较，以及对应的测试窗口和边界样本。 |

登记表应同时保存 Source 位置和 BaseTSBenchMark C/C++位置，形成如下关系：

```text
BaseTSBenchMark typed profile
    → BaseTSBenchMark source adapter / C or C++ codec
    → Source input contract and original entry
```

Selected 和 Unique 的路径保留为实现来源和差异说明：

```text
Source contract
    → Selected historical rewrite
    → Unique selected implementation
    → BaseTSBenchMark C/C++ adapter
```

第二条关系用于追踪代码来源，第一条关系决定 BaseTSBenchMark 的输入行为。两者不能互换。

## 4. 输入限制的判定原则

### 4.1 三种不同的拒绝

每次拒绝必须标明所属层次：

| 状态 | 含义 | 是否可归入 Source 不支持 |
|---|---|---|
| `source-input-reject` | Source 对该输入、操作或参数本身拒绝，或其调用条件无法满足 | 可以。应保存 Source 入口和判定理由。 |
| `adapter-required` | Source 可以处理，但需要 BaseTSBenchMark 先完成可逆转换、布局准备、模型准备或协议封装 | 不可以。应补充 C/C++ adapter，或在配置中明确要求该适配。 |
| `native-implementation-gap` | Source 可以处理，但当前 BaseTSBenchMark 的 C/C++实现没有相同能力 | 不可以。应补齐 C/C++实现；在完成前不得伪装为 Source 拒绝。 |
| `rewrite-only-reject` | 只有 Selected/Unique 的重写接口拒绝，Source 没有相同条件 | 不得作为公开拒绝理由。应修正 C/C++入口和 `check-typed`。 |
| `read-error` | 用户文件格式、编码、行数、字段或 dtype 声明错误 | 属于输入文件错误，不属于算法能力。 |

`check-typed` 的结果中应至少保存 `source_reason`、`adapter_action`、`native_reason` 和 `rewrite_difference`。公开输出使用完整状态名，避免把所有情况写成一个 `unsupported`。

### 4.2 不得把重写版的内部格式当作 Source 输入合同

以下内容必须逐项核对后才可以公开：

- 重写版为方便 C ABI 增加的整数下限或上限；
- 多个算法共用的 dtype、列数或块长检查；
- 将整数、浮点或时间戳先统一转换为 `float64`；
- 删除 Source 原生时间轴或把时间轴固定为样本序号；
- 把多列拆成多个单列后再称为原生多变量；
- 把 Python 填补、排序、归一化或量化算作 codec 内部功能；
- 把 `batch` 入口当作 `stream` 入口，或把逐值接口当作低延迟输出；
- 把自定义帧的外部长度、列序或模型元数据当作 Source 不需要的信息。

如果 Source 的处理包含这些步骤，应在 C/C++ adapter 中实现，并将转换参数、附加字节和耗时写入结果。若 Source 不包含这些步骤，BaseTSBenchMark 也不应为了让多个选版使用同一入口而强行加入。

## 5. NeaTS 与 LeaTS 的实施示例

当前问题可按两个独立的 Source 契约处理。重写版的统一检查位于 [`neats-native/src/codec.cpp`](../Build_Rewrite_Source/Unique_Selected_Compression_Rewrite/fix_ReWrite/neats-native/src/codec.cpp)；BaseTSBenchMark 的公开兼容判定位于 [`codec_profiles.py`](../basebench/codec_profiles.py)。两处都应改为使用选版自己的 Source 契约。

### 5.1 NeaTS

Source 的 [`main_simd.cpp`](../Build_Rewrite_Source/Selected_Compression_Rewrite/Source/NeaTS/upstream/main_simd.cpp) 先根据原始整数的最小值和 `bpc` 做可逆平移，再调用 `partitioning()`。因此，原始输入中的 0、负数或较小正整数不能仅因低于重写版 NTI2 的下限而被拒绝。

BaseTSBenchMark 应执行：

1. 从 typed reader 保留原始整数 dtype 和位型；
2. 在 C/C++ adapter 中按 Source 的最小值、`bpc` 和溢出条件计算平移量；
3. 只检查平移后的核心输入是否满足 Source/算法真正需要的范围；
4. 将平移量和原始类型写入恢复所需的帧或 schema；
5. C/C++ codec 编码平移后的值；
6. C/C++ 解码后执行逆平移，逐位比较原始整数；
7. 分别报告原生编码时间、平移时间、逆平移时间和完整交付字节。

`neats-v-i64-upstream-shift` 保留统一读取获得的原始 `int64` 缓冲区。`adapters/native/typed_neats.c` 按 Source 规则计算平移值，在原生编码前完成平移，整窗解码和独立帧恢复都在 C 中执行逆平移。核心使用 Source 入口的 `double, float, double` 模型类型。输入检查要求平移值符合建模下限并可用 `int64` 表示。交付文件使用 8 字节 `NTI2` 头和 Source 序列化载荷，逆平移参数记录在 typed schema 中。

结果的 `performance.preprocess` 分别记录 `source_shift_ns_median` 和 `source_inverse_shift_ns_median`，两项均不计入原生编解码时间。Source 的浮点模型在极端整数窗口可能产生观测误差；BaseTSBenchMark 按 Source 的恢复值记录 `source_bitwise_exact`、`nonzero_error_count`、`max_abs_error` 和 `sum_abs_error`，不将该情况误报为输入转换失败。

### 5.2 LeaTS

Source 的 [`LeaTS.cpp`](../Build_Rewrite_Source/Selected_Compression_Rewrite/Source/NeaTS/upstream/LeaTS.cpp) 直接读取二进制整数并调用 `partitioning()`，不应自动继承 NeaTS 的平移。BaseTSBenchMark 应为 LeaTS 单独登记：

- Source 接受的原始整数范围；
- `bpc` 和模型系数类型；
- 标量解码、SIMD 解码和逐点访问分别支持的操作；
- 直接输入和恢复的位级结果；
- 当前 C/C++入口与 Source 之间仍存在的差异。

如果标量解码、SIMD 解码或逐点访问出现不同结果，应先把该操作标为 `native-implementation-gap`，暂停扩大该档的性能范围；不得通过放宽 Python 检查或只保留 SIMD 通过结果来表示 LeaTS 已完整支持原始整数输入。

`leats-v-i64-source` 直接传入 `int64`，使用 Source 活跃入口的 `double, float, float` 模型类型和 `bpc=32`。残差生成、标量解码、SIMD 解码和逐点访问使用一致的预测精度。其 C/C++适配器不继承重写版针对 NTI2 设置的固定正整数下限，负数、零值和小正整数按 Source 输入路径处理。`NTI2` 仅作为 BaseTSBenchMark 的内部序列化格式；Source 入口未启用序列化，使用分段、系数、残差和恢复值进行行为对照。`leats-v-i64` 使用独立的 `double, double, double` 重写版模型。对 Source 系数精度无法精确恢复的整数窗口，Source 输入档不计无损成绩，也不自动切换模型。

同一组原始值可以同时用于两个选版：

```text
Source input: [98, 120, 131]
NeaTS C/C++ adapter: 可逆平移后交给 NeaTS 核心
LeaTS C/C++ adapter: 保留原值交给 LeaTS 核心
Required result: 两者都恢复 [98, 120, 131]
```

公平比较比较的是同一原始输入、相同交付目标和相同质量要求。Source 本身采用观测误差的选版，应同时保存 Source 与 BaseTSBenchMark 的误差统计。内部核心所接收的表示可以不同；NeaTS 的平移参数和适配时间应计入恢复所需信息与端到端时间。

### 5.3 ELF 的流式能力差异作为统一检查示例

ELF 的 Source 契约必须同时记录输入生命周期和输出时机。Source 的 [`INetCompressor`](../Build_Rewrite_Source/Selected_Compression_Rewrite/Source/SElfStar/upstream/src/main/java/org/urbcomp/startdb/selfstar/compressor/INetCompressor.java) 与 [`INetDecompressor`](../Build_Rewrite_Source/Selected_Compression_Rewrite/Source/SElfStar/upstream/src/main/java/org/urbcomp/startdb/selfstar/decompressor/INetDecompressor.java) 只覆盖 #1 ELF、#2 Elf+ 和 #4 SElf* 的逐值传输；#3 Elf* 没有该接口。四个选版都有批量块生命周期，但 #3 需要收集完整块统计信息，在块结束时才完成编码。

BaseTSBenchMark 的 [`sf_c_begin`、`sf_c_add`、`sf_c_finish`](../Build_Rewrite_Source/Unique_Selected_Compression_Rewrite/fix_ReWrite/elf-selfstar-native/src/selfstar.c) 是统一 C11 生命周期接口。它允许四个选版逐值调用 `sf_c_add`，但调用形式相同不表示输出时机相同：

| 选版 | Source 原生行为 | BaseTSBenchMark 应登记的行为 | 可使用的公开输入档 |
|---|---|---|---|
| #1 ELF | `compress(value)` 可产生逐值传输片段，末值带结束语义 | 逐值处理并持续输出 | 批量 `elf-v-f32/f64`；传输 `elf-transmit-v-f64` |
| #2 Elf+ | `compress(value)` 可产生逐值传输片段，末值带结束语义 | 逐值处理并持续输出 | 批量 `elf-v-f32/f64`；传输 `elf-transmit-v-f64` |
| #3 Elf* | 只有批量块编码，需在块结束时完成统计和编码 | 可以逐值加入会话，但输出在 `finish` 后完成 | 仅批量 `elf-v-f32/f64` |
| #4 SElf* | `compress(value)` 可产生逐值传输片段，并保留规定的跨块状态 | 逐值处理并持续输出，另测跨块状态 | 批量 `elf-v-f32/f64`；传输 `elf-transmit-v-f64` |

因此，#3 的生命周期测试只能标记为“逐值输入、块结束输出”，不能写成 Source 的逐值传输，也不能给 #3 增加 `elf-transmit-v-f64`。这一规则应推广到全部 82 个选版：登记 `stream` 时必须同时登记 `first_output`、`finish` 和 `block_state`。

## 6. 其他选版的迁移规则

| Source 输入形态 | BaseTSBenchMark C/C++实现方式 | 主要检查 |
|---|---|---|
| Source 直接接收 typed 数组 | 建立薄 C/C++ adapter，按 Source dtype 和布局传入 | 禁止额外统一转换；检查位型、尾块和空输入。 |
| Source 先做可逆平移、缩放或量化 | 在 C/C++ adapter 中实现，保存逆变换参数 | 适配参数来源、溢出、恢复位型、附加字节和端到端时间。 |
| Source 处理真实时间轴 | 保留 `PreparedInput.time_axis`，按 Source 的时间单位和顺序传入 | 不因多数算法使用值列而自动删除时间轴；删除只能由输入档明确声明。 |
| Source 处理多个同步变量 | 保留 Source 要求的行列布局和列数 | 区分真正跨列模型、多个独立状态和框架逐列调用。 |
| Source 只处理字节 | 由 C/C++ adapter 按声明的 dtype、列序、时间轴和字节序列化 | 字节排列、时间轴和 schema 计入完整交付；不把字节 codec 误写为数值 codec。 |
| Source 需要训练或字典 | 在 C/C++中分离训练、模型交付和测试窗口 | 训练窗口与测试窗口不重叠；首次部署和模型复用分别计量。 |
| Source 提供流式会话 | C/C++实现 `push/pop/finish/reset` 或等价会话 | 每次提交大小、状态保留、首个可恢复输出、收尾、重置和跨块结果。 |
| Source 仅有批量入口 | 只登记 `batch`；不能用框架循环模拟 `stream` | 记录一次调用的输入范围和内部块状态。 |
| Source 有查询、范围或渐进恢复 | 为每个操作建立独立 C/C++调用和质量检查 | 不能用完整解码后扫描代替原生查询；不能用一次完整解码代替渐进恢复。 |

## 7. 统一窗口与输入范围的处理

统一窗口只规定**从原始数据中取哪些行、哪些列和哪些时间轴**。它不规定所有算法必须对原始值使用同一种内部表示，也不允许在窗口之后静默删除无法适配的值。

对一个用户窗口，记录以下阶段：

```text
source_window
  → source_contract_input
  → cxx_adapter_input
  → native_frame
  → restored_source_window
```

每个阶段保存：dtype、行数、列序、时间轴状态、缺失处理、内部转换参数和状态边界。Source 输入与 C/C++核心输入不同的情况，必须能从记录中恢复转换过程。转换后无法逆向恢复原始窗口时，执行前拒绝并说明原因。

同一窗口可以得到不同结果：

- Source 原版拒绝：记为 `source-input-reject`，不调用 C/C++ codec；
- Source 接受但 C/C++适配未完成：记为 `native-implementation-gap`，不计性能；
- Source 接受且 C/C++适配完成：调用 C/C++ codec，恢复并记录性能；
- Source 不明或只有本地快照：只写“与本地快照一致”的结论，不写成已证明与作者原版一致。

用户数据批次应优先扩大到 Source 合同允许的原始范围。对于需要数值转换的选版，转换不得依赖某一份固定 CSV 的取值范围，也不得为了让一个家族共用配置而使用家族中最窄成员的范围。

## 8. 与公平性能比较的关系

输入契约迁移完成后，性能比较仍遵守以下规则：

1. 各算法读取相同的原始窗口、列序、dtype、时间轴和缺失语义；
2. 各算法按自己的 Source 契约进行 C/C++适配；
3. 恢复结果必须满足同一交付目标；无损按位核对，有损按相同质量定义逐列核对；
4. Source 规定的可逆适配参数、模型、字典、时间轴和列目录计入完整交付大小；
5. 原生 C/C++ codec 时间、C/C++适配时间和从准备输入到完整交付的端到端时间分别记录；
6. Source 原版对照使用相同的原始窗口和参数，原版输入准备时间不计入 C/C++正式性能，但可作为兼容性对照记录；
7. 原生多线程、框架独立任务并发、原生 SIMD 和框架布局 SIMD 分别登记，不能由输入适配行为推断算法具有并行或向量能力。

同一个内部表示不属于公平比较条件。同一个原始输入、相同恢复目标、相同资源预算和完整交付计量才是共同条件。

## 9. Source 行为差异和双向码流验证

每个选版必须先完成 Source 与 BaseTSBenchMark 的行为对照，再进行正式性能测试。只完成“自己编码、自己解码”的往返，不能证明重写后的输入处理、输出时机、块状态和码流格式与 Source 相同。

### 9.1 三阶段检查

| 阶段 | 对照对象 | 必须检查的内容 | 结果
|---|---|---|---|
| 输入等价 | Source 原生输入准备 vs BaseTSBenchMark C/C++ adapter | dtype、位型、行列顺序、时间轴、缺失处理、平移/缩放/量化参数、布局、训练结果和状态初始化 | `input-equivalent` 或具体差异 |
| 算法行为 | Source codec vs BaseTSBenchMark C/C++ codec | 编码输出时机、结束语义、块边界、状态转移、模型/字典、解码值、查询答案、恢复层级和错误条件 | `behavior-matched` 或 `behavior-gap` |
| 码流互通 | Source 与 BaseTSBenchMark 交叉编码/解码 | Source 写/C++读、C++写/Source读、结束位置、旁数据和错误处理 | `interop-passed` 或具体不互通原因 |

输入等价通过后，才进入算法行为对照；算法行为对照完成后，才把该操作列为可互通。三种状态分别写入结果，不能用一次往返结果代替其中任何一项。

### 9.2 两种输入来源分别进行双向码流测试

每个适用操作建立两组输入来源。两组都从同一原始窗口开始，使用相同 dtype、列序、时间轴、缺失规则和参数。

**A. Source 原生输入组**

- 按 Source 原版的读取、转换、训练和状态初始化方式生成输入；
- Source 编码后交给 BaseTSBenchMark C/C++解码；
- BaseTSBenchMark C/C++编码后交给 Source 解码；
- 比较恢复值、结束位置、模型/字典、块状态和错误条件；
- 确定性格式另行逐字节比较；允许多种合法输出时比较规定的状态和恢复结果。

**B. BaseTSBenchMark Source 契约输入组**

- 从相同原始窗口生成 `PreparedInput`；
- 由 BaseTSBenchMark C/C++ adapter 执行 Source 等价的转换，得到 `source_contract_input`；
- 使用同一 Source 契约的参数、布局和状态初始化进行 C/C++编码；
- 让 Source 原版读取 BaseTSBenchMark 产生的 Source 兼容码流，再让 BaseTSBenchMark 读取 Source 产生的兼容码流；
- 将恢复结果逆适配回原始窗口，并与 A 组逐位或按质量要求比较。

如果 Source 的公开入口只接受自己的对象或文件接口，无法直接接收 BaseTSBenchMark 的内部缓冲区，则不能伪造交叉测试。此时必须完成两项检查：一是比较 Source 输入与 `source_contract_input` 的值、位型和参数；二是在共同的 Source 原生输入和 Source 线格式上完成交叉编码/解码，并将“Source 接口不暴露内部缓冲区”记录为接口限制。

### 9.3 双向码流测试表

| 测试编号 | 输入来源 | 编码端 | 解码端 | 主要结论 |
|---|---|---|---|---|
| S1 | Source 原生输入 | Source | BaseTSBenchMark C/C++ | C/C++解码器能否读取 Source 码流 |
| S2 | Source 原生输入 | BaseTSBenchMark C/C++ | Source | Source 解码器能否读取 C/C++码流 |
| B1 | BaseTSBenchMark Source 契约输入 | BaseTSBenchMark C/C++ | Source | 修正后的 C/C++输入适配和码流能否被 Source 读取 |
| B2 | BaseTSBenchMark Source 契约输入 | Source 兼容编码器 | BaseTSBenchMark C/C++ | C/C++解码器能否读取相同契约下的 Source 码流 |
| D1 | 两组相同原始窗口 | Source、C/C++分别编码 | 两端分别解码 | 确定性码流、块边界、模型和恢复结果是否一致 |

S1/S2 主要验证 Source 原生格式的互读；B1/B2 主要验证 BaseTSBenchMark 的 Source 等价输入适配；D1 主要验证两条输入准备路线是否仍保持同一原始行为。任一项失败都必须保留失败的具体阶段，不能只记录“编解码失败”。

FPC 1.1 的奇数长度块会读取原版编码器未初始化的最后一个 dummy 控制半字节。该半字节不参与恢复值和有效残差，FPC 的 D1 比较只要求其余帧内容一致、双方能够交叉解码并逐位恢复原始值；不能把这一处未定义输出要求为固定字节。

### 9.4 Sprintz Huff0 变体的分层测试

Source Sprintz 仓库提供 Delta 和 FIRE 的预测、位打包及解码入口；#20 和 #21 的 Huff0 外层属于选定 C++ 工程的附加包装，Source 仓库没有对应的外层接口。因此，这两个选版按内层和外层分别检查：

- 将 BaseTSBenchMark 产生的 Huff0 载荷解开，交给 Source Delta 或 FIRE 解码，并比较原始值；
- 将 Source 产生的 Delta 或 FIRE 内层载荷使用同一 Huff0 实现包装，再交给 BaseTSBenchMark 解码，并比较原始值；
- 对 `uint8`、`uint16`、低维和通用多通道分别执行上述两条方向；
- 将结论记录为“Source 内层双向互读，C11 Huff0 外层分层验证”，不把附加 Huff0 包装写成 Source 原生外层格式。

### 9.5 ELF 的具体测试矩阵

对 #1、#2、#4，Source 的 `INetCompressor` 逐值传输与 BaseTSBenchMark `elf-transmit-v-f64` 应分别执行 S1、S2、B1、B2，并逐片检查输出长度、值和结束位置。对 #4，可在 `elf-transmit-v-f64` 设置 `params.block_values`，按固定块长和末尾短块关闭，逐块检查 Huffman 模型和 XOR 位置表复用；未设置时整窗为一块。对 #3 只执行批量块输入的 S1、S2、B1、B2；其 `sf_c_add` 生命周期测试另记录每次加入值和 `sf_c_finish` 后的单次块输出，不登记为逐值传输。

### 9.6 变换类选版的中间结果比较

对于 Source 只提供变换或系数对象、没有与 BaseTSBenchMark 共同帧格式的选版，比较 Source 输入后的中间结果和恢复结果。#53 DCT 已按此规则执行：Source `DWTCompressor` 的正交 DCT-II 系数与 C11 COF1 在 129 行、`fraction=0.5` 下逐项比较，最大差异小于 `1e-12`；该测试位于 `tests/test_typed_spectrum.py`。#52 DFT 的 Source 入口只提供 FFT 原语，BaseTSBenchMark 的 TSF1 另有低频前缀和块格式，因此继续分别核对频点、保留数量、帧恢复和原始域误差，不把 TSF1 帧误写成 Source 原生文件格式。

### 9.8 DST 归一化比较

#58 DST-II 使用 Source `scipy.fft.dst(type=2, norm=None)` 的未归一化定义进行原语比较，并同时检查 C11 逆变换与 Source `idst(type=2, norm=None)` 的结果。`norm='ortho'` 属于不同的数值定义，不能与当前 `TS_DST` 默认路径混合比较。

### 9.7 阈值变换的特殊值处理

#56 和 #57 的阈值原语需要比较阈值相等、正负零和超阈值系数。Source `pywt.threshold` 与 C11 在正阈值下的有限结果一致。Source 软阈值在 `value=0` 且输入为零时会产生非有限结果；BaseTSBenchMark 的有限值 codec 因此保留 `epsilon=0` 的拒绝，不能把该拒绝写成 Source 支持任意零阈值输入。

### 9.7 计时边界

输入等价检查、双向码流对照和错误条件检查均在性能计时之外完成。正式 C/C++性能结果分别报告：

- C/C++ Source adapter 时间；
- C/C++原生编码、解码、查询或训练时间；
- 逆适配和整表恢复时间；
- 从已准备输入到完整交付物的端到端时间。

Source Java、Python、Rust 的执行时间只写入兼容性对照记录，不进入正式 C/C++性能结果。

## 10. 工作顺序和交付物

### 阶段 A：建立 82 个 Source 契约

逐个选版确定 Source 仓库、入口、版本、输入转换、操作和拒绝条件。每个变体独立登记，不能把同一家族某一变体的范围和操作复制给其他变体。无 Source 的 #86–#88 使用可识别的作者材料；只有本地快照时明确记录来源等级。

交付：

- `source_contracts` 登记文件；
- 82 个选版的来源路径和入口；
- Source 输入、输出和操作差异表；
- Source 可接受、Source 拒绝、实现缺失的初始清单。

### 阶段 B：删除重写版限制的公开影响

检查 `codec_profiles.py`、各 `typed_*.py`、C/C++ adapter 和构建入口。对每项预检查回答：

- 该检查是否存在于 Source；
- 该检查是否需要由 Source 的预处理得到；
- 该检查是否只是 Unique/Selected 的统一 ABI 限制；
- 删除后 C/C++入口是否仍能执行同一 Source 行为。

不允许只修改兼容性判断。若 C/C++接口仍拒绝 Source 可接受的输入，应补充 C/C++ adapter、扩展 C ABI 或更换为 Source 契约对应的 C/C++实现。

### 阶段 C：按 Source 契约补齐 C/C++操作

优先处理已发现输入范围差异的选版，再处理时间轴、流式、训练、查询、渐进恢复和多变量输入。每一项补齐都要提供：

- C/C++入口和适配参数；
- 输入范围与溢出检查；
- 编码、解码、查询或训练结果；
- 必要的帧或 schema 字段；
- 独立恢复；
- Source 双向码流对照；
- Source 原生输入组与 BaseTSBenchMark Source 契约输入组各自的双向码流结果；
- 输入等价、算法行为和码流互通三个独立状态；
- 两套内置 CSV 和至少一组用户格式数据的测试。

### 阶段 D：重新执行统一输入和性能测试

`check-typed` 和 `run-typed` 必须使用同一 `source_contract` 判定。对 CSV、TXT、NPY 和用户文件分别记录文件读取、Source 适配、C/C++原生操作、逆适配、恢复和端到端时间。符合 Source 但当前实现尚未补齐的输入不进入性能汇总。

### 阶段 E：更新文档和结果

每个选版完成后更新：

- [输入设计](1-BaseTSBenchMark_多格式类型保真输入设计.md)中的适用 dtype、时间轴和转换；
- [原生输入登记流程](2-BaseTSBenchMark_codec_原生输入能力登记与兼容流程.md)中的判定理由；
- [算法参数与并行配置](4-BaseTSBenchMark_算法可选参数与统一并行配置设计.md)中的适配参数和计时边界；
- [算法分类与批量实验](5-BaseTSBenchMark_算法分类与批量实验配置.md)中的 `processing_mode`、`column_mode`、`decode_requires` 和 `fidelity`；
- `docs/Other/04-原生功能接入现状与验收台账.md` 和 `docs/Other/05-逐选版原生功能差异与待验证项.md`中的选版状态；
- 结果目录中的配置、兼容判定、Source 对照、恢复记录和性能结果。

## 11. 完成标准

只有同时满足以下条件，选版的 Source 输入迁移才可标记为完成：

- Source 输入入口、参数和变换已有可定位登记；
- `check-typed` 不包含无法由 Source 说明的重写版限制；
- C/C++ adapter 能处理 Source 规定的输入变换；
- C/C++ codec 能完成登记的编码、解码及已声明的其他操作；
- 原始值、时间轴、缺失语义、列序和 dtype 按 Source 契约恢复；
- Source 写入与 C/C++读取、C/C++写入与 Source读取的适用项均已测试；
- 适配参数、旁数据、模型、字典和完整交付字节已经计入；
- 正式性能结果全部由 C/C++计算产生；
- Source 支持但尚未补齐的输入标为 `native-implementation-gap`，没有被写成 Source 不支持；
- 只验证到本地快照的选版没有写成已与作者原版一致；
- 输入等价、算法行为和码流互通分别达到已通过状态，不能以单项通过替代三项结论。

## 12. 当前示例的最终判断

NeaTS 与 LeaTS 不应继续共用一个由重写版 `configured_encode()` 提供的统一整数范围。NeaTS 使用 Source 的可逆平移契约；LeaTS 使用 Source 的原值输入契约，并单独核对其标量、SIMD 和逐点恢复。两者可以读取同一批原始整数，也可以使用不同的 C/C++内部表示。当前任何只因重写版统一范围而产生的拒绝，都应重新归类为 `rewrite-only-reject`，随后通过 Source 契约适配或 C/C++实现补齐来处理。


## 9. Mix-Piece 与 Sim-Piece 时间轴适配

Source 的 `MixPiece` 和 `SimPiece` 使用 `Point.timestamp` 计算分段斜率，并在解码时按单位时间逐点生成结果。BaseTSBenchMark 对保留时间轴的输入执行以下处理：

- 验证 `int64` 时间戳严格递增；
- 普通均匀时间轴使用连续整数路径，保持既有结果的可比性；
- 单位步长时间轴通过 `bb_mixsim_encode_time` 和 `bb_mixsim_decode_time` 使用 Source 时间戳计算；
- 分段边界和恢复值使用 `timestamp[j] - timestamp[start]`；
- table delivery 单独保存共享时间轴，C11 帧保存模型和样本位置；
- 不规则时间轴在公开入口拒绝，因为 Source 解码器会补出中间整数时间点并改变恢复行数。

单位步长时间轴的 C11 分段边界、斜率区间中点和恢复值已经完成比较。
