# BaseBench 类型保真兼容入口

此入口实现 [Codec 原生输入能力登记与兼容流程](2-BaseTSBenchMark_codec_原生输入能力登记与兼容流程.md) 的运行合同。已验证的范围和未覆盖项见[验收索引](codec-profile-acceptance.md)。它绑定现有 Unique 选版和构建目标，不改 `unique-v1` / `basebench-v1` 冻结主表及专项收据。`Selected_Compression_Rewrite/Source` 用于核对来源，不是运行依赖，也不用于替代实际执行的选版。

## 看能力、判定、运行

```bash
conda run -n basebench python -B -m basebench codec-profiles --selection 19
conda run -n basebench python -B -m basebench check-typed --config configs/typed-sprintz-u16-fixture.json
conda run -n basebench python -B -m basebench run-typed \
  --config configs/typed-sprintz-u16-fixture.json --output /tmp/typed-sprintz-profile
```

- `codec-profiles` 不读数据、不构建；不指定 `--selection` 时列出 82 个 selection，全部 82 个均有可执行 typed 档。`pending-abi-audit` 仅表示未接入新的 typed 路径，不表示算法本身不支持该类型。
- `shape_constraints` 将源列数和原生通道数分列，并列出行数、逻辑值数和原生字节数上限；这些上限须同时满足。Sprintz 另列 `auto`／`generic`／`lowdim` 通道额度，位片档的 `lowdim` 源列上限为 `0`，表示不可用。QABBA、CORAD 的 `model_contract` 区分编码端显式依赖和不需要外部模型的解码端。
- `check-typed` 生成 `PreparedInput` 并检查、物化本次 `NativeInput`；不构建、不调用 C/C++。即使判为 `unsupported`，成功生成判定仍退出 `0`。`run-typed` 复用同一判定：`unsupported` 写 `not_run` 收据，退出 `1`，不解析 `--source-root`、不构建。兼容后才解析源码树，配置可给 `source_root`，或用 `--source-root` 覆盖；输入无法读入或执行所需的源码树无效时退出 `2`，不将其伪报为不兼容。成功实跑退出 `0`。
- 两个入口的 `compatibility_report` 都提供 §14.4 的标签和来源／目标 dtype、布局等字段。`read-success` 与兼容标签并列；`native-compatible` 对应旧字段中的 `direct`，不表示已经实跑。未物化时目标 dtype、布局和转换无损性为 `null`。
- `direct` 是无需改变输入语义的原生数值/T/V 路径；`explicit-adaptation` 记录转换、源与目标摘要及精度；`byte-only` 只保证目标字节恢复，即使有显式适配也不升级为语义支持；`unsupported` 有结构化原因码。判定、原生输入与恢复收据对同一运行使用一致的语义保证；例如丢轴、补全和量化可同时生效，报告会分别注明。`native_input.dtype_conversion` 绑定实际 dtype 转换的输入/输出摘要及参数摘要，可和补全前后摘要、最终 `native_input_sha256` 以及输出 schema 分段核对。
- 配置沿用 `source` 或 `fixture`（见 [读取合同](1-BaseTSBenchMark_多格式类型保真输入设计.md)）。可选 `profile`，原有 `typed_profile` 继续接受。默认 `timestamp_mode: keep`、`missing_policy: preserve`、不转换 dtype。窗口超限使用显式 `max_rows`；不会自动截窗。

