# BaseTSBenchMark 算法可选参数与统一并行配置设计

每个选版至少提供一份可以直接复现的默认配置。用户可以只改一个参数，也可以对一家族的多个选版应用同一设置；线程和 SIMD 使用统一的配置方式，同时保留每个选版实际支持的操作、数据类型和后端。**统一的是请求和报告的方式；具体工作由谁执行、是否改变压缩格式、是否实际使用了并行能力，都须分别记录。**

本文是公开 typed 接口的实施设计。当前 82 个选版均有 `configs/presets/<selection>/default.json`，并提供 Chimp、ChimpN、Gorilla 续写定位与 TSXor 在线编码的命名配置，其中固定算法属性通过 `codec-profiles` 的 `encode_options` 展示，可调参数通过 `params` 传入并写入运行记录。文中的 `preset`、`params` 和 `execution` 已在 typed CLI 中实现；`run-typed` 可以执行一次请求，也可以用 `execution.tasks` 执行同一选版的多个独立请求。跨选版的家族配置仍在单次运行外展开。现有可执行配置见[使用说明](codec-profile-usage.md)，82 个选版的差异见[逐选版调查](Other/05-逐选版原生功能差异与待验证项.md)。输入类型、时间戳和缺失值仍遵循[类型保真输入设计](1-BaseTSBenchMark_多格式类型保真输入设计.md)与[兼容性检查流程](2-BaseTSBenchMark_codec_原生输入能力登记与兼容流程.md)，结果按[公平比较与并行测量方法](3-BaseTSBenchMark_时序压缩算法的公平比较与并行测量.md)汇总。

## 1. 默认配置与参数发现

在现有 [`codec-profiles` 登记](../basebench/codec_profiles.py)中按 **选版编号、输入档 `profile`、操作** 登记参数。`profile` 决定能接收什么输入、能交付什么结果；`preset` 是该范围内一组有名字的算法和执行设置。输入窗口 `max_rows`、算法块长、外部任务大小是三个独立量。改其中一个不应隐式修改另两个。

- **82 个选版各有自己的默认配置。** 建议在 `configs/presets/<选版编号>/` 保存命名 JSON，并为每个选版标出唯一首选的 `default`。首选默认配置采用已经成功执行的公开 C/C++ 设置，并配一份可直接运行的 CSV 示例；需要特定字典、码本或训练窗的选版同时提供有效引用。不同输入档可以有不同的默认设置。对固定行为的算法，`params` 可以为空。
- **同一选版可以提供多份预设。** 例如 ELF 提供块编码默认配置，支持逐值传输的选版另提供传输配置；Zstandard 默认使用 level 3、串行编码；`zstd_dictionary.operation=train-reuse` 使用同一 CSV 窗口完成字典训练、带字典编码、重新加载和恢复，字典模式提供独立命名配置。替换输入档、操作、字典来源或交付格式，应在配置名称与结果中可见。
- **CORAD 推理稀疏参数。** #80 的 `corad-crd1-f64` profile 提供 `params.corad_inference`，字段为 `nonzero`（1–32，默认 4）和 `threshold`（-1–1，默认 0.8）。参数由 C11 `corad_model_config` 接收，并写入 CRD1 数据帧；训练求解器、随机种子和字典大小仍属于模型训练配置。
- **ACD 二元 binary32 配对布局。** #79 的 `acd-pairs-f32` profile 提供 `params.acd_pair_layout`，可选 `packed` 或 `morton`；输入为两列 binary32，每个原生块最多 512 行。块长属于当前 C11 ACD ABI 的固定属性，未伪造为公开可调参数。
- **FPC 的预测器级别。** #16 `fpc-original-file-f64` 提供 `params.fpc_level`，整数范围为 0–24，默认 20；块长继续采用原版 32768 值。该字段由 `bench_fpc_level_ex` 传入原版 `Compress(level)`，结果保存实际帧级别并由恢复过程读取。
- **省略新增字段时保持现有行为。** 显式 `preset: "default"` 和省略 `preset` 对同一输入档应产生相同的有效设置。在确定性模式中检查原生载荷；允许不同合法输出时检查恢复、质量和格式。保留既有结果对应的实现版本与配置，不用新默认值重算历史记录。
- **用户应能在运行前列出可选值。** `codec-profiles` 的输出应包含参数名、含义、类型、单位、默认值或推导规则、范围或枚举、适用操作、数据类型和变体、互斥或依赖条件，以及对应的 C/C++ 参数。默认值取决于库版本或输入时，注明由谁决定，并在运行结果中记录最终值。只有专项可以调用或尚无 C/C++ 实现的功能列为待接入，不出现在当前可运行的选项中。
- **当前可调参数清单。** ELF 使用 `params.block_values`；Chimp/ChimpN 使用 `params.chimp_window` 和 `params.chimp_operation`；Gorilla 使用 `params.gorilla_operation`、`params.gorilla_resume_options`；TSXor 使用 `params.tsx_operation`；Gorilla XOR2 使用 `params.xor2_operation`、`params.start_timestamp` 和 `params.xor2_resume_options`；ALP、NeaTS、LeaTS 使用后端选择项；Sprintz 使用路径与查询后端；Pcodec 使用路由；FPC 使用 `params.fpc_level`；FSE/Huff0 使用 `params.entropy_options`；ZFP expert、ZFP array、Zstandard（包括 `zstd_dictionary`）、ACD、CORAD、CAMEO、QABBA 和 Mix-Piece/Sim-Piece 使用各自的对象参数。Mix-Piece/Sim-Piece 的 `params.mixsim_options.zstd_level` 范围为 -5–22，直接传入 `ms_c_encode_ex`。Serf-XOR 和 Serf-Qt 分别提供 `serf-v-f32`、`serf-v-f64` 输入档，`codec-profiles` 记录请求 ε、块长、实际生效 ε 和观测误差。
- **已提供命名配置。** #5 提供 `chimp-lifecycle`，#6 提供 `chimp-window-256` 和 `chimpn-lifecycle`，#7 提供 `gorilla-resume-seek-17`，#17 提供 `tsx-online`，#40 提供 `zstd-dictionary`，#85 提供 `titchy-stream`；#9 和 #10 的 binary64 ALP 提供 `alp-f64-avx2`、`alp-rd-f64-avx2`；#14 和 #15 提供 `neats-simd`、`leats-simd`；#16、#28–29、#31、#32–37、#39–40、#44–53、#54–62、#63–65、#66–78、#79–85 也分别提供已验证的非默认预设。每个预设只改变登记的算法设置，输入类型、时间轴处理和资源请求仍须在配置中单独声明。
- **固定算法属性的处理。** `codec-profiles` 的 `encode_options.fixed` 展示当前 C/C++ ABI 已固定的窗口、变换、模型和模式；只有适配器确实把字段传入原生入口时，字段才进入 `public_parameters`。Source 中存在但当前选版 ABI 没有可传参数的设置，保留在逐选版差异文档中，不生成无法生效的配置字段。
- **固定属性也有运行记录。** `codec-profiles` 的 `encode_options.fixed` 列出当前 ABI 固定的窗口、模型、模式和布局；例如 #52 的 DFT 使用固定的 256 行 TSF1 分块，#87 的 PBEPLA-RR 使用三个恢复层。支持的可调参数单独列在 `public_parameters`。

