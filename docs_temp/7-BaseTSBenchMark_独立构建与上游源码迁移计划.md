# BaseTSBenchMark-Single 独立重写计划

**在 `/home/fzg/PycharmProjects/BaseTSBenchMark-Single` 从空目录编写独立的 BaseBench。** 新项目只负责读取数据、处理输入、调用指定的压缩算法、解压本轮产生的字节、检查恢复质量并报告性能。默认算法范围为现有的 82 个选项、29 个原生工程。复用实际编解码实现和必要的适配代码，重新编写运行器、构建入口、配置和产品测试。

旧项目 `/home/fzg/PycharmProjects/BaseTSBenchMark` 提供选版材料，并在迁移期间承载原生 Source 对照测试。新项目不创建 `Source/`，不归档上游快照，不收录上游对照测试、对照程序或其工具链。新项目交付后，构建、测试和运行均不访问旧项目。

## 1. 独立交付的边界

### 算法功能与类型转换的来源（适用于所有算法）

**Single 只实现所选交付范围内、能在 `Build_Rewrite_Source/Selected_Compression_Rewrite/Source/` 对应版本的上游仓库中定位的算法行为。** 这条规则同样适用于已接入的算法、正在迁移的代码和今后新增的算法，覆盖默认模式、可选模式，以及适配器内部自动执行的步骤。依据 `SOURCE_LOCK.json` 查找算法主仓库和作者配套仓库，按具体入口及其调用的实现确定可接受的输入、转换顺序、操作语义、输出格式和恢复方式。上游提供多个操作时，只能按作者实际实现的组合公开为一个算法功能。

**代码可以从 `Unique_Selected_Compression_Rewrite` 和旧 `BaseTSBenchMark` 复用，算法能力不能从这两个工程继承。** 迁入已有实现或重新编写实现时，都须说明对应的上游文件、函数及适用条件。旧接口能接收的类型、已有配置和示例、重写版之间可互读的码流，只能说明本地实现的行为。仅在本地存在的功能、输入类型或转换，不进入算法注册表、命令行、预设、实验脚本及原生性能报告；已经接入的也应移除，包括未作为配置项公开、但会在编码前或解码后自动执行的转换。

**框架负责把用户选定的数据交给算法，不扩大算法的输入域。** CSV/TXT/NPY 读取、窗口选择、独立任务的外部并行、阶段计时与资源记录由 BaseBench 提供。读取器按文件声明解析数据；适配器可以按上游接口准备缓冲区，但须保留元素值、位型、形状和逻辑顺序。凡改变输入类型、精度、缺失值、样本数量或时间轴的处理，以及解码后对应的逆转换，均须有该上游入口的实现依据。转换可逆、恢复值正确或耗时单独记录，均不能使本地转换成为原生功能。独立恢复所需的实验元数据与原生载荷分别保存和计量。

### 交付物与平台

- **运行交付物**面向 Linux x86-64，包括启动程序、Python 解释器及用到的标准库、时区数据、已编译的编解码器和它们需要的非系统运行库。用户指定输入与输出目录后即可运行；机器无需安装 Python、Conda、NumPy、编译器或特定压缩库，不访问网络。随包样例可在没有用户数据的机器上直接运行。
- **源码交付物**包括完整运行器、所有启用目标的源码、头文件、构建说明、随附的离线构建工具和许可证。开发目录体积允许大于运行包；编译器、链接器、CMake、构建程序、sysroot 及构建脚本实际调用的工具只进入开发目录。工具应使用可搬移的发行形式，不能复制带有原 Conda 前缀的环境后假定可用。运行包由同一源码项目生成。
- **平台要求**明确列为 Linux 内核、目标架构和发行包声明的系统装载器及 libc ABI。OpenMP、C++ 运行库等实际新增依赖随包提供。默认二进制使用声明的通用 CPU 指令集；AVX2 等后端按主机能力选择和记录。普通运行不要求 GPU。输入数据是用户提供的实验对象；随包示例、预设或模型不得指向用户主目录。

## 2. 现有项目盘点及取舍

已递归盘点当前目录中的文件，解析 `basebench/`、`tests/`、`tools/` 的 Python 模块，并按实际命令入口、配置、原生构建目标和输出文件核对职责。以下数量描述现有项目，不作为新项目的文件数目标。

| 现有位置 | 当前内容 | 对新项目的处理 |
|---|---|---|
| `basebench/` | 271 个 Python 源文件。`__main__.py` 调用 `cli.main()`；`cli.py` 同时管理编译、历史实验、专项检查与恢复。类型化执行另在 `typed_benchmark.py`。 | 提取输入规则、参数、有效适配器调用和计时方法；不整体导入旧包及其专项检查。 |
| `adapters/native/`、`patches/native/` | 84 个 C/C++ 实现、头文件和包含文件，5 份构建时补丁。 | 逐目标收录实际调用的入口和传递包含文件；将正式采用的补丁合入新项目源码。仅用于记录内部事件、上游互操作或历史审查的驱动不迁入。 |
| `Build_Rewrite_Source/` | 约 6.4 GiB。`Unique_Selected_Compression_Rewrite` 含选定实现和独立发布版本；`Selected_Compression_Rewrite/Source` 含上游快照。 | 以 Source 确定算法功能，从选定工程复用符合上游行为的实现，导入编译、运行所需的代码及许可证；新项目不保留旧根目录、发布归档副本或整个上游树。 |
| `configs/` | 600 个 JSON、1 份 CSV，包含选版、参数预设、并行配置、套件和历史实验。264 处 `source_root` 指向旧绝对路径，另有 8 处指向旧构建目录，117 处以源码目录解析数据。 | 从 `selection_manifest.json`、`presets/`、`parallel/`、`suites/` 提取仍适用的设置。重写可运行示例；新配置中只指定算法、输入、参数与执行条件。 |
| 旧项目 `datasets/` | 约 3.4 GiB，含 `Forecast_TS/`、`univariate/`、`native-telemetry/` 及三组类型化数据目录。 | 迁移期间仅按需选取输入样本或历史核对材料；新项目运行不依赖旧项目的数据目录。 |
| 新项目 `datasets/` | `/home/fzg/PycharmProjects/BaseTSBenchMark-Single/datasets/codec-input-fixtures-v2/` 与 `codec-input-fixtures-v2-with-timestamp/` 已提供算法输入测试数据，分别覆盖无时间轴和带时间轴场景。 | 迁移测试可直接使用这两组数据。可按格式、类型或时间轴等用途调整 `datasets/` 内部目录结构，并同步更新测试、示例配置及文档中的相对路径；保留数据内容及其类型、列和时间轴含义。运行样例所需数据随新项目交付。 |
| `results/`、`results_origin/`、`decode.out` | 已有实验记录、日志、表格、样本、模型及临时输出。部分旧配置直接读取 `results/.../model.json`。 | 迁移期间可读取其中适用的验证记录、输入和样本；新项目运行不依赖旧结果目录。模型通过新项目的训练命令生成，或由用户明确提供；示例若需模型必须可在本项目内生成。 |
| `tests/`、`pytest.ini` | 267 个 Python 源文件，另有 `native/`、`reference/`、`fixtures/`；本地往返测试与 Java、Go 等对照测试混合。 | 新写基准程序自己的输入、编解码、误差、计量和命令行测试，使用标准库 `unittest`。原有对照脚本留在旧项目，从外部调用 Single 本次构建的实现；独立交付包只运行自身测试。 |
| `scripts/`、`tools/` | 一个套件启动脚本和 16 个按算法或输入组织的 Python 批处理脚本。 | 单项与批量实验共用 `bin/basebench`，另提供按任务、数据集和算法组织的 Shell 实验脚本，具体配置与交付要求见第 5.3 节。 |
| `README.md`、`docs/` | 使用说明、输入设计、运行流程、上游对照、历史报告。 | 依据当前《BaseTSBenchMark 压缩运行流程说明》编写新的运行与构建说明，文档示例使用新项目自带的数据。 |

