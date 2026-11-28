# BaseTSBenchMark 算法分类与批量实验配置

**算法按主要编码原理各归一类，实验按要求恢复的数据和实际执行的操作分组。** 前者回答“有哪些方法可选”，后者回答“哪些结果可以放在同一张性能表里”。例如，Zstandard 和 ELF 属于不同类别，但在都要按位恢复同一列 `float64` 时可以比较；同一个 ZFP 的可逆配置和有损配置则应分开。

本文给出 82 个选版的分类、批次配置和性能结果的组织方式。[`run-suite.sh`](../scripts/compression/run-suite.sh) 展开实验计划，再调用 `check-typed` 和 `run-typed`。默认结果目录为 `results/batches/`。选版身份取自[发布清单](../configs/selection_manifest.json)，参数和数据类型以[公开输入档](codec-profile-usage.md)为准。

## 1. 文献中的分类及其用途

| 来源 | 分类依据 | 在本项目中的用法 |
|---|---|---|
| Chiarot、Silvestri《Time Series Compression Survey》，2022 年作者版，图 1、第 3–5 节、表 2 [1] | 五类：字典、函数逼近、自编码器、顺序算法、其他。另记是否需要针对数据训练、是否无损、编解码是否执行互逆步骤、能否指定压缩比例或最大误差。 | CORAD 对应字典类，Sprintz 对应顺序类，DFT、DCT、DWT 对应函数逼近类。82 个选版中没有神经自编码器。表 2 描述论文所收方法；项目中无损与误差性质按具体输入档和模式登记。论文的比例 ρ 是压缩后／压缩前；本项目的 CR 方向相反。 |
| Lin 等的时间序列表示分类，图 1 [2] | 按表示是否随数据改变，进一步区分分段、符号、频谱、小波等表示。固定基底和自适应分段是不同的选择。 | 拆分综述中的函数逼近大类：按时间段保存模型、按点保存索引、按基底保存系数，产生的字节和支持的访问操作不同。此处的“自适应”指表示如何选择，与是否需要离线训练分开。 |
| Sprintz 论文与作者项目 [3]；ALP 论文与实现 [4] | 前者在整数多通道上组合预测和位打包，后者针对浮点数据选择十进制编码或按位分解。 | 用主要机制排列选版，用辅助机制描述组合。Sprintz 加入 Huff0 后仍属于数值预测；ALP 使用字典或向量指令，不因此归入通用字节或并行算法类。 |
| ZFP 官方模式说明 [5]；lzbench 项目 [6] | ZFP 区分可逆、固定码率、固定位精度、固定绝对误差容限等模式；lzbench 从相同内存字节比较压缩器及其参数。 | 质量目标和字节输入各自作为筛选条件。通用压缩器若参加整表比较，必须说明表怎样排列成字节、怎样恢复；上游提供的模式仍需在 bench 有可执行输入档。 |

论文的五类适合解释原理，却不能直接充当运行清单。下表保留对应关系，并为数值位表示、通用字节压缩、熵编码等已有实现设置独立类别。多个类别可以在同一个实验中接受比较。

## 2. 当前 82 个选版的主分类

左列是批次选择器使用的稳定标识。一个编号只出现一次；辅助技术不增加选版数。`family` 用于再选同家族成员，例如 `elf` 为 #1–4、`sprintz` 为 #18–21、`hire` 为 #81–82。共享源码工程只说明实现位置，如 DCT 与点简化算法可位于同一工程，分类仍按各自的方法确定。逐项实现见[来源及核心说明](Other/02-逐选版来源入口与实测依据.md)。

