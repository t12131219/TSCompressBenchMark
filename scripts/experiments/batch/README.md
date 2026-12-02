# 批量实验

```bash
scripts/experiments/batch/by-tag.sh --processing-input stream --first-output block --preview
scripts/experiments/batch/by-dataset.sh --selection 1 --data-dir datasets/mine --recursive --output runs/elf
scripts/experiments/batch/all.sh --data-manifest datasets/mine.json --incompatible record --output runs/mine
scripts/experiments/batch/lossy.sh --control acf --output runs/acf --metrics cr,rmse,acf_mae --format md
```

所有脚本接受 `basebench suite` 的选项。`all.sh`、`lossy.sh`、`lossless.sh` 和 `stream.sh` 分别默认选择所有编号、有损配置、无损配置和流式输入配置。标签筛选在同一字段内取并集，在不同字段间取交集。按标签查找时会搜索已登记的操作变体；`--all` 和显式的 `--selection` 默认使用代表配置，可用 `--all-variants` 增加已登记变体。

## 数据与参数

`--data` 和 `--data-dir` 接受 CSV、TXT 和 NPY 文件。直接读入的 CSV 和 TXT 默认有表头，分别使用逗号和分号作为分隔符，数值类型由现有读取规则确定。需要指定类型、列、时间单位、分隔符或无表头文件时，使用 `--data-manifest`。`--dtype` 和 `--input-format` 筛选实际输入，不转换文件格式或数值类型。

数据清单路径以当前目录为起点，清单中的文件路径以清单所在目录为起点。例如：

```json
{
  "datasets": [
    {
      "name": "sensor-a",
      "path": "sensor-a.csv",
      "format": "csv",
      "header": true,
      "dtype": "float32",
      "time": {"column": "timestamp", "unit": "unix_ms"},
      "value_column": "value",
      "max_rows": 10000
    },
    {"name": "sensor-b", "path": "sensor-b.npy", "format": "npy"}
  ]
}
```

`--time-column` 可以使用列名或从零开始的列位置。已有时间声明的解析规则保持不变；未声明时使用 Unix 毫秒。使用新数据文件时，原文件的行起点、列选取和时间轴设置不再适用。`--incompatible record` 将不兼容用例及原因写入结果；`--incompatible fail` 在发现此类用例时终止。

每个批量选项对应同名的 `BASEBENCH_*` 环境变量，例如 `BASEBENCH_DATA_DIR`、`BASEBENCH_DTYPE`、`BASEBENCH_CPU_BUDGET` 和 `BASEBENCH_PARAMS_JSON`。可重复选项的环境变量用逗号分隔；布尔环境变量接受 `1` 或 `0`。参数取值按命令行、环境变量、清单、代表配置的顺序确定。`--repetitions` 指定至少测量多少轮；可另用 `--min-encode-ms` 和 `--min-decode-ms` 指定累计编码和解码测量时长。两项时长和次数均达到要求时结束测量，结果记录实际次数和累计时长。

## 对比报告

指定 `--metrics`、`--sort-by`、`--group-by`、`--format` 或 `--report-output` 时，脚本会为本次运行生成报告。默认报告路径为结果目录下的 `compare.csv` 或 `compare.md`。这些选项及 `--output` 同样可通过环境变量提供，例如 `BASEBENCH_OUTPUT=runs/elf` 和 `BASEBENCH_METRICS=cr,encode_ms`。

`cr` 使用逻辑输入字节数和完整交付字节数计算；`encode_mb_s` 和 `decode_mb_s` 使用十进制 MB。`stage_layout_ms` 汇总有记录的布局阶段，并分别列出编码方向与恢复方向的测量值。没有记录或不适用的指标留空。对比报告按时间交付、质量类型和恢复目标区分用例，并在每组内排序。
