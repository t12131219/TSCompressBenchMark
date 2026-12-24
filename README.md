# TSCompBench (TSCB)

面向时间序列压缩研究的统一评测基准与命令行工具。支持在统一数据协议下评估 **88 个原生编解码实现选项**（来自 34 个实现项目，编号 `#1–21` 与 `#28–94`），覆盖无损压缩与有损近似、单列/多列、带时间戳 `TV`、缺失值序列、3D 时空张量及科学场数据。

## 核心特性

- **统一原生算法池**：88 个已实现算法（`./bin/tscb list` 查看完整清单），涵盖 XOR、浮点预测/缩放、字典/通用字节、分段线性近似、变换域、科学数组压缩（ZFP / FPZIP / SZ2 / SZ3 / MGARD-X / MDR-X）与轨迹/索引压缩。
- **声明式自适应批跑（`tscb bench`）**：自动扫描任意 `.csv` / `.txt` / `.npy` 文件、自定义目录、`canonical_manifest.json` 或完整数据池根目录；内置兼容规则（`configs/runner/limits.json`）、按 `size_tier` 与维度有序分波次、1-to-1 物理核 `taskset` 绑核、AIMD 并发与 OOM 退避冷却、原生崩溃自动回退子进程重试及默认断点续跑。
- **紧凑低 inode 输出**：worker 默认 `csv_only=True`，每个 chunk 完成后按策略即时提取失败诊断并清理散装 `chunk_runs/`，波次原子合并为 `results/<wave>.csv.gz` 后自动清除 `_work/chunks/<wave>/`，仅在存在失败时创建 `failures/`。
- **一体化特征提取与低内存关联（`tscb features` / `tscb join`）**：同一套入口提取 190 维单变量、多变量、空间场与 3D 时空张量特征，并通过两遍流式 JOIN（无需全量载入大表）将特征宽表与基准结果关联。
- **测速与白盒埋点严格隔离**：无埋点原生构建 `build/` 用于压缩率与严格微基准耗时；可选埋点构建 `build-instrument/`（`-DTSCB_INSTRUMENT=ON`）专门采集 Tier 3.2 内部机理计数器，运行清单自动标注 `build_variant` 防止混表。
- **隔离修复版对照（`analysis/patched_codecs/`）**：保留原版算法行为不变，以独立统一 `.patch` 副本对比数值守卫修复前后的误差界合规率、CR 与吞吐代价。

---

## 快速开始

### 1. 环境准备与从源码构建

以 Ubuntu 22.04+ x86-64 为例（需要 CMake 3.22+、支持 C11 / C++17 / OpenMP 的 GCC/G++ 11+、Python 3.10+）：

```sh
sudo apt install build-essential binutils cmake m4 python3 tzdata zlib1g-dev
pip install -r requirements.txt

# 编译无埋点原生版（build/，用于日常评测与严格测速）
JOBS=8 ./scripts/build.sh

# （可选）编译白盒埋点版（build-instrument/，仅用于提取 Tier 3.2 内部计数器）
cmake -S . -B build-instrument -DTSCB_INSTRUMENT=ON
cmake --build build-instrument -j8
```

验证构建结果：

```sh
./bin/tscb list
python3 -m pytest tests/bench/ -q
```

> 仅使用单用例核心运行时可不安装第三方分析依赖；`bench` / `features` / `join` / `analysis` 模块需安装 `requirements.txt` 中的 `numpy`、`pandas`、`scipy`、`scikit-learn`、`pytest`。

### 2. 运行内置样例

克隆构建后可直接运行仓库自带的 FSE 示例（无需额外下载数据集）：

```sh
./bin/tscb check --config examples/fse-u16-symbols.json
./bin/tscb run --config examples/fse-u16-symbols.json --output runs/quickstart-fse
```

成功时在 `runs/quickstart-fse/` 生成 `frame.bin`（压缩帧）、`frame.json`（恢复元数据）和 `records.json`（压缩比、耗时与恢复结果）。使用 [`examples/elf-f32.json`](examples/elf-f32.json) 可在准备 `datasets/codec-input-fixtures-v2` 后验证 `float32` 流压缩与独立恢复：

