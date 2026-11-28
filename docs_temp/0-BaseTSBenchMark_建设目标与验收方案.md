# BaseTSBenchMark 建设目标与验收方案

**版本 1.2 · 2026-11-18 · 状态：待实现**

## 1. 交付目标

基于 `Unique_Selected_Compression_Rewrite` 构建可重复运行的时序压缩 benchmark。基础版验收范围为 Unique 的 **82 个 selection、29 个来源工程**。第一项交付是全量批量报告：在冻结数据和配置上执行真实编解码、验证恢复，报告**原生压缩率、编解码时间及带宽**。第二项交付是原生能力验收：在同一运行入口中验证各选定实现支持且纳入范围的流式、访问、查询、线程、状态、训练/模型和渐进恢复等能力。**原 12 项是先行接入和回归集，不是最终验收门槛。** `raw-store` 是对比和计量自检基线，不计入 82 项。

基础版允许通过配置直接依赖本机的 Unique 源码、数据和工具链。优先复用其构建目标、CLI、原生函数、测试向量和验证器，仅在传参、测量或独立调用确有需要时写薄适配。算法、编排和报告分层，同一工程/家族可复用构建和适配，但每个 selection 独立登记、运行和判定，不由同族代表项代验。

不要求 82 项提供相同的服务。框架切块包装、外部并行、外置索引、全量解码后查询、派生 T/V 或 T+V 组合不能冒充原生能力。Unique 已选版包含的适配格式或共享解码器可以使用，但须披露边界，不据此宣称论文或上游原生具备完整 codec。独立离线交付、完整阶段剖析和正式服务矩阵仍留在后续阶段。

## 2. 来源、数据与 82 项范围

### 2.1 身份冻结与运行配置

- **集合与构建**：以根目录 `SELECTION_MANIFEST.json` 的 ID、算法名、工程及 target 为准，交叉核对选版 CSV、`fix_ReWrite/`、`fix_Release/<工程>/unique-v1/` 及归档/源码清单。有效 ID 为 **1–21、28–88**；22–27 无选项，89–90 为空行。每个算法只选一个发布实现，发布包内多个 API、模式和后端不增加算法数。冻结清单和 CSV 摘要，以及实际源码/归档与构建产物摘要、工具链、编译选项及入口；不以 `Source/`、旧版本或同名算法替换。选版内明确保留的 Source 桥是条件专项路线，不是额外主选。
- **声明与实效**：CSV/manifest 的配置声明、构建后 probe 和实际运行结果分别留存。对 pcodec 路由、ALP ISA、Huff0 BMI2 等冲突保留双方值；未经确认的配置冲突不得作为通过或静默回退。专项由当前 Rewrite 能力矩阵、修复补充、工程公开接口及实际构建共同冻结，不从依赖库或历史上游矩阵继承能力。
- **数据**：优先使用 Unique `datasets/`；可用 2026-11-10 的 `forecasting_transpose_simple` 运行的数据清单（18 个 CSV、77 个数值列）核对复跑数据身份，只有解析口径和摘要匹配才称同一输入。另配确定性边界样本覆盖原生类型、真实时间戳、位宽、短尾及特殊值。记录输入文件/列/布局、长度、轴单位与来源、数值域、缺失规则、类型/位片转换及摘要；不得静默排序、删尾、填补、降精度或把样本序号冒充真实时间。模型型路线分开冻结训练数据和测试数据，披露重叠及模型依赖。
- **冻结粒度**：每项至少锁定一条合法批量基线（入口、数据、参数、原生表示、质量合同、资源及计量）。不要强制所有算法吃同一形状或数值类型。批量配置列出每个计划用例及预先认定的不兼容项；专项按 `selection × 原生操作 × 执行路线` 展开，关联用例、启用条件、验证器和证据。一组操作可覆盖多个用例，不能把操作数或样本数当算法数。
- **历史证据**：2026-11-10 的 Unique 批量报告记录了所选配置 82/82 三指标覆盖，供找入口、反例和复跑方法；不表示本项目通过，也不代表所有能力已覆盖。新运行重新生成观测和判定；单项证据只有构建、API、有效参数、输入域、验证器和证据边界一致时才可引用，不能用历史成绩补齐新运行缺测。

### 2.2 逐项验收清单

每行均需批量恢复验证与计量；末列给出基线路线与差异化核对点，不是冻结参数的全部。与 §2.3、§4 一并使用；具体 API、可选模式、输入域和依赖以 §6 对应工程的矩阵、修复及说明为核对依据。未列出的能力不能推定为“不支持”或“已通过”。

#### 浮点、整型、时值与多通道（21 项）