## 3. 新项目结构与模块接口

**现有文件集中在少数目录，而同一个功能的实现又分散在多处。** `basebench/` 直属的 271 个 Python 文件没有按职责划分子包；`cli.py` 有 6,765 行，包含参数解析、CMake 构建、算法调用和报告生成。`adapters/native/` 的 84 个文件、`tests/` 顶层的 267 个 Python 文件以及 `configs/` 顶层的 379 个 JSON 都需要按名称查找。以 ELF 为例，输入模式在 `codec_profiles.py`，目标映射在 `plugins.py`，调用与恢复分别涉及 `typed_benchmark.py`、`elf.c` 和 `typed_elf_transmit.c`，实现与头文件又在另一个工程。迁移时按运行职责和原生构建目标归档，保留选项编号与具体工程的对应关系。

**两个参考项目提供了不同的组织方式：**

- 本地 [lzbench 的 Makefile](/home/fzg/PycharmProjects/temp/lzbench/Makefile) 汇集 `mk/<codec>.mk` 中各算法的构建规则；`bench/` 放置运行器、算法调用入口和线程池，`lz/`、`lz+entropy/`、`bwt/` 等目录容纳实际实现。Single 采用每个原生工程自行声明构建目标的方式，沿用 CMake；算法实现、私有依赖和本项目专用适配器在该工程目录内可一并找到。
- 本地 [TFB 的 pipeline.py](/home/fzg/PycharmProjects/temp/TFB/ts_benchmark/pipeline.py) 调用 `data/`、`models/`、`evaluation/` 和记录模块，报告位于 `report/`，各具体模型位于 `baselines/<模型>/`。Single 按时序压缩的实际步骤划分 Python 子包，让命令入口只负责分派。两个参考仓库均不作为源码、构建或运行依赖。

**建议的目录树。** 下图展开 ELF 和 lzbench 两个实际构建工程，其余工程按第 4 节清单采用相同归属原则。目录树表示职责和路径；只有出现相应源码、配置或用例时才建立子目录。

```text
BaseTSBenchMark-Single/
├── README.md
├── bin/basebench                       # 定位随包解释器，启动命令行
├── basebench/
│   ├── __main__.py、cli.py              # list、check、run、train、recover、suite、report
│   ├── inputs/                         # 文件解析，保留原始窗口
│   │   ├── text.py、npy.py               # CSV/TXT 共用文本解析；NPY 保留 dtype
│   │   └── window.py                    # PreparedInput、行窗口、列与时间轴
│   ├── profiles/                       # 读取选版登记，解析参数及原生输入条件
│   │   ├── registry.py
│   │   └── prepare.py                   # check 与 run 共用；实际转换交给原生适配器
│   ├── runner/                         # 单次实验的执行与恢复
│   │   ├── native.py                    # 加载已安装的库并调用登记的 ABI
│   │   ├── run.py、train.py、recover.py
│   │   └── parallel.py                  # 独立任务、CPU 预算与亲和性
│   ├── metrics/                        # stages.py、quality.py、sizes.py
│   ├── suite/                          # 批量配置展开与任务调度
│   └── report/                         # 从本次 records.json 生成表格与汇总
├── native/
│   ├── CMakeLists.txt                  # 显式加入原生工程，统一安装库
│   ├── adapters/                       # 仅放跨工程共用的 ABI 声明与布局实现
│   │   ├── include/                    # 公共结构、类型及缓冲区所有权声明
│   │   └── layout/                     # 通用列提取、交错布局和 SIMD 实现
│   └── codecs/                         # 一个实际工程一份源码，按实现家族分组
│       ├── xor/elf-selfstar-native/     # 选项 1–4 共用
│       │   ├── CMakeLists.txt
│       │   ├── include/selfstar.h
│       │   ├── src/                     # selfstar.c、powers.h
│       │   ├── adapter/                 # 块接口、f32 接口、逐值传输接口
│       │   └── licenses/
│       ├── bytes/lzbench-native/        # 选项 32–40 共用
│       │   ├── CMakeLists.txt
│       │   ├── include/、src/、adapter/
│       │   ├── vendor/                  # sources.cmake、config/ 及实际内核
│       │   └── licenses/
│       └── models/abba-family-native/   # 选项 41–43；其他家族同理
├── configs/
│   ├── codecs/                         # 每工程一份登记，含稳定 ID、版本、模式与操作
│   ├── presets/<选项编号>/              # 常用算法参数，引用登记中的模式
│   └── suites/                         # 可复用的批量实验与并行设置
├── datasets/                           # 迁移与产品测试使用的算法输入数据
│   ├── codec-input-fixtures-v2/         # 无时间轴测试数据
│   └── codec-input-fixtures-v2-with-timestamp/ # 带时间轴测试数据
├── examples/                           # 用户可直接运行的完整配置
│   ├── data/                           # 从 datasets 选取的小型 CSV、TXT、NPY 示例及必要说明
│   └── elf-f32.json、qabba-train.json、suite.json
├── tests/                              # Single 自身测试，按被测职责查找
│   ├── inputs/、codecs/、runner/、metrics/、suite/
│   └── cli/                            # 运行包的命令行及独立恢复用例
├── scripts/
│   ├── README.md                       # 按实验目的列出脚本、配置和输出示例
│   ├── build.sh、package.sh、test.sh     # 开发目录使用
│   ├── experiments/                    # 单项实验：任务 / 数据集 / 算法或选版
│   │   ├── univariate/values-v2/elf.sh
│   │   ├── multivariate/values-v2/sprintz.sh
│   │   ├── timestamped/timed-v2/mix-piece.sh
│   │   └── bytes/values-v2/zstd-levels.sh
│   └── workflows/                      # 组合实验与结果处理
│       ├── run-selections.sh、compare-formats.sh
│       ├── train-and-run-qabba.sh、recover-sample.sh
│       └── profile-stages.sh、report-suite.sh
├── docs/                               # 构建、配置、算法接入和计量说明
├── licenses/                           # 分发许可索引与公共组件许可
├── runtime/                            # bin/ 解释器、lib/ 及所需运行数据
├── toolchain/                          # 离线开发工具，仅源码交付物需要
├── build/                              # 生成：按工程分开的编译产物
├── dist/                               # 生成：可搬移的独立运行包
└── runs/                               # 示例输出位置，可由 --output 替换
```