| 主分类 | 选版编号 | 选版与归类理由 |
|---|---|---|
| `predictive` 顺序预测、差分及历史引用 | 1–8, 16–21, 65, 86 | #1–4 ELF、Elf+、Elf*、SElf*；#5–6 Chimp、ChimpN；#7–8 Gorilla、Gorilla XOR2；#16 FPC、#17 TSXor；#18–21 Sprintz 的 Delta、FIRE 及各自的 Huffman 变体；#65 APCA（Adaptive Predictive）、#86 Kangaroo。记录预测残差、XOR 有效位或历史引用。#65 是预测加精确校正，不是表示分类文献中同名的 Adaptive Piecewise Constant Approximation。 |
| `numeric-coding` 数值表示、量化与自适应打包 | 9–13, 79, 88 | #9 ALP Auto、#10 ALP-RD、#11 Pcodec、#12 Serf-XOR、#13 Serf-Qt、#79 ACD、#88 ACTSD。可逆表示和近似量化分别参与相应质量实验；#79 可编码配对位模式，#88 使用二元映射，外层 Zstd 不决定主类。 |
| `model-residual` 分段模型与精确残差索引 | 14–15 | #14 NeaTS、#15 LeaTS。用模型描述数列，保存精确恢复所需的残差和索引；全窗解码、点查和范围访问分别计量。 |
| `byte-entropy` 字节符号熵编码 | 28–30 | #28 FSE、#29 Huff0、#30 ZLIBH。输入为字节符号，分别使用有限状态熵编码或 Huffman 编码。 |
| `byte-general` 通用字节压缩 | 32–40 | #32 Brotli、#33 Bzip2、#34 DEFLATE、#35 LZ4、#36 LZSSE2、#37 LZSSE8、#38 Snappy、#39 XZ/LZMA2、#40 Zstandard。可进一步筛选 LZ 匹配、BWT、过滤器、字典等；整表字节流不表示跨列数值建模。 |
| `symbol-dictionary` 符号、码本与字典表示 | 41–43, 80, 85 | #41 ABBA、#42 fABBA、#43 QABBA 将段映射为符号；#80 CORAD 使用学习字典与稀疏系数；#85 Titchy 使用流内活动字典。已有模型推理、离线训练与在线更新须区分。 |
| `point-selection` 选点、删点与插值恢复 | 44–51 | #44–47 CAMEO、AGG、FG、FG-AGG；#48 VW、#49 PIP、#50 TP、#51 SWAB。按这里的实现，恢复依赖所选位置及插值。CAMEO 的 ACF 目标与逐点误差是两种质量指标。 |
| `transform` 块变换、频谱与小波系数 | 31, 52–59 | #31 ZFP 块变换与位平面；#52 DFT、#53 DCT、#54 DWT、#55 WaveletPacket、#56 DWT-hard、#57 DWT-soft、#58 DST-II、#59 Hartley。记录系数选择、阈值或码率；单凭“变换”不推定有损。 |
| `piecewise` 分段常数、直线与样条逼近 | 60–64, 66–78, 83–84, 87 | #60 PMC-MR、#61 PAA、#62 Swing、#63 Greedy PLR、#64 Optimal PLR；#66–72 SplineOP 的标准、剪枝 v1/v2、迭代、两种迭代剪枝及约束版；#73–78 分段拟合的 DP、Heuristic1/2、TopDown、Alternate Flat/Linear；#83 Mix-Piece、#84 Sim-Piece；#87 PBEPLA-RR 用多层分段线性模型表示残差，可渐进恢复。分段数、系数预算、拟合容差各有定义。 |
| `hierarchical-residual` 分层插值与残差量化 | 81–82 | #81 HIRE、#82 Multivariate HIRE 分层表示并量化插值残差，分别处理单列与多列。两者与 #87 均可按 `progressive` 恢复能力筛选。 |

编号 #22–27 不在当前选版清单。#86–88 的分类依据本地保存的实现。主分类用于选择编码原理；同一选版可以提供多种处理和恢复方式。

### 2.1 按输入档和操作筛选能力

下列字段用于批次选择器 `select.capabilities`。按「选版、输入档、操作及实际选用的模式」匹配；编码和解码分别登记。`batch` 指单次调用处理一段已准备好的输入；`stream` 指同一会话分次接收输入并保留状态。Bash 批量运行是安排多个实验，可以包含任一种模式。串行、并发与 SIMD 仍由 `execution` 配置。