```sh
./bin/tscb check --config examples/elf-f32.json
./bin/tscb run --config examples/elf-f32.json --output runs/quickstart-elf
./bin/tscb recover --run runs/quickstart-elf --output runs/quickstart-elf.values.bin
```

---

## 核心工作流一：`./bin/tscb bench` 声明式自适应基准评测

无需手写冗长编排脚本，一条命令即可完成发现、兼容过滤、波次切分、并发调度、结果合并与摘要报告生成。

### 输入支持

`--input` 支持传入一个或多个以下路径：
- 单个 `.csv`、`.txt`、`.npy` 文件；
- 包含任意上述文件的自定义目录（无需 manifest）；
- 单个 `canonical_manifest.json`；
- 包含规范数据池根目录（`datasets_final`、`datasets_final_with_timestamp`、`datasets_final_scientific`、`datasets_final_missing`）的父目录。

### 官方 Profile 一览

配置位于 [`configs/runner/profiles.json`](configs/runner/profiles.json)，兼容过滤规则位于 [`configs/runner/limits.json`](configs/runner/limits.json)：

| Profile | 适用场景 | 执行模式 | 默认重复次数 | 关键策略 |
| --- | --- | --- | ---: | --- |
| `quick` | 快速冒烟与自定义数据初测 | `hybrid` | 1 | 物理核并发、`rel_bounds=[0.001]`、跳过重复特征计算 |
| `cr-full` | 全量压缩比 / 误差 / 完整性主表 | `hybrid` | 1 | 物理核并发、`rel_bounds=[0.0001, 0.01]`、自动防 OOM 回退 |
| `strict-timing` | 论文严谨微基准耗时与吞吐主表 | `subprocess` | 5 | 单物理核独占（`core0`）、强制无埋点 `build/` |
| `patched-compare` | 原版与隔离修复版配对对照 | `subprocess` | 1 | 调用 `analysis.patched_codecs.run_paired` 输出配对表 |

### 常用命令

```sh
# 1. 先做干跑预览（查看发现文件数、跳过原因、有序波次、chunk 数与物理核预算）
./bin/tscb bench --input ./my-data --dry-run --output /tmp/unused

# 2. 在自定义目录上快速运行
./bin/tscb bench --input ./my-data --profile quick --output runs/my-bench

# 3. 仅指定部分算法与误差界
./bin/tscb bench --input ./my-data --selections 1 7 31 79 --rel-error-bounds 0.001 0.01 --output runs/subset

# 4. 在完整规范数据池上运行全量纯值评测，并自动关联已有特征宽表
nohup ./bin/tscb bench \
  --input /path/to/datasets_outputs \
  --profile cr-full \
  --only-v \
  --join-features /path/to/features \
  --output runs/full_v_run \
  > runs/full_v_run.log 2>&1 &
```

> **断点续跑**：默认开启 resume。若运行中断，重新执行同一条命令会自动跳过已完成并合并的波次及已落盘的 chunk（如需强制从头运行，加 `--no-resume`）。

### 紧凑输出目录结构

`./bin/tscb bench` 按 `size_tier` 与维度生成带序号的自解释波次文件（`01_values_1d_s0_s2` ~ `13_timestamped_tv`）：

```text
<output>/
├─ SUMMARY.md                      # 人类可读运行摘要（硬件、状态、波次表、Top 失败/跳过算法、目录导航）
├─ run_manifest.json               # 溯源信息（git commit、build_variant、profile、limits、硬件、OOM/回退事件）
├─ audit_summary.json              # 机器可读审计（top_failed_codecs 仅统计 status=="failed"，跳过单独列于 top_skipped_codecs）
├─ results/
│  ├─ wave_index.csv               # 全波次索引表（行数、通过/失败/跳过数、完整性、越界数、体积）
│  ├─ 01_values_1d_s0_s2.csv.gz    # 各波次原子合并结果宽表
│  └─ ...
├─ failures/                       # 仅在确实存在失败用例或失败 chunk 时按需创建
│  ├─ failed_cases.jsonl.gz        # 压缩单文件失败详情（配置、标签、row、frame/records）
│  └─ failed_chunks.json           # 仅在存在失败 worker chunk 时创建
├─ joined/                         # 仅在使用 --join-features 时创建
│  ├─ join_summary.json
│  └─ 01_values_1d_s0_s2.csv.gz
└─ _work/
   └─ scheduler_state.json         # 调度与断点续跑状态（波次合并后自动清理 _work/chunks/）
```

