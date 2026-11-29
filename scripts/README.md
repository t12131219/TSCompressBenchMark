# 实验脚本

从源码目录或运行包内调用。下表中的脚本路径相对于 `scripts/`。除已注明的必填参数外，第一个参数为输出路径；第二个参数可替换默认配置。用户指定的相对路径以调用时的工作目录为起点。

| 脚本 | 默认输入和实验 | 默认输出或参数 |
| --- | --- | --- |
| `experiments/univariate/values-v2/elf.sh` | `examples/elf-f32.json`，单列浮点、ELF 块编码 | `runs/values-v2/elf/` |
| `experiments/multivariate/values-v2/sprintz.sh` | `examples/sprintz-delta-u16.json`，多列无符号整数 | `runs/values-v2/sprintz/` |
| `experiments/timestamped/timed-v2/mix-piece.sh` | `examples/mix-piece-unit-timestamp-f64.json`，显式时间轴 | `runs/timed-v2/mix-piece/` |
| `experiments/bytes/values-v2/zstd-levels.sh` | `configs/suites/zstd-levels.json`，同一字节输入的多个压缩级别 | `runs/values-v2/zstd-levels/` |
| `workflows/run-selections.sh` | `configs/suites/selections.json`，为 82 个选项分别选择适用输入 | `runs/selections/` |
| `workflows/compare-formats.sh` | `configs/suites/formats.json`，比较同一列的 CSV、TXT、NPY 窗口，并检查 ELF 对带时间轴输入的拒绝 | `runs/formats/` |
| `workflows/profile-stages.sh` | `configs/suites/stages.json`，测量样本布局、整数平移、跨步长布局和帧处理 | `runs/stages/` |
| `workflows/train-and-run-qabba.sh` | `examples/qabba-train.json` 训练；以生成的模型运行 `examples/qabba-model-f64.json` | `runs/qabba/`；第二、三个参数分别为训练和推理配置 |
| `workflows/recover-sample.sh` | 读取一次运行的帧及元数据 | 必填：运行目录、恢复值文件 |
| `workflows/report-suite.sh` | 从 `records.json` 生成 CSV | 必填：套件结果目录、报告文件 |

```sh
./scripts/experiments/univariate/values-v2/elf.sh runs/elf-demo
./scripts/workflows/recover-sample.sh runs/elf-demo runs/elf-demo.values.bin
./scripts/workflows/compare-formats.sh runs/formats-demo
./scripts/workflows/report-suite.sh runs/formats-demo runs/formats-demo.csv
./scripts/workflows/profile-stages.sh runs/stages-demo
./bin/basebench report --run runs/stages-demo --output runs/stages-demo.csv --stages
```

`workflows/run-selections.sh` 接受 `--progress auto|live|log|off`、`--progress-detail case` 和 `--verify-delivery`，可跟在输出目录和可选的套件配置路径之后。

源码目录中的 `build.sh`、`package.sh` 和 `test.sh` 分别编译、打包和运行项目自身测试。