| Selection | 可执行输入档 | 边界 |
| --- | --- | --- |
| #1–4 ELF 家族 | 原生单列 f32 / f64 V-only，分别最多 4096 行；另可显式扩宽至 f64 或补全缺失 | 512 值原生块，短尾可用；#4 跨块保留状态；拒绝未补全的缺失 |
| #5 Chimp / #6 ChimpN | 单列 f32 或 f64 V-only，最多 65,536 行 | 512 值原生块，支持短尾；拒绝原生保留的结束字。Chimp 的 `chimp_window` 固定为 1；ChimpN 默认为 128，可指定 1–4096 内的 2 的幂 |
| #7 Gorilla / #8 Gorilla XOR2 | 单列 int64 Unix-ms T + f64 V；允许显式 f16/f32 扩宽 | 非递减轴，可重复；最多 65,535 行；XOR2 此档无 ST，不与带真实 ST 的专项合并 |
| #9 ALP Auto / #10 ALP-RD | 原生单列 f32 或 f64 V-only，以输入实际位宽选择 | 1024 值/向量、102400 值/行组；此档最多 262,144 行；ALN1 内含宽度及样本数 |
| #11 Pcodec NativeAuto | 单列 i8/i16/i32/i64/u8/u16/u32/u64/f32/f64 V-only，最多 262,144 行 | 独立 `pco!` 流包含实际 dtype 与样本数；原生整数不会经过 f64；不含 Rust SourceAuto 或原生 f16 |
| #12 Serf-XOR / #13 Serf-Qt | 单列有限 f64 V-only，最多 8192 行 | 4096 值一块；XOR 保持跨块状态，Qt 各块独立。原生有损，逐值核验绝对误差 ≤0.001，未接入 f32 |
| #14 NeaTS / #15 LeaTS | 单列 f64 位模式 `NTS1` 或数值 i64 `NTI2`，最多 8192 行 | `bpc=32`、f64 系数、AVX2 构建；原生 i64 域 `[2147483648,6442450944]`；f64 分高低位片，不是浮点预测 |
| #16 FPC 1.1 原版 | 单列 f64 V-only、level 20、原版 FILE 入口 | Linux LP64、小端，32768 值/块，允许奇数短尾；此档最多 131,072 行，不是 `FPCMEM1` |
| #17 TSXor | f64 V-only，或 int64 Unix 秒 T + f64 V；1–16 列、最多 4096 行 | W127；当前 Unix-ms 来源进入 T/V 档须显式选择 `timestamp_transform: unix_ms_to_unix_s_exact`，拒绝亚秒余数、零和超界差分 |
| #18–21 Sprintz | 原生 u8/u16；独立的官方风格量化档和 f64 位片档 | 1–128 交错原生通道，每次不超过 65,536 输入字节；位片档每源列占 4 个通道，最多 32 源列；强制 lowdim 时 u8 最多 4 通道、u16 最多 2 通道 |
| #28–30 FSE / Huff0 / ZLIBH | V 或 T/V 的显式小端序列化；仅字节档 | 原生 FEC1 分块（32 KiB），包含模式、长度和 CRC；总输入上限 16 MiB |
| #31 ZFP reversible | 单列 i32/i64/f32/f64 V-only，最多 262,144 行 | 1D 串行可逆；4 值一块，可含短尾；完整原生头和 64 位对齐均计入输出。不把多维、定率、OpenMP 或 CUDA 专项记作该档能力 |
| #31 ZFP expert | `zfp-expert-v-{i32,i64,f32,f64}` | 同样处理一维单列。显式提供 `zfp_expert` 四个整数参数；报告头部读出的实际参数和观测恢复误差。[示例及重复测试命令](Other/03-原版对照样本与复验方法.md#zfp-expert) |
| #32–40 字节 codec（含 LZ4、Zstd） | V 或 T/V 的显式小端序列化 | 每块最多 65,536 字节，总输入上限 16 MiB；不宣称数值/时间/缺失或查询语义 |
| #41 ABBA / #42 fABBA | 单列有限 f64 V-only，最多 4,096 行，绝对值不超过 `1e150` | 有损 ABF1，逐帧拟合已包含在 `encode_ns`，不虚报独立训练时长；报告观测最大误差和 RMSE，不把分段容差当作端到端误差界 |
| #43 QABBA | 同上；显式绑定 QCB1 或指定独立窗口原生训练 | 有损 ABF1/ABF2，解码不需要外部码本。独立记录 fit/save/load 耗时、编码侧码本字节、帧内量化字典及标签 |
| #44–47 CAMEO / AGG / FG / FG-AGG | 单列有限 f64 V-only，1–65,536 行，绝对值不超过 `1e150` | 同一 CAM1 格式的四个独立选版；FG 可请求 OpenMP 评分，收据记录实际团队和任务；不存在原生 T/V 或隐式类型转换 |
| #48–51 VW / PIP / TP / SWAB | 单列有限 f64 V-only，1–65,536 行，绝对值不超过 `1e150` | 完整 COF1 点模型；前三项核验 16 阶 ACF，SWAB 的阈值用于归一化 OLS 拟合/合并 |
| #52 DFT / #53 DCT | 单列有限 f64 V-only，此档 1–65,536 行；DFT 绝对值不超过 `1e20`，DCT 不超过 `1e150` | 分别为 TSF1 的 256 值分块复频前缀和 COF1 的正交 DCT-II 实系数前缀；源域误差仅为观测 |
| #54–59 DWT / WaveletPacket / DWT-hard / DWT-soft / DST-II / Hartley | 单列有限 f64 V-only，1–65,536 行，绝对值不超过 `1e20` | 默认 TSF1；256 值/块，末块按原长度恢复；各模式分别核对前缀、索引或位图及逆变换 |
| #60 PMC-MR / #61 PAA / #62 Swing | 同上 | 默认 TSF1；PMC-MR 与 Swing 的拟合内部使用 binary32，PAA 以实际输入长度做加权聚合，无补零 |
| #63 Greedy PLR / #64 Optimal PLR | 单列有限 f64，1–1024 行；隐式行轴或 PLRXY2 显式 f64 轴 | 隐式 `plr-model-v1` 需外部长度；显式轴仅接纳配置授权的严格递增 UTC 整秒；两档都不保证严格 gamma |
| #65 APCA | 单列有限 f64 V-only，1–8192 行 | 完整 APCARP1 zlib 流，默认标量 w3、nearest/even；逐位恢复，不与配置化或 BLAS 路线混用 |
| #66–72 SplineOP | 单列有限 f64 V-only，1–1024 行 | 七种默认 SPO1 变体；等距隐式索引，原生 z-score 累积必须有限；#72 至多 3 个默认变点 |
| #73–78 Piecewise | 单列有限 f64，1–256 行；隐式索引或 PLX2 显式 f64 轴 | 预算 8、nearest/even；PLX2 只接纳显式授权的 UTC 整秒相对轴；不含扩展窗口与修复版 |
| #79 ACD | 单列 i64 V-only，最多 131,072 行；f64 位模式为显式独立档 | 默认上下文每块最多 512 字，支持短尾；不计 f32 配对、Morton 或扩展上下文 |
| #80 CORAD | 1–64 列有限 f64 V-only，列优先；最多 1,024 个值 | 必须提供绑定列序的 CRD1 模型；完整 tricklet 按模型均值/尺度检查归一化和方差乘积溢出，字面量短尾不参与；tricklet=40、atoms=200、nonzero=4、threshold=0.8 |
| #81 HIRE / #82 多变量 HIRE | 单列 HIR1／2–1024 列行优先 HIM1；有限 f64 V-only，每窗最多 262,144 个值 | 一个原生帧；三档解码；`hire_threads` 1–64，实际团队规模单列；仅回放本轮可信编码输出 |
| #83 Mix-Piece / #84 Sim-Piece | 单列 f64 V-only，每窗最多 8192 行 | 固定 Zstd level 3；使用 f32 模型、有符号量化和隐式整数索引；不承诺逐点误差上界 |
| #83–84 Mix/Sim-Piece | `columns` | `float64`，可设置 `params.mixsim_options.zstd_level`。[示例](../configs/parallel/mix-piece-table-columns-tv.json) |
| #85 Titchy | 单列原生 u64 V-only；f64 仅可显式位重解释 | TCHY v2 字典、索引和 split；不提供浮点数值语义 |
| #86 Kangaroo | 单列 f64 V-only | 完整 KANG；Fast、32 字历史和可逆擦除；逐位恢复 |
| #87 PBEPLA-RR | 单列有限 f64 V-only | PBEP 三层及完整头；逐层验证存储误差界 |
| #88 ACTSD | 2–1024 列 f32 V-only 或 f32 + Unix-ms int64 T/V | ACTS 按相邻列配对，最多 65,536 个逻辑值；需要 schema 恢复完整表 |

### 显式配置要点