## 1.1 当前公开配置覆盖

`codec-profiles` 为每个已登记 profile 返回 `public_parameters`。当前公开配置按原生入口分为：

| 配置类别 | 适用选版 | 公开字段 |
|---|---|---|
| 块长、窗口与时间轴操作 | #1–#8、#17 | `block_values`、`chimp_window`、`chimp_operation`、`gorilla_operation`、`gorilla_resume_options`、`tsx_operation`、`xor2_operation`、`start_timestamp`、`xor2_resume_options` |
| 数值后端、ZFP 与查询 | #9–#11、#14–#16、#18–#21、#31 | `alp_backend`、`neats_backend`、`pcodec_route`、`fpc_level`、`zfp_expert`、`zfp_array`、`sprintz_path`、`query_backend` |
| 类型、熵编码与字节库 | #11、#16、#28–#40 | `pcodec_route`、`fpc_level`、`entropy_options`、`byte_options`、`zstd_options` |
| 模型、点简化与变换 | #41–#65 | `abba_operation`、QABBA 模型和符号字段、`cameo_options`、`cof_options`、`spectrum_options`、`tsf1_options`、`plr_options`、`apca_options` |
| 分段、模型和专用格式 | #66–#88 | `splineop_options`、`piecewise_options`、`acd_pair_layout`、`corad_inference`、`hire_options`、`mixsim_options`、`titchy_options` |
| 框架执行设置 | 所有选版，受输入布局和操作限制 | `execution.cpu_budget`、`external_workers`、`tasks`、`layout_simd`、`table_delivery` |
| 原生并行设置 | `codec-profiles` 登记的适用操作及输入档 | 分阶段 `native_workers` 与 `native_simd` |

#4 SElf* 的 `elf-transmit-v-f64` 使用 `params.block_values` 控制每个传输块何时关闭，允许 1–1,000 个值；省略时整窗为一块。同一会话在块边界保留学习到的模型。多块交付使用 `BET2` 记录块长，单块默认使用 `BET1`。

公开字段只有在兼容检查和原生执行都能接收时才登记。Source 中存在但当前 C/C++ ABI 没有等价输入字段的设置继续作为固定属性记录。

### Chimp、ChimpN 与 TSXor 生命周期配置

#5、#6 的 `params.chimp_operation` 支持 `batch` 和 `lifecycle`。`lifecycle` 在同一 CSV 窗口内调用 `cp_encoder_append`、`cp_encoder_finish`、`cp_reader_reset` 和 `cp_encoder_reset`，并将逐值读取数量、重置后码流一致性及原生帧结果写入运行记录；`params.chimp_window` 继续控制 ChimpN 的历史窗口。

#17 的 `params.tsx_operation` 支持 `batch` 和 `online`。`online` 通过 `tsx_encoder_add_value`、`tsx_encoder_finish` 生成原生帧，并使用同一 C11 解码入口恢复值列和时间列。公开预设为：