**实际迁移时的文件归属：**

1. `typed_input.py` 的文件解析与窗口表示放入 `inputs/`；`codec_profiles.py`、`plugins.py` 的静态选版信息按工程写入 `configs/codecs/`，Python 的解析和检查放在 `profiles/`。登记以选项 ID、版本、模式和操作定位实际目标与入口，算法分类只用于组织目录和选择实验，不靠扫描目录名推断可用能力。
2. `typed_benchmark.py` 中调度、库加载和恢复归 `runner/`，质量、字节和阶段资源统计归 `metrics/`；`cli.py` 的构建部分交给 `scripts/build.sh` 与 `native/CMakeLists.txt`。`suite/` 调用同一个单项运行器；`report/` 只读结果，不导入原生库。
3. `adapters/native/elf.c`、`typed_elf32.c`、`typed_elf_transmit.c` 中实际使用的入口归 `native/codecs/xor/elf-selfstar-native/adapter/`；`bytes_features.cpp` 及其私有 `.inc` 归 `native/codecs/bytes/lzbench-native/adapter/`；`typed_layout.c` 归 `native/adapters/layout/`。每个工程的 `CMakeLists.txt` 声明内核、适配器和私有包含目录。内部有多种编码器的工程（如 lzbench）保持其 `vendor/` 相对布局；同一选项存在不同实现版本时，在所属工程内分目录并声明独立构建目标。
4. 预设只记录可覆盖参数；`examples/` 提供可执行的配置及相对数据路径；实际测量输出由 `--output` 指定。`tests/codecs/` 按工程或家族组织本地编解码用例。迁移时沿用的上游对照脚本、历史数据与结果保留在旧项目，不进入上述目录树。
5. 构建输出写入 `build/`，发布时把算法库和适配库安装到运行包的 `runtime/lib/`；运行包包含启动程序、Python 包、登记配置、示例、用户实验脚本及其引用的数据、使用说明、运行库及许可证，不含构建缓存、开发工具或历史运行结果。发布检查在另一目录启动 `dist/` 中的包，执行一次 `list`、ELF 样例和独立恢复，确认程序没有引用源码树或编译目录的绝对路径。

| 新模块 | 可参考的现有实现 | 输出与调用关系 |
|---|---|---|
| `inputs` | `typed_input.load`、`PreparedInput`、`npy_header`、`typed_fixtures.py` | 读取 CSV、TXT、NPY；返回值缓冲区、dtype、列名、形状、缺失标志和可选时间轴。现有 NPY 读取器可用标准库实现，保留其支持的格式范围。 |
| `profiles`、`prepare` | `plugins.py`、`codec_profiles.py`、`typed_config.normalize`、`typed_benchmark._prepare_typed` | 将选项及参数解析为具体实现，检查类型、布局、维度和时间轴；输出实际执行参数及转换说明。`check` 与 `run` 共用该判断。 |
| `runner`、原生适配器 | `typed_benchmark._typed_spec`、`_run_single`、`native_recover`、各 `typed_*.py` 的实际编解码部分 | 加载已安装的局部库；准备本轮状态，编码得到帧及必要元数据；用新解码状态恢复。能独立解码的帧不传入原始值；需要外部模型、形状或块长的格式明确保存这些输入。 |
| `metrics`、`report` | `typed_benchmark.py` 中字节统计、单调时钟、误差及结果写入 | 区分输入文件、实际送入算法的字节和完整可解码表示。只有成功生成并校验的结果进入性能汇总。 |
| `suite` | `suite.cases`、`run_suite`、`typed_parallel.py` | 展开数据、选项、参数和行窗口；逐任务复用 `runner`，分开记录本次失败、输入不兼容与成功任务。纯报告读取本次结果，不触发构建或重跑。 |

### 3.1 每个 codec 的原生输入与转换

参考[文档 6《Source 原生输入契约与适配实现指导》](6-BaseTSBenchMark_Source原生输入契约与适配实现指导.md)定位候选入口，再以 Source 中的实际实现确定原生输入。判定单位为**选版、输入模式和操作**。依据是指定版本原实现实际执行的入口、调用顺序和参数。旧 C ABI 能接收某种缓冲区，只说明该实现可以被调用；其内部格式、范围检查和辅助转换需逐项与原入口核对。

在新项目的 `configs/codecs/` 中登记各模式的 `source_contract`，包含以下可直接用于实现和测试的内容：

- **入口与输入域：** 原实现版本、变体、函数，本项目对应的 C/C++ 入口；dtype、符号和位宽、特殊值、列组织、时间轴单位与顺序、缺失语义、行数与尾块条件。来源仅能定位到本地快照时（如文档 6 对 #86 至 #88 的说明），登记快照或作者材料及可确认的行为。
- **转换与恢复：** 按原入口的执行顺序列出每一步转换、参数来源、计算精度、溢出条件、可逆性，以及解码后如何恢复原始域。记录实际需要保存的偏移量、列目录、字典、码本、时间轴和模型。对有损转换登记原定误差或质量目标。直接接收原值的选版登记为直接输入。
- **状态与输出：** 分别登记编码、解码以及本项目实际交付的训练等操作；注明批量或流式、首次可恢复输出、`finish` 和跨块状态。明确区分算法载荷、原生格式与本项目为了独立恢复增加的外层字段。