| ID | 算法 | Unique 工程 / target | 基线与原生专项验收重点 |
|---:|---|---|---|
| 1 | ELF | `elf-selfstar-native` / `selfstar_c` | V1 `SF_ELF`，f64 512 点独立块；校验 ±0、Inf、subnormal 位模式及 NaN 拒绝；验证逐值 add、块 reader、reset 与短尾。 |
| 2 | Elf+ | `elf-selfstar-native` / `selfstar_c` | V1 `SF_ELF_PLUS`；同 #1 位级域及逐值生命周期，单独核对 Plus 分支与结束标记，不借用 V2 成绩。 |
| 3 | Elf\* | `elf-selfstar-native` / `selfstar_c` | V1 `SF_ELF_STAR`；位级往返，验证块内统计与 Huffman 模型计费；add 缓冲至 finish，不认作即时吐流。 |
| 4 | SElf\* | `elf-selfstar-native` / `selfstar_c` | V1 `SF_SELF_STAR`；同列 f64 顺序块、逐值入口和原生 reader；验证跨块 Huffman 学习、换列 reset、初态回放，不把后续块当独立块。 |
| 5 | Chimp | `chimp-native-v2` / `chimp_c` | V2 `CP_CHIMP`，默认 f64、window=1；检查裸流结束符、保留 NaN 位型、短尾，覆盖 add/finish、懒 reader 和 reset。 |
| 6 | ChimpN | `chimp-native-v2` / `chimp_c` | V2 `CP_CHIMPN`，默认 f64、window=128；除 #5 生命周期，覆盖历史窗口回绕、块边界与复用 workspace。 |
| 7 | Gorilla / XORChunk | `gorilla-native` / `gorilla_c` | Prometheus XORChunk：int64 毫秒 T + f64 V，核对 T/V 位模式及原生头；验证 append/snapshot/resume、迭代和 forward seek，计入续写扫描/复制，不当随机索引。 |
| 8 | Gorilla XOR2 | `gorilla-xor2-native` / `gorilla_xor2_c` | XOR2Chunk：ST=0 批量基线；另用真实非零 ST、stale 分支验证 T/V/ST 与原生头；验证续写恢复、迭代和前向 seek，ST 字节按实际输入计。 |
| 9 | ALP（Auto） | `alp-native` / `alp_native` | `ALPN_AUTO` f64 基线，另测 f32；覆盖采样选路、ALP/RD、异常与 raw 回退，记录各输入实际解码后端及 ISA，不把编译通过当实跑。 |
| 10 | ALP-RD | `alp-native` / `alp_native` | `ALPN_RD` f64 基线，另测 f32；覆盖 RD 字典/索引与 raw 兜底，按实际码流分支核对位模式；不继承 decimal FALP SIMD 成绩。 |
| 11 | pcodec / pco | `pcodec-native` / `pcodec_c` | Native Auto 与 Rust Source Auto 分开，冻结 level/chunk 与实际路由；验证各自 pages、IntMult，并按选中 C11 接口验证 Dict/Conv1 等显式路由、类型/页容量与累计限额；f16 仅合格 Source 路径，Cargo 为条件依赖。 |
| 12 | Serf-XOR | `serf-xor-fixed` / `serf_xor_fixed` | f64、ε=0.001、window=4096 的 Serf-XOR；验证逐值 add/finish、完整块恢复、同列跨块状态、reset；报告最终误差并保留舍入超界负例。 |
| 13 | Serf-Qt | `serf-qt-fixed` / `serf_qt_fixed` | f64、ε=0.001 的 Serf-Qt；验证逐值量化、finish、独立块/reset 与误差；不继承 #12 跨块状态或宣称 strict ε。 |
| 14 | NeaTS | `neats-native` / `nts_port` | `Algorithm::NeaTS` / NTS1；正整数原生域及 f64 可逆高低位拆分分别验证；单列 full SIMD、索引加载后复用、点/范围与 SIMD range 分开测。 |
| 15 | LeaTS | `neats-native` / `nts_port` | `Algorithm::LeaTS` / NTS1；分别验证正整数、可逆位片、全量 SIMD、点和标量范围；不沿用 NeaTS 的 SIMD range。 |
| 16 | FPC (Burtscher 1.1) | `fpc-burtscher` / `fpc-original` | FPC 1.1 `fpc-original`，默认 level=20、32768 值块；保留原生 FILE 流与位级核验，验证分块输出、奇尾/dummy 和已知 UB 限制；FILE 路线与内存成绩分开，仅在可核验合同 §4.1 时给主表成绩，不换修复版。 |
| 17 | TSXor | `tsx-native` / `tsx_c` | TSXor C11 mode=0、W=127，逐列独立历史；校验多列、尾块、状态式 add/finish 对批量的等价性；保留的时间戳模式另测实际 T/V 与所用 reader，不把 V-only 转称 TV。 |
| 18 | Sprintz-Delta | `Sprintz-family` / `repaired_codec` | Sprintz `algorithm=0`：Delta 预测；验证 u8/u16 多通道往返、预测器 reset、四变体共用的查询用例见 §2.3。 |
| 19 | Sprintz-FIRE | `Sprintz-family` / `repaired_codec` | Sprintz `algorithm=1`：FIRE 预测；验证消息内自适应、跨消息复位；u8/u16 查询实际 SIMD/标量分派见 §2.3。 |
| 20 | Sprintz-Delta-Huffman | `Sprintz-family` / `repaired_codec` | Sprintz `algorithm=2`：Delta + Huffman；单独验证熵层、尾块与查询，查询需计入先解熵与临时缓冲，见 §2.3。 |
| 21 | Sprintz-FIRE-Huffman | `Sprintz-family` / `repaired_codec` | Sprintz `algorithm=3`：FIRE + Huffman；同时覆盖自适应和先解熵的查询路径，核对短尾/RLE 与实际后端，见 §2.3。 |