- `timestamp_mode: drop` 才丢时间轴，收据保留源轴摘要，`B_in` 不含被丢弃的轴。`time_axis.op: add_external` 沿用文件 SHA-256、源身份和行对齐检查；`add_synthetic` 必须显式指定开始值和步长。没有自动行号轴。
- `missing_policy` 可配置 `reject`，或在档案登记后选 `raw`，或写 `{"mode":"impute","method":"linear"}`。补全不是原始观测值恢复；整型插值遇非整数默认拒绝，只有显式舍入规则才允许改值。
- `dtype_transform: float32_to_float64` / `float16_to_float64` 在进原生前验证反向位级恢复；不默认做整数转浮点或窄化。`dtype_transform: auto` **是显式授权**：原生 dtype 优先；否则只在该档登记的候选内按「官方来源 → 同名参考 → BaseBench 复用 → BaseBench 通用」优先，同级多解拒绝。未审核的候选不运行。
- ELF 家族 `elf-v-f32` 直接使用冻结 C11 `selfstar.h` 的 `SF_F32`，不转 f64。`configs/typed-elf32-fixture.json` 演示 #4 的 513 行跨块输入。原生块需位长、模式与行数，故 f32 用 `BBE2` 包封，计入 `B_out`；f64 仍用原有 `BBE1`。f32 默认及授权 `auto` 均选原生 f32，只有显式指定 f64 扩宽才改变位宽。上游 Java `compressor32` 是能力来源证据，不在测量链中运行。Pcodec 的上游 SourceAuto 虽有 f16，但不等于当前 C11 NativeAuto 的直接支持；不将其混进该档。
- ALP 通过 `alp-v-f32` / `alp-v-f64` 调同一个冻结 ABI 的不同宽度，不默认把 f32 扩宽。`alp_backend` 缺省沿用 `scalar-unfused`，可显式选 `falp-scalar`、`falp-auto` 等；硬件后端只登记于原生 f64。指定后端不可用时报告 `blocked`，不回退成其他后端。收据同时报告实际后端和向量计数，避免把 RD/RAW 向量冒充 FALP；独立恢复用 scalar。来源为 `Source/ALP/upstream` 的 `31ca0ed…`，实际宽度、模式和后端以固定目标 `alp_native` 的 C ABI 为准。
- `gorilla-xor2-tv-no-st` 只接纳原生 T/V，无独立的 start timestamp 输入。冻结 `x2_sample.start_timestamp=0` 表示 ST 不存在，不是人为构造观测时间；在 ≥128 行时原生格式仍含位置 127 的 ST 状态转换标记，解析后逐样本检验 ST 都为 0。该原生字节计入 `B_out`，`B_in` 只计真实传入的 T/V 字段。拒绝声明有真实 ST 的帧。来源核对 `Source/prometheus/upstream/tsdb/chunkenc/xor2.go`。
- `fpc-original-file-f64` 保留原版 FPC 的 GNU memory stream 适配，原生耗时含 `FILE` 读写、flush 和原版表分配；不当作指针内存 API 档。每个重复在独立进程；恢复先检查原生块长度并独立重建预测结果，再验证新鲜原版解码。奇数末块的无效半字节可变化，其余帧字节必须一致；输出大小和样本保留原样。核对 `Source/fpc-burtscher/upstream/fpc.c` 和冻结 `fpc-original.c`，除首行邮件标题的构建注释和换行形式外一致。
- Serf 的 `direct` 表示输入不经适配，不表示算法无损。`BSF1` 记录选版和总行数，计入 `B_out`；实际块边界从原生位流推断，并同原生解码结果逐位对照。`codec_quality` 单报最大绝对误差、RMSE 和源值是否位级原样恢复。
- NeaTS/LeaTS 的 `neats_backend` 可选 `scalar`（默认）或 `simd`，收据记录实际 lanes 和原生调用数；解码计时含原生索引加载，独立恢复用 scalar。冻结构建即便选择 scalar 也需要 AVX2，不可用时报告 `blocked`。
- NeaTS #14 的 `neats-v-i64-upstream-shift` 源自 `Source/NeaTS/upstream` 的 `main_simd.cpp` 和 `include/algorithms.hpp`：`dtype_transform: neats_keep_min_offset_i64` 显式指定；`dtype_transform: auto` 仅在实际超出直接输入域时选择。使用精确整数运算，平移后超域则拒绝，逆平移参数和原始值摘要写进 schema 并由独立进程校验。原生 `NTI2` 只恢复平移后的值，要计算可恢复源值的总压缩率用 `with_schema_cr`。不把这项 NeaTS 适配自动用于 LeaTS #15。
- Sprintz `sprintz-benchmark-float-to-u16` / `...-u8` 是从 `Source/sprintz-author/upstream` 的 `a056cdb…`、`cpp/Compress/sprintz.h` 与 `python/datasets/compress_bench.py::_quantize` 核对的**修正适配**：每列减最小值、用 binary32 归一化与截断、保存反量化参数及误差。不修改源值缓冲区，不复刻历史脚本可选的外部 delta/zigzag，不宣称 Sprintz 原生支持浮点。量化档拒绝 `missing_policy: raw`；如需量化含缺失的输入，先显式补全。`sprintz-f64-bitpattern-4xu16` 是独立的 BaseBench 位模式档，不作为自动候选。
- 显式 V-only 字节 profile 名可选择 `little-endian-c`（同质行优先）；异质 V 输入选 `little-endian-columns`；有时间轴选 `little-endian-tv-row`（时间在每行首字段）或 `little-endian-tv-separated`（轴、各值列分离），或先显式 `drop`。LZ4 核对 `Source/lzbench/upstream/lz/lz4/lib/lz4.h` 的字节 ABI；Gorilla 核对 `Source/prometheus/upstream/tsdb/chunkenc/xor.go` 的 T/V 入口；ELF 以冻结 C11 的批量入口和拒绝合同为准，不继承 `Source/SElfStar/upstream` Java 路径的 NaN 改写行为。

### QABBA 的模型配置

`qabba_model_manifest` 指向历史 `basebench-qabba-model-v1` 收据，并核对同目录 `model.qcb1` 的 SHA-256。也可用 `qabba_training` 选择独立的 `source` 或 `fixture` 窗口，例如：

```json
{
  "input_mode": "typed",
  "selection": 43,
  "fixture": {"manifest": "datasets/codec-input-fixtures-v2/manifest.json", "dataset": "float64-1var-clean-05mb.npy"},
  "max_rows": 513,
  "qabba_training": {
    "fixture": {"manifest": "datasets/codec-input-fixtures-v2/manifest.json", "dataset": "float64-1var-clean-05mb.npy"},
    "skip_rows": 513, "max_rows": 511,
    "method": "sampled-lloyd", "symbols": 8, "seed": 42, "sample_rate": 0.5
  }
}
```

两种方式不可同时配置。无模型的基线矩阵将合格 QABBA 输入标为 `model-required`，不会隐式拿推理窗口训练。对能识别为同源的输入拒绝窗口重叠，也拒绝训练与推理窗口值摘要完全相同；不宣称跨文件内容去重。运行时训练和 QCB1 加载单列 `performance.model_preparation`，不混入推理编解码计时。帧内量化字典计入 `B_out`，编码侧 QCB1 按实际大小另列、不重复计入解码流。新训练的 QCB1 默认仅留内存；此入口不宣称与上游 sklearn 训练实现等价。

### CAMEO 的原生档和线程档

`configs/typed-cameo-fg-agg-fixture.json` 可直接交给 `check-typed` 或 `run-typed`。默认 `cameo_threads: 1`；只有 FG/FG-AGG 能请求 2–64，非 FG 只允许 1。固定 `lags=16`、`hops=8`、阈值 `0.01`，AGG 按四点组均值校验 ACF，其他选版按原序列校验。来源为对应 `Source/cameo/upstream` 的输入和位置轴流程，实际能力以冻结 C11 `cameo-native` 的 ABI 为准，不把上游加载器的时间列、预处理或索引当作 CAM1 原生输入。