- `configs/presets/5/chimp-lifecycle.json`
- `configs/presets/6/chimpn-lifecycle.json`
- `configs/presets/17/tsx-online.json`
- `configs/presets/7/gorilla-resume-seek-17.json`

三类操作均使用 `check-typed` 和 `run-typed` 的同一配置；`lifecycle` 与 `online` 的操作收据保存在 `rounds[].operation`。

## 1.2 配置覆盖与验证结果

当前公开配置覆盖 82 个选版：每个选版都有 `configs/presets/<selection>/default.json`，另有 72 份命名预设，共 154 份。参数发现来自 `codec-profiles` 的 `public_parameters`，算法参数统一放在 `params`，资源和后端请求统一放在 `execution`。

配置完整性检查逐份调用 `typed_config.normalize`，结果为 154 份全部通过。配置完整性测试 `tests/test_typed_config_options.py` 在 `basebench` 环境中通过 8 项；两套 CSV 数据集的原生运行结果继续按选版、输入类型、时间轴处理和操作分别记录。

当前各选版可用的配置类别如下：

| 配置类别 | 公开结构 | 适用范围 |
|---|---|---|
| 块长、窗口和生命周期 | `block_values`、`chimp_window`、`chimp_operation`、`tsx_operation` | #1–#7、#17 |
| 时间轴续写和定位 | `gorilla_operation`、`gorilla_resume_options`、`xor2_resume_options` | #7–#8 |
| 数值后端和类型路线 | `alp_backend`、`neats_backend`、`pcodec_route`、`fpc_level` | #9–#16 |
| 查询和访问后端 | `sprintz_path`、`query_backend` | #18–#21 |
| 字节、熵编码和字典 | `entropy_options`、`byte_options`、`zstd_options`、`zstd_dictionary`、`brotli_dictionary`、`lz4_operation`、`xz_options` | #28–#40 |
| 分段、模型和变换 | `abba_options`、`qabba_training`、`qabba_symbols`、`cameo_options`、`cof_options`、`spectrum_options`、`tsf1_options`、`plr_options`、`apca_options`、`splineop_options`、`piecewise_options` | #41–#78 |
| 数据布局、模型推理和流式处理 | `acd_pair_layout`、`corad_inference`、`hire_options`、`mixsim_options`、`titchy_options`、`titchy_operation` | #79–#85 |
| 固定属性与专项功能 | 无公开参数，保留在 typed profile 和专项配置中 | #86–#88 及各选版固定 ABI |

Source 中没有对应 C/C++ 参数字段的内容仍显示为固定属性；QABBA 的缺失值填补属于 Source 输入预处理，当前不伪装为原生参数。

## 2. 单次运行与家族批量调整

单次配置保留 `selection`、`profile`、`fixture`、输入转换和窗口字段；新增的 `params` 只放算法参数，`execution` 只放资源和后端请求。下例说明如何在选版 #1 的默认设置上将块长改为 256。513 行应交付 3 块，实际长度为 256、256、1；仍使用原数据类型，不需要换文件。

```json
{
  "input_mode": "typed",
  "selection": 1,
  "profile": "elf-v-f64",
  "fixture": {
    "manifest": "datasets/codec-input-fixtures-v2/manifest.json",
    "dataset": "float64-1var-clean-05mb.csv"
  },
  "max_rows": 513,
  "preset": "default",
  "params": {"block_values": 256},
  "repetitions": 3
}
```

批量实验在**单次配置之外**指定成员和共同修改项。建议按下例展开：以同一份输入配置分别产生四份独立的 ELF 块编码配置，共同块长设为 256，只有 #4 改为 128。运行报告保留每份配置，无须人工复制四份文件。

```json
{
  "family": "elf",
  "selections": [1, 2, 3, 4],
  "profile": "elf-v-f64",
  "preset": "default",
  "params": {"block_values": 256},
  "overrides": {"4": {"params": {"block_values": 128}}}
}
```

解析顺序为：**所选输入档的命名预设 → 批量共同设置 → 单个选版的明确设置**。单次运行没有中间一层。按已登记的字段逐项覆盖，数组整体替换；选版、数据类型和算法身份不能被参数覆盖。输入档不同的家族成员使用各自输入档，分别检查同一逻辑输入。已有 `hire_threads`、`alp_backend`、`zfp_expert` 等有效配置仍可运行；新旧写法若同时指定同一参数且值不同，报告冲突，不依据读取顺序取值。

**家族共用参数须具有相同含义、单位和适用操作。** 批量展开后逐成员检查；显式指定的共同设置只要有一个成员不接受，就在执行前指出编号、字段和原因。用户可以缩小成员集合，或对适用的子集分别配置。跨全部选版做能力调查时，保留每个组合的结果和不适用原因，不将未执行项计入性能比较。例如，不把 #3 Elf* 加入逐值即时传输测试，也不把 FSE 的 `tableLog` 传给 ZLIBH。

## 3. 82 个选版如何共用参数

下表给出实施时的分组。各行列出适合共同调整的代表性设置，并指出应单列的选项；并非行中所有选版都支持列出的每个参数。参数名称尽量沿用所选 C/C++ 接口，只有含义相同的字段才登记为家族公共字段。