通过 `--keep-case-artifacts {compact,failed,none,all}`（默认 `compact`）控制逐用例产物保留策略，或通过 `--keep-work` 保留中间工作目录用于调试。

---

## 核心工作流二：特征提取（`tscb features`）与流式关联（`tscb join`）

```sh
# 1. 从自定义目录、单文件或 canonical_manifest.json 提取特征宽表
./bin/tscb features --input ./my-data --workers 8 --output runs/my-features

#    支持筛选子集、超长序列确定性分块采样与干跑预览
./bin/tscb features --input ./datasets_outputs --only-v --max-sample-rows 65536 --format csv.gz --dry-run --output /tmp/unused

# 2. 将基准结果与特征宽表关联（支持新版 *.csv.gz 与旧版 all_*.csv 命名）
./bin/tscb join --bench runs/my-bench --features runs/my-features --output runs/my-joined

#    可选为附加特征列添加前缀
./bin/tscb join --bench runs/my-bench --features runs/my-features --feature-prefix feat_ --output runs/my-joined

# 3. 一步运行 bench 并自动输出 joined/ 目录
./bin/tscb bench --input ./my-data --profile quick --join-features runs/my-features --output runs/my-bench-joined
```

- `tscb features` 自动归一化自定义数据的 `dataset_id`（与 `bench` 一致），并行提取 `univariate`、`multivariate`（有数据时另输出 `spatial`、`temporal_tensor`）并写入 `feature_manifest.json`；单个坏文件会被记录到 `failed_files.json` 而不会中断批次。
- `tscb join` 采用**两遍低内存流式 JOIN**：第一遍仅扫描基准表收集需要的 `dataset_id`，第二遍过滤加载匹配的特征行，即使对接数百 MB 的全量特征宽表也无需整体载入内存，且绝不覆盖基准表原有列。

---

## 核心工作流三：单用例、套件、恢复与旧目录瘦身

### CLI 子命令速查

| 命令 | 用途 |
| --- | --- |
| `./bin/tscb list` | 查看全部 88 个算法选项、家族分组、参数预设与输入要求 |
| `./bin/tscb check --config <cfg>` | 校验单个实验配置与输入兼容性 |
| `./bin/tscb run --config <cfg> --output <dir>` | 运行单个实验并输出 `frame.bin` / `frame.json` / `records.json` |
| `./bin/tscb recover --run <dir> --output <file>` | 从已保存压缩帧独立恢复数据（支持 PBEPLA-RR `--layers` 与 MDR-X `--target-epsilon`） |
| `./bin/tscb train --config <cfg> --output <dir>` | 训练保存模型或原生字典（供 `#80 CORAD` 等使用） |
| `./bin/tscb suite` | 按家族/恢复类型/误差界筛选并批量运行配置（支持 `--preview` 与 `--verify-delivery`） |
| `./bin/tscb report --run <dir> --output <file>` | 将批量运行结果导出为 CSV 或 Markdown（支持 `--stages` / `--stage-samples`） |
| `./bin/tscb bench` | 声明式自适应基准批跑、物理核绑核、OOM 回退与紧凑落盘 |
| `./bin/tscb features` | 统一特征宽表提取（单变量 / 多变量 / 空间场 / 3D 时空张量） |
| `./bin/tscb join` | 低内存两遍流式关联基准结果与特征宽表 |
| `./bin/tscb compact` | 安全巡检、归档或清理历史遗留的零散 `*_runs/` 目录 |
| `./bin/tscb inspect` / `prefix` / `decode-segment` | 检查或裁剪 PBEPLA-RR / ACTSD 原生帧 |
| `./bin/tscb seek` / `append` | 在已保存的 Gorilla XORChunk / XOR2Chunk 上执行时间点查询或追加样本 |