- `rounds[].execution` 区分 `requested_threads`、`max_team_threads`、实际评分 worker 和任务；请求多个线程并不等于并行评分。`output_path` 单报插值、raw 或原生审计后 raw 回退；即便回退前有并行评分，也不是并行压缩成功或并行解码。
- 完整 CAM1 的头、delta 索引和保留点/原始值全部计入 `B_out`，外部 schema 另计。新进程独立解析帧，用原生解码比对实际计时输出，同时复核源 knot 位型、独立线性插值和 raw 位级恢复。
- `codec_quality` 对可定义的 16 阶 Pearson ACF 检查平均绝对误差不超过 `0.01`（浮点比较容差 `1e-10`）。太短、零方差及 AGG 不整除的窗口标记为未定义，不计为零；最大绝对误差和 RMSE 仅供观察，不表示逐点误差受 `0.01` 约束。时间轴仅可显式 `drop`，不接受缺失单元，未登记补全或 dtype 适配。

### COF1 点模型和 DFT / DCT

- **VW/PIP/TP**：使用 `cof-vw-v-f64`、`cof-pip-v-f64` 或 `cof-tp-v-f64`，检验可定义时的 16 阶 Pearson ACF MAE ≤ `0.01`（比较容差 `1e-10`）；太短或零方差不记为零。完整 32 字节 COF1 头、delta 索引与保留点/原始值均进入 `B_out`。独立进程只用帧恢复，与计时解码结果逐位对照；点帧另外核对源 knot 位型和插值，raw 帧要求逐位原样恢复。
- **SWAB**：示例 `configs/typed-cof-swab-fixture.json`。`0.5` 是归一化空间 OLS 拟合与合并的 root-SSE 阈值，不是解码后的插值误差界，也不是 ACF 阈值。`codec_quality` 分别记录参数和最终插值的观测误差。
- **DFT**：`tsf1-dft-v-f64` 登记默认 TSF1，而不是可调 TSF2。每块最多 256 值，末块内部补零不计 `B_in`，复频前缀及算法编号/样本数计 `B_out`。独立三角参考核验全部保留频点与解码样本；上游的按幅值选择频点不冒充冻结原生档。
- **DCT**：`cof1-dct-v-f64` 固定丢弃比例 `0.9`，保留源实现 `int(n × 0.9) = 0` 时为空前缀的约定。COF1 头及实系数计 `B_out`。独立正交变换参考在 ≤513 行时全量验证；更长的非空前缀固定抽查至多 16 个系数和 16 个样本位置，收据显式标为 `sampled`。所有长度仍完整比对独立原生解码和计时解码的摘要，并在源域记录全量最大绝对误差与 RMSE。
- 这六个档都不接受隐式丢时间轴、隐式缺失处理或 dtype 转换；显式 `timestamp_mode: drop` 才可将带轴文件运行成 V-only。

### TSF1 小波、频域与分段模型（#54–62）

这些档以冻结 `timeseries-native/ts_c_core` 的 `double*` 入口为准，独立于上游库的输入习惯和冻结主表计时。PAA 及变换档以最大 256 值为内部块；PAA 不补零，其他变换仅在内核补零，不把补零计入 `B_in`。PMC-MR 与 Swing 使用整窗分段，不套用 256 值块。带轴输入仅在显式 `timestamp_mode: drop` 时进入此档，不默认插值或扩宽 dtype。

- 小波档区分 Haar 前缀、WaveletPacket 按幅值 top-k、硬阈值和软阈值。前向计算用独立参考核验；WaveletPacket 排序和阈值临界值用与独立基底交叉验证过的原生系数判断。DST-II 核对低频前缀，Hartley 核对环形对称低频，PAA 用整数网格核对加权积分。`configs/typed-tsf1-soft-fixture.json` 展示带短尾的软阈值运行。
- 详情阈值和模型参数按窗口取 `max(1e-300, 0.01 × (max−min))`。PMC-MR 核对 binary32 分段和中点位型，Swing 核对舍入域斜率区间；遇到临界并列时，收据将 Swing 区间参考标为不确定，但仍完整核对从真实帧恢复的结果。两者分开报告 binary32 拟合阈值、舍入输入误差和原始 f64 输入误差，不把拟合阈值当作原始域误差界。
- 完整 TSF1 的算法号、规范化样本数、系数及必要的索引/位图，或段长及模型，均列入 `byte_ledger.native_frame_components` 并计入 `B_out`；命名 schema 单列。所有模式用新进程仅凭帧恢复，并对照实际计时解码输出。此处登记默认 TSF1，不把既有 TSF2 配置化专项或独立变换原语视为 typed 档的性能数据。

### PLR 与 APCA（#63–65）

- **PLR 隐式轴**：`plr-model-v1-v-f64` 计入 8 字节样本数及每段 24 字节。少一个完整末段可能仍能通过原生解码，因此实际 JSON schema 的 `coded_bytes` 和 `coded_sha256` 是独立恢复的必需信息。`B_out` 计入 schema；`native_cr` 和 `decodable_stream_cr` 留空，载荷比只作诊断。
- **PLR 显式轴**：`configs/typed-plrxy2-fixture.json` 用 `unix_ms_to_float64_unix_s_exact` 显式转换；拒绝亚秒余数、重复、倒序和 `|x| > 1e12`。原生 `B_in` 为每行两个 f64；PLRXY2 头、每段模型和完整轴计入 `native_frame_bytes`。schema 另记录算法选版、UTC 单位和轴摘要，计入 `B_out`；独立恢复后精确逆回 Unix-ms 核对。夹具轴仍标为合成，不视为真实观测时间。
- 两个 PLR 档分别测量冻结 C 的拟合、封包和解码；观测最大绝对误差、RMSE、超 gamma 个数不等于严格误差保证。没有把 `basebench-v1` 的 PLRIM1 修复版纳入这两条 `unique-v1` 证据。
- **APCA**：`configs/typed-apcarp1-fixture.json` 用 `apcarp1-scalar-v-f64`。计时实际输出、独立进程原生解码和标量残差/修正回放均逐位核对源值。完整 zlib 流包含头及尾部，计入 `native_frame_bytes`；内层未压缩分项只用于诊断，不重复加到 `B_out`。`B_out` 为完整流加实际 JSON schema。
- 三个选版均拒绝未授权的轴转换、不匹配 dtype 与缺失值；带时间轴的输入若要跑 V-only，须明确 `timestamp_mode: drop`。本组 `output_cr = B_in / B_out`；PLRXY2 与 APCARP1 另报不带解释 schema 的原生帧 CR。

### SplineOP 与 Piecewise（#66–78）