| 筛选维度 | 可选择的区别及其对实验的影响 |
|---|---|
| 处理模式、输入单位与首次输出 | `processing_mode` 选 `batch` 或 `stream`；另记一次提交一个值、一块或整个窗口。`first_output` 区分每值可恢复（`per_value`）、形成块或包后可恢复、仅在 `finish` 后可恢复。编码端以接收方**可解码**为准，解码端以返回首个恢复值为准。#1、#2、#4 ELF 的 binary64 逐值传输可逐片恢复；#3 需完成块统计。见[逐值传输测试](../tests/test_typed_elf_transmit.py)。 |
| 块间状态 `block_state` | 区分独立块、依赖前块、可从指定重启点恢复。#4 SElf* 的块编码会沿用前块的模型；框架若改为逐块重置，会改变被测配置。 |
| 访问与恢复 `access` | 可选顺序恢复、按点或范围读取、压缩域聚合、渐进恢复（`progressive`）。NeaTS 的范围读取选择**位置**，HIRE 的渐进恢复选择**精度层级**；Sprintz 的聚合还须区分原生压缩域查询和完整解码后扫描。 |
| 解码依赖 `decode_requires` | 记录仅凭帧即可恢复，或另需长度、列目录、时间轴、字典、模型，可同时需要多项。如部分 PLR 输入档需外部长度。标明恢复对象是原生序列还是整张表；共享数据分别报告首次交付大小及指定复用次数下的平均大小。 |
| 恢复质量 `fidelity` 与控制目标 `control_target` | 位级无损（`bit_exact`）、有严格误差界、仅报告观测误差分别筛选；另选固定码率、固定位精度、绝对误差容限或 ACF 等目标。控制参数与最终恢复保证分别登记；在一个窗口达标只计入该窗口的实测结果。 |
| 输入表示 `representation` 与时间轴 `time_axis_role` | 值列区分原生数值、位重解释、量化和字节序列化；时间区分无轴、隐式样本序号、原生编码时间戳、框架另存轴和显式删轴。要求恢复带轴表时可接受两种保存方式；比较时间戳编码器时只选原生编码时间戳的操作。 |
| 列组织 `column_mode` | 区分单列、框架逐列调用、原生多列但各列独立预测、跨列建模以及整表字节序列化。#17 TSXor 的多列输入保留各列独立历史，#80 CORAD 使用相关列模型。 |
| 训练 `training` 与模型复用 `model_use` | 区分固定参数无训练、在线更新、逐块拟合和离线训练后复用；注明模型供编码、解码或双方使用。#85 Titchy 在线更新字典，#80 CORAD 推理需要预训练模型。训练成本与复用后的推理成本分别报告。 |

例如，以下**批次选择片段**选择能逐值传输并按位恢复的原生编码配置。三个条件须由同一配置满足。未登记、仅有上游实现或仅能从专项测试调用的能力，不计为公开 typed 支持；未核实项保留其状态。

```json
{"select": {"capabilities": {"operation": ["encode"], "processing_mode": ["stream"],
  "first_output": ["per_value"], "fidelity": ["bit_exact"]}}}
```

## 3. 批量实验怎样选择和比较算法

每项实验先确定数据集、行窗口、值列及顺序、是否恢复时间轴、缺失值处理、恢复质量、操作和总资源。再选择主类、家族、编号或输入档。同一列表内取并集，不同筛选维度取交集，最后剔除显式排除项；候选选版按编号去重，保留分别匹配的输入档、操作和模式。主类筛选与跨类别的技术标签分别命名。按能力筛选时读取 `codec-profiles --selection N`，最终以实际数据的 `check-typed` 为准。

