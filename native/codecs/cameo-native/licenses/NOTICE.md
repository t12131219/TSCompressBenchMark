# CAMEO 来源

算法来源：<https://github.com/cmcuza/cameo>，提交
`97d146b4d06662107fe6ac5aaf7b24f55a45d862`（2025-06-10）。原作者的 Cython
入口位于 `compression/lpc/cameo.pyx`、`compression/hpc/hp_agg_cameo.pyx`、
`compression/fgc/fg_cameo.pyx` 和 `compression/fgc/fg_agg_cameo.pyx`。
该提交未附许可证文件。

本目录提供独立 C11 实现及 `CAM1` 模型保存格式。保留点按各变体的自相关
统计、候选评分与堆更新顺序选择。并行变体使用 OpenMP 计算邻点评分。