- **SplineOP**：七个档分别绑定 penalized、pruning v1/v2、iterated 及其 v1/v2、constrained。`configs/typed-spo1-constrained-fixture.json` 演示 #72。数据保持 f64 输入；z-score 在原生编码计时内执行，非有限或会让原生累积溢出的窗口在兼容阶段拒绝。迭代档的两阶段拟合均计入原生编码。SPO1 由 16 字节帧头、16 字节归一化参数和每段 26 字节构成，不接受被静默当作等距索引处理的真实时间轴。
- **Piecewise**：六种独立选版的隐式档使用 `x=(i+1)/n`；显式档用 `configs/typed-plx2-dp-fixture.json` 所示转换 `unix_ms_to_float64_relative_s_exact`，拒绝亚秒、重复、倒序或跨度大于 `1e12` 秒。PLX2 的 9 字节封装、6 字节内层头、段头和系数及每行 8 字节相对轴均计入原生帧；外部 schema 保存首个 Unix 秒用于逆变换，恢复后与源 Unix-ms 摘要核对。不将 `piecewise-stable-v2`、额外拟合选项或扩展承载上限混入冻结证据。
- 两组都在新进程比较原生解码与从帧独立计算的模型值，并记录源域最大绝对误差及 RMSE；这不是独立拟合最优性或逐点误差保证。`native_cr` 只使用完整原生帧，`B_out` 和 `output_cr` 另计实际 UTF-8 schema。仅有原生 PLX2 帧可以恢复相对轴，不能恢复绝对时间单位及起点。

### ACD 与 CORAD（#79–80）

- **ACD**：`configs/typed-acd-i64-fixture.json` 测原生 `acd-i64`；`configs/typed-acd-frozen-f64.json` 单独指定 `acd-f64-i64-bits` 和 `dtype_transform: float64_bitpattern_int64`。后者复刻已核对的上游 ACD benchmark 中 `decimal.AppendFloatToInt64` / `AppendInt64ToFloat`，按优先级 1 登记，只重解释位模式，不做数值转换。默认不转换；显式设置 `dtype_transform: auto` 时，f64 可选中位模式档，i64 仍走 direct。512 字块的段目录、段头、载荷均计入原生流。独立进程从语法推导块界，不读取计时产生的块长度；如果恰好删去整个尾块，原生前缀仍合法，需要 schema 的长度和摘要发现截断。
- **CORAD**：`configs/typed-corad-frozen-model.json` 指定 `corad_model_manifest`；由 manifest 绑定同目录的 `model.crdm`、摘要、训练窗口及列顺序。同源摘要的训练/推理行区间不得重叠；摘要不同不等于证实内容不重叠。行优先数据在原生计时外无损重排为列优先，模型加载另计。CRD1 一帧包含完整字典、均值/尺度、稀疏/引用记录和字面量短尾；解码不需要训练模型文件，编码侧 CRDM 不重复计入输出。报告逐列观测误差和 RMSE，短尾单独核验逐位恢复，不宣称统一误差上界。
- `train-corad` 的新收据在未指定 `skip_rows` 时也写入明确的训练起点 `0`。预检对完整 tricklet 复核冻结 C11 归一化和 Pearson 方差乘积的有限性，其中超域输入报告 `corad-domain`，不构建或改写原生库。检查不缩放源值，也不替代真实的稀疏推理。
- 两者默认都不丢轴、不补缺失。`native_cr` 仅按完整原生流计算，`B_out` 另计实际 UTF-8 schema。四个冻结窗口复跑是 typed 专项验证，不改 `basebench-v1` 主表。

### HIRE 与 Mix/Sim（#81–84）

- **HIRE**：`configs/typed-hire-hir1-frozen.json` 和 `configs/typed-hire-him1-frozen.json` 分别绑定单列 HIR1、联合行优先 HIM1；HIM1 不是逐列 HIR1 拼接。冻结原生路径使用 `epsilon=0.005`、请求块大小 4096、起始层 0。短窗实际块大小由原生帧核验。同一帧按 `0.005 / 0.02 / 0.1` 分别计解码时长、吞吐和逐列误差；通用 `decode_ns` 只取 `0.005`。在 2048 个值以内额外核验二进制半精度模型与各层重建，熵展开仍调用原生 TurboRC。
- **HIRE 线程与恢复边界**：`configs/typed-hire-him1-workers.json` 使用内部 libsais BWT/unBWT 两线程。实际团队大小、是否进入并行区和 worker 掩码均取原生遥测；请求线程数不是实到人数，也不意味着外部并行调用安全。冻结 TurboRC 需要 x86 CPU 特性门槛，只回放本次编码器产出的受信帧；截断／破坏头校验在进入原生解码前执行。CRC 或外部 schema 不能单独把任意文件变成可信输入。`configs/typed-hire-him1-timestamp-fixture.json` 演示显式丢轴，默认不丢轴。
- **Mix/Sim**：`configs/typed-mix-piece-frozen.json` 与 `configs/typed-sim-piece-frozen.json` 各自登记。默认 epsilon 为窗口值域的 1%，常量窗按 `0.01*max(abs(value),1)`；输入仍是 f64，模型序列化使用 f32，不是输入降型。兼容检查拒绝超出 f32 / 有符号量化域的窗口。独立恢复从原生 Zstd 帧和模型语法推导变体与样本量；比较两种 epsilon 下的超限数，不能把零超限的测试误读成普适误差保证。其他显式 epsilon / Zstd level 是单独专项，不属于这两个默认档。
- 四项都在 `B_out` 计入完整原生帧及实际 schema；独立恢复和预处理不混入原生计时。运行示例时可显式传 `--source-root` 指向已冻结源树。

### Titchy、Kangaroo、PBEPLA-RR 和 ACTSD（#85–88）

- **Titchy**：`configs/typed-titchy-u64-fixture.json` 直接读取 u64，4001 行跨 split。`configs/typed-titchy-frozen.json` 显式使用 `float64_bitpattern_uint64`，编码器只看到 u64 字；禁止用 `auto` 将 f64 当作 u64。
- **Kangaroo / PBEPLA-RR**：`configs/typed-kangaroo-frozen.json` 与 `configs/typed-pbepla-frozen.json` 绑定默认批量档。PBEP 在同一原生帧上分别计量三层解码，以第 3 层为常规解码吞吐；原生重建与独立模型回放核对，并按帧内的有效误差界逐层检验。PBEP 不承诺原始 f64 逐位恢复。
- **ACTSD**：`configs/typed-actsd-v-fixture.json` 与 `configs/typed-actsd-tv-fixture.json` 分别演示直接 f32 V-only 与带合成 Unix-ms 轴的直接 f32 T/V。原生 T/V 支持重复和倒序，不排序。默认不添加、删除或转换轴。历史可比配置 `configs/typed-actsd-frozen.json` 已读取 f64，因此用显式有损 `float64_to_float32_actsd`；逐列记录变化数、最大绝对误差和 RMSE。不应以该转换替代直接从文本读取 f32 的源示例。
- **ACTSD 恢复与计量**：独立进程按外部 schema 的列顺序和 pair 映射解析 ACTS 帧，核对末对 `+0` 补位、重复轴及整表摘要。`B_in`、编码/解码带宽按唯一逻辑表字节计；`codec_pair_input_bytes` 另列实际 pair 输入，分解补位及重复轴。没有完整表的裸原生 `native_cr`。四项 `B_out` 都包含完整原生帧和实际 schema，而不是只数负载。八个冻结窗口的原生帧与各自历史收据逐字节一致，仅为 typed 专项证据。