| 选版范围 | 适合共同调整的设置 | 需按变体区分的设置 |
|---|---|---|
| #1–4 ELF；#5–6 Chimp | ELF 块编码的每块值数；Chimp 家族的字宽按输入档选择 | #4 跨块保留模型；#3 整块统计后编码。历史窗口大小是 ChimpN 的选项。 |
| #7–8 Gorilla；#9–10 ALP | Gorilla 的续写边界、向前查找目标；ALP 的浮点宽度与适用解码后端 | XOR2 独立起始时间 ST；ALP-RD 不使用 decimal FALP 解码分支。 |
| #11 Pcodec；#12–13 Serf；#14–15 NeaTS/LeaTS | Pcodec 登记模式、差分与页；Serf 共用适用的 ε；索引算法共用点查位置和范围 | Pcodec 模式须按 dtype 检查；Serf 两变体的状态不同；SIMD 范围读取按选版登记。 |
| #16 FPC；#17 TSXor；#18–21 Sprintz | FPC 自有压缩级别；TSXor 自有历史窗口；Sprintz 共用整数宽度、通道数、查询及适用后端 | FPC 保留 FILE 接口。Sprintz 的 Delta/FIRE 与是否有 Huff0 由选版决定。 |
| #28–30 熵编码；#31 ZFP | FSE/Huff0 可共用熵表参数；ZFP 按模式公开 field 形状、步长和精度设置 | ZLIBH 无相同表参数。ZFP 的 expert 四参数、固定率数组与可逆 field 各有适用条件。 |
| #32–40 字节压缩 | 共用输入的字节排列、时间轴保存方式及外部执行设置 | 每种库保留自己的级别、策略、字典和流式接口；LZSSE2 无 Fast，Snappy raw 无压缩级别。相同的级别数字不表示相同压缩强度。 |
| #41–43 ABBA 家族；#44–47 CAMEO | 分段、训练和重建分开配置；CAMEO 共用 `lags`、`hops`，聚合变体单独配置 `kappa`，质量阈值固定为 0.01 | QABBA 量化位数与训练方法单列；CAMEO 的 `kappa` 只用于聚合变体，候选并行只用于 FG 变体。 |
| #48–51 点简化；#52–59 变换 | VW/PIP/TP 共用 ACF 滞后数、阈值；适用的变换可共用块长 | SWAB 使用拟合代价；DCT 丢弃比例、DFT 频点保留比例、小波深度和硬／软阈值分别登记。 |
| #60–62 近似表示；#63–64 PLR；#65 APCA | PLR 共用 `gamma` 与横轴选择；PMC-MR、Swing 分别登记 ε；PAA 配分箱数 | 不统一不同算法的误差保证。APCA 的初始权重、窗口及数值后端归其选版。 |
| #66–72 SplineOP；#73–78 分段拟合 | 同家族分别共享状态网格、分段预算 | SplineOP 约束版指定变点数、不接受 `beta`；剪枝余量只适用相应变体。次数范围只用于 #73/#76。 |
| #79 ACD；#80 CORAD；#81–82 HIRE；#83–84 Mix/Sim-Piece；#85 Titchy | HIRE 共享层级、ε 与线程设置；Mix/Sim-Piece 共享适用的 ε 和熵编码级别 | ACD 二元输入、CORAD 训练求解器、Titchy 字典和流包各自登记。HIRE 逐列和多列联合的结果须保留列组织方式。 |
| #86–88 Kangaroo、PBEPLA-RR、ACTSD | 三者都接受统一的资源请求；算法参数分别登记 | 压缩选路、渐进恢复层级、成对列布局分别属于三个选版。默认值注明所依据的本地复现版本。 |

## 4. 用同一份资源请求驱动不同算法

把**资源上限**与**执行位置**分开。`execution.cpu_budget` 为整次测量可用的物理核数；`external_workers` 为同时处理独立任务的实例数。`execution.stages` 按 `encode`、`decode`、`query`、`train` 等实际操作分别声明 `native_workers` 与 `native_simd`；输入布局转换等框架操作另用 `layout_simd`。省略某个阶段的配置时沿用预设。下例是用于 #40 的资源配置片段：一个实例，在四核预算内请求两个原生**编码**工作线程，解码保持串行。

```json
{
  "execution": {
    "cpu_budget": 4,
    "external_workers": 1,
    "layout_simd": "auto",
    "stages": {
      "encode": {"native_workers": 2, "native_simd": "auto"},
      "decode": {"native_workers": 0, "native_simd": "auto"}
    }
  }
}
```

**线程。** `native_workers: 0` 表示不请求内部并行，正数表示请求原生工作线程；适配器按库的实际语义换算。例如 Zstd 的 `nbWorkers=0` 是同步编码，而 HIRE 的串行请求为 1 个线程。登记时明确原生参数是后台 worker 数还是含调用线程的团队大小。在 Linux 上，框架从进程允许使用的 CPU 中为每个物理核选择一个逻辑 CPU。配置超出预算或可用物理核数时，在构建前拒绝；各个并发任务绑定到互不重叠的 CPU 集合。请求了两个 worker 而输入过短时，配置可有效；报告实际活跃数，不将短输入标为双线程测速结果。