### 按算法家族与恢复类型运行套件

```sh
./bin/tscb list --selection 31
./bin/tscb suite --config configs/suites/zfp-compare.json --preview
./bin/tscb suite --config configs/suites/zfp-compare.json --output runs/zfp-compare --verify-delivery
```

### 旧输出目录安全瘦身（`tscb compact`）

对于早期按逐 case 目录落盘、包含大量 `*_runs/` 小文件的历史输出目录，可先只读巡检再决定归档或清理（破坏性模式必须显式带 `--yes`）：

```sh
# 1. 只读巡检（零修改）
./bin/tscb compact --input stage5_outputs --mode inspect

# 2. 先打包为 .tar.gz 并校验成员可读，再提取失败详情并删除已校验的散装 *_runs/
./bin/tscb compact --input stage5_outputs --mode archive-and-prune --yes

# 3. 仅删除已有校验汇总表的 *_runs/（未校验目录绝不触碰）
./bin/tscb compact --input stage5_outputs --mode prune-verified --yes
```

### 算法 `#89–#94` 关键参数速查

| 算法 | 支持输入与关键约束 | 主要参数 |
| --- | --- | --- |
| **Camel (`#89`)** | 单列 `float64`（多列逐列处理），仅值无时间轴；有限值且 `\|x\| ≤ INT32_MAX`，块内整数截断差 `< 65536`；小数部分最多保留 3 位 | `block_values`（默认 `1000`） |
| **FPZIP (`#90`)** | `float32` / `float64`，仅值；支持 `1–3` 维 `field_shape`（`[nx, ny, nz]`，`nx` 最快） | `prec`（`0` 为无损；有损 `f32: 2..32`、`f64: 4..64` 偶数） |
| **SZ2 (`#91`) / SZ3 (`#92`)** | `float32`/`float64` 及 8–64 位整型，仅值；支持 `1–3` 维 `field_shape`（末轴最快）；SZ3 的 64 位整数绝对值须 `< 2^53` | `mode`（`ABS`/`REL`/`ABS_AND_REL`/`ABS_OR_REL`/`PW_REL`/`PSNR`/`L2`）、对应误差界 |
| **MGARD-X (`#93`) / MDR-X (`#94`)** | 有限 `float32`/`float64`，仅值；`1–3` 维 `field_shape` 每轴 `≥ 3`；MDR-X 保存全部位平面并支持渐进恢复 | `tol`（默认 `0.001`）、`mode`（`abs`/`rel`）、`s`（`"inf"`/`0.0`）、`dev_type`（`#93`）、`lossless`（`#94`） |

```sh
./bin/tscb run --config examples/camel-f64.json --output runs/camel
./bin/tscb run --config examples/fpzip-f64.json --output runs/fpzip
./bin/tscb run --config examples/sz3-f32.json --output runs/sz3
./bin/tscb run --config examples/mdrx-huffman-zstd-f64.json --output runs/mdrx
./bin/tscb recover --run runs/mdrx --output runs/mdrx-finer.bin --target-epsilon 0.0001
```

---

## 测速隔离与修复版对照