`inputs.load` 按文件声明解析 CSV、TXT、NPY，为选定窗口生成 `PreparedInput`，保留原始列、dtype、行序、缺失标志和时间轴。`prepare` 根据登记选择适配器，检查可行性；算法规定的平移、缩放、量化、布局、模型准备和逆转换由对应 C/C++ 实现执行。复制到连续缓冲区时保留元素的值、位型和次序。对于只接受字节的 codec，原生输入域就是字节串。若基准另行将数值表序列化为字节，则单列为表序列化实验，记录布局、时间、恢复 schema 及字节数，不能据此登记该 codec 原生支持数值表。框架自行填补缺失值、降低精度、丢弃时间轴或拆列，不作为原生模式的自动补救措施。

`check` 和 `run` 共用判定：文件读取失败为 `read-error`；原入口拒绝该输入为 `source-input-reject`；需要原生适配时列出 `adapter-required` 及具体步骤，已实现则执行；已确认原实现支持而本地未实现的操作记为 `native-implementation-gap`，列入该选版本次迁移的实现任务。补齐 C/C++ 实现、接入 `check` 和 `run` 并按第 3.3 节复测；完成前该操作不计性能，选版迁移保持未完成。若某项限制仅来自旧重写版，标记为 `rewrite-only-reject` 并修正 Python 检查与 C/C++ 入口。无法定位到对应 Source 实现的模式不注册、不执行。

### 3.2 有代表性的实现与测试

NeaTS 和 LeaTS 按上游整数入口接收数据；重写版的 binary64 位拆分不构成浮点输入模式。LeaTS 的 `operator[]` 对应逐点访问，循环调用它不构成原生区间读取。Sprintz 的原生查询按作者查询入口的返回值验证；普通解码后计算的逐列统计只用于测试。

| 选版 | 原生输入和转换 | 在新项目中检查的结果 |
|---|---|---|
| #14 NeaTS、#15 LeaTS | 同一 `int64` 窗口 `[98, 120, 131]`：NeaTS 按窗口最小值和 `bpc` 计算可逆平移，检查平移后范围；LeaTS 直接输入原值，使用对应入口的模型精度。 | 检查实际送入核心的三个值。NeaTS 保存平移参数并执行逆平移；LeaTS 不做平移。分别测试零、负数和极端整数；对浮点模型产生的恢复误差记录原始域误差，不计为位级无损。 |
| #1 至 #4 ELF 家族 | 批量 `elf-v-f64` 接收单列 `float64` 值，不含时间轴。原实现中 #1、#2、#4 另有逐值传输入口；#3 可逐值加入，但在块结束时才完成编码。 | Single 的块压缩测量使用批量入口。分别用原生块和传输片段核对相应操作，不迁入旧框架的 `elf-transmit-v-f64` 封装。对 #1、#2、#4 补齐已确认的逐值传输能力并单独测试；#3 只检查块结束输出。默认批量实验不调用传输入口。 |
| #83 Mix-Piece、#84 Sim-Piece | 带时间轴时使用原始时间坐标计算分段斜率和恢复值。对单位步长窗口，段内偏移取 `timestamp[j] - timestamp[start]`。 | 测试严格递增的单位步长窗口和带间隔的窗口。若原解码方式会在间隔中补点，与按原行恢复的目标不符，则拒绝该模式；不改用行号。整表所需共享时间轴计入交付字节。 |
| #20、#21 Sprintz Huff0；#58 DST-II | Sprintz 保持 Delta/FIRE 的原生整数通道布局，#20、#21 按作者配套仓库 `lzbench-sprintz-author/upstream/_lzbench/compressors.cpp` 执行后续 Huff0 编码；DST-II 使用 `type=2, norm=None` 对应的未归一化变换。 | 前者对作者入口返回的完整 Huff0 载荷逐字节比较并双向解码；后者检查已知输入的系数和逆变换值。能恢复本地帧不能替代对输入布局或变换定义的核对。 |

### 3.3 迁移时补全原生能力，并用实际码流核对

**每迁移一个选版，先查原仓库对该重写版本已完成哪些验证，直接复用适用的结论和材料，再用 Single 本次构建的产物核对实际迁入的操作。** 以 `configs/source-contracts/selection-source-inventory.json` 和 [逐选版原生功能差异与待验证项](Other/05-逐选版原生功能差异与待验证项.md) 定位入口、已有用例和待查操作。逐项核实是核心缺少实现、C ABI 未暴露操作，还是配置未将参数传入。分别修改所属工程的 `src/`、`adapter/` 或 `basebench/profiles/prepare.py` 中的相应代码。对原实现可接受的输入，不能通过缩小取值范围、改换模型或回退到另一算法来取得通过结果。

**实现来源与验证范围。** 只有参考端实际调用对应 Source 上游入口，或样本由该入口生成，已有结果才可用于确认上游行为。仅与重写版、旧 BaseBench 或修改过的参考程序比较的结果，应注明实际比较对象。 逐项注明直接采用的原作者 C/C++ 核心、移植自其他语言的核心及 BaseBench 增加的适配或封装。原作者源码按版本和实际入口标识；重写实现按已验证的输入、操作和格式描述其与指定原版的一致性。两者都要检查 Single 的公开入口实际传入的数据、调用的目标和交付的字节。

**复用已有验证。** 从[原版对照样本与复验方法](Other/03-原版对照样本与复验方法.md)、[逐选版来源入口与实测依据](Other/02-逐选版来源入口与实测依据.md)及对应的 `results/` 记录查找原版和重写版的版本、操作、参数、窗口以及实际核对过的内容。对未改变且适用条件一致的核心，直接引用既有的输入行为、块边界或互读结论，注明原记录及适用范围。可直接使用已保存的原版输入、压缩载荷、期望输出和解码参数，无需为同一窗口重新生成原版样本。

例如，`results/source-contract/neats-leats-v1/` 已保存输入 CSV、NeaTS 平移结果、两种算法各自的参考输出与配置；用这些材料检查 Single 实际传入核心的整数及恢复值。Gorilla 的留存帧可以交给 Single 解码，LZSSE 的裸块需要同时提供原始长度。若 Single 在确定性格式上产生的载荷与已由原版解码通过的样本逐字节相同，且解码参数和初始状态一致，可直接沿用该样本的原版解码结论，并分别记录本次字节比较与原有解码记录。只保存了摘要性结论、没有可比载荷时，沿用已有分析，按需重新运行相应方向的测试。