#### 熵编码、ZFP 与通用字节压缩（13 项）

| ID | 算法 | Unique 工程 / target | 基线与原生专项验收重点 |
|---:|---|---|---|
| 28 | FSE | `FiniteStateEntropy` / `reference` | `Algorithm::FSE`，32 KiB FEC1/CRC 字节基线；验证可复用熵表训练、保存、加载和 ETB1 恢复；不继承 Huff BMI2。 |
| 29 | Huff0 / Huff (HUF) | `FiniteStateEntropy` / `reference` | `Algorithm::Huff`，32 KiB FEC1/CRC 基线；单测共享表训练、保存、加载、复用及恢复依赖；探测当前动态 BMI2 与 portable 路径，保留 CSV 旧声明差异。 |
| 30 | ZLIBH | `FiniteStateEntropy` / `reference` | `Algorithm::Zlibh`，32 KiB FEC1/CRC，输入为可信编码器产物；内部逐块建表，不继承外部熵表复用。原 C 解码路径无界，不向不可信流开放。 |
| 31 | ZFP | `zfp-native` / `zfp_native_c` | `ZN_REVERSIBLE` f64 1D field 基线；分列 rate/precision/accuracy、OpenMP field 编码、CPU 定率压缩数组点/范围读写和 dirty/flush 后恢复；CUDA 及适用维数、布局、模式须实机验证后才算通过。 |
| 32 | Brotli | `lzbench-native` / `lzbench_native` | `LN_BROTLI` quality=5/window=22；字节批量和原生增量 session 分开，验证 flush/finish、前缀或序列化共享字典及对应解码。 |
| 33 | Bzip2 | `lzbench-native` / `lzbench_native` | `LN_BZIP2` level=6；验证批量及原生双向增量、截尾和 finish，不把独立块串接当 session。 |
| 34 | DEFLATE（libdeflate raw） | `lzbench-native` / `lzbench_native` | `LN_DEFLATE` level=6 raw；验证整块字节恢复及长度边界，非 zlib/gzip，也不从依赖库推导流式。 |
| 35 | LZ4 | `lzbench-native` / `lzbench_native` | `LN_LZ4` 默认 raw；另测 frame、continue/continue-HC、字典状态与依赖恢复，分别登记 wire 和可消费输出。 |
| 36 | LZSSE2 | `lzbench-native` / `lzbench_native` | `LN_LZSSE2` level=5；验证指定 raw 与容量边界；探测 SSE4.1，缺失时不跑且不假定可回退。 |
| 37 | LZSSE8 | `lzbench-native` / `lzbench_native` | `LN_LZSSE8` level=5；按自身 raw 与解析器验收，不借用 #36 的码流、性能或运行结果；同样要求 SSE4.1。 |
| 38 | Snappy | `lzbench-native` / `lzbench_native` | `LN_SNAPPY` raw；验证字节容量、短尾与长度，不将 raw 块 API 当 Snappy framing/在线接口。 |
| 39 | XZ / LZMA2 | `lzbench-native` / `lzbench_native` | `LN_XZ` preset=6、check=NONE、单线程块基线；验证原生流式、多块 MT 编码和 MT 解码，记录实际 worker 及其内存/块条件。 |
| 40 | Zstandard | `lzbench-native` / `lzbench_native` | `LN_ZSTD` level=3、默认单线程；验证批量、流式、ZDICT 训练/保存/加载及共享字典恢复，另验有足够输入时的内置编码 worker；不报内部 MT 解码。 |

#### 符号、ACF、变换与近似（22 项）