外部并行可供各选版处理**相互独立的请求**。`execution.tasks` 显式列出各任务的 `skip_rows`、`max_rows` 和可选的 `value_column`；同一选版每个任务使用独立的原生进程。设 `external_workers=1` 或更大的值即可用相同的任务定义比较串行与并发。对一份输入并行时，仅在列或帧确实可独立恢复时拆分；多变量联合编码保留同一帧的全部列，跨块模型、共享字典和流式状态保留其依赖次序。改变重置位置后得到的独立帧方案另报大小、恢复质量及索引等开销。单请求延迟与多请求总吞吐分别报告。比较外部 1 个和多个 worker 时，两组使用相同任务和切分位置。

**SIMD。** `auto` 允许在可用实现中选择；显式请求 `scalar` 或特定指令集（如 `avx2`、`neon`）时，该操作、dtype、构建及设备均须支持对应后端。无法明确选择纯标量时，不把库默认运行标为标量对照。编译通过、硬件支持、运行时选择和本次实际处理了向量数据分别记录；短尾可能全部由标量完成。无法观测的字段记为未知。对只有标量内核的选版，可以统一驱动可用的**外部**布局转换 SIMD；若输入本就满足布局，不额外转换。 行式缓冲的 AVX2 列提取支持 1、2、4、8 字节字段，结果分别报告向量处理元素和标量处理元素。若要让多个独立预测流占用不同向量通道，需要实际实现 C/C++ 批量内核并单独登记。未来增加原生 SIMD 或多线程时，仅为实现并验证的操作开放相应选项。

| 实验 | 固定条件 | 可作出的比较 |
|---|---|---|
| 原生串行与内部多线程 | 一份输入、一个实例、相同参数及分块 | 每个操作的延迟、吞吐、编码作业数和实际内部线程数。 |
| 外部并发 | 相同的独立任务与总核数；控制每个实例的内部线程 | 整批实际耗时与吞吐；内部与外部叠加时单列结果。峰值内存需要专门测量。 |
| 标量与原生 SIMD | 相同操作、dtype、算法参数、布局、线程数、浮点语义 | 实际分派的内核、向量处理量、尾部及输出质量。 |
| 框架布局 SIMD | 同一算法内核；标量和向量两种布局实现输出相同字节 | 布局阶段及端到端耗时。可逆 shuffle 会改变送入字节算法的内容时，另与未过滤结果比较并计入逆变换。 |

**整表比较。** 82 个选版均提供 `execution.table_delivery`。#80、#82、#88 使用 `joint`；#17–21、#28–30、#32–40 提供 `columns` 和 `joint`；其余选版使用 `columns`。具体可用模式由 `codec-profiles` 按输入档列出。交付文件保留列顺序和帧目录。需要交付时间轴时，可在容器中保存一份原始时间轴，也可由 Gorilla 的各原生列帧分别保存；压缩大小按实际文件计算。每次运行分别记录原生调用耗时以及从内存输入到封装、从封装到恢复整表的实际经过时间。适用参数、命令与输入示例见[整表交付配置](codec-profile-usage.md#同一张表的逐列与联合交付)。

## 5. 两个完整的实施实例

### ELF：把块长传到写入、读取和恢复检查