复测范围由改动决定：输入适配变更时重查核心接收的值与布局；编码、结束标记、模型或影响输出的编译选项变更时重查受影响的码流与交叉解码方向；仅外层封装变更时可沿用未变内层的验证，检查新封装能否取出相同载荷和所需旁数据。原仓库未覆盖的操作、窗口或解码方向按下述方法补测。正式性能使用 Single 本次运行值。

**测试执行位置。** Source 从旧项目的 `Build_Rewrite_Source/Selected_Compression_Rewrite/Source/` 读取，优先沿用旧项目 `tests/` 的参考程序和比较逻辑。例如 ELF、FPC、Sprintz、变换类分别从 `test_typed_elfstar_source.py`、`test_typed_fpc_source.py`、`test_typed_sprintz_source.py`、`test_typed_spectrum.py` 开始；Mix/Sim 的时间轴使用 `test_mixsim_source_java_timestamp.py`。运行前检查脚本实际调用的两端：若脚本默认编译旧版 `basebench`，在旧项目的测试端改为调用 Single 本次生成的库或命令行程序，并从该程序输出中取得本轮载荷。缺少反向解码或真实数据窗口的用例，在旧测试端补充。测试脚本、Source、比较用的依赖和结果均留在旧项目，Single 不导入这些文件。

**选择数据。** 两端使用同一数据文件、行窗口、列序、dtype、时间单位和参数。按原生入口选样，不为适配同一文件而更改算法输入。以下为首批可直接选用的旧项目数据：

| 适用操作 | 数据与窗口 | 重点检查 |
|---|---|---|
| ELF、FPC 的 binary64 编解码 | `datasets/codec-input-fixtures-v2/float64-1var-clean-05mb.csv`；ELF 取 511、512、513 行，FPC 另取奇数长度及跨 32768 值块窗口 | 对应模式的有效位数、块边界、末块和独立恢复；ELF 传输另按片段比较。 |
| NeaTS、LeaTS 整数输入 | 同目录 `int64-1var-clean-05mb.csv`，另加含负数、零和接近模型精度边界的短窗口 | 比较核心实际接收的整数、平移参数、模型和逆适配后的值；分别检查标量、SIMD 和点查操作。 |
| Sprintz 多通道 | 同目录的 `uint16-4var-clean-05mb.csv`；补测注册入口支持的 `uint8`、低维和通用通道布局 | 保持相同通道顺序，分别检查 #18 至 #21 的完整原生码流、整块及尾块。 |
| 时间轴、训练和真实数据 | 使用 `datasets/codec-input-fixtures-v2-with-timestamp/` 中匹配的列型；Mix/Sim 补充单位步长和不规则轴。以 `datasets/Forecast_TS/ETTh1.csv` 的明确列和窗口完成用户格式 CSV 测试 | 对照时间轴、行数和恢复值；训练与推理窗口不重叠，固定共同的模型、字典或训练条件。 |

其余选版按同样原则选择适合的值域、维度、块长、缺失语义及参数。覆盖纯值 CSV、带时间轴 CSV 和用户格式输入；同一原始窗口另以适用的 TXT、NPY 读取，核对送入核心的值与位型。对于只压缩字节的选版，两端直接接收同一段字节。

**按文档 6 的顺序判定。** 先比较原版和 Single 准备的输入、转换参数及初始状态，再比较输出时机、结束标记、跨块状态和恢复质量。对于共享原生格式的操作，从相同窗口分别按原版输入流程（S1/S2）和 Single 类型化输入流程（B1/B2）准备数据；每组均执行 Source 编码 → Single 解码，以及 Single 编码 → Source 解码。D1 直接比较两端当次生成的原生载荷。固定版本、配置、模型和初始状态后，确定性码流要求长度、有效位和每个已定义字节一致；双向解码成功仍需通过这项比较。输入接口未暴露内部缓冲区时，先核对其可观察的输入与参数，再用共同原生格式交换载荷。

- **按格式确定比较对象。** 将 Single 外层帧、schema 和原生载荷分开核算。FPC 1.1 的奇数长度块只排除最后未定义的控制半字节，其余已定义内容照常比较。格式允许多种合法编码时注明该规则，检查两端互读、状态及恢复结果，单列实际字节是否相同。
- **没有共同外层格式时按层报告。** DFT、DCT 或 LeaTS 的指定原入口若只输出系数、模型或恢复值，则比较频点、系数精度、分段、残差及原始域误差。该项结论写为原语或模型行为一致，不登记为整帧字节一致。原版不可执行或硬件未满足的项目保留未验证状态；只有本地快照时注明所测版本。
- **修正与记录。** 每个选版、模式和操作记录 Source 入口与版本、Single 实际库或程序位置、输入窗口、配置、比较层次、两端长度、双向恢复及 D1 结果。出现差异时定位到输入、编码、帧封装、解码或状态更新，修正后重跑该窗口和相关边界用例。按操作区分直接引用的原仓库结论、使用留存样本完成的本次核对，以及本次重新执行的 Source 对照。跳过或仅做本地往返的项目，不计为已完成双向互读。对照运行不计入正式性能；正式测量在 Single 独立环境中分别报告适配、编解码、逆适配及端到端耗时。

## 4. 原生实现清单与构建安排

下表取自现有 `configs/selection_manifest.json`，列出默认实现，作为新注册表的起点。新注册表记录选项、版本、实际目标、适配入口、输入单位、可用模式和解码所需元数据。编号 22 至 27 不在现有选版范围内；`raw-store` 可作为单独的原样存储比较项，不计入 82 项。