| ID | 算法 | Unique 工程 / target | 基线与原生专项验收重点 |
|---:|---|---|---|
| 41 | ABBA | `abba-family-native` / `abba_c` | ABF 批量 `algorithm=0`；核对有限 f64、分段/聚类/重建与原始域误差，覆盖适用 C11 incremental 训练和 Source 训练桥；tol 不当逐点界。 |
| 42 | fABBA | `abba-family-native` / `abba_c` | ABF 批量 `algorithm=1`；核对 fABBA 排序聚合与适用 C11 训练、Source 训练桥；不借用 ABBA incremental 或 QABBA 训练结论。 |
| 43 | QABBA | `abba-family-native` / `abba_c` | QCB1 冻结码本推理 + ABF 恢复；核对模型身份、量化参数、帧内码本，单独验证 C11 fit/save/load 和 Source 多序列训练桥与 n_jobs，训练开销不摊入冻结推理。 |
| 44 | CAMEO | `cameo-native` / `cameo_c` | CAM1 `variant=0`；在完整恢复序列上核验原序列 ACF、插值边界和 raw 回退，不把 ACF 目标改称逐点 ε。 |
| 45 | CAMEO-AGG | `cameo-native` / `cameo_c` | CAM1 `variant=1`；在相同 kappa 聚合语义下核验均值序列 ACF、尾组和回退，不宣称整列 ACF 保证。 |
| 46 | CAMEO-FG | `cameo-native` / `cameo_c` | CAM1 `variant=2`；核验原序列 ACF 与 OpenMP 候选评分阶段，记录实际团队人数和串行/并行输出质量。 |
| 47 | CAMEO-FG-AGG | `cameo-native` / `cameo_c` | CAM1 `variant=3`；核验聚合均值 ACF、尾组、适用回退及 FG 实际 OpenMP 团队，目标与 #46 分开。 |
| 48 | VW | `cameo-other` / `cameo_other_c` | COF1 `algorithm=0`；验 VW 保留点、顺序、边界插值与最终 ACF MAE，按隐式样本轴恢复。 |
| 49 | PIP | `cameo-other` / `cameo_other_c` | COF1 `algorithm=1`；验 PIP bottom-up 选点及最终 ACF MAE，点模型、索引、头完整计费。 |
| 50 | TP | `cameo-other` / `cameo_other_c` | COF1 `algorithm=2`；验 TP 保留点及插值后的 ACF MAE，覆盖单调/常量及短序列。 |
| 51 | SWAB | `cameo-other` / `cameo_other_c` | COF1 `algorithm=3`；验 SWAB 前缀 OLS、窗口/尾段及 normalized root-SSE，不与 ACF 或 max_abs 合同混排。 |
| 52 | DFT | `timeseries-native` / `ts_c_core` | `TS_DFT`，rFFT 低频前缀；检查频点位置、实际保留数、奇偶长度与原始域恢复误差；完整 codec 与原语分别报告。 |
| 53 | DCT | `cameo-other` / `cameo_other_c` | COF1 `CO_DCT`；检查 DCT 前缀系数、V2 IDCT 恢复与声明的旧格式兼容，按保留率、RMSE/max_abs 报告。 |
| 54 | DWT | `timeseries-native` / `ts_c_core` | `TS_DWT`，Haar 粗尺度前缀；检查分解级数、补齐/裁尾和逆变换质量，不把内部零填充算输入有效字节。 |
| 55 | WaveletPacket | `timeseries-native` / `ts_c_core` | `TS_WP`，Haar 全分支 top-k；检查节点/系数选择、索引模型账本与逆变换恢复。 |
| 56 | DWT-hard | `timeseries-native` / `ts_c_core` | `TS_HARD`，Haar detail 硬阈值；核对阈值边界、实际系数数目和原始域误差，不套用逐点 ε。 |
| 57 | DWT-soft | `timeseries-native` / `ts_c_core` | `TS_SOFT`，Haar detail 软阈值；核对收缩幅度、近阈值/零系数和恢复误差，不共用 #56 判据。 |
| 58 | DST-II | `timeseries-native` / `ts_c_core` | `TS_DST`，DST-II 低频前缀；核对所选 norm、正逆变换与边界长度，近似质量按实际保留配置报告。 |
| 59 | Hartley | `timeseries-native` / `ts_c_core` | `TS_HARTLEY`；核对对称频点选择、奇偶边界及配对逆变换质量。 |
| 60 | PMC-MR | `timeseries-native` / `ts_c_core` | `TS_PMC`；核对 f32 分段模型、有限域尾段和原始域误差；拟合容差不自动保证序列化后误差。 |
| 61 | PAA | `timeseries-native` / `ts_c_core` | `TS_PAA`；核对非整除窗口的加权聚合、同定义积分 inverse、长度与误差，不仅验证聚合系数。 |
| 62 | Swing | `timeseries-native` / `ts_c_core` | `TS_SWING`；核对末段、f32 样本/f64 斜率和最终恢复误差，区分源拟合 ε 与码流质量。 |

#### 分段拟合、样条与自适应编码（17 项）