[#1–4 的 C 内核](../Build_Rewrite_Source/Unique_Selected_Compression_Rewrite/fix_ReWrite/elf-selfstar-native/src/selfstar.c)对单块接受 1 至 1,000 个值；[当前块适配器](../adapters/native/elf.c)按 512 个值计算块数、起始位置和短尾。[binary32 适配器](../adapters/native/typed_elf32.c)、输出缓冲、位数目录、恢复时的行数计算也须使用同一个有效块长。新设置不能只改编码循环。非默认块长若无法由现有交付物推导，应保存解码必需的块长或每块行数并计入交付大小。用仅持有交付物的读取过程验证恢复，不依赖编码端原配置。#4 的编码器和解码器须按同一顺序保留跨块模型。

以 513 行 CSV 对比默认 512 和自选 256；再测块长 1、1,000、超限 1,001 及非整块输入；当前公开参数范围为 1–1000。块长是块操作的参数；#1/#2/#4 的 binary64 逐值传输另测输出边界和末值，#3 不接受即时逐值操作。正式编解码都由 C11 执行。[Java 写端和收端对照](../tests/test_typed_elf_transmit.py)属于兼容性测试，两者耗时均不计入 C11 指标；Source Java 收端已完成逐片读取和按位恢复，测试结果为 4 passed。

### Zstandard：仍用相同的 CSV，配置字典、策略和并行编码

`zstd-bytes` 压缩的是 CSV 按类型读取后排列的字节。[现有运行记录](../results/typed-byte-csv-v1/summary.json)中，`uint64-4var-clean-05mb.csv` 的同一 1,025 行窗口，四列值占 32,800 字节，保留时间戳后占 41,000 字节。[现有 C++ 实现](../Build_Rewrite_Source/Unique_Selected_Compression_Rewrite/fix_ReWrite/lzbench-native/src/extended.cpp)已经设置并读取 Zstd 的 `strategy`、`workers`、`job_size` 等参数，公开入口通过 C/C++ 调用同一原生库，读取生效配置和实际作业计数。`execution.stages.encode.native_workers` 明确选择单帧执行；`0` 和正值使用相同的输入帧范围。既有默认 64 KiB 帧方案单独统计。

| 用户要选择什么 | 如何执行并确认生效 |
|---|---|
| 压缩级别与策略 | 从同一 CSV 产生相同字节，传入原生压缩上下文，记录请求值和库读回值；解码并逐字节核对。更换策略不保证每份短输入都产生不同字节。 |
| `dictionary.mode`：不用、训练、复用 | 训练配置给出 CSV、列顺序、字节排列、多个训练样本边界和目标字典大小；复用配置指定字典文件。用 `ZDICT` 训练，在不重叠的测试窗口编码，由独立解码上下文加载同一字典恢复。训练时间、字典字节、帧大小、首次交付与复用成本分别记录。 |
| `job_size_bytes` 与编码 `native_workers` | 在一个持续的编码会话中提交足以产生多个作业的字节；按所选库的约束检查大小并读回实际值。分别测串行、短输入、长输入。已有[原生专项](../results/zstd-native-routes-preflight-v1/records.json)观察到长输入产生 5 个作业、2 个实际编码 worker；公开 CSV 测试应独立记录自己的结果。 |

两套 CSV 都可以使用。选择 `little-endian-c` 或包含时间轴的 `little-endian-tv-row` 后，在同一组策略比较中保持字节布局不变。单帧解码不继承编码端的线程数；分别解码多份独立帧时，记为外部并行。

### Titchy 流式配置

#85 的 `params.titchy_operation` 支持 `batch` 和 `stream`。`stream` 在批量结果之外，从同一 CSV 窗口调用 `titchy_stream_push`、`titchy_stream_finish`、`titchy_stream_pop`、`titchy_stream_decode_packet` 以及编码器和解码器重置操作。`params.titchy_options` 中的 chunk、split、字节序、阈值和活动字典上限同时用于批量和流式入口。预设为 `configs/presets/85/titchy-stream.json`。

### Zstandard 字典训练与复用

#40 的 `params.zstd_dictionary` 支持 `operation=train-reuse`。该操作要求输入字节数至少为 32,768，由 C11 字节适配器执行固定训练窗口、字典生成、带字典编码、重新加载解码以及错误字典和缺失字典检查。运行结果记录训练字节数、测试字节数、字典大小、字典标识、帧标识、训练和编解码耗时。

预设为 `configs/presets/40/zstd-dictionary.json`。字典测试结果单独记录在 `rounds[].zstd_dictionary`，不改变默认无字典 Zstandard 结果。

### HIRE：通过 typed 入口配置层级和误差参数

#81 和 #82 提供 `params.hire_options`，字段为 `epsilon`、`block_values`、`start_level` 和三个 `decode_requests`。范围分别遵循 C11 头文件：ε 为 1/4096–0.5，块长为 2–4096 的二次幂，起始层不超过块长的对数。参数传入 `hire_c_encode` 或 `hire_c_mv_encode`；恢复过程使用同一组请求层级，并将帧中的有效块长和 ε 交给独立检查。默认值保持 ε=0.005、块长=4096、起始层=0、请求 `[0.005, 0.02, 0.1]`。

### ZFP 数组：通过 typed 入口调用 `zn_array_*`

#31 提供 `zfp-array-v-f64` profile。`params.zfp_array` 包含 `mode`、`parameter`（固定 15.875）和 `cache_bytes`，运行过程覆盖数组创建、点读取与写入、范围读取与写入、flush、缓存、导出、独立导入恢复。值列和带时间戳后删除时间轴的 CSV 结果保存在 [`typed-zfp-array-csv-v1`](../results/typed-zfp-array-csv-v1/summary.json)，命名预设为 [`configs/presets/31/zfp-array.json`](../configs/presets/31/zfp-array.json)。

## 6. 接入位置、结果记录与完成条件

1. **登记参数和默认配置。** 以[选版清单](../configs/selection_manifest.json)为全集，从[现有 CSV 成功记录](../results/typed-csv-selection-coverage-v1.json)提取每个选版的首选设置。把已有固定值、原生可调值、仅框架可调值分开。涉及缺少的原生功能时先补实现：例如 fABBA 按原片段重建不能仅增加配置名；QABBA 的聚合训练分支及量化位数可先接现有 C 接口，而多序列共享码本还需要保留每条序列的边界。
2. **让检查和执行共用一份解析结果。** 在[typed 输入](../basebench/typed_input.py)接受规定的字段，由[功能登记及兼容检查](../basebench/codec_profiles.py)解析参数、检查输入与操作，再将同一份有效设置交给[运行入口](../basebench/typed_benchmark.py)和 C/C++ 适配器。显式指定未知键、无效枚举、超范围值、错误操作或互斥模式均须拒绝。主机条件不能静态确定时报告待运行时检查；明确指定的后端不可用时不改用其他后端出成绩。#11 Pcodec 的 binary16 `dict/conv1/wrapped` 是现成的回归用例：在 C 入口支持前，检查不能返回可执行。
3. **保存运行所需的信息。** 除选版、版本、输入档、预设和操作外，保存原始请求、合并后的设置、原生端实际采用的值、输入类型与行列窗口、保留或删除的时间轴、模型／字典依赖、分块与状态策略、请求及实际线程和 SIMD 后端。原生端有查询接口则读回；否则根据帧头、作业数、块边界或测试时可观察的调用结果验证。将配置值写入报告本身不能证明原生代码使用了它。
4. **先验证 ELF 和 Zstandard，再推广到其余家族。** 使用 `codec-input-fixtures-v2` 与 `codec-input-fixtures-v2-with-timestamp` 中的 CSV。每个选版至少运行其首选配置；每个新增预设均须有可复跑的公开入口示例。每个开放参数覆盖默认值、一个有意义的非默认值、适用边界和所需的无效配置；涉及状态、并行或耦合参数时增加相应组合。家族批量测试同时检查共同修改生效、单项覆盖只影响指定成员，以及不适用项在构建前被识别。
5. **分别验证行为与性能。** 无损操作检查值及所选时间轴的精确恢复；有损操作按原始单位逐列检查质量；查询、训练、流式和分层解码检查其各自输出。确定性码流与上游对照，必要时双向解码。分别记录读取、布局转换、原生编码／解码、外部调度和端到端墙钟时间。比较时固定输入、交付内容、质量目标、资源和调参预算；默认成绩和调参成绩分开，测试窗口不参与挑选最佳参数。

**当前公开执行选项**见[执行配置说明](codec-profile-usage.md#并行执行配置)。`codec-profiles` 按选版、输入档与操作列出可选项；`check-typed` 检查输入与资源，`run-typed` 保存实际执行结果。专项操作及设备限制见[逐选版差异](Other/05-逐选版原生功能差异与待验证项.md)。

**完成的标志**是用户可以发现可用参数，直接运行任一选版的默认配置，改变家族共同设置或某个变体设置，并从结果中确认原生实现实际执行了什么。每个选版都应能解释同一份线程与 SIMD 请求：支持的操作运行并报告实际使用情况，不适用的操作给出具体原因。

## 10. 字节选版公开参数登记

#32–#39 的 typed 配置使用 `params.byte_options`，参数只在对应选版中出现，并由 `check-typed` 与 `run-typed` 共同检查后传入 C/C++ 实现：

| 选版 | 可选字段 | 默认值 | 原生执行位置 |
|---|---|---|---|
| #32 Brotli | `level`、`window`、`mode`、`lgblock`；`brotli_dictionary.operation` | `5`、`22`、`0`、`0`；`reuse` | `BrotliEncoderCompressStream` 会话；`bb_brotli_dictionary_capture` |
| #33 Bzip2 | `level`、`work_factor`、`small` | `9`、`30`、`0` | `BZ2_bzCompress`/`BZ2_bzDecompress` 会话 |
| #34 DEFLATE | `level`、`variant`、`acceleration` | `6`、`0`、`1` | libdeflate raw block |
| #35 LZ4 | `level`、`variant`、`acceleration`；`lz4_operation`；`lz4_continuation_options.mode` | `0`、`0`、`1`；`batch`；`fast` | LZ4 fast 或 HC block；`bb_lz4_continue_capture` |
| #36 LZSSE2 | `level`、`variant`、`acceleration` | `0`、`0`、`1` | LZSSE2 optimal block |
| #37 LZSSE8 | `level`、`variant`、`acceleration` | `0`、`0`、`1` | LZSSE8 optimal 或 fast block |
| #38 Snappy | 无可调压缩参数 | 固定 raw block | Snappy raw block |
| #39 XZ/LZMA2 | `level`、`preset`、`threads`、`check`、`dict_size`；`xz_options.memory_limit`、`block_size`、`filter`、`distance`、`offset` | `6`、`6`、`1`、`4`、`0`；`536870912`、`0`、`none`、`1`、`0` | liblzma 多线程 frame 会话；`bb_xz_options_capture` |

`variant` 的含义按选版解释：LZ4 中 `0` 为 fast、`1` 为 HC；LZSSE8 中 `0` 为 optimal、`1` 为 fast。#34、#36、#37 保留字段以维持字节选版配置结构，实际有效范围由兼容检查确定。#38 的 Source 接口没有相应压缩级别、字典训练或内部线程设置，因此保持固定配置。

已提供命名预设：`brotli-quality-9`、`bzip2-level-9`、`deflate-level-9`、`lz4-hc-9`、`lz4-continuation`、`lzsse2-level-9`、`lzsse8-fast` 和 `xz-preset-9`；#32 另提供 `brotli-dictionary`。每个配置均使用 CSV typed 入口完成编码、解码、原始字节恢复和参数写入结果报告。


## 11. 熵编码选版公开参数

#28 FSE 和 #29 Huff0 使用 `params.entropy_options`：`max_symbol` 范围为 0–255，`table_log` 为 0 或 5–12。参数进入 `entropy_port::Options`，编码和恢复结果仍使用 FEC1 帧及独立块目录。#30 ZLIBH 的当前原生接口不接受这些参数，因此保留固定配置。命名预设为 `fse-table-log-9` 和 `huff0-table-log-9`。


## 12. CAMEO 选版公开参数

#44–#47 使用 `params.cameo_options` 的 `lags`（1–256）、`hops`（1–256）和聚合变体的 `kappa`（1–64）。#44/#46 固定 `kappa=4`，ACF 阈值固定为 0.01。参数传入 `cameo_encode_ex`；#46/#47 的候选评分使用 `execution.stages.encode.native_workers`。命名预设为 `cameo-lags-12` 和 `cameo-agg-kappa-8`。

## 13. COF 点简化与 DCT 参数

#48–#51 使用 `params.cof_options`：

| 选版 | 字段 | 默认值 | 范围 | 原生入口 |
|---|---|---:|---:|---|
| #48 VW、#49 PIP、#50 TP | `lags` | 16 | 1–256 | `bb_cof_capture_options` 的 ACF 滞后数 |
| #48 VW、#49 PIP、#50 TP | `acf_threshold` | 0.01 | `(0, 1]` | `co_options.acf_threshold` |
| #51 SWAB | `swab_error` | 0.5 | `>0` | `co_options.swab_error` |

`check-typed` 与 `run-typed` 使用同一份设置。实际 COF1 帧中的阈值和滞后数会被读取并写入运行结果；质量检查在原始序列上计算 ACF，滞后数和误差阈值均从交付帧读取。CSV typed 参数测试已覆盖非默认值和原生帧字段。

#53 DCT 使用 `params.spectrum_options.fraction`，默认值为 `0.9`，范围为 `[0, 1]`。该值传入 `bb_cof_capture_options` 的 `fraction`，并写入 COF1 帧；`int(n*fraction)==0` 时保留空系数前缀的行为保持不变。#52 DFT 的 typed TSF1 路径继续使用固定的 256 行分块和低频保留规则；可配置 TSF2 仅通过已有专项配置运行，不在 typed 公共参数中伪装成同一帧格式。

## 14. TSF1 变换与近似算法参数

#54–#62 使用 `params.tsf1_options`。设置进入 `ts_c_encode_ex` 的 `ts_options`，并以 TSF2 帧保存实际值；省略该对象时继续使用历史 TSF1 固定路径。

| 字段 | 默认值 | 范围 | 作用 |
|---|---:|---:|---|
| `block_rows` | 256 | 1–65536 | 变换块和尾块行数 |
| `keep_fraction` | 0.125 | 0–1 | PAA、频域和小波系数保留比例 |
| `level` | -1 | -1–16 | 小波层数；-1 使用完整层数或 WaveletPacket 的默认层数 |
| `norm` | 1 | 0–2 | 变换归一化；Haar 和阈值变体固定为 1 |
| `epsilon` | 0.001 | 0–1e20 | PMC-MR、DWT-hard、DWT-soft 的原生拟合或阈值参数 |

适用选版为 #54–#62。`check-typed` 会检查变体与参数组合，`run-typed` 通过 `ts_c_encode_ex`、`ts_c_decode_ex` 完成 TSF2 编解码和恢复。默认配置继续保留 TSF1 历史结果；`tsf1-tuned` 预设已为 #54–#62 提供。

### 已提供的 COF/DCT 预设

- `configs/presets/48/cof-lags-8.json`
- `configs/presets/49/cof-lags-8.json`
- `configs/presets/50/cof-lags-8.json`
- `configs/presets/51/cof-swab-error-0-25.json`
- `configs/presets/53/dct-fraction-0-5.json`

### Titchy 配置

#85 Titchy 使用 `params.titchy_options`：

| 字段 | 默认值 | 范围 | 原生结构字段 |
|---|---:|---:|---|
| `samples_per_chunk` | 4 | 1–7 | `titchy_config.samples_per_chunk` |
| `chunks_per_split` | 1000 | 1–65535 | `titchy_config.chunks_per_split` |
| `endian` | 0 | 0 或 1 | `titchy_config.endian` |
| `threshold` | 0.25 | 0–1 | `titchy_config.threshold` |
| `max_active_bytes` | `2^64-1` | 0–`2^64-1` | `titchy_config.max_active_bytes` |

`bits_per_sample` 对 binary64 位模式固定为 64。批量 typed 入口会使用同一份设置调用 `titchy_c_encode`、`titchy_c_decode`，并从 TCHY 帧头读取实际 chunk、split、endian、阈值和字典上限。预设为 `configs/presets/85/titchy-chunk-3.json`。


### XZ 过滤器配置

#39 的 `params.xz_options` 允许用户选择内存限制、块大小和过滤器。当前公开过滤器为 `none`、`delta` 和 `x86`；Delta 使用 `distance`，BCJ 使用 `offset`。过滤器配置通过独立的原生会话执行，编码和解码使用相同的实际参数，并在结果中保存 `encoder_memory_bytes`。


### ABBA/fABBA 参数配置

#41 和 #42 使用 `params.abba_options` 公开 C11 `af_options`。字段包括容差、聚类范围、排序方式、最大段长以及长度和增量位宽。#41 的 `scl` 可取非负值，#42 要求正值；fABBA 使用 `norm=2`。`patched_reconstruction` 与参数化普通编码分开运行。