| 选项编号 | 工程 | 当前主目标 |
|---|---|---|
| 1, 2, 3, 4 | `elf-selfstar-native` | `selfstar_c` |
| 5, 6 | `chimp-native-v2` | `chimp_c` |
| 7 | `gorilla-native` | `gorilla_c` |
| 8 | `gorilla-xor2-native` | `gorilla_xor2_c` |
| 9, 10 | `alp-native` | `alp_native` |
| 11 | `pcodec-native` | `pcodec_c` |
| 12 | `serf-xor-fixed` | `serf_xor_fixed` |
| 13 | `serf-qt-fixed` | `serf_qt_fixed` |
| 14, 15 | `neats-native` | `nts_port` |
| 16 | `fpc-burtscher` | `fpc-original` |
| 17 | `tsx-native` | `tsx_c` |
| 18, 19, 20, 21 | `Sprintz-family` | `repaired_codec` |
| 28, 29, 30 | `FiniteStateEntropy` | `reference` |
| 31 | `zfp-native` | `zfp_native_c` |
| 32, 33, 34, 35, 36, 37, 38, 39, 40 | `lzbench-native` | `lzbench_native` |
| 41, 42, 43 | `abba-family-native` | `abba_c` |
| 44, 45, 46, 47 | `cameo-native` | `cameo_c` |
| 48, 49, 50, 51, 53 | `cameo-other` | `cameo_other_c` |
| 52, 54, 55, 56, 57, 58, 59, 60, 61, 62 | `timeseries-native` | `ts_c_core` |
| 63, 64 | `plr-native` | `plr_c` |
| 65 | `apca-repaired-native` | `apca_repaired_c` |
| 66, 67, 68, 69, 70, 71, 72 | `splineop-native` | `splineop_c` |
| 73, 74, 75, 76, 77, 78 | `piecewise-linear-native` | `pl_cpp` |
| 79 | `acd-native` | `acd_c` |
| 80 | `corad-native` | `corad_c` |
| 81, 82 | `hire-native` | `hire_c` |
| 83, 84 | `mixsim-native` | `mixsim_c` |
| 85 | `titchy-native` | `titchy_c` |
| 86, 87, 88 | `tsbenchmark-algorithms-native` | `tba_native` |

**导入方式。** 从 `Unique_Selected_Compression_Rewrite/fix_Release/<工程>/unique-v1/` 的登记归档取出主实现，结合现有 `plugins.py` 的适配器选择和该工程的 `CMakeLists.txt` 确定源码、生成步骤、头文件、数据表、汇编和库依赖。只把选定目标需要的内容放入 `native/codecs/`。使用新项目内的相对路径组织构建；不能仅复制 `.h`、单个适配器或原机器上的 `.so`。按第 1 节核对各版本的上游入口、输入和恢复行为。只有可定位到指定上游实现的操作才登记为 Single 算法功能。Piecewise 选项 73 至 78 使用作者的六种拟合入口，Single 保存分段模型及独立恢复所需的坐标信息。

**需要逐项处理的构建差异：**

- **ELF 与 lzbench。** `elf.c` 调用 `sf_c_*`，保留同一版本的 `include/selfstar.h`、`src/selfstar.c`、`src/powers.h`，编译 `selfstar_c` 再链接适配器。`lzbench-native` 保留 `vendor/sources.cmake`、`vendor/config/` 和各实际启用内核；`bytes_features.cpp` 也需要 Brotli 头文件。注册表中 32 至 40 共用构建目标，但逐项执行各自模式。
- **不同目标形式。** FPC 的 `fpc-original` 是可执行目标，当前 `fpc.c` 还会以重定向文件句柄的方式编译原实现；保留该选版的 FILE 流和按块处理行为。`FiniteStateEntropy` 的实际共享库目标名为 `reference`，供 28 至 30 使用，应随包构建。不能按文件名是否含 `reference` 决定去留。
- **合入运行所需修改。** 分别核对 `pcodec_binary16.patch`、`neats_source_integer.patch`、`qabba_series.patch`、`zfp_worker_observation.patch` 对应的选项，保持各版本可观察的编解码和线程行为。Mix/Sim 工作目录中的 `include/mixsim.h`、`src/alg_c.c`、`src/internal.h`、`src/codec.c` 含时间轴扩展；以归档与这四个文件的差异导入有效实现。通过 83、84 的带、无时间轴输入分别检查。
- **本地构建依赖。** PLR 使用工程内 GMP、MPFR，其 configure、make 和生成的静态库均在构建目录运行。HIRE、CAMEO 及启用 OpenMP 的 ZFP 配置使用随工具链提供的 OpenMP，并将所需运行库打入运行包。pcodec 使用本地 C/C++ 内核；已确认由 Rust 原入口支持而本地缺少的处理，在迁移时补齐对应 C/C++ 操作，并与该 Rust 入口在旧项目中对照。APCA 的普通标量实现不加载原用户环境中的 OpenBLAS。
- **迁移开发环境。** 当前可用的 Conda 环境名为 `tsbench`，迁移期间可用它运行 Python 开发工具和项目测试，例如 `conda run -n tsbench ...`。使用前核对具体命令所需的包和工具是否已安装；构建脚本不得依赖该环境的绝对路径。`tsbench` 仅用于开发与验证，不进入运行交付物，也不改变新项目源码和运行包的独立要求。
- **移除运行时编译。** 除算法库外，预编译 `typed_layout.c` 及实际选用的辅助适配器。旧 `typed_parallel.layout_kernel()` 会在运行时调用 `cc`；新 `runner` 按实际支持的布局后端加载随包库。新项目的 `run`、`recover` 和批量子进程都不得调用编译器。通用构建避免全局 `-march=native`，受指令集限制的目标分别编译并在执行前检查。

## 5. 数据、性能测量与使用方式

1. **解析实验。** 输入配置给出文件、格式、列及顺序、dtype、时间列、时区、缺失值规则和行窗口；实验配置给出 `selection`、`profile`、`params`、`repetitions`、`execution`。配置中数据和模型的相对路径以该配置文件所在目录为起点。输入与输出的命令行参数按调用者的当前目录解析。应用自身的位置与实验数据的位置分开。
2. **保留原输入含义。** 不把所有值转成 `float64`。例如 `uint64` 大整数和二进制浮点的符号零应按原类型传递。多列表记录列顺序、类型和布局；值与时间戳分开处理。只执行第 3.1 节登记的原生转换。无法保持所选窗口及恢复目标时，返回具体原因，不生成该原生模式的性能数据。
3. **执行与校验。** 每次重复按算法需要初始化或重置状态，保留同一流内必要的块间状态。解码本轮实际压缩输出。无损模式按所承诺的字节、值及时间轴比较；有损模式记录相应误差和已声明的容差。QABBA、CORAD 等需要训练的模式分别提供训练输入、生成的模型与推理输入；训练、模型加载和帧内拟合的耗时分别归属其实际阶段。
4. **字节与计时。** `B_in` 取实际送入算法的字节数，另列原始输入量；报告帧字节、必要的块目录和外部元数据字节。压缩率为输入量除以注明范围的输出量；依赖共享模型时单列模型大小和复用条件。跨算法比较同时给出同一原始窗口字节数与完整交付大小之比；平移、布局转换等所需的额外信息计入完整交付。原生编码和解码分别用单调时钟计时，报告重复次数、中位数和 `B_in / 2^20 / 秒数`（对解码注明恢复字节数；与输入量不同时以实际恢复量计算）。解析、预处理、库加载、质量检查和端到端耗时分别记录。构建不进入计时区间。
5. **并行与产物。** 记录实际外部任务数、原生工作线程、CPU 预算、请求与实际指令后端。多列拆分与算法联合编码分别计量；批量吞吐用总输入量除以批次实际经过时间。`records.json` 列出选项、版本、窗口、实际参数、字节、时间、质量和状态。要求保留样本时写出 `sample.bin` 和必要的 `sample.schema.json`，在新进程仅凭本次交付的帧、元数据及声明的模型完成恢复。