| 用户要比较什么 | 可以直接采用的实验设计 |
|---|---|
| 同家族、同配置 | 选 ELF #1–4 的块编码 `elf-v-f64`，相同值列、窗口和 `params.block_values=256`。固定输入和资源，比较四种方法。逐值传输不属于这个批次。 |
| 同算法、流式与批式 | #85 Titchy 的[批式默认配置](../configs/presets/85/default.json)和[流式配置](../configs/presets/85/titchy-stream.json)使用同一段 `uint64`、相同原生参数和核数。按位核对恢复值并分别报告交付字节。流式诊断记录包数量和传输字节；其结果没有首包延迟与流式吞吐，批式计时不进入流式结果行。 |
| 同算法、不同配置 | 同一 #1、同一窗口分别使用默认块长 512 和命名配置 `elf-block-256`；或同一 #40 固定输入字节和布局，只调整压缩级别。为每种配置保存独立结果。 |
| 不同算法、同一目标 | 比较按位恢复一列 `float64` 的 #1、#5、#9 和 #40；前三者使用匹配的数值输入档，#40 显式使用相同数值的字节表示。比较有损算法时，统一逐列最大绝对误差、RMSE 或其他指定目标和单位；严格保证与仅在窗口中达标分别汇总。固定码率另组比较；不同算法的同名 `epsilon` 或相同级别数字不视为相同质量。 |
| 单变量逐列与多变量联合 | [#81 逐列](../configs/parallel/hire-table-columns-tv.json)与[#82 联合](../configs/parallel/hire-table-joint-tv.json)恢复同一张四列表、共享时间轴并使用相同恢复层级和总核数。比较整表结果；若要单独研究列组织效果，两边先都设串行。 |
| 原生线程与框架并发 | 一次只改变一种执行方式。固定同一输入实例测 `stages.encode/decode.native_workers`；固定独立任务列表与块边界测 `external_workers`；比较组合方案时共享 `cpu_budget`，包括调用线程。分别报告单流延迟、整表耗时、独立请求总吞吐。 |
| 原生 SIMD 与布局 SIMD | 同一操作、dtype、线程数下分别测标量和向量实现。Sprintz 的 `query.native_simd` 只用于查询；`execution.layout_simd` 只用于列提取或布局整理，标量与 SIMD 布局输出须相同。记录实际后端、实际参与的线程和向量处理量；仅有 CPU 支持或请求值的不计算加速比。 |

每个窗口先核验恢复再计入同组统计。整表 `CR = 逻辑输入字节数 / 完整交付字节数`；逻辑输入含规定恢复的所有值及一份共享时间轴，输出含帧、目录和解码必需的模型、字典、轴及其他数据。多个窗口用总字节相除。吞吐按相同逻辑字节除以实际经过时间，分别报告编码和解码。原生 C/C++ 时间、整表从内存输入到交付或重组的时间、含读取和调度的独立请求批次时间各列一项。训练和测试窗口分开，报告训练代价及复用次数；调参使用相同预算，不用测试成绩反选参数。详见[公平比较与并行测量](3-BaseTSBenchMark_时序压缩算法的公平比较与并行测量.md)。

已有[整表 CSV 记录](../results/table-delivery-coverage-csv-v1/summary.json)覆盖 82 个选版、164 个组合，162 个通过，2 个按输入要求未运行：#7、#8 的指定配置需要时间轴，而该文件只有值列。另有[独立请求并发记录](../results/typed-parallel-csv-v1/selection-batches.json)。这两组回答不同问题，分别进入整表与独立请求报告。

## 4. 用户数据与每个选版的多份默认配置

**数据来源、算法设置、执行资源独立配置。** 两套内置数据各 44 个 CSV 继续用于可复现的 CSV 测试；用户数据不受这些文件名、目录、大小或列名限制。算法预设不写入用户文件路径。[typed 读取器](../basebench/typed_input.py)接受 `fixture` 和 `source` 二选一；`fixture` 引用清单与条目，`source` 直接描述用户文件。公开运行从同一份有效配置执行 `check-typed` 和 `run-typed`。

| 用户输入 | 需要写明的设置 |
|---|---|
| CSV、TXT | `path`、`format`、`header`；可指定 `encoding`、单字符 `delimiter`、`decimal`、列名或列位置及顺序。`dtype` 可统一指定或按文本列指定；未声明时记录类型推断范围及结果。可选 `time` 指出时间列、格式与时区，`missing` 声明缺失表示。分隔符与小数符号须可区分。 |
| 数值 NPY | 使用文件的物理类型。支持指定范围内的一维序列或二维同质数组，用 `columns` 为完整值列命名；不把它当作 CSV 式任意列切片。独立时间字段可用受支持的一维结构化数组，首字段是小端 `int64` Unix 毫秒，后续值字段同质，字段名与顺序一致。对象数组不属于此输入格式。 |
| 两种来源共有 | 顶层 `skip_rows`、`max_rows` 选择相同行范围；可显式选列、保留或删除时间轴、设置缺失值和类型转换。记录转换前后 dtype、列顺序、轴、实际行数；无损值、插补值、降精度值、含轴与仅值结果分别汇总。详见[输入设计](1-BaseTSBenchMark_多格式类型保真输入设计.md)和[兼容流程](2-BaseTSBenchMark_codec_原生输入能力登记与兼容流程.md)。 |

例如，用户提供两列的 UTF-8 分号 TXT，首列是已知为 UTC 的观测时间，目标是仅比较温度值；以下是单次 typed 配置，路径由用户指定。`header: false` 的文本可改用列位置。读取相同值列的 CSV 可修改 `format`、`delimiter`、`decimal`；无时间轴的同质 NPY 直接给出 `source: {"path":"/data/temperature.npy","format":"npy","columns":["temperature"]}`，并省略删轴设置。

```json
{
  "input_mode": "typed", "selection": 1, "profile": "elf-v-f64", "preset": "elf-block-256",
  "source": {"path": "/data/temperature.txt", "format": "txt", "header": true,
    "delimiter": ";", "decimal": ",", "columns": ["temperature"], "dtype": "float64",
    "time": {"column": "date", "format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC"}},
  "timestamp_mode": "drop", "skip_rows": 0, "max_rows": 513, "repetitions": 3
}
```

**每个选版至少提供两份具名、可运行、行为有区别的默认配置，其中仅一份是省略名称时使用的 `default`。** 用户只指定数据和选版即可使用首选配置，也能选择其他推荐配置并覆盖单个参数。每份默认配置都应有适用输入、恢复目标、操作、资源要求以及可复跑的数据示例；需要模型的选版给出有效模型引用。示例数据与算法参数分别保存，替换 `source` 不改变算法默认值。

- 优先提供真正有区别的原生配置，例如 #1 的默认 512 值块与 `elf-block-256`；不同恢复层级、码率或模型的配置明确标出目标，不混在同一质量组。已在 [presets](../configs/presets/) 中存在的有效配置直接复用。
- 原生设置固定的选版也应提供多个实验默认配置：例如 #38 Snappy 的单请求串行和两个独立请求并发，算法参数均保持固定。命名和报告标明区别来自框架。两种配置须可在各自声明的数据上完成恢复；不得新增上游没有的 `level` 或 `simd` 参数。
- [预设目录](../configs/presets/)覆盖 82 个选版，共 171 份配置。#11 的 `binary16-c11` 和 #18–21 的 `uint16` 选择不同原生输入档；`two-requests` 在两核上并发执行同一有界窗口的两个独立请求。后者可覆盖 `external_workers: 1`，在相同两核预算下测量相同请求列表的串行执行。`two-requests` 由批量入口展开；其他批量预设以展开后的 `config.json` 调用公开 typed 命令。
- [预设示例目录](../configs/suites/preset-examples.json)记录适用的 CSV、行窗口及模型引用。用户可替换输入，也可按选版编号直接运行示例。`corad_model_manifest`、`qabba_model_manifest` 等模型文件可在数据集或算法设置中指定。

## 5. Bash 批量入口

```bash
conda activate basebench
scripts/compression/run-suite.sh --list
scripts/compression/run-suite.sh configs/suites/elf-block-study.json --dry-run
scripts/compression/run-suite.sh configs/suites/elf-block-study.json
scripts/compression/run-suite.sh configs/suites/exact-table-layout.json --output-root ./results/batches
scripts/compression/run-suite.sh --examples --selection 11 --preset binary16-c11
```

`BASEBENCH_PYTHON` 可指定 Python 可执行文件。省略 `--selection` 和 `--preset` 时，`--examples` 运行目录中的全部预设示例。`--source-root` 可覆盖原生源码目录；缺省使用项目内的 `Build_Rewrite_Source/Unique_Selected_Compression_Rewrite`。`--dry-run` 只展开配置，不读取数据、不创建结果目录。

计划文件中的输入路径相对于计划文件所在目录。`source.path` 选择单个文件；`source.glob` 按路径排序展开相同格式的多个文件，可使用 `**` 递归匹配。不同格式分别声明 `source`。单个 `fixture` 引用内置清单的一个条目。CSV、TXT、NPY 的其他字段与单次 typed 配置相同。可用 `select.class`、`family`、`selections`、`projects`、`profiles`、`capabilities` 限定范围，并用 `select.exclude` 排除编号。`profiles` 会展开相匹配的输入档；能力条件在读取数据和确定实际模式后应用。没有登记的能力字段值不参与匹配。

目标包括 `bit-exact-values`、`bit-exact-table`、`observed-error` 和 `codec-recovery`。`bit-exact-table` 要求保留原时间轴。`observed-error` 使用 `{"id":"temperature-error","kind":"observed-error","metric":"max_abs_error","limit":0.1,"unit":"°C"}` 等对象，逐列检查误差；也可使用 `rmse`，有多层恢复时可用 `decode_request` 指定层级。`codec-recovery` 用于运行各预设自己的恢复验证，不生成跨算法比较组。要求 `bounded-error` 时，只有登记并验证了严格源单位误差界的实现才可参加。

下面的计划可在用户提供 `sensor.csv` 后运行：

```json
{
  "suite": "elf-block-study", "goal": "bit-exact-values",
  "select": {"class": ["predictive"], "family": ["elf"], "selections": [1, 2, 3, 4]},
  "datasets": [{"id": "sensor-a", "source": {"path": "sensor.csv", "format": "csv", "header": true,
    "columns": ["temperature"], "dtype": "float64"}}],
  "windows": [{"id": "w0", "skip_rows": 0, "max_rows": 513}],
  "common": {"profile": "elf-v-f64", "preset": "default", "repetitions": 3,
    "execution": {"cpu_budget": 1, "external_workers": 1}},
  "variants": [{"id": "standard"}, {"id": "block256", "params": {"block_values": 256}}],
  "overrides": {"4": {"variants": {"block256": {"id": "block128", "params": {"block_values": 128}}}}}
}
```

这一计划展开为 4 个选版 × 1 份数据 × 1 个窗口 × 2 个方案，共 8 项。#4 第二种方案的名称与真实块长都改为 128。共享参数只应用于含义、单位和适用操作相同的成员；跨家族使用“相同目标”时各成员选择自己的输入档。展开顺序为**所选输入档的预设、批次共同设置、实验变体、逐选版覆盖**；对象逐字段合并，数组整体替换，数据类型、时间轴与恢复目标的改变需要另命名实验组。

执行顺序：

1. 按用户的数据清单与选择器生成任务，打印数量、成员和结果路径；对存在多个文件的目录按明确的文件筛选规则展开，每个文件分配唯一数据集 ID。解析用户路径后保存实际位置，不要求用户将文件复制到仓库。检查批次内用例 ID 和输出目录是否重复。
2. 对每项保存完整单次配置，运行 `check-typed --config … --output …` 并读取 JSON。`check-typed` 成功写出“不兼容”也可返回 0。显式指定但无效的家族公共参数应在测速前报告；调查全部选版时，对数据不兼容的项目保留原因，继续其他独立项目。
3. 对兼容项运行 `run-typed --config … --source-root … --output …`，使用该选版的 C/C++ 实现并检查恢复。批次内逐项执行，程序内依据物理核预算设置亲和性；程序内的线程数和任务数由 `execution` 决定。运行失败、硬件不可用、质量不达标和预期不兼容分别记录，不能填入零吞吐。
4. 将每项结果写入索引。汇总仅选择相同输入、输出、精度目标和计时范围的成功项，同时列出各组的计划数、已运行数、达标数及排除原因。可跨类别检索原始记录，不必按每种标签复制性能文件。

## 6. 脚本与结果目录

TFB 的[多变量脚本示例](/home/fzg/PycharmProjects/temp/TFB/scripts/multivariate_forecast/ETTm2_script/PatchTST.sh)按“任务／数据集／模型”组织，重复使用同一个 Python 入口，修改预测长度和模型参数，用 `--save-path ETTm2/PatchTST` 指定位置。[单变量脚本](/home/fzg/PycharmProjects/temp/TFB/scripts/univariate_forecast/univariate-forecast.sh)也支持一条命令传入多个模型及各自参数。[记录写入函数](/home/fzg/PycharmProjects/temp/TFB/ts_benchmark/recording.py)将相对路径写入 `result/<save-path>/`，为原始记录生成独立文件名；[报表函数](/home/fzg/PycharmProjects/temp/TFB/ts_benchmark/report/report_csv.py)另存汇总表。BaseTSBenchMark 沿用按任务、数据集、方法浏览和明细与汇总分开的做法，沿用本仓库已有的 `results/`、`config.json`、`records.json` 和可选的 `table.btd`。

批次目录如下；图中以用户 TXT 的 ELF 块长实验为例：

```text
scripts/compression/run-suite.sh                    # 通用入口
configs/suites/elf-block-study.json                  # 批次计划
configs/presets/1/{default,elf-block-256}.json        # 已有选版预设
results/batches/elf-block-study/<run-id>/
  plan.json                                         # 此次采用的批次计划
  environment.json                                  # 源码位置、编译环境、CPU/ISA、可用 CPU
  cases/bit-exact-values/sensor-a-txt/w0/001-elf/block256-serial/
    config.json                                     # 已展开的 typed 配置
    check.json                                      # 兼容性判定
    native/records.json                             # run-typed 的实际输出
    run.log                                         # 运行信息；出错时可定位
  index.csv                                         # 所有计划项、状态、配置及结果相对路径
  summary.csv                                       # 按可比较条件分组的性能指标
  by-class.csv                                      # 按算法分类浏览
  coverage.csv                                      # 各数据窗口及资源预算的状态计数
  status.json                                       # 批次运行状态
```

目录层次为 `目标/数据集/窗口/选版/配置与资源方案`；流式与批式、整表模式、SIMD 后端、线程组合或参数改变时分配不同的方案 ID。一个运行批次使用新的 `run-id`，重复实验不覆盖历史结果。同一文件名来自不同目录或使用不同列定义时，必须选不同的数据集 ID。整表配置的 `native/` 中可另有 `table.btd`；不兼容项保留 `config.json`、`check.json` 和索引状态，无压缩帧或性能成绩。用户原始数据仍留在原位置。

索引至少记录：选版编号、主类、家族、输入档、实际配置、目标、数据集 ID 与格式、实际行范围与列、dtype、轴与缺失处理、列组织、操作、匹配的能力字段（含处理模式、块间状态与恢复方式）、资源方案、状态和相对路径。汇总给出逻辑字节与交付字节、编码与解码时间及吞吐、时间范围、各列质量指标、重复次数与离散程度；查询、模型准备及分层恢复分别列行。保留请求与实际线程、SIMD 后端及可获得的内存测量范围。用相同索引生成“按算法类浏览”和“按目标比较”两种视图，原始结果只保存一次。

### 结果的读取方式

`index.csv` 包含计划中的所有项目。输入不兼容、目标不适用或未匹配能力的项目保留检查结果；配置错误、设备阻塞、执行失败或恢复质量不达标也有独立状态。后一组状态使脚本返回非零退出码，且不进入性能汇总。依赖模型、训练或字典的个别操作应按实际输入档配置。

`summary.csv` 的 `comparison_group` 按数据、实际窗口、值列及类型、时间轴与缺失处理、恢复目标、操作、恢复层级、计时范围、重复次数和核数预算分组。若比较只改变框架布局 SIMD 或线程配置，仍应依据 `observed_execution` 核对实际使用的后端与线程数。单次原生操作、整表编解码、独立请求总吞吐各自成组；模型准备与查询单列。原始计时样本和多阶段执行信息保存在 `native/records.json`。

## 参考文献与项目

1. Chiarot, G.; Silvestri, C. *Time Series Compression Survey*. ACM Computing Surveys. [作者版](https://arxiv.org/abs/2101.08784v2)；[期刊 DOI](https://doi.org/10.1145/3560814)。
2. Lin, J.; Keogh, E.; Wei, L.; Lonardi, S. *Experiencing SAX: a novel symbolic representation of time series*. Data Mining and Knowledge Discovery, 2007. [作者公开论文，图 1](https://www.cs.ucr.edu/~stelo/papers/DMKD07b.pdf)。
3. Blalock, D.; Madden, S.; Guttag, J. *Sprintz: Time Series Compression for the Internet of Things*, 2018. [论文](https://arxiv.org/abs/1808.02515)；[作者实现](https://github.com/dblalock/sprintz)。
4. Afroozeh, A.; Kuffo, L. X.; Boncz, P. *ALP: Adaptive Lossless floating-Point Compression*, Proc. ACM Manag. Data, 2023. [DOI](https://doi.org/10.1145/3626717)；[CWI 论文与出版信息](https://ir.cwi.nl/pub/33334)；[作者实现及测试](https://github.com/cwida/ALP)。
5. LLNL. *zfp 1.0.1: Compression Modes*. [官方模式定义](https://github.com/LLNL/zfp/blob/1.0.1/docs/source/modes.rst)。
6. *lzbench*. [项目与测量方法](https://github.com/inikep/lzbench)。
7. *TFB: Time Series Forecasting Benchmark*. [项目](https://github.com/decisionintelligence/TFB)；本文的目录与参数示例依据第 6 节列出的本机脚本和写入函数。