## 账本与复查

- `B_in` 是实际送入原生 codec 的有效值、T/V 或序列化字节；`native_payload_bytes` 含原生帧头。`B_out` 另计独立恢复原生缓冲区必需的 wrapper 及块目录（例如 BBK1、BBE1、BBC1、BBX1，不冒充算法原生格式）。`B_out_with_schema` 再计命名表、输入类型、布局及逆转换参数的实际 UTF-8 schema 字节。对 #63–88，`schema.included_in_B_out: true` 明确标注 `B_out` 已计入 schema，不重复累加。压缩率分别按适用分母给出；需要 wrapper 的档返回 `native_cr: null`，裸载荷比只作诊断；仅字节档的恢复不代表缺失语义恢复。ZFP 原生头不含校验和；不能以结构检查替代 schema 的帧摘要校验。
- #28–30、#32–40 的 `byte_layout` 随输出 schema 保存：标注小端字节序、时间字段（若有）、实际列序、dtype、字段宽度、字节偏移、步长、总长度及各列**预处理后**的 SHA-256；交错和分离布局分别核对。独立回放在进入原生解码前检查布局几何，解码后从恢复的字节逐字段验摘要。旧 schema 没有该元数据时仍按整段摘要校验。计算字段摘要计入 `preprocess`，不计入原生编解码时间；`B_out` 保持完整帧及必需目录的口径，新增 JSON 字节只进入 `B_out_with_schema`。字段摘要不认证来源，也不意味着缺失语义或原始掩码可恢复。
- dtype 转换的 schema 单独绑定转换前（补全之后）和转换后的**值缓冲区**摘要，不把时间轴混入这两个摘要。独立回放对浮点扩宽、位重解释与 NeaTS 平移核对逆变换；只有逆回的摘要也等于补全前的源值摘要时，才报告 `restored_source_values_sha256`。Sprintz 量化只核对整数码和近似 f64，ACTSD 窄化只核对 f32 目标字，不宣称恢复原始 f64。用于验证的 schema 随原档位字节账本计量，收据中的来源证据不属于 codec 原生帧。
- `imputation.positions` 按逻辑值列序记录受补全的列。编码为 `window-row-lsb0-base64`：相对 `scope[0]` 的第 `r` 行位于第 `r//8` 字节的第 `r%8` 位。只保留受影响列的位图及摘要，不保留原值。独立回放校验位图尾部填位、数量和摘要；这是 schema 中的操作记录，不是原生流恢复出的缺失掩码。
- `timestamp_operation` 记录添加、删除或精确单位转换的源身份、绝对行窗口、源总行数和行索引对齐，以及原有／预处理后 Unix-ms／实际传入原生轴三段摘要。回放验证原生轴（字节档核对布局中的时间字段），合成轴还按窗口和起点／步长重新推导。删除轴只校验记录，不宣称恢复该轴；外部轴回放不重新访问文件，源文件绑定在读入时核验。两项扩展的实际 schema 字节沿用各档位原有分账，不改变原生帧。
- `performance.native_codec` 只含 C/C++ 的编解码计时；`preprocess` 单列兼容检查和适配；`end_to_end` 含读取、转换、重复编解码、子进程和恢复检查，不含编译或报告写入。端到端吞吐分子是源窗口 typed 字节，不是完整文件大小。
- 原生输入通过内存传递，独立进程仅用测量输出恢复原生缓冲区；同时检查去掉最后一字节、空帧及破坏头部。对于多块 Zstd，删去完整帧需要由 schema 的流长度与 SHA-256 发现，不能要求原生拼接格式识别。默认只写 JSON 收据，`retain_frame: true` 才保存样本和配套 schema。

全量文件/行额外用 `scan-typed-fixtures` 核对；兼容矩阵是每个逻辑数据的前 1024 行（按需调 `--max-rows`），不冒充整文件兼容或测量：

```bash
M=datasets/codec-input-fixtures-v2
conda run -n basebench python -B -m basebench matrix-typed-fixtures \
  --values-manifest "$M/manifest.json" --timestamp-manifest "$M-with-timestamp/manifest.json" \
  --output /tmp/basebench-profile-matrix.json
```

基线矩阵保留轴及缺失、不默认转换，给字节档显式指定同质 V/T/V 行优先布局。因此基线不产生 `explicit-adaptation`，该分支由指定配置和端到端测试覆盖。CORAD 在没有模型的基线兼容矩阵上不运行；通过 dtype 和窗口等前置检查后报告 `model-required`。#73–78 的默认档上限是 256 行，需加 `--max-rows 256` 才能在矩阵看到其直接兼容组合。判定数按「窗口 × 基线 profile」计：当前登记 82 个选版、139 个 profile，其中 118 个进入默认基线；264 × 118 = 31,152 条判定。其他显式档通过指定配置验证，不能把矩阵判定数当作选版覆盖率或跑分覆盖率。[审计摘要](../results/codec-profile-audit-v2.json)索引了全部 82 个选版的分批证据；仍不等同于设计 §14 的每个边界用例均已逐档验收。

按登记逐档复查最短输入和拒绝路径，可运行：

```bash
BASEBENCH_NATIVE_TESTS=1 PYTHONPATH=tests conda run -n basebench \
  python -B -m unittest test_typed_profile_boundaries -v
```

该测试对当前 133 个档逐一调用冻结原生编码器验证最短窗口，核对独立恢复、字节账本和带宽分母。当前统一回归覆盖 55 个档的 61 个原生块或历史转换边界（界前／界上／界后共 183 个窗口），以及 55 个档的有限特殊位型或边界；另有 `test_typed_elf32` 的 20 个边界窗口与一个真实夹具窗口，`test_typed_widening_matrix` 的 28 个扩宽组合，以及 `test_typed_operation_evidence` 的补全与时间轴回放证据。越界窗口、缺失元数据及错误回放 schema 逐档检查；12 个有轴档另查顺序、重复、倒序和亚秒精度。测试按目标复用临时构建，退出后删除。模型和自适应单帧档的其他专用测试仍见分批审计。