### 5.1 原生能力与框架执行方式

按 `selection + profile + operation` 分别登记可接受的列数与布局、是否联合建模、可用的原生线程和 SIMD 后端。编码与解码分别登记。`check` 对照当前硬件说明配置可用性，`run` 记录实际执行方式。多个独立单列任务可以使用框架进程并发执行；其结果归入整表逐列处理和批量吞吐。布局转换即使使用 SIMD，也只在布局阶段报告。要求同步通道或成对坐标的算法不得靠复制输入列来获得单变量成绩。

框架定义的 profile 名称用于选取操作。只有原实现确实支持的输入与操作才登记为原生模式；表序列化、独立拆列等交付方式另列。ELF 的批量与逐值传输分别按第 3.2 节登记，各自计算载荷大小、首次输出及吞吐率。

### 5.2 编码前转换与解码后逆转换的资源测量

每一次**实际执行**的转换都有独立阶段记录，包括平移与逆平移、类型或布局转换、通道交错与拆分、时间轴处理以及恢复原始表结构。`prepare` 给出有序的操作名称；`runner` 在对应 C/C++ 调用或函数内的实际转换边界采集数据；`metrics` 将每次观测写入 `records.json` 的 `performance.stages`。原生算法内部固有的预测、变换、量化及逆运算仍属于算法本体；归属以该选版的原生编解码入口为准。若当前适配器把额外转换和编解码合在一次调用中，应在内部划分测量区间，不将整次调用当作纯编解码。

| 每条阶段记录 | 采集与解释 |
|---|---|
| 操作与执行范围 | 记录正向或逆向、操作名、任务、窗口、重复序号、调用次数和实际线程或 SIMD 后端。一次准备多轮复用时，只记录实际执行的那一次及其复用范围。直接传入且无需转换时标记为直接输入。 |
| 实际经过时间与 CPU 时间 | 用单调时钟记录起止时间及 `wall_ns`。在执行转换的工作线程测量 `cpu_ns`；多线程转换汇总参与线程各自的 CPU 时间。并行任务不使用整个基准进程的 CPU 时间差代替单项消耗。 |
| 数据量与内存 | 记录逻辑输入、输出字节及显式复制的字节，标示原地处理或新建缓冲区。按适配器管理的工作缓冲区分配、释放及复用情况记录该阶段临时空间峰值（字节）；借用输入或复用已有缓冲区不重复统计为新分配。进程峰值 RSS 如另有采集，单独标明其进程范围，不作为某次转换的内存峰值。无法归属的指标注明未测，不填零。 |

默认 `encode_ns` 和 `decode_ns` 及其吞吐率只使用原生编解码区间。另报从原始窗口准备到压缩交付、从压缩输入到原始域恢复的实际经过时间，并保留端到端结果。时间区间重叠时按各自起止时刻统计整体耗时，不把并行阶段的时间直接相加。元数据和模型的必要字节仍计入完整交付大小。

实施时用 NeaTS 的平移与逆平移检查双向阶段均有记录，使用 LeaTS 直接输入作比较；再用多列布局转换检查输入输出字节、原地或分配方式及临时空间。计量测试使用可控时钟分别增加正向或逆向转换时间，确认只有对应阶段和包含它的总耗时增加，纯 codec 时间与吞吐率不变。

拟定的命令接口如下。配置及路径为新项目拟交付的文件；命令在实施阶段运行：

```bash
./scripts/build.sh                         # 使用随附工具编译
./scripts/test.sh
./scripts/package.sh dist/linux-x86_64
./bin/basebench list
./bin/basebench check --config examples/elf-f32.json
./bin/basebench run --config examples/elf-f32.json --output runs/elf
./bin/basebench recover --run runs/elf --output runs/restored.bin
./bin/basebench train --config examples/qabba-train.json --output runs/qabba-model
./bin/basebench suite --config examples/suite.json --output runs/batch
./bin/basebench report --run runs/batch --output runs/summary.csv
```

### 5.3 可直接运行的 Shell 实验脚本

**组织依据。** 当前 BaseTSBenchMark 的 `scripts/compression/run-suite.sh` 能定位项目并转交套件参数，但用户要复现某个算法的具体实验仍需另找配置。TFB 的 [ETTh1/DLinear.sh](/home/fzg/PycharmProjects/temp/TFB/scripts/multivariate_forecast/ETTh1_script/DLinear.sh) 给出另一种方式：文件路径直接标明数据集和模型，文件内依次调用同一个 `run_benchmark.py`，分别指定 96、192、336、720 四个预测长度、模型参数、工作进程和保存目录。[univariate-forecast.sh](/home/fzg/PycharmProjects/temp/TFB/scripts/univariate_forecast/univariate-forecast.sh) 则按 yearly、quarterly 等数据组批量调度多个模型。当前本地 TFB 的多变量目录有 741 个 `.sh`，单变量目录有 1 个组合脚本。Single 采用这两种使用方式：能从路径找到某个算法的可执行实验，也能用一条命令完成跨算法比较。[lzbench 的运行示例](/home/fzg/PycharmProjects/temp/lzbench/README.md) 展示了在同一程序中指定算法、多个压缩级别、输入和重复次数；Single 将这些实验变量写入具名配置，通过同一个命令行程序执行。

**首批脚本及其实际工作：**