| ID | 算法 | Unique 工程 / target | 基线与原生专项验收重点 |
|---:|---|---|---|
| 63 | Greedy PLR | `plr-native` / `plr_c` | `PLR_GREEDY`；验隐式轴与严格递增显式 x (`PLRXY2`)、逐点 process/finish/reset、末段和 gamma；MPFR128 条件路径单列。 |
| 64 | Optimal PLR | `plr-native` / `plr_c` | `PLR_OPTIMAL`；同验批量、显式轴和状态式拟合；保留 gamma=1 而最终 max_abs≈1.2 的已知反例，不改选 Greedy 或判 strict 通过。 |
| 65 | APCA (Adaptive Predictive) | `apca-repaired-native` / `apca_repaired_c` | repaired `window=3` 基线及 APCRW2 扩展；核对有限 f64、舍入环境、初始权重、按恢复值更新、位校正/raw，覆盖 -0/subnormal；流内更新不等于公开 push 服务。 |
| 66 | SplineOP | `splineop-native` / `splineop_c` | `SP_PENALIZED`；以 SPO1 按惩罚目标验模型、段界与恢复，覆盖工作量拒绝，见 §2.3。 |
| 67 | SplineOP / pruning-v1 | `splineop-native` / `splineop_c` | `SP_PRUNING_V1`；独立核对 pruning-v1 与对应基准目标、有效剪枝路径及恢复，见 §2.3。 |
| 68 | SplineOP / pruning-v2 | `splineop-native` / `splineop_c` | `SP_PRUNING_V2`；独立核对 pruning-v2、候选/边界与恢复，不以 v1 结果代验，见 §2.3。 |
| 69 | SplineOP / iterated | `splineop-native` / `splineop_c` | `SP_ITERATED`；覆盖迭代参数、终止与模型恢复，见 §2.3。 |
| 70 | SplineOP / iterated-pruning-v1 | `splineop-native` / `splineop_c` | `SP_ITERATED_V1`；同时核对迭代终止、v1 剪枝及恢复，见 §2.3。 |
| 71 | SplineOP / iterated-pruning-v2 | `splineop-native` / `splineop_c` | `SP_ITERATED_V2`；同时核对迭代终止、v2 剪枝及恢复，见 §2.3。 |
| 72 | SplineOP / constrained | `splineop-native` / `splineop_c` | `SP_CONSTRAINED`；核对可行段数/预算、不可行状态和原始域恢复，不宣称逐点 ε，见 §2.3。 |
| 73 | PiecewiseLinearTimeSeriesApproximation DP | `piecewise-linear-native` / `pl_cpp` | `dp_linear` mode=0；小输入用独立预算/SSE 参考核对 DP 与共享模型恢复，见 §2.3。 |
| 74 | PiecewiseLinearTimeSeriesApproximation Heuristic1 | `piecewise-linear-native` / `pl_cpp` | `heuristic1` mode=4；验证 DEF-001 修复身份、Heuristic1 输出和边界，见 §2.3。 |
| 75 | PiecewiseLinearTimeSeriesApproximation Heuristic2 | `piecewise-linear-native` / `pl_cpp` | `heuristic2` mode=5；独立覆盖 DEF-001 修复及 Heuristic2 路径，见 §2.3。 |
| 76 | PiecewiseLinearTimeSeriesApproximation TopDown | `piecewise-linear-native` / `pl_cpp` | `td_adaptive` mode=1；核对 TopDown 分割、段预算及最终 SSE，见 §2.3。 |
| 77 | PiecewiseLinearTimeSeriesApproximation Alternate Flat | `piecewise-linear-native` / `pl_cpp` | `alternate_flat` mode=2；核对 flat 模型交替流程、预算与最终 SSE，见 §2.3。 |
| 78 | PiecewiseLinearTimeSeriesApproximation Alternate Linear | `piecewise-linear-native` / `pl_cpp` | `alternate_linear` mode=3；核对 linear 模型交替流程、斜率及最终 SSE，见 §2.3。 |
| 79 | ACD | `acd-native` / `acd_c` | ACD 主选 f64 bitcast int64、precisionBits=64、≤512 字块；检验原始位模式、尾块、原生 Zstd payload；二元 f32 路线单列，不将类型转换损失称无损。 |

#### 模型、层次、索引与专用时序编码（9 项）

| ID | 算法 | Unique 工程 / target | 基线与原生专项验收重点 |
|---:|---|---|---|
| 80 | CORAD | `corad-native` / `corad_c` | CRD1 冻结字典推理；验证列顺序、尺度/均值、模型保存/加载与恢复质量；C11 训练与冻结 sklearn Source 桥分别验，收敛失败显式记录。 |
| 81 | HIRE | `hire-native` / `hire_c` | HIR1 单列；验 binary16 残差/原始域各精度层、精度请求前完整解熵的成本、真实 BWT/unBWT worker 与 AVX2；非重入，顶层串行或进程隔离。 |
| 82 | Multivariate HIRE | `hire-native` / `hire_c` | HIM1 联合矩阵；核对形状、列序和交错恢复、各层误差、全流解熵与双向 worker；同 #81 的非重入限制，不能用逐列 HIR1 代验。 |
| 83 | Mix-Piece | `mixsim-native` / `mixsim_c` | `algorithm=0`，Mix-Piece + Zstd；验证隐式轴、常量列及 f32 序列化后的误差，列 range×0.01 不替代实际误差测量。 |
| 84 | Sim-Piece | `mixsim-native` / `mixsim_c` | `algorithm=1`，Sim-Piece + Zstd；验证自身分段、共享模型解码及最终超界反例，不从内部 epsilon 推断 strict 保证。 |
| 85 | Titchy | `titchy-native` / `titchy_c` | TCHY v2 批量；验证 TSTR 包式流和发布字典、背压/finish/reset；复用 reader 的 sample/bit/range 和无状态 range 分列，打开成本与查询逻辑读取量单列。 |
| 86 | Kangaroo | `tsbenchmark-algorithms-native` / `tba_native` | `kind=0`，KANG v1，f64 默认 W32 Fast erasure；声明域逐位恢复，覆盖原生选项、块边界/尾部及拒绝域，不将 erasure 当最终有损。 |
| 87 | PBEPLA-RR | `tsbenchmark-algorithms-native` / `tba_native` | `kind=1`，PBEP 默认三层；验有效 ε、每级原始域误差、前缀/选层解码、callback 及累计字节/时间；回放通常多遍、含临时文件成本，不标单遍 push。 |
| 88 | ACTSD | `tsbenchmark-algorithms-native` / `tba_native` | `kind=2`，ACTSD 二元 f32、ZOrder 基线；验证行尾、奇数列配对/剔除补列、可选真实 int64 时间轴与适用布局；f64→f32 的输入适配误差单列。 |

