# TSCompBench

用于比较时间序列压缩算法的命令行工具，供需要在同一批数据上评估压缩率、编解码耗时和恢复误差的开发者与研究人员使用。

## 功能特性

- 运行 88 个算法选项（来自 34 个原生实现项目，编号 `#1–21` 与 `#28–94`），覆盖无损压缩和有损近似。
- 读取 CSV、TXT、NPY 或原始字节；按算法选择单列、多列或带时间戳的输入，并可截取行窗口。
- 在压缩前检查输入是否符合算法要求，运行后记录压缩大小、编解码耗时和恢复结果。
- 从已保存的压缩帧独立恢复数据，或批量运行多组配置并将结果导出为 CSV。

## 快速开始

### 1. 准备运行环境

- **预编译运行包**：在 Linux x86-64（glibc 2.35 或更新版本）上解包后，进入包根目录。运行包包含 Python、编解码共享库及示例数据。可按[组装预编译运行包](#组装预编译运行包)从源码生成。
- **从源码运行**：在 Linux x86-64 上按[从源码构建](#从源码构建)安装系统依赖并编译，从源码根目录执行下方命令。编译完成即可运行，无需组装运行包。

### 2. 运行随仓库提供的 FSE 示例

从 Git 克隆并完成构建后，可以直接运行小型样例，无需另行准备数据：

```sh
./bin/tscb check --config examples/fse-u16-symbols.json
./bin/tscb run --config examples/fse-u16-symbols.json --output runs/quickstart-fse
```

### 3. 使用基准数据运行 ELF

运行包附带所需的 CSV；从 Git 克隆的源码运行此示例前，请按[基准数据](#基准数据)准备 `codec-input-fixtures-v2`。此示例使用 ELF 对前 513 行单列 `float32` 数据进行压缩并验证恢复结果。

```sh
./bin/tscb check --config examples/elf-f32.json
./bin/tscb run --config examples/elf-f32.json --output runs/quickstart-elf
```

成功时，`run` 在终端输出的 JSON 中显示 `"status": "passed"` 和 `"shape": [513, 1]`，并在 `runs/quickstart-elf/` 生成三个文件：

| 文件 | 内容 |
| --- | --- |
| `frame.bin` | 压缩帧 |
| `frame.json` | 独立恢复所需的元数据 |
| `records.json` | 压缩大小、耗时和恢复结果 |

## 配置说明

实验通过 JSON 文件配置。可复制 [`examples/elf-f32.json`](examples/elf-f32.json)，用 `selection` 选择算法，将 `input.fixture` 替换为 `input.source` 以读取自己的数据，并用 `input.max_rows` 限制行数。配置中的输入路径相对于配置文件所在目录；命令行参数中的相对路径以当前工作目录为起点。源码和运行包使用相同的配置格式及命令。

整表运行可参考 [`examples/elf-table-f32.json`](examples/elf-table-f32.json)。`delivery.columns` 选择联合或分组交付，`delivery.independent_rows` 划分独立行块；`execution` 分别配置原生线程、框架工作进程和布局后端。支持时间轴的选项可用 `delivery.time_mode` 选择带时间轴或仅值交付。

运行预编译包无需设置环境变量。源码构建可使用以下变量：

| 变量名 | 是否必填 | 默认值 | 说明 | 示例 |
| --- | --- | --- | --- | --- |
| `BUILD_DIR` | 否 | 源码根目录下的 `build/` | 指定编解码库的构建目录；使用自定义目录时，应在构建、运行、测试和打包时使用同一个绝对路径。 | `"$PWD/build-alt"` |
| `JOBS` | 否 | `2` | 并行编译任务数。 | `8` |

## 常用命令

在源码或运行包根目录执行：

- `list`：查看算法选项及其支持的输入。
- `recover`：独立恢复快速开始生成的压缩帧，输出 2,052 字节的 `float32` 数据。
- `suite`：批量运行样例配置；其中的 HIRE 实验需要支持 `x86-64-v3` 的 CPU。
- `report`：将批量实验结果导出为 CSV。

```sh
./bin/tscb list
./bin/tscb recover --run runs/quickstart-elf --output runs/quickstart-elf.values.bin
./bin/tscb suite --config examples/suite.json --output runs/quickstart-suite
./bin/tscb report --run runs/quickstart-suite --output runs/quickstart-suite.csv
```

### 按算法家族和恢复类型批量运行

`./bin/tscb list --selection 31` 显示 ZFP 的家族、具名配置和恢复类型。家族属于算法编号，恢复类型由配置决定。例如，ZFP 的可逆模式属于 `lossless`，固定码率模式属于 `lossy`。

在套件 JSON 顶层使用 `select`。同一字段中的值取并集，不同字段取交集。例如，下列套件选择 ELF 和 Chimp 家族的无损流式配置：

```json
{
  "select": {
    "family": {"subgroup": ["elf", "chimp"]},
    "type": {"group": ["lossless"]},
    "processing": {"input": ["stream"]}
  }
}
```

还可按 `family.group`、`type.subgroup`、`domain`、`mechanism`、`input.dtype`、`processing.first_output`、`metric` 和 `control` 限定范围。只写 `select` 会筛选项目登记的代表用例和具名配置；同时写 `cases` 则只筛选显式列出的用例，按参数覆盖后的配置判定。代表用例可能使用不同数据集或类型。同数据的性能比较应通过 `cases` 指定相同的输入、行范围和交付要求。

```sh
./bin/tscb suite --config configs/suites/zfp-compare.json --preview
./bin/tscb suite --config configs/suites/zfp-compare.json --output runs/zfp-compare --verify-delivery
```

预览不运行编解码器，列出入选配置、实际值列类型、恢复对象及算法编号数。示例套件在同一列 `float64` 上运行两种 ZFP 模式；在 `select` 中加上 `"type": {"group": ["lossless"]}` 即可只运行可逆模式。批次结果及其 CSV 报告保留选择标签，误差与吞吐量仍由实际运行测量。对于登记了误差界的配置，可在 `select` 中加入 `"error_bound": {"at_most": 0.25}`，筛选有效上界不超过指定值的配置。

### 算法 #89–#94 使用说明

- **Camel（#89）**：[`examples/camel-f64.json`](examples/camel-f64.json) 使用单列 `float64` 数据，不编码时间轴；多列输入由框架逐列处理。`params.block_values` 默认为 1,000。输入值必须有限、绝对值不超过 `INT32_MAX`，块内相邻值截断为整数后的差值绝对值必须小于 65,536。小数部分最多保留三位，舍入进位时小数部分归零，整数部分保持原值。
- **FPZIP（#90）**：[`examples/fpzip-f64.json`](examples/fpzip-f64.json)、[`examples/fpzip-f32.json`](examples/fpzip-f32.json) 与 [`examples/fpzip-prec16-f64.json`](examples/fpzip-prec16-f64.json) 支持 `float32` 和 `float64`。默认将单列作为一维数组，多列作为二维数组。`params.field_shape` 可指定一至三个正整数轴长，乘积须等于交付的行数乘以列数。轴的顺序为 `[nx, ny, nz]`，`nx` 为变化最快的轴，省略的尾部轴长为 1。`params.prec` 默认为 0，表示无损压缩；设置压缩精度时，`float32` 支持 2 至 32，`float64` 支持 4 至 64 的偶数。该算法仅处理数值，不编码时间轴。

#90 至 #94 的 `params.field_shape` 只改变编解码使用的数组形状。原有数值顺序及恢复后的行数和列数保持不变。显式形状保存在 `frame.json` 的 `codec_options.field_shape` 中，供 `recover` 使用。

**SZ2（#91）与 SZ3（#92）。** 两者接收仅值输入，支持同类型的 `float32`、`float64` 和 8、16、32、64 位有符号或无符号整数。默认将单列作为一维数组，多列按行优先顺序作为二维数组。`params.field_shape` 可指定一至三个正整数轴长，乘积须等于交付的行数乘以列数，最后一个轴变化最快。`frame.bin` 保存上游原生载荷；`recover` 使用随附的 `frame.json` 恢复数据。

| `params.mode` | 所需参数 | 含义 |
| --- | --- | --- |
| `ABS` | `abs_error_bound`（默认 `0.001`） | 逐点绝对误差上限 |
| `REL` | `rel_error_bound` | 数组极差乘以给定比率，得到绝对误差上限 |
| `ABS_AND_REL` / `ABS_OR_REL` | `abs_error_bound`、`rel_error_bound` | 分别取两个绝对误差上限中的较小值或较大值 |
| `PW_REL`（SZ2 浮点） | `pw_rel_error_bound` | 逐点相对误差上限 |
| `PSNR` | `psnr` | 峰值信噪比目标，单位为 dB |
| `L2`（SZ3） | `l2_error_bound` | 误差向量的 L2 范数目标 |

上游根据 PSNR 和 L2 目标估算逐点容限。运行结果中的 `sz_quality` 报告实测误差以及是否达到目标。SZ2 的 64 位整数极差及 `uint64` 最大值须能用 `int64` 表示；SZ3 的 64 位整数绝对值须小于 `2^53`。

```sh
./bin/tscb run --config examples/sz2-f64.json --output runs/sz2
./bin/tscb run --config examples/sz3-f32.json --output runs/sz3
```

**MGARD-X（#93）与 MDR-X（#94，MGARD 1.7.0 HP-MDR）。** 两者接收同类型的有限 `float32` 或 `float64` 值。默认将单列作为一维网格，多列按行优先顺序作为二维网格。`params.field_shape` 可指定一至三个整数轴长，每个轴长至少为 3，乘积须等于交付的行数乘以列数，最后一个轴变化最快。输入不包含时间轴或坐标轴。两列数据可指定满足条件的 `field_shape`，也可使用 `delivery.columns` 分列交付。

| 参数 | 默认值 | 用途 |
| --- | --- | --- |
| `tol` | `0.001` | 压缩或渐进恢复的目标容差 |
| `mode` | `abs` | `abs` 使用绝对容差；`rel` 按输入范数换算容差 |
| `s` | `"inf"` | `"inf"` 对应最大绝对误差；`0.0` 对应 L₂；其他有限值传给上游误差模型 |
| `dev_type` | `serial` | #93 支持 `serial` 和 `openmp`；OpenMP 默认使用 2 个线程，可通过 `native_threads` 设置 |
| `lossless` | `huffman` | #94 的位平面组编码支持 `huffman`、`huffman_zstd` 和 `bypass`。较小的组直接保存，`bypass` 对所有组直接保存 |

`mgard_quality` 报告最大绝对误差、RMSE 和 L₂ 误差。`s=0.0` 时，#93 使用归一化网格上的 RMSE 评估目标，#94 使用未归一化的 L₂ 误差。MDR-X 保存全部位平面组，恢复时按目标选择所需的组；MDR-X 的恢复容差是请求目标，`bound_met` 给出实测结果；上游 L₂ 估计在部分输入上会超过请求的误差。报告中的原生 MDR-X 编解码耗时包含容器写入或读取以及恢复请求计算，Python 缓冲区复制单独计时。

```sh
./bin/tscb run --config examples/mgardx-f64.json --output runs/mgardx
./bin/tscb run --config examples/mdrx-huffman-zstd-f64.json --output runs/mdrx
./bin/tscb recover --run runs/mdrx --output runs/mdrx-finer.bin --target-epsilon 0.0001
```

## 从源码构建

以 Ubuntu 22.04 x86-64 为例。需要 CMake 3.22 或更新版本、支持 C11、C++17 和 OpenMP 的 GCC/G++（已验证 GCC 11）、GNU Binutils、Make、M4、Python 3.10 或更新版本及系统时区数据。先安装依赖：

```sh
sudo apt install build-essential binutils cmake m4 python3 tzdata zlib1g-dev
```

在源码根目录构建和测试：

```sh
JOBS=8 ./scripts/build.sh
./scripts/test.sh
./scripts/workflows/run-selections.sh runs/default-selections
```

工具和 Python 通过 `PATH` 查找。项目自带编解码器及其所用的算法库源码，无需安装 Python 第三方包。系统工具已就绪后，编译和运行均可离线完成。使用自定义构建目录时，先执行 `export BUILD_DIR="$PWD/build-alt"`，再运行上面的命令。

## 基准数据

Git 仓库随附小型样例。大型数据集单独分发；将取得的数据目录放在 `datasets/` 下，保留原有目录名和内部结构。完整产品测试需要 `Forecast_TS`、`codec-input-fixtures-v2` 和 `codec-input-fixtures-v2-with-timestamp`，默认算法套件和运行包组装使用两个 v2 数据目录。已有 v1 配置可使用 `codec-input-fixtures-v1`。

## 组装预编译运行包

在 Ubuntu 22.04 x86-64 上完成构建后执行：

```sh
./scripts/package.sh dist/local-linux-x86_64
```

打包脚本使用该系统的 Python 3.10、`ldd` 和 `dpkg-query`。它将系统 Python、编解码共享库及其运行所需的共享库、时区数据和示例组装到新目录。输出目录必须尚不存在。运行包不含编译器、CMake 或测试；运行包的 glibc 最低要求取决于构建系统，因此发布 glibc 2.35 版本时应在上述系统构建和打包。需要在未安装编译器的环境中离线从源码构建时，可另行使用包含工具的离线源码包。

## 目录结构

| 目录 | 用途 |
| --- | --- |
| `examples/` | 可直接运行的实验和批量配置。 |
| `datasets/` | 样例和测试数据。 |
| `configs/` | 算法清单、参数预设和批量配置。 |
| `scripts/` | [实验脚本](scripts/README.md)；源码包另含构建、测试和打包脚本。 |
| `tscb/` | 命令行程序以及实验、恢复和报告逻辑。 |
| `native/` | 编解码器源码，仅在源码包中提供。 |

## 部署与常见问题

在目标 Linux 主机上解包后直接运行 `bin/tscb`。程序按命令执行，无需启动服务或配置端口。

1. **提示 `GLIBC_* not found`**：确认主机使用 glibc 2.35 或更新版本；版本过低时，换用满足要求的 Linux 环境。
2. **提示 `Permission denied`**：检查 `bin/tscb` 和所用 Python 是否具有执行权限，并确认输出目录的上级目录可写。
3. **输出路径已存在**：为本次运行指定新的 `--output` 路径。保留上一次的 `frame.bin` 和 `frame.json` 可供后续恢复。
4. **提示 `read-error` 或 `source-input-reject`**：前者应检查数据路径和文件格式；后者应核对所选算法要求的数据类型、列数和时间轴。
5. **算法提示 CPU 指令集不受支持**：HIRE 需要 `x86-64-v3`；Sprintz 需要 AVX2、BMI、BMI2、LZCNT 和 POPCNT；LZSSE 需要 SSE4.1。可先运行快速开始中的 ELF 示例。

## TSCompBench (TSCB) benchmark CLI

`./bin/tscb bench` runs a reusable adaptive benchmark from declarative input metadata.

```sh
./bin/tscb bench --input ./my-data --profile quick --output runs/my-bench
./bin/tscb bench --input ./datasets_outputs --profile cr-full --output runs/canonical
./bin/tscb bench --input ./my-data --selections 7 31 79 --dry-run --output /tmp/unused
```

Inputs may be one `.csv`, `.txt`, or `.npy` file, a directory of those files, a
`canonical_manifest.json`, or a directory containing the canonical publish roots.
The official profiles are `quick`, `cr-full`, `strict-timing`, and
`patched-compare`. Use `--dry-run` to inspect discovered files, compatibility
skips, waves, chunks, and the physical-core budget before execution.

### Benchmark output and compaction

`./bin/tscb bench` writes one readable result table per ordered wave under `results/`, together with `SUMMARY.md`, `run_manifest.json`, `audit_summary.json`, and `_work/scheduler_state.json`. Failed-case diagnostics are created under `failures/` only when failures exist. Use `--keep-case-artifacts compact|failed|none|all` to choose case-artifact retention and `--keep-work` to retain working directories.

Legacy fragmented trees can be inspected or compacted safely:

```sh
./bin/tscb compact --input stage5_outputs --mode inspect
./bin/tscb compact --input stage5_outputs --mode archive-and-prune --yes
./bin/tscb compact --input stage5_outputs --mode prune-verified --yes
```

### Feature extraction and joins

```bash
./bin/tscb features --input path/to/data --output features
./bin/tscb join --bench benchmark-output --features features --output joined
./bin/tscb bench --input path/to/data --output benchmark-output --join-features features
```