- **无埋点测速 vs 白盒埋点**：全量池（`cr-full`）与论文严谨耗时主表（`strict-timing`，单物理核 `core0` + `rep=5`）必须使用无埋点 `build/`；`strict-timing` 会主动拒绝 `build-instrument/`。如需采集 Tier 3.2 内部计数器，可在代表性锚点子集上单独使用 `build-instrument/` 运行 [`analysis/instrumentation/native_probe.py`](analysis/instrumentation/native_probe.py) 或 [`native_counters.py`](analysis/instrumentation/native_counters.py)，并只采用其计数结果。
- **隔离修复版对照**：[`analysis/patched_codecs/`](analysis/patched_codecs/) 以独立补丁文件维护针对上游数值/精度缺陷的对照副本（如 `optimal_plr_ldouble`、`neats_leats_int64`、`mixsim_double_eps`、`pmcmr_swing_f64`、`camel_safe_reject`、`camel_ext`），不会修改 `native/codecs/` 原版实现。可通过 `python3 analysis/patched_codecs/build_all.py` 构建并使用 `./bin/tscb bench --profile patched-compare` 或 `run_paired.py` 配对验证。

---

## 环境变量与目录结构

### 常用环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `BUILD_DIR` | 源码根目录 `build/` | 指定编解码共享库构建目录（自定义路径请使用绝对路径） |
| `JOBS` | `2` | `scripts/build.sh` 并行编译任务数 |
| `TSCB_DATA_ROOT` | — | 指定外部规范数据池根目录 |
| `TSCB_IN_PROCESS` | `1`（由调度器控制） | 设为 `0` 时强制每个 case 使用独立子进程隔离执行 |
| `TSCB_CASE_TIMEOUT` | 空 | 单个 case 的执行超时秒数 |

### 仓库目录结构

| 目录 / 文件 | 用途 |
| --- | --- |
| `bin/tscb` | 统一命令行入口 |
| `tscb/` | CLI、输入评估、88 算法 runner、套件调度，以及 `tscb/bench/`（`discover`/`planner`/`scheduler`/`features`/`join`/`compact`） |
| `analysis/` | 特征提取（`features/`）、实验脚本（`experiments/`）、白盒埋点（`instrumentation/`）、指标与建模（`metrics/`、`modeling/`）、ETL、下游探针与隔离修复对照（`patched_codecs/`） |
| `configs/` | 算法注册清单（`codecs/registry.json`）、声明式兼容规则与 Profile（`runner/`）、套件预设（`suites/`） |
| `native/` | 34 个原生 C/C++/ASM 编解码项目与插桩适配源码 |
| `examples/` | 可直接运行的单用例与套件配置样例 |
| `scripts/` | 构建、测试、打包与工作流脚本（见 [scripts/README.md](scripts/README.md)） |
| `tests/` | 单元测试与集成测试（`bench/`、`cli/`、`codecs/`、`inputs/`、`metrics/`、`runner/`、`suite/`、`analysis/`） |
| `tools/` | 预编译运行包组装辅助工具 |
| `requirements.txt` | Python 分析与测试依赖清单 |

---

## 打包与常见问题

### 组装预编译运行包

```sh
./scripts/package.sh dist/local-linux-x86_64
```

输出目录必须尚不存在。运行包包含系统 Python、编解码共享库及运行依赖与示例，不含编译器或测试；最低 `glibc` 版本取决于构建主机（如 Ubuntu 22.04 为 `glibc 2.35`）。

### 常见问题

1. **提示 `GLIBC_* not found`**：请使用 `glibc 2.35` 或更新版本的 Linux x86-64 环境。
2. **提示 `Permission denied`**：检查 `bin/tscb` 与 `scripts/*.sh` 的执行权限，以及输出目录上层是否可写。
3. **提示 `source-input-reject`**：核对所选算法对 `dtype`、列数、行数上限与时间轴的要求（可先用 `./bin/tscb list --selection <id>` 或 `./bin/tscb bench --dry-run` 查看）。
4. **CPU 指令集不受支持**：HIRE 需要 `x86-64-v3`；Sprintz 需要 `AVX2`、`BMI`、`BMI2`、`LZCNT`、`POPCNT`；LZSSE 需要 `SSE4.1`。
5. **在 `bench` 中跳过大量文件**：`--dry-run` 会汇总所有跳过原因（如 `dtype` 不匹配、`rows > max_rows`、`requires --model`、`requires tv`），均由 [`configs/runner/limits.json`](configs/runner/limits.json) 声明式控制。