### 2.3 家族共用验收与条件项

- **浮点裸流（#1–6）**：在所选 f64 基线之外，为声明支持的 f32 建立同样的位级与生命周期用例。裸流的字宽、块边界、计数/位长等恢复依赖单列，必要元数据按 §4.1 记账；结束标记保留位型按各 wire 核验，不互相继承。
- **Sprintz（#18–21）**：每个变体验证 u8/u16、有效通道数、generic 与 lowdim、短输入、RLE/长条带和不完整尾行。分别对原始无符号数据计算逐通道 COUNT、SUM、MAX，核对 `QueryResult::backend`，确认 generic 实际 AVX2 路线及 lowdim 标量扫描；标量查询后备不等于整个 codec 可无 ISA 运行。若批量用浮点位片，转换和逆变换单列；位片聚合不是原始浮点语义，通道数不是线程数。
- **字节族（#28–30、#32–40）**：基线在明确的原始字节序列上校验，无损指字节恢复。独立块、frame、session、字典/熵表是不同 profile；固定字典和每帧模型分别记账，核对独立进程恢复所需依赖。字节 codec 不因此获得数值类型或真实时间轴语义。
- **变换与分段（#48–62）**：恢复目标是完整的原始数值序列，不只比较系数/选点。选版完整格式与变换原语分别验收；TSF1 默认与 TSF2 扩展不能混为同一格式。冻结块长、长度边界、阈值/保留比例、频点或模型参数，实际计模型、索引、必要长度和有效载荷。整列 ACF、聚合 ACF、SSE、RMSE、max_abs 与参数 ε 分开。
- **模型格式（#63–64、#66–78）**：登记拟合核与共享 pack/decode 格式归属；实际序列化再恢复，不能只用内存模型打分。SplineOP 逐模式冻结惩罚/段数/候选与工作预算，核对 SPO1、适用 Gaussian 候选/扩展入口及越限行为，记录随机种子。PiecewiseLinearTimeSeriesApproximation 逐模式验证隐式轴与 PLX2 显式 x、预算/SSE、奇异拟合拒绝及资源门槛。显式轴能参与拟合不等于保留任意时间戳语义，只有验证 T/V 恢复且完整计费才进入相应 TV 比较组。
- **依赖与平台**：以冻结目标的实际探测为准。pcodec Rust/Cargo、ABBA 家族与 CORAD 的 Source 桥、ZFP OpenMP/CUDA、ALP 可选 ISA、XZ/Zstd/HIRE 等内置并行分别绑定启用条件；检查 build、runtime 与实际行为三层。缺设备/驱动、缺依赖、未测 ISA 分别说明，不计通过。核心所需 ISA 缺失时是该机器上的基线阻塞，不是算法不支持该功能。

## 3. 最小运行结构

| 组成 | 职责 |
|---|---|
| `configs/` | 定义来源路径、数据与解析规则、算法/操作、参数、验证和时序测量口径；保存小型预检、12 项回归、82 项批量及原生专项完整配置。 |
| `adapters/` | 按 selection 登记可调用的 CLI 或原生函数，传递有效参数、状态和输入，返回操作结果与原生计时。CLI 可用于调用算法，但进程总耗时不能作为 codec 时间。可共用的入口和验证组件由批量及专项用例复用。 |
| `runner/` | 解析配置、复用匹配的构建和输入，一次提交后执行、验证并提交记录；显式记录通过、失败、阻塞、条件未满足、不适用及未执行项。 |
| `report/` | 从原始结构化记录重算 CSV/Markdown 报告，按 selection / profile 展示覆盖、成绩、不可比原因及证据链接，不重新运行算法。 |
| `results/<run_id>/` | 保存解析后的配置、输入及构建身份、观测与验证收据、失败日志、报告和必要留样。 |

