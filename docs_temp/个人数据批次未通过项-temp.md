# 个人数据批次未通过项

适用批次：`run-20261124T142940Z`。输入限于 `Forecast_TS` 和 `univariate` 的 23 个文件。统计单位为一项运行配置，同一问题可能影响多个数据文件或参数组合。15,472 项中，11,276 项通过，4,196 项未通过。82 个选版均至少通过一项；146 个登记的 C/C++ 输入档中，143 个至少通过一项。

[批次统计](../results/batches/personal-data-modes/run-20261124T142940Z/combined-status.json) · [逐项索引](../results/batches/personal-data-modes/run-20261124T142940Z/all-cases.csv) · [按模式统计](../results/batches/personal-data-modes/run-20261124T142940Z/all-modes.csv)。索引的 `config`、`check` 和 `log` 列指向该项的配置、兼容性检查和日志。`incompatible` 的具体原因以 `check.json` 中的 `reason_code` 和 `reason` 为准。

## 1. 执行失败：33 项

| 选版和操作 | 数量 | 数据、配置与实际表现 |
| --- | ---: | --- |
| #7 Gorilla T/V 续写与定位 | 3 | `bitcoin_dataset_without_missing_values_1.csv` 的 `[0, 512)` 窗口，`gorilla-resume-seek-17` 和 `gorilla_operation=resume-seek` 各失败一次；`dominick_dataset_365.csv` 的 `[0, 165)` 窗口，`gorilla-resume-seek-17` 失败一次。均为 `channel_1`。普通 T/V 编码已通过该分支的初始检查，随后原生续写与定位检查返回非零；现有日志未区分具体失败步骤。 |
| #8 Gorilla XOR2 无 ST 续写与定位 | 23 | 23 个文件的 `gorilla-xor2-tv-no-st` 在 `gorilla_operation=resume-seek` 下均失败。Python 执行路径查找 `bb_typed_gorilla_lifecycle`，但该符号在 [C 适配器](../adapters/native/typed_gorilla.c) 中只在未定义 `XOR2` 时编译。无 ST 的普通批式模式有成功记录；独立 ST 模式另见第 4 节。 |
| #11 Pcodec C11 的 8 位整数模式 | 6 | `LD2011.txt` 的 `MT_001`，窗口 `[0, 512)`。`uint8` 和 `int8` 各在 `dict`、`conv1`、`wrapped` 三种模式下返回 `typed Pcodec native batch failed status=1`。日志未进一步区分返回码的触发条件。 |
| #61 TSF1 PAA 默认模式 | 1 | `dominick_dataset_365.csv` 的 `channel_1`，`float64`，窗口 `[0, 165)`。已编码系数与参考结果的误差为 `4.63273`，超过容差 `1.0939e-08`；该配置未计入性能汇总。 |

## 2. 输入准备或配置失败：3,485 项

| 选版或类别 | 数量 | 实际问题 |
| --- | ---: | --- |
| 整数输入声明 | 3,158 | 所选值列包含小数文本，严格的十进制整数读取器拒绝 `5.827000141143799`，也拒绝 `14.000000`、`1.0` 这类在数学上为整数的文本。涉及 #11（888）、#18–21（各 400）、#31（272）、#14（152）、#85（110）、#15（89）、#79（47）。相关配置在调用原生 codec 前失败。 |
| #43 QABBA 内嵌训练 | 299 | 个人 CSV/TXT 的 `dtype_basis` 是列表；[`typed_abba._disjoint`](../basebench/typed_abba.py) 在读取训练与推理数据的来源信息时，对该字段调用 `.get('dataset')`，兼容性检查触发 `AttributeError`。涉及单序列训练、`sampled-lloyd`、多序列共享训练及与内嵌训练组合的符号编码配置。使用独立窗口训练并传入 QCB1 清单的补充批次通过 256 项，覆盖符号编码和逐列整表；内嵌训练路径仍未通过。 |
| #31 ZFP 压缩数组具名预设 | 23 | `zfp-array` 预设保留内置 `fixture`，展开后的配置又指定个人数据 `source`，违反两者只能选一的要求。直接指定 `zfp-array-v-f64` 和固定码率参数、仅使用个人数据 `source` 的补充配置通过 23 项。 |
| #11 Pcodec C11 `binary16` 输入 | 5 | `bitcoin_dataset_without_missing_values_3.csv` 的数据行索引 114 有 `147061.0`，超过 `binary16` 最大有限值 `65504`。默认、`binary16-c11`、`dict`、`conv1`、`wrapped` 五个配置均在读取时失败。 |

## 3. 后端不可用：138 项

#9 ALP Auto 和 #10 ALP RD 各有 69 项。对每个选版，强制 `falp-avx512bw`、`falp-neon`、`falp-sve` 各检查了 23 个文件；当前构建和测试主机均未执行这些指定的解码后端。日志为 `ALP decode backend unavailable on the pinned build/host`。这些项目没有对应后端的性能结果。

## 4. 输入或模式不兼容：540 项

| 选版或类别 | 数量 | 检查结论 |
| --- | ---: | --- |
| #8 Gorilla XOR2 独立 ST | 92 | 四种 `gorilla-xor2-tv-st` 配置各检查 23 个文件。输入没有独立 `start_timestamp` 列；观测时间列不能同时代替 ST。该输入档没有成功记录。 |
| #18–21 Sprintz | 92 | `float64` 位序列转换成四个 `uint16` 通道，超过所选 `lowdim` 路径的通道数限制。 |
| #79 ACD、#82 HIRE 多变量、#88 ACTSD | 80 | `shape` 检查拒绝行数或变量数不在输入档范围内的配置，包括将单值列数据交给需要至少两列的模式。 |
| #17 TSXor、#63–64 PLR、#73–78 Piecewise | 70 | TSXor 14 项含非整秒时间，精确转换到秒会丢失精度；PLR 14 项未满足严格递增、取值有界的整秒要求；Piecewise 的 PLX2 路径 42 项不满足整秒要求。 |
| #80 CORAD | 52 | 32 项涉及四个 LD TXT 文件，运行时未提供可用的模型清单；使用同一文件的独立训练窗口准备模型后，`corad-txt` 批次对应 16 项均通过。其余 20 项涉及 10 个 `univariate` 文件，所用批次训练流程要求至少两列，未生成模型。 |
| #35 LZ4 续写参数组合 | 46 | 单独设置了 `lz4_continuation_options.mode`，未同时设置 `lz4_operation=continuation`。补充批次使用配套参数运行 HC 续写，字节数不足的情况单独统计。 |
| #79 ACD binary32 配对 | 30 | 请求配对布局，但输入不满足两列 `float32` 的要求。 |
| #11 Pcodec C11 `conv1` | 27 | 所选值类型超过 32 位，超出 C11 `conv1` 当前允许的类型宽度。 |
| #35 LZ4 续写数据长度 | 22 | 可用窗口少于 49,152 输入字节；主批次和补充批次各 11 项。 |
| #14 NeaTS、#15 LeaTS 原生 `int64` | 12 | 成功读成整数的窗口未满足 NTI2 的 `[2147483648, 6442450944]` 值域；其他窗口还有第 2 节的整数读取问题。`neats-v-i64` 与 `leats-v-i64` 两个原生输入档均无成功记录。 |
| #40 Zstandard 字典训练 | 9 | 可用窗口少于 32,768 输入字节。 |
| #32 Brotli 字典复用 | 8 | 可用窗口少于 16,384 输入字节。 |
