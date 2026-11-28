# 原生输入能力登记与兼容：验收索引

本页按 [设计](2-BaseTSBenchMark_codec_原生输入能力登记与兼容流程.md) §14、§17–22 列出可重跑的证据和未覆盖范围。**“已验证”只对证据列指定的档位和窗口有效**；策略检查不代替原生实跑，原生实跑也不必然覆盖同一算法的其他 API。示例配置及各档 ABI 见[使用说明](codec-profile-usage.md)。分批原生证据保留在[审计收据](../results/codec-profile-audit-v2.json)，历史矩阵不以新摘要回填。

## §14.1 输入能力

| 验收项 | 状态与证据 | 未覆盖或不适用 |
|---|---|---|
| dtype、位宽、符号、字节序及实际 ABI | [逐档入口测试](../tests/test_typed_profile_boundaries.py)调用当前 133 档实际原生入口；不匹配 dtype 无隐式转换；大端 NPY 特殊位型样本按小端 ABI 复验；[ELF f32](../tests/test_typed_elf32.py)区分 `BBE1` 和 `BBE2`。 | 字节档只有字节视图，没有该 dtype 的数值 ABI；Pcodec C11 `NativeAuto` 不因上游 Rust `SourceAuto` 支持 f16 而增加 f16 直连。 |
| 单／多变量和布局 | [原生列数边界](../tests/test_typed_column_boundary.py)对全部 26 个多变量数值档核验有效列上限及其前一列（52 个窗口）。[联合上限](../tests/test_typed_joint_extents.py)与 CORAD 的 64×16 测试合计覆盖 26 档：在最大有效列数取按行数／总值数／字节额度允许的最大窗口，原生恢复通过；同宽再增一行均构建前拒绝。另测异质数值布局拒绝和[字节布局](../tests/test_typed_byte_layout.py)。 | CORAD 的 63/64 列在 1,024 值总上限下只编码短尾；满 40 行模型路径另测。字节档无独立列数上限。联合上限不是对中间尺寸的穷举。 |
| 最小长度、空输入、块边界 | 逐档最短实跑、空输入及资源上限拒绝；`typed_block_domain_and_replay_audit` 保存历史实际块边界，ELF f32 另有边界证据。 | 不适用于无固定块阈值的单帧／自适应档；其算法相关窗口见分批收据，不能用任选行数冒充块边界。 |
| 时间轴、顺序、重复及精度 | [带轴原生回放](../tests/test_typed_axis_boundaries.py)对所有 12 个带轴数值档检查不等距递增、重复、倒序和毫秒轴：21 个允许组合均原生恢复，27 个不允许组合在构建前拒绝。另有 3 个补全组合复跑。无轴档须显式删轴，带轴档不得默认为合成轴。 | 字节布局不要求单调；合成轴是独立标记测试轨，不是真实时轴。未声称穷举时间戳的整个取值域。 |
| clean、缺失、哨兵 | 所有 profile 核对相同整数词在 clean／sentinel 下的不同判定、原样、拒绝及补全政策；f16/f32/f64 NPY 的带 payload NaN 仅在显式缺失规则下进入读取，并核对字节档保留该位模式。 | `raw` 只保证整数原始词，没有原生缺失语义；不按数值编码器推断保持缺失掩码。 |
| NaN、±Inf、±0、次正规、极值 | 读取层拒绝未声明 NaN 和 ±Inf。无损专项核对符号零、次正规及有限极值；[有损边界](../tests/test_typed_lossy_boundaries.py)对全部 53 个有损档用带符号零、次正规和有限大幅值的窗口核验独立恢复质量，另有 52 个超域构建前拒绝。 | 读取层或兼容层拒绝不等于 C/C++ 拒绝；CORAD 同一超域窗口另验证 C11 入口返回 `CORAD_INVALID`。Serf-XOR 不设统一有限幅值上限；数据依赖档以实际见证窗口为准。 |

## §14.2 显式转换