先实现满足上述职责的最小入口，目录可按实现规模合并；不为每个算法或原生用例编写一套调度和报告。小数据预检与完整运行共用同一套接口。完整运行按机器余量安排，允许串行和必要的内部工作单元；不要求手工按块、列或算法拆出小任务后拼报告。算法原生的块、流和 worker 按对应合同保留。

## 4. 正确性、测量和证据

| 检查对象 | 全量要求 |
|---|---|
| 批量编解码 | 对实际编码产物解码，验证恢复。位无损按原始位模式；有损按所选模式定义验证原始域质量、记录误差，与无损及不同质量合同分开报告。 |
| 原生专项 | 至少有覆盖实际入口和必需边界的可复跑用例，核对实际调用、有效参数、状态及结果。以原始数据或独立参考计算查询结果；验证流式尾块、背压、状态恢复、训练/推理划分、原生并行活动等适用行为。仅 API 声明、批量往返或请求线程数不能证明专项通过。 |
| 时间及大小 | 原生主表按 §4.1 计算，单独记录压缩和解压的时间、实际 codec 字节数、轮次、有效线程、后端及覆盖率。训练、部署和框架开销可作为单独诊断。 |
| 可比性 | 只在输入、恢复目标、质量、计时边界和资源条件相匹配时比较或排名。分开报告 V-only、原生 TV/TV+ST、字节输入；含外部类型/布局转换的路线另标转换后的原生输入与原始域恢复结果。原生入口计时和进程端到端时间分开。缺测或失败不填零，不沿用历史成绩。 |
| 可追溯性 | 保留 `selection / 操作 / 构建与有效参数 / 输入和任务 / 验证结果 / 耗时和字节 / 状态与证据引用`。一个操作可包含多个用例，报告可回到同一算法及其原生能力。 |

### 4.1 原生 codec 性能合同（主表强制）

主表衡量冻结版本和有效参数下，**已准备的内存输入到原生输出就绪**的编解码性能。压缩与解压分别计时；验证用的参考数据、复核解码及日志不进入性能区间。整段区间以单调时钟包住原生入口或完整原生操作；若以多次调用组成一轮，记录调用次数及该轮实际处理量。多线程或异步输出必须等到必要工作完成、输出可消费才停止计时，不将线程耗时相加，也不只测提交请求。

| 计时位置 | 包含的工作 |
|---|---|
| 原生操作区间内 | 所选 codec 自身为生成或读取该原生格式实际执行的工作，包括编码时的采样/选模、内部变换、异常处理、原生帧头或索引、内部校验、必要分配/拷贝和线程同步。原生流式若需 `finish` 才生成完整输出，必须计入对应操作。不能将这些工作提前做完，再宣称测得完整 codec 时间。 |
| 原生操作区间外 | 读写文件、CSV/NPY/TXT 解析、框架类型/布局转换、输入与输出缓冲准备（仅可由调用方预先提供的部分）、进程启动、动态加载、外部调度/分块、框架封装及拷贝、验证/哈希/落盘、日志和报告。独立训练、预热以及可复用上下文或模型的一次性加载单列；冻结并披露初始化、reset、上下文复用与缓存策略，不移除每次操作语义要求的工作。 |

从 CLI/worker 启动到退出的墙钟时间只能作为控制层或端到端诊断。复用 Unique 的 CLI 时，只有能核验其内部计时边界符合本合同，才能使用其计时；否则在原生调用点加薄计时或将该项标为“原生时间未测”。不得从总时间估算并扣除额外步骤。文件 reader、训练、查询等原生专项按实际操作单独报告；若其操作本身包含无法分离的文件 I/O，明确披露并保持为专项成绩，不混入内存 codec 编解码榜。

- **原始字节 `B_in`**：实际送入所选 codec 的原生表示所含的有效逻辑字节，排除 CSV 文本、框架元数据、未用缓冲和填充。原生 TV 按实际 T、V 输入计；TV+ST 涵盖实际输入的 ST；V-only 只按 V 计。若框架做了位片或其他输入变换，披露转换与 codec 原生表示，不用转换前对象的大小替代实际 codec 输入字节。
- **编码字节 `B_out`**：实际生成的原生码流及该份输入为恢复必须携带的原生头、索引、旁数据等，按不重叠口径计；不计框架自加容器、传输封装或临时文件。固定共享模型、字典、熵表等记录尺寸、版本及复用前提；不把它们冒充每次码流的一部分，也不把依赖它们的结果称为自包含压缩率。随对象生成且恢复必需的模型或字典计入该对象的编码字节。
- **指标**：原生压缩率 `CR = B_in / B_out`；压缩带宽 `B_in / 压缩时间`；全量解压带宽 `恢复的有效逻辑字节 / 解压时间`。带宽默认用 MiB/s（`1 MiB = 2^20 bytes`）；若报告部分读取、流式或训练指标，明确各自工作量和时间区间，不套用全量带宽。计时轮次及字节数匹配，报告合计带宽时按总字节除以总时间。编解码轮次、每数据单元聚合与跨数据集统计规则需事先冻结；部分覆盖不生成冒充全量的汇总。