| 脚本（相对于 `scripts/`） | 输入、运行内容与输出 |
|---|---|
| `experiments/univariate/values-v2/elf.sh` | 使用无时间轴的单列浮点数据，执行兼容检查、块压缩和恢复校验；输出 `records.json`。块长或行窗口对比由套件明确列出，批量与逐值传输分别运行。 |
| `experiments/multivariate/values-v2/sprintz.sh`、`experiments/timestamped/timed-v2/mix-piece.sh` | 前者展示多通道无符号整数的原生编码，后者展示带时间轴的值序列；分别指定列、顺序和窗口，检查解码后形状或时间轴。 |
| `experiments/bytes/values-v2/zstd-levels.sh` | 从配置取得同一字节输入和多个合法压缩级别，调用 `suite` 逐项测量。各级别在独立结果目录记录输入量、输出量和编解码时间。若输入来自数值表，明确其序列化方式及耗时。 |
| `workflows/run-selections.sh`、`workflows/compare-formats.sh` | 前者按登记为 82 个选项选取各自适用的数据和模式，并汇总实际执行情况；后者从同一逻辑窗口读取 CSV、TXT、NPY，在该输入适用的 codec 上比较结果。保留预期拒绝、未执行与运行失败之间的区别。 |
| `workflows/train-and-run-qabba.sh`、`workflows/recover-sample.sh` | 前者按配置使用不重叠的训练与推理窗口，将本次生成的模型交给推理命令；后者接受已有运行目录，在新进程恢复保留的样本，不重新压缩。 |
| `workflows/profile-stages.sh`、`workflows/report-suite.sh` | 前者选择实际发生正向和逆向转换的窗口，输出第 5.2 节的阶段资源统计；后者从指定的批次结果生成汇总表，不触发测量。 |

**脚本与配置分工。** `scripts/README.md` 对每个公开脚本列出用途、有效参数、默认配置、输入数据、输出位置和可复制的命令。单个算法的脚本应能直接看出运行哪个配置、调用哪个子命令；块长、压缩级别、误差参数、线程预算等放在 `examples/` 或 `configs/suites/` 的具名 JSON 中。批量脚本用现有 `suite` 展开参数组合；`train`、`recover`、`report` 等有先后关系的步骤可在 Shell 中顺序调用。Shell 不实现输入转换、选择算法后端或计算性能指标。82 个选项均有套件入口；有代表性的用法提供独立 `.sh`，无需为每个选项与每份数据的组合复制同一个脚本。

以下是 `scripts/experiments/univariate/values-v2/elf.sh` 的拟定内容，说明单项脚本如何从任意工作目录定位随包入口并重复使用同一配置。两个可选位置参数依次为输出目录、实验配置；用户传入的相对路径以调用时的工作目录为准。

```sh
#!/bin/sh
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")/../../../.." && pwd)
out=${1:-"$root/runs/values-v2/elf-f32"}
config=${2:-"$root/examples/elf-f32.json"}
"$root/bin/basebench" check --config "$config"
exec "$root/bin/basebench" run --config "$config" --output "$out"
```

**执行与交付。** 运行脚本保留可执行权限，使用目标 Linux 上声明的 POSIX `sh`；定位项目后只调用随包程序，不查找系统 Python、Conda、TFB 或 lzbench。默认输出按数据集、算法和实验配置分开；已有运行目录由 CLI 拒绝覆盖，脚本允许调用者传入新目录。运行失败返回非零状态并保留原始诊断。`experiments/`、`workflows/`、脚本索引及其引用的配置和数据随运行包交付；构建、打包和开发测试脚本仅随源码交付。

**实施检查。** 在打包前对所有交付的 `.sh` 执行其解释器的语法检查；在搬移后的运行包中，从含空格的外部工作目录执行上述各类脚本，核对实际配置、输出目录、恢复值及退出状态。另用不兼容输入验证单项脚本返回失败且不产生成功测量记录。同一配置通过脚本和直接调用 CLI 时，选版、输入窗口、参数、字节计量和恢复结果应一致；两次独立运行的耗时无需相等。

## 6. 实施顺序与完成条件

| 阶段 | 需要完成的工作 | 进入下一阶段的实际结果 |
|---|---|---|
| 1．建立独立工程 | 在目标目录编写入口、模块结构、离线构建和打包脚本；盘点并接入 `datasets/codec-input-fixtures-v2/` 与 `datasets/codec-input-fixtures-v2-with-timestamp/`，按格式和用途整理数据目录，准备必要的预期值。 | 在旧项目不可见时，从空构建目录编译 ELF 和布局适配器；在另一位置用新包读取示例。测试与示例配置均解析到新项目内的数据文件。 |
| 2．打通一次完整运行 | 接入 ELF 与一个 lzbench 字节模式，完成参数解析、时间测量、帧保存及新进程恢复。 | 一次实验得到可解码的帧、正确的恢复值、非零编解码时间和可从原始字节数复算的压缩率。 |
| 3．扩展全部原生选项 | 按第 3.1 节分别登记 82 个选版的输入与转换，再按第 4 节导入实现；为每个编号编写有效输入示例和原生输入边界测试；补齐选定上游入口支持的有损处理、时间轴和模型训练；逐项移除没有对应上游实现的公开模式和转换。 | 29 个默认工程从源码编译；82 个选项的每项公开算法操作及正向、逆向类型转换均能定位到对应的 Source 入口和验证记录。已确认缺失的能力已实现；有共同格式的操作完成双向互读和适用的逐字节比较，其余按第 3.3 节注明比较层次。仍有已知实现缺失或应测项目未执行时，该选版不标记为完成。 |
| 4．批量与报告 | 执行多列、独立任务、原生线程与参数预设实验，覆盖支持的布局、后端及 CPU 预算；完成第 5.3 节的实验脚本、脚本索引和运行示例。 | 单项与套件对相同输入窗口使用同一统计方法；超预算或不兼容的实验给出具体原因。 |
| 5．检验独立交付 | 在断网、无法访问旧项目和用户缓存的 Linux 环境中，仅提供新源码项目离线构建；在第二个干净环境中仅提供运行包，在不同路径、不同工作目录执行所有示例及产品测试。 | 第二个环境没有开发工具、系统 Python 或额外压缩库也可运行。检查程序、子进程和动态库的实际加载位置；除声明的平台接口、用户输入和输出外，所有必需文件均来自交付目录。 |

迁移和自身测试优先使用 `datasets/codec-input-fixtures-v2/` 与 `datasets/codec-input-fixtures-v2-with-timestamp/` 中适合相应算法的数据；数据目录可按实施需要整理，整理后同步更新所有引用。自身测试至少包含：同一数据在 CSV、TXT、NPY 下得到一致的类型与数值；有符号和无符号边界；跨块和单块输入；带时间轴与无时间轴；一个有损模式的误差边界；训练模型重新加载；帧保存后新进程恢复；输出字节与落盘帧长度一致；单项与批量运行的时间、字节和吞吐率可复算。所有测试均由新项目的数据和实现独立完成。迁移比较在旧项目的独立输出目录执行，不覆盖历史实验结果。