| 验收项 | 状态与证据 | 未覆盖或不适用 |
|---|---|---|
| 转换名称、输入／输出与参数摘要 | [转换回放](../tests/test_typed_conversion_replay.py)覆盖登记的 dtype 转换；核对配置、参数和分阶段摘要；[扩宽接收档回放](../tests/test_typed_widening_matrix.py)覆盖 14 档 × 2 位宽。 | 转换能力与可直接接收的 dtype 分开登记。转换是否无损也不代表 codec 无损。 |
| 无损逆变换、有损变化数量 | 扩宽、位重解释、整数平移审计目标及逆回字节；Sprintz 量化审计近似反量化、ACTSD 窄化审计目标 f32 字和变化数量；不会声称逆回原始浮点。 | ACTSD 窄化和 Sprintz 量化不是历史输出复刻。不是所有输入域的误差上界证明。 |
| 整数转浮点边界 | 2⁵³ 附近及大整数用例证明不会静默进入 f64；登记范围外的显式整数转浮点也拒绝。 | 当前无已接入的通用整数→浮点档；不得把拒绝证据算作转换测量。 |
| 补全位置、方法、摘要；时间轴增删／单位转换及对齐 | 全部 63 个登记可补全的档位有原生组合：[V-only／字节档](../tests/test_typed_fill_matrix.py)60 档各实测一种补全并显式删轴；[带轴档](../tests/test_typed_axis_boundaries.py)3 档分别实测四种补全连同外部轴绑定。 [操作回放](../tests/test_typed_operation_evidence.py)另核验位图、篡改拒绝、合成轴及精确转秒。 | 补全位图和删轴摘要来自 schema，不是 codec 原生输出。V-only／字节档不是每种方法与每种档位的全交叉跑分。 |

## §14.3–14.4 恢复、计量与结果标签

| 验收项 | 状态与证据 | 未覆盖或不适用 |
|---|---|---|
| 同进程及独立进程恢复、逐值／逐位语义 | 逐档最短窗口实测；无损比较 ABI 缓冲区，有损比较实测重建及各档质量合同；byte-only 只验证字节和受校验布局。 | 最短窗口通过不等于整库夹具实跑，也不等于任意合法参数均已验证。 |
| 截尾、错头、长度、字典与轴 | [逐档边界](../tests/test_typed_profile_boundaries.py)和[字节布局](../tests/test_typed_byte_layout.py)区分原生拒绝和 schema 先拒绝；Sprintz、TSXor 另检查字节数不变的帧与 schema 维度不一致，ACTSD 在回放入口同样检查逻辑值上限。模型适用处见 [CORAD](../tests/test_typed_acd_corad.py)、[QABBA](../tests/test_typed_abba.py)，字典另见[历史 Zstd 专项](../tests/test_zstd_special.py)。 | 无字典的档位不适用错字典；无轴档不适用错原生轴；没有不可信帧/fuzzing 的完备性声明。HIRE 只回放可信编码输出。 |
| 帧元数据、字节账、原生编解码计时 | 同一最短窗口核对帧长、恢复 schema 和 `B_in`、`B_out`、带宽分母；必须的 schema 按档记入 `B_out`，同时公布 `B_out_with_schema` 供端到端比较。 | `native_cr` 仅在完整原生帧适用；有包装协议或 schema 绑定的档不能混成裸 payload 压缩率。分批帧明细见审计收据。 |
| 读入、兼容性、运行三种状态 | `check-typed` 和 `run-typed` 的 `compatibility_report` 提供 `read-success` 以及 `native-compatible`／`explicit-adaptation`／`byte-only`／`unsupported` 标签；[政策与原生收据对照](../tests/test_codec_profiles.py)验证字段一致，保证拒绝路径不构建。 | `native-compatible` 是输入判定，不等于执行通过。无法读入时不生成 `read-success`。 |

## §17–22 转换来源优先级