### 4.2 证据留存

按用例保存计划身份、实际入口、输入摘要、线程/后端、计时区间、每轮字节与时间、恢复事实及证据引用。专项按必需、条件适用、不适用冻结；条件满足即应跑，不适用需有选版依据。状态分开记录：`通过`、`失败`、`阻塞`、`条件未满足`、`不适用`、`未执行`。必需项失败、阻塞或未执行均阻塞验收；越界拒绝、合法回退及质量负例是否通过，按预定期望判定，不能计作成功编解码或严格质量通过。

长任务默认共用只读输入和构建。完成验证、提交字节数/摘要/验证事实并确认留样可恢复后，回收重复编码帧、临时恢复对象和中间副本。持久保留报告、足以重算报告的原始记录、必要独立恢复样本及模型/字典等依赖、可复现的失败反例。留样不依赖原始明文解码，已释放产物只保留当时验证事实。资源不足要记录实际原因；不靠跳过用例换取全通过。

## 5. 开工顺序与完成标准

| 阶段 | 交付与判定 |
|---|---|
| A. 闭环预检 | 用 `raw-store`、#40 Zstandard、#9 ALP Auto 和少量真实/边界输入完成构建、编码、恢复、计量和报告复算，核对原生时间与字节账本。 |
| B. 原 12 项先行回归 | 依次启用 #4、7、9、11、19、29、31、39、40、80、85、87 的批量与原生操作（具体接入顺序按依赖安排）。旧 36 个操作组只作迁移检查，不能作为 82 项的专项总数。 |
| C. 全量批量报告 | 接入其余 **70 项**，形成 **82 项**统一批量配置。每项在合法真实输入上至少一条通过的基线；同一入口提交完整配置，分别报告 CR、压缩、解压的实际覆盖和不可比项。身份、恢复、计时或字节合同有缺口时可先出覆盖报告，但不记为批量全部通过。 |
| D. 全量原生专项 | 按 §2.2–2.3 和当前能力矩阵为 82 项逐项冻结操作清单，运行所有必需操作及已满足启用条件的专项，覆盖实际机制和关键边界。可共享用例实现，不共享通过结论；不要求穷举参数笛卡尔积。 |
| E. 基础版验收 | 一条命令运行完整冻结范围。能重算报告、独立恢复留样、定位失败和计时口径。必须有 **82/82 批量基线**及全部必需运行项的通过证据，已启用条件项同样需要通过；无未说明的配置冲突、缺测或跳过。另行披露未满足条件项和不适用项，均不计通过。 |
| F. 迁移到正式框架 | 保留版本、入口、适配器、用例、验证器和原始记录；按 TSDataCompressBenchMark 的 M0–M6 补齐正式计划、阶段剖析、外部服务和离线交付。匹配证据可复用，不匹配则定向补验；不自动改变正式阶段或服务矩阵状态。 |

验收报告至少显示：**选版登记数（目标 82/82）**、**批量基线通过数（目标 82/82）**、**各指标和数据用例覆盖**、**必需专项通过/应跑数**、**已启用条件专项通过/应跑数**，以及条件未满足、不适用、失败、阻塞、未运行清单。预先冻结目标分母，不能把运行失败项从中移除。已知超界反例复现可作为负例用例通过，但绝不能使该算法的 strict 质量档通过。

## 6. 本地参考

- [Unique 选版清单](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/SELECTION_MANIFEST.json) · [选版 CSV](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/selected_compression_mine_fix_2.csv) · [当前算法指向与运行基线](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/bench/Unique当前算法指向与运行基线.md) · [构建与发布说明](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/README.md)
- [Rewrite 能力矩阵](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/capabilities/source_rewrite_20261109/02_Rewrite_能力矩阵.md) · [能力修复补充](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/capabilities/source_rewrite_20261109/04_能力修复补充_20261110.md) · [Sprintz 四变体查询验证](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/validation/sprintz-simd-query-20261110.json) · [工程接口与功能报告索引](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/README.md)
- [Unique 构建及功能验收记录](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/VALIDATION.json)
- [2026-11-10 批量实测报告](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/results/forecasting_transpose_simple_20261110_full_rerun/all_selected_algorithms_results.md) · [原生计量驱动](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/results/forecasting_transpose_simple_20261110_full_rerun/harness/README.md)
- [历史先行集功能覆盖建议](/home/fzg/PycharmProjects/Unique_Selected_Compression_Rewrite/docs/bench/Unique_首批算法功能覆盖并集建议.md)
- [TSDataCompressBenchMark 阶段目标](/home/fzg/PycharmProjects/TSDataCompressBenchMark/TSDataCompressBenchMark目标.md)及[完整建设方案](/home/fzg/PycharmProjects/TSDataCompressBenchMark/TimeSeries_Compression_Benchmark_重建设计与实施方案.md)