`run-typed` 在独立恢复进入原生代码前，验证 schema 对帧长、帧摘要、登记档、输入形状、dtype、布局、时间单位和转换参数的绑定。`rejects_*` 表示整条恢复路径拒绝，不等于变造负载一定进入或被 C/C++ 解码器拒绝；`malformed_check_scope` 记录这一边界。CORAD 另外校验内嵌字典摘要；新版 schema 还用 `model_named_columns_sha256` 将已核对的训练列顺序绑定到内嵌模型，拒绝仅改名或重排的 schema（旧 schema 仍支持，但不提供列序摘要校验）。QABBA 校验原生帧模式，TSXor 校验回算的时间轴摘要。schema 摘要不认证来源，也不拓宽 HIRE 的可信帧回放范围。


## 并行执行配置

```bash
python -m basebench codec-profiles --selection 40
python -m basebench check-typed --config configs/parallel/zstd-encode-workers.json
python -m basebench run-typed --config configs/parallel/zstd-encode-workers.json \
  --source-root Build_Rewrite_Source/Unique_Selected_Compression_Rewrite --output results/zstd-parallel
```

每个输入档的 `public_parameters.execution.stages.operations` 列出可调节的操作。`native_workers=0` 请求串行。Zstandard 的正数是后台编码线程数，另为调用线程保留一个核；ZFP、CAMEO FG 和 HIRE 使用包含调用线程的团队配置。XZ 的编码器和解码器可以分别设置线程；`native_workers: 0` 对应各自一个 liblzma 工作线程。单变量、多变量和资源设置独立；输入经过兼容性检查后才调用选定后端。

| 选版 | 可选择的原生操作 |
|---|---|
| #31 ZFP reversible、expert | `encode.native_workers`；解码串行 |
| #39 XZ | `encode.native_workers`、`decode.native_workers`；使用 `params.xz_options` 选择块大小与过滤器 |
| #40 Zstandard | 非字典 `encode.native_workers` 与 `execution.job_size_bytes`；解码串行 |
| #46–47 CAMEO FG | `encode.native_workers` 控制候选评分；原始值回退路径不进行候选评分 |
| #81–82 HIRE | 分别设置 `encode.native_workers` 和 `decode.native_workers`；短输入可能只使用一个线程 |
| #9–10 ALP | `decode.native_simd`；可选值按 dtype 登记，FALP 后端只处理实际使用 decimal ALP 的向量 |
| #14–15 NeaTS/LeaTS | `decode.native_simd`，`scalar` 或 `simd`；后者使用 AVX2 |
| #18–21 Sprintz | `query.native_simd`，`auto`、`scalar` 或 `simd`；显式 SIMD 查询需要 `params.sprintz_path: "generic"` |

### 独立请求与布局转换

[Zstandard 示例](../configs/parallel/zstd-independent-jobs-avx2.json)并发处理两段带时间戳的数据。将 `external_workers` 从 2 改为 1，可在相同的核数上限和窗口下比较框架串行与并发。`execution.layout_simd` 可取 `auto`、`scalar`、`avx2`。当 `value_column` 从行式数据提取 1、2、4 或 8 字节字段时，可使用 C 标量或 AVX2 实现，适用于接受该列的选版。例如 [ELF 配置](../configs/parallel/elf-independent-columns-avx2.json)从同一窗口并发提取并压缩第一列和第四列。字节压缩的按列序列化和 CORAD 列提取也提供此选项。单列连续缓冲无需提取，显式请求 `avx2` 时要求存在适用的布局操作。布局记录包含实际后端、向量元素数、标量尾部和耗时。

### 同一张表的逐列与联合交付

`execution.table_delivery` 要求 `cpu_budget` 和一个顶层行窗口，当前接受无缺失值的原始输入。`columns` 用 `external_workers` 控制同时运行的列数，并可用 `layout_simd` 比较标量与 AVX2 列提取。`joint` 调用一个外部实例并保留各列的联合表示。CORAD 和 ACTSD 需要将行式输入转换为列式输入；可用 `layout_simd` 对照标量和 AVX2，布局转换在整表编码时间内单独计量。可独立配置算法支持的原生线程。