| 验收项 | 当前证据和边界 |
|---|---|
| §17 原仓库 → 同名来源 → BaseBench | [来源审计收据](../results/codec-profile-audit-v2.json)记录冻结构建与来源仓库身份。Sprintz 对照 `sprintz-author` 与作者的 `lzbench-sprintz-author`；后者同样提供逐列量化（逐列 `maximum`），但仍会就地修改输入、未保存反量化参数，C++ 端接收整数。现有官方来源已适用，故第二来源仅为旁证，并未登记优先级 2 的运行档。 |
| §18–19 默认与显式覆盖 | [转换策略测试](../tests/test_typed_conversion_replay.py)验证明确授权 `auto` 后才选缺省适配，顺序为官方、同名、候选复用、通用；同优先级不擅选。优先级 2 的验证为候选排序单元测试，不是原生实跑。Sprintz 的位片显式档独立保留。 |
| §19.1 候选复用及历史区分 | ACTSD 窄化及 Titchy 位视图明确标记 BaseBench 候选复用；通用扩宽不声称由原算法提供；Sprintz 为 `corrected-adaptation`，未声称 `source-reproduction`。没有额外纳入历史 NumPy 复刻档。 |
| §20 Sprintz 量化限制 | 按列计算且不改源缓冲，记录舍入、拒绝溢出、保留逆参数并独立验证近似值；历史脚本可选 delta/zigzag 与本档分开。本档不测历史预编码 delta/zigzag。 |
| §21–22 收据和结论 | `conversion_resolution`、`native_input.dtype_conversion` 及输入／输出摘要一起解释来源、参数和恢复语义；路径没有来源级适配就不声称官方支持。独立同名来源和未登记的原生扩展能力仍按选版分别复核。 |

两套夹具扫描为 **264 个文件／132 对逻辑数据集**；默认矩阵为 **264 个窗口 × 118 个基线档 = 31,152 条判定**，并非性能覆盖率。冻结 `basebench-v1` 仍为 **82/82 个选版、164/164 个窗口**，不接收本页 typed 跑分。

登记表的列范围、总值／字节额度和模型合同适用于**当前冻结 C/C++ ABI 及其 typed 路径**，不是对所有上游同名实现的承诺。`typed_joint_extent_and_model_contracts` 收据核对了 TSXor、Sprintz、QABBA、CORAD、HIRE、ACTSD 的锁定文件。只增加这些登记元数据造成矩阵文件 SHA-256 变化；移除新增字段可精确复现旧矩阵，窗口和兼容判定没有变化。


## 公开 CLI 复验与当前边界

[CLI 回归](../tests/test_typed_cli_acceptance.py)直接调用 `check-typed` 与 `run-typed`，使用现有示例配置及其显式变体，验证判定一致、字节账、分阶段带宽和恢复证据。Gorilla 未授权扩宽和 CORAD 缺模型应返回 `not_run`；传入不存在的源码路径也不能掩盖这两项不兼容原因。读取失败和兼容之后的源码错误另行报告。扫描与默认矩阵的公开命令按现有收据复现，不将矩阵判定记作跑分。

| 选版 | 当前 typed 入口 | 不由当前 typed 证据覆盖 |
|---|---|---|
| #8 Gorilla XOR2 | T/V，`ST=0` | 非零 ST 的 T/V/ST 合同在 `gorilla_special`／`xor2_telemetry` 专项，不从行号或 T 列猜测 ST。 |
| #11 Pcodec | 冻结 C11 NativeAuto 的已登记 dtype | `Source/pcodec/upstream/pco/src/data_types/float.rs` 的 f16 是 Rust 实现；Rust SourceAuto 专项不能证明 C11 f16 直连。 |
| #31 ZFP | `zfp_field_1d` 串行可逆 | `Source/zfp/upstream/include/zfp.h` 的多维 field 和 OpenMP／CUDA 入口不在此档；硬件或构建条件须按独立路线验证。 |
| #40 Zstd | 无字典的有界分块字节档 | `Source/zstd-v1.5.7/upstream/lib/zstd.h` 的字典及 worker API 属于独立路线。旧专项的字典恢复、worker 轨迹不计入 typed；不对该字节档声称缺失值或时间轴语义。 |