| 选版 | 组织方式 | 可用输入与设置 |
|---|---|---|
| #1–4 ELF 家族 | `columns` | ELF 块模式支持 `float32` 与 `float64`；`params.block_values` 控制列内块长。#4 每列在相邻块间保留模型。[示例](../configs/parallel/elf-table-columns.json) |
| #5–6 Chimp/ChimpN | `columns` | 批量 `float32`、`float64`；每列保留原有 512 值独立块及末尾不足一块的值，支持 `params.chimp_window`。[Chimp](../configs/parallel/chimp-table-columns-tv.json) · [ChimpN](../configs/parallel/chimpn-table-columns-tv.json) |
| #7–8 Gorilla / XOR2 | `columns` | 批量 `float64` 与原始 Unix 毫秒时间轴；每个列帧同时编码时间轴和值，全部帧计入交付大小。XOR2 使用无 ST 模式。[Gorilla](../configs/parallel/gorilla-table-tv.json) · [XOR2](../configs/parallel/xor2-table-tv.json) |
| #9–10 ALP/ALP-RD | `columns` | `float32`、`float64`；用 `execution.stages.decode.native_simd` 选择当前输入档支持的后端；`falp_avx2_vectors` 记录实际使用 AVX2 FALP 的向量数。[ALP](../configs/parallel/alp-table-columns-tv.json) · [ALP-RD](../configs/parallel/alp-rd-table-columns-tv.json) |
| #11 Pcodec | `columns` | C11 `pcodec-native-*` 输入档。各列保留原始类型；可用 NativeAuto 或 `params.pcodec_route` 的 Dict、Conv1、wrapped/page。Rust 参考输入档独立执行。[binary16 示例](../configs/parallel/pcodec-table-columns-tv.json) |
| #14–15 NeaTS / LeaTS | `columns` | 支持 `float64` 位模式和原生域内的 `int64`；在 `execution.stages.decode.native_simd` 中选择 `scalar` 或 `avx2`。两种解码设置均使用 AVX2 构建，报告实际解码后端、向量通道数和原生调用次数。[NeaTS](../configs/parallel/neats-table-tv.json) · [LeaTS](../configs/parallel/leats-table-tv.json) |
| #16 FPC | `columns` | `float64`，使用原版 FILE 格式和 `params.fpc_level`。逐位验证恢复；比较奇数行帧时只忽略原版未使用的末尾半字节。[示例](../configs/parallel/fpc-table-tv.json) |
| #17 TSXor | `columns`、`joint` | `tsx-v-f64` 批量模式。支持原生多列输入，或由框架并发压缩各列；共享 Unix 毫秒轴单独保存。原生 Unix 秒时间戳模式及在线模式使用独立请求。[示例](../configs/parallel/tsx-table-joint-tv.json) |
| #18–21 Sprintz | `columns`、`joint` | 原生 `uint8` 或 `uint16`，保存 SFB1 帧。设 `execution.stages.query.native_simd` 为 `scalar` 或 `avx2` 可在压缩帧上计算各列的计数、总和和最大值；AVX2 查询要求 `params.sprintz_path: "generic"`，查询耗时单独列示。[Delta](../configs/parallel/sprintz-delta-table-tv.json) · [FIRE](../configs/parallel/sprintz-fire-table-tv.json) · [Delta+Huff0](../configs/parallel/sprintz-delta-huff-table-tv.json) · [FIRE+Huff0](../configs/parallel/sprintz-fire-huff-table-tv.json) |
| #28–30 FSE、Huff0、ZLIBH | `columns`、`joint` | 行式值字节进入原生 FEC1 流，时间轴单独保存；#28–29 可设置 `params.entropy_options`。[FSE](../configs/parallel/fse-table-joint-tv.json) · [Huff0](../configs/parallel/huff0-table-joint-tv.json) · [ZLIBH](../configs/parallel/zlibh-table-joint-tv.json) |
| #31 ZFP | `columns` | reversible 和 expert 一维数据档；原生编码可请求 OpenMP，并报告实际获得压缩任务的线程数；解码保持串行。expert 单独记录每列的最大绝对误差与 RMSE。[示例](../configs/parallel/zfp-table-columns.json) |
| #32–38 通用字节压缩 | `columns`、`joint` | Brotli、Bzip2、DEFLATE、LZ4、LZSSE2、LZSSE8 和 Snappy 使用独立的最多 65,536 字节的块。适用的 `params.byte_options` 保持生效；字典或跨块续写使用各自专项配置。[LZ4 HC 示例](../configs/parallel/lz4-table-columns-tv.json) |
| #39 XZ | `columns`、`joint` | 每列或整表行式字节序列使用一个 XZ 流；使用 `params.xz_options` 配置块大小及过滤器，编码和解码可分别设置原生线程。[示例](../configs/parallel/xz-table-joint-tv.json) |
| #40 Zstandard | `columns`、`joint` | 非字典单帧格式，逐列或按整表行式字节序列编码。可配置编码后台 worker、级别、策略和作业大小；解码保持串行。[逐列](../configs/parallel/zstd-table-columns-tv.json) · [联合](../configs/parallel/zstd-table-joint-tv.json) |
| #41–43 ABBA 家族 | `columns` | `float64`，无缺失值。#43 指定预训练 QCB1 模型；每个列帧存储恢复所需的中心。[示例](../configs/parallel/qabba-table-columns-tv.json) |
| #44–47 CAMEO | `columns` | `float64`。#46–47 的原生编码可使用 FG 评分线程，与外部实例共用 `cpu_budget`。[示例](../configs/parallel/cameo-fg-table-columns-tv.json) |
| #48–53 COF、DFT 和 DCT | `columns` | `float64`。#48–51 使用 `params.cof_options`，#53 使用 `params.spectrum_options`；#52 使用固定 TSF1 频域模式。按列报告恢复误差。[示例](../configs/parallel/cof-table-columns-tv.json) |
| #54–62 TSF | `columns` | 九个变换及近似选版接受 `float64`；默认使用 TSF1，`params.tsf1_options` 选择可配置 TSF2。分别报告逐列误差和实际格式。[示例](../configs/parallel/tsf-table-columns-tv.json) |
| #79 ACD | `columns` | 原生 `int64`，保留每列 512 值分块和尾块。 |
| #80 CORAD | `joint` | `float64`，指定 `corad_model_manifest`。在相同模型下使用 `layout_simd` 对照布局转换，列误差分别记录。[示例](../configs/parallel/corad-table-joint-tv.json) |
| #81–82 HIRE | #81 `columns`，#82 `joint` | `float64`；三个恢复请求分别计时，编码和解码线程可分别配置。 |
| #85 Titchy | `columns` | 原生 `uint64` 批量模式，保留每列完整 TCHY 字典及索引，支持 `params.titchy_options`。流式处理和 `float64` 位重解释使用独立请求。[示例](../configs/parallel/titchy-table-tv.json) |
| #86 Kangaroo | `columns` | `float64`，默认 Fast 模式，按位恢复。 |
| #87 PBEPLA-RR | `columns` | `float64`，三个恢复层分别计时并验证有效误差界。[示例](../configs/parallel/pbepla-table-columns-tv.json) |
| #88 ACTSD | `joint` | `float32`，按相邻列配对编码，支持标量和 AVX2 布局转换；恢复原列顺序，另保存一份共享 Unix 毫秒时间轴。[示例](../configs/parallel/actsd-table-joint-tv.json) |

HIRE 示例：

| 输入 | #81 逐列 | #82 联合 |
|---|---|---|
| 仅值列 | [配置](../configs/parallel/hire-table-columns.json) | [配置](../configs/parallel/hire-table-joint.json) |
| 共享时间轴与值列 | [配置](../configs/parallel/hire-table-columns-tv.json) | [配置](../configs/parallel/hire-table-joint-tv.json) |

```bash
python -m basebench check-typed --config configs/parallel/hire-table-columns-tv.json
python -m basebench run-typed --config configs/parallel/hire-table-columns-tv.json \
  --source-root Build_Rewrite_Source/Unique_Selected_Compression_Rewrite --output results/hire-table-columns-tv
```

结果 `table.btd` 以 `BTD1` 保存原生帧和恢复所需的列顺序、帧长度及其他描述；保留的 Unix 毫秒时间轴通常在目录后以原始 `int64` 保存一份；Gorilla 和 XOR2 将时间轴与值保存在各原生列帧中，并比较恢复的各份时间轴。支持仅值列的输入档可用 `timestamp_mode: "drop"`。`records.json` 将原生操作耗时与整表编码、各层恢复的实际经过时间分开，按原列顺序记录观测误差。整表时间从内存输入开始，包含列提取、进程启动、调度、数据传输、封装或重组；不含 CSV 读取、构建、正确性检查或磁盘写入。峰值内存为各进程各自的驻留内存峰值。无损模式逐字节检查整表；Serf、TSF、ZFP expert 和 HIRE 分别报告原有恢复参数下的逐列误差。HIRE 恢复仅用于本次运行生成的可信帧。

独立请求结果分别列出读取、布局、适配、原生操作和恢复。批量 `batch_elapsed_ns` 是从启动任务到结果写出的实际耗时，包含读取、调度和恢复检查，不含编译和运行前检查。它适合比较同一批请求的串行与并发。框架并发、框架布局 SIMD 和算法原生性能分别统计。
