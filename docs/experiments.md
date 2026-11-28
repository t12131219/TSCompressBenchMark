# 实验配置与结果

## 输入及窗口

`input.source` 可以指定 `path`、`format`、`dtype`、CSV 表头、列名、缺失值标记与时间列。测试数据使用 `input.fixture`，由 `manifest` 和 `dataset` 选择一份输入。`skip_rows` 与 `max_rows` 在公共输入层选择窗口。按输入声明保留列顺序、整数符号和位宽、浮点位型及时间轴。显式输入转换及时间轴变更写入输入说明。相同类型的数值列按行排列；编码器要求其他排列时由对应适配器处理。

`input.time_axis.op: "add_external"` 按原始行号附加独立时间轴，可读取 `csv`、`txt` 或小端 `i64le`。时间文件覆盖值源的全部行，窗口仍由 `skip_rows` 和 `max_rows` 指定。外部时间轴的配置包括值源标识 `source_binding`、时间文件的 `sha256` 和 `alignment: "source_row_index"`。相对路径以声明该时间轴的配置文件所在目录为起点；套件覆盖 `time_axis` 时，以套件配置所在目录为起点。见 [TSXor 外部时间轴示例](../examples/tsx-external-axis.json)。 `input_time_axis_add_external` 的资源记录以时间轴缓冲区为范围。CSV 和 TXT 解析并校验整个时间文件，记录文件字节数作为输入量，只为所选窗口构造时间轴；`i64le` 的输入量为所选二进制窗口。

结构化 NPY 的字段提取记录为 `npy_extract_fields`，大端数值转为小端记录为 `npy_normalize_byte_order`。两者只处理所选窗口，保留浮点位型和独立时间字段，每个窗口的转换结果供各轮实验复用。资源统计按转换所管理的缓冲区有效字节计算，不计读取的原始窗口、解释器对象头和容量预留。

用 `check --config` 查看选定的编解码操作、类型、输入尺寸及执行参数。算法所需的误差、字典、模型和分块参数通过 `params` 设置。`repetitions` 控制重复次数；每次恢复使用该次生成的字节。供独立恢复的元数据随帧目录保存。

## 算法操作

- ELF、Elf+、Elf* 和 SElf* 的 `params.operation: "lifecycle"` 逐值写入原生块，在块结束时保存完整码流，解码时逐值读取并消费结束标记。`block_values` 默认为 512。块长可配置至 10,000 行；`float32` 的 Elf* 受作者值缓冲区大小限制，块长最多为 1,001 行。Elf* 在块结束前保存待编码的值；SElf* 在同一窗口的连续块之间保留学习状态。实验记录包含块数及首块完成时已读取的行数。可使用 `examples/elf-star-lifecycle.json` 和 `examples/self-star-lifecycle.json` 查看运行和恢复。
- ELF 家族的 `block` 与 `lifecycle` 可将仅含表头的 CSV 编码为一个零样本块。原生块保留所需的格式字段与结束标记；独立恢复生成空的值文件。
- ELF、Elf+ 和 SElf* 的 `params.operation: "transport"` 接收单列 `float64` 并逐值输出。`frame.bin` 依次保存作者压缩入口返回的片段，包含每个片段开头的保留字节；片段长度存放于 `frame.json` 的 `packet_lengths`，独立计入元数据大小。解码按作者入口的要求跳过保留字节。`block_values` 控制状态刷新的间隔；SElf* 在末值片段写入结束标记并在块之间延续模型。默认 `block` 操作测量块编解码。
- NeaTS 和 LeaTS 接收一列 `int64`。NeaTS 按原版规则平移整数窗口，恢复时减去随帧保存的偏移量；LeaTS 直接处理原始整数。`NTI2` 保存模型供独立恢复。误差按本轮所选原生解码入口的实际输出计算。参见 [NeaTS 示例](../examples/neats-i64.json)和 [LeaTS 示例](../examples/leats-i64.json)。
- NeaTS 和 LeaTS 均支持 `params.point_indices: [5, 0, 11]`，依次调用原生逐点访问。NeaTS 还支持 `params.row_range: [4, 12]`，调用原生 SIMD 区间扫描。索引从当前窗口的第 0 行开始，区间含起始行且不含结束行。查询报告记录模型加载、实际后端、调用次数和耗时。NeaTS 的查询单独记录逆平移；LeaTS 的 SIMD 尾部结果和逐点结果可能不同。整窗解码将 `neats_load_model` 单列计量。
- ELF 家族的 NPY 值列可包含正、负无穷。块编码和生命周期模式支持 `float32`、`float64`，可用的逐值传输模式支持 `float64`。无穷值在原生码流中按原始位型保存；SElf* 的首个 `float64` 块还可逐位恢复 `0xfff8000000000000`。对于不支持的 NaN 位型或所在块，`check` 和 `run` 报告从 0 开始的窗口行号。
- Chimp 和 ChimpN 的 `params.operation: "lifecycle"` 在块内逐值写入和读取，结束时交付包含原生结束标记的完整码流。每块使用独立的编码器和解码器。`params.block_values` 指定每块最多写入的行数，默认 512；可设置为作者实验采用的 1,000。仅含表头的 CSV 生成一个包含结束标记的原生块，独立恢复输出空值文件。ChimpN 的 `params.window` 指定历史窗口，默认为 128，可选 1 至 4096 之间的二次幂。NPY 保留 `float32` 和 `float64` 的原始位型。原版使用正规范 NaN（分别为 `0x7fc00000` 和 `0x7ff8000000000000`）标记块结束；`check` 和 `run` 会拒绝包含该位型的窗口，并报告从 0 开始的窗口行号。其他 NaN 位型和无穷值可逐位恢复。
- Gorilla 和 Gorilla XOR2 保留 NPY 值列的全部 binary64 位型。XOR2 按原版规则编码并恢复 Prometheus 的陈旧标记 `0x7ff0000000000002`。`params.operation: "resume-seek"` 根据 `split_row` 分两段写入。Gorilla 在同一个 `XORChunk` 上重新取得 `Appender`；XOR2 用已编码的原生块初始化新的 `XOR2Chunk` 后继续写入。随后按 `seek_row` 的时间戳定位。也可用 `seek_unix_ms` 指定一组 Unix 毫秒目标，按给定顺序在同一个原生迭代器上查询；两种参数只能选择一种。参见 `examples/gorilla-forward-seek.json`。迭代器只向前移动，目标超过末行时该次查询不返回样本。`performance.seek` 按查询顺序单独记录耗时、续写前的原生块大小、目标和命中行。XOR2 可通过 `input.source.start_time` 读取独立的起始时间列，参见 `examples/gorilla-xor2-start-time-f64.json`。CSV、TXT 使用与 `time` 相同的时间格式；结构化 NPY 的前两个字段依次为声明的 `<i8` 时间列和起始时间列。独立恢复写出数值、`.time.bin` 和 `.start-time.bin`，时间文件均为小端 `int64` Unix 毫秒。 原生吞吐率按 Gorilla 每行 16 字节、XOR2 每行 24 字节计算。未提供独立起始时间时，XOR2 的原生布局以零填充该字段，恢复只写出值和时间轴。布局转换及输出复制另行计量。

Gorilla 与 Gorilla XOR2 的批量模式接受仅含表头的 CSV。零样本原生块分别占 2 字节和 3 字节，可保存、恢复和续写。恢复生成空的值文件及配置中指定的时间轴文件；定位不返回样本。向已保存的块追加零行时，原生字节保持不变。

对已保存的 Gorilla 或 Gorilla XOR2 帧，可运行 `./bin/basebench seek --run runs/gorilla --at-unix-ms 1577836801000 --at-unix-ms 1577836805000`。命令仅需运行目录中的 `frame.bin` 和 `frame.json`。按给定顺序在同一个原生迭代器上定位，较早的目标不会使迭代器回退。每个结果包含目标、原生定位耗时和命中的样本；无匹配时 `sample` 为 `null`。命中样本以十六进制 `value_bits` 返回 binary64 位型，Gorilla XOR2 另返回 `start_unix_ms`（无起始时间时为零）。

对已保存的 Gorilla XORChunk 或 XOR2Chunk，可运行 `./bin/basebench append --run runs/xor2 --config examples/gorilla-xor2-f64.json --output runs/xor2-extended`。配置须使用与已保存块相同的选项，并指定待追加的输入窗口。新目录可用于 `recover`、`seek` 或再次 `append`，原运行目录保持不变。两段合计最多 65,535 行。XOR2 无起始时间的样本使用原生零值。`append.json` 分别记录原生续写、样本布局准备和输出复制耗时。

XORChunk 仅能从在字节边界结束的已保存块续写。其原版 `Reset` 和 `Appender` 组合从新字节开始写入；若最后一个字节尚有填充位，命令给出诊断且不写入新块。同一次运行中从同一个块重新获取 `Appender`，仍可在字节内部续写。


- ALP（#9）和 ALP-RD（#10）接收单列 `float32` 或 `float64`。非空窗口按最多 102,400 行的行组编码。原生向量为 1,024 行；末向量不足时，用该向量首值补足，行组采样和恢复行数均使用原始值。`alp_pad_tail_vector` 单列补齐耗时、填充字节和工作缓冲区用量，补齐耗时不计入 codec 编码时间。#9 按原版采样选择 ALP 或 ALP-RD，#10 直接调用 ALP-RD。`ALN2` 由 BaseBench 封装原版 FastLanes 向量数据、参数与异常值，供独立恢复。`execution.backend` 可指定 `scalar-unfused`、`falp-scalar`、`falp-avx2` 或 `falp-avx512bw`；默认选择可用的融合解码路径。融合 AVX 后端适用于 binary64 的 ALP 向量。`codec_options` 记录实际使用的行组类型、向量数量与解码路径。
- Serf-XOR（#12）和 Serf-Qt（#13）接收一列有限的 `float32` 或 `float64`，原生块最多含 65,535 个值。`params.append_values` 设置块内单次写入的行数，范围为 1 至 65,535；省略时逐块调用批量编码。Serf-XOR 保留跨块状态，支持 `window`（默认 4096）及仅适用于 `float64` 的整数 `adjustment`。Serf-Qt 在各块独立量化。两者均可用 `params.block_values` 设置原生块的行数，范围为 1 至 65,535，默认 65,535。尾块使用剩余行数。独立恢复时，Serf-XOR 按原生结束标记读取各块，Serf-Qt 从原生块头读取实际行数。见 [Serf-XOR 示例](../examples/serf-xor-append-f64.json)及 [Serf-Qt 示例](../examples/serf-qt-append-f32.json)。
- Serf 的 `params.epsilon` 默认为 `0.001`。`serf_quality` 分别报告请求值、原生库实际使用的值及最大绝对误差；实际误差可以超过请求值。`native_payload_bytes` 仅包含原生块，`payload_bytes` 另含 `SFX1` 或 `SQT1` 帧头与块目录。编解码统计包含原生编解码调用；上下文创建与释放、参数查询、缓冲区处理及帧封装与拆解分别统计。空间数据以适配器能单独统计的字节缓冲区为限。
- Serf 编码与解码按块记录输入缓冲区的使用次数。批量编码、分次写入和解码均借用原缓冲区，不分配或复制块输入。输出块的复制、压缩帧的封装与拆解，以及多块恢复值的拼接分别计量；单块恢复无需拼接复制。`run` 和 `recover` 使用相同的统计方式。
- Sprintz #18 和 #19 支持 `params.native_query: true`，输入为通用布局的 `uint8` 或 `uint16`，使用 AVX2 执行作者的 `MaxQuery` 和 `SumQuery`。`performance.native_queries` 按原生消息报告最大值和有符号 32 位累加值。原样存储的尾部元素不参与查询；解压仍恢复完整窗口。报告单独记录查询用时、工作缓冲区分配和结果复制。
- Sprintz（#18 至 #21）接收同类型的 `uint8` 或 `uint16` 值列，按行排列。#20 和 #21 的 Huff0 入口按上游实现自动选择内层布局。`params.message_bytes` 设置单条原生消息的输入上限，范围为 65,536 至 16,777,216 字节。超过 65,536 字节时须使用 `path: "auto"`。行数按列宽计算，消息总在完整行后结束；末条消息可以较短。扩展帧 `SFB3` 保存消息大小，供独立恢复和查询使用。Huff0 变体的内层压缩消息仍受 128 KiB 上限约束，超出时可减小 `message_bytes`。见 [扩展消息示例](../examples/sprintz-large-message-u16.json)。编码和解码分别计量 C/C++ 工作缓冲区的分配、带填充的输入准备以及编解码本身。工作缓冲区按块分配，报告每轮分配总量和单块最大空间。输出阶段区分 C/C++ 写入调用方缓冲区与 Python 构造字节串的复制。复制不计入原生编解码时间，C/C++ 复制使用已分配的目标缓冲区；Python 复制记录新建字节串的大小。
- ZFP 按原生字段编码。单列默认是一维，表格默认是二维且列轴变化最快。可通过 `params.field_shape` 指定一至四个轴长，第一轴变化最快，轴长乘积须等于窗口的元素数。可选 `reversible`、`rate`、`precision` 和浮点 `accuracy`。
- ZFP 字段可通过 `params.field_strides` 指定每个轴在内存中的步长，单位为标量元素。零使用该轴的连续步长，负值表示反向，可设置轴置换。CPU 字段可设置填充；CUDA 固定码率字段只接受连续的主机存储，允许反向和轴置换，不允许填充。布局必须满足 ZFP 适配器的非重叠矩形条件：按步长绝对值排序后，每个非单元素轴的步长须覆盖前面各轴占用的范围；后备缓冲区最多 1 GiB。原始窗口按第一轴变化最快的顺序映射到逻辑坐标。`prepare_zfp_strided_field` 单独记录重新布置的耗时和内存。压缩帧与等价连续字段相同，解码输出原始逻辑顺序。见 `examples/zfp-strided-f64.json`。
- ZFP 的 `execution.backend` 可选 `auto`、`serial`、`openmp` 或 `cuda`。`auto` 在 `execution.native_threads` 大于 1 时使用 OpenMP 编码；OpenMP 帧使用串行解码。`params.chunk_size` 指定每个 OpenMP 分段的块数。CUDA 仅用于一至三维的 `rate` 模式，使用 CUDA 完成本轮编解码，独立 `recover` 使用串行 CPU。结果分别记录编码和解码后端。原生编码阶段记录每轮实际 OpenMP 线程数及其最大值；线程请求仍保留在 `execution.native_threads`。CUDA 不报告 CPU 编解码线程数。
- ZFP 的 `params.mode: "expert"` 接受 `int32`、`int64`、`float32` 或 `float64` 的一至四维字段，并将 `params.parameter` 中的 `minbits`、`maxbits`、`maxprec` 和 `minexp` 传给 `zfp_stream_set_params`。`field_shape` 仅指定轴长，不改变窗口的值顺序。`frame.bin` 使用 ZFP 原生完整头部，保存类型、各轴长度和实际参数。`recover` 按原窗口的值顺序输出。单列和四维字段示例分别见 `examples/zfp-expert-f64.json` 与 `examples/zfp-expert-4d-f64.json`。
- `params.operation: "array"` 使用一至四维的原生固定码率压缩数组，支持 `float32` 和 `float64`。默认采用单列或二维表的形状。可设置 `field_shape`，各轴长度乘积须等于输入窗口的值数，第一轴变化最快，输入字节顺序保持不变。见 [单列示例](../examples/zfp-array-f64.json)和[四维示例](../examples/zfp-array-4d-f64.json)。`parameter` 为每值请求位数，`cache_bytes` 为缓存目标容量，`updates` 为 `[索引, 值]` 数组，`read_ranges` 为半开区间数组。平面索引从 0 开始，默认按行展开且列变化最快；声明 `field_shape` 后，索引按所声明的数组轴顺序展开。更新提交后读取区间；误差相对含更新值的原始窗口计算。`performance.array` 记录实际码率、缓存容量、更新、提交、读取、导入和导出。`recover` 从提交更新后的原生数组字节恢复整个窗口。
- Titchy 接收单列 `uint64`，`params.bits_per_sample` 指定原生样本位宽（1 至 64）。`params.operation: "stream"` 逐值输入、按原生状态生成数据包并在结束时提交末尾数据。`params.chunks_per_packet` 指定每包的目标块数，默认值与原版流式命令相同，为 1。分段边界和新增字典项上限也会结束当前数据包。`frame.bin` 使用 TSTR 保存原生数据包及其块数；`performance.stream` 记录首次产生数据包时已输入的样本数、截至该时点的累计编码时间和结束操作耗时。示例见 `examples/titchy-stream-u64.json`。
- fABBA 的 `fillm` 和 QABBA 的 `fill_value` 按各自原版规则填补 NaN。`mean` 和 `median` 使用与输入窗口等长的工作缓冲区；`zero`、`ffill`、`bfill` 只分配填补结果缓冲区。填补和将结果复制到交付给编码器的值缓冲区分别记录，均不计入编解码或模型拟合耗时。
- TSXor 接收单列或多列 `float64`。超过 255 个值列时，`TSX2` 从原生载荷读取列数。保留 NPY 值列的全部 binary64 位型，包括无穷值和 NaN 的有效载荷。每行须提供非零的整秒 Unix 时间戳；编码前精确转换为秒，解码后恢复为毫秒。每列使用作者实现固定的 127 项历史窗口。可用 `params.block_timestamp` 指定原生块起始时间（Unix 秒），默认取首行时间；首行时间减去块起始时间须为 `uint32` 范围内且不等于 16,383。块起始时间和差值写入原生载荷。`params.operation: "online"` 单独记录逐行追加和结束的耗时；完成后生成可独立恢复的帧。编码输出缓冲区和解码目标缓冲区的分配分别计量，包含缓冲区初始化的时间和字节数，不计入原生编解码耗时。见 `examples/tsx-block-timestamp.json`。
- FSE（#28）的 `params.operation: "symbols16"` 接收一列 `uint16`，按 16 位符号编码。`max_symbol` 默认为 286，可设为 1 至 286，设为 0 时使用原版上限 286；`table_log` 可设为 0 至 13，0 使用原版默认值，非零值由各块的原生编码器按实际符号分布和块长调整。越界值在编码前报告。FEC1 帧记录符号类型，独立恢复按原 `uint16` 位型输出。见[16 位符号示例](../examples/fse-u16-symbols.json)。
- Huff（#29）在 `params.operation: "block"` 下使用独立块，每块生成自己的 Huffman 表。`params.huffman_streams` 可设为 `1` 或 `4`，默认为 `4`。FEC1 块目录保存压缩流类型，独立恢复时自动选择对应原生解码入口；原样块和单符号游程块沿用相同表示。见[单流示例](../examples/huff-single-stream.json)。
- FPC 直接使用一列 `float64`，`params.level` 取 0 至 24，默认 20。原版每块最多编码 32,768 个值，同一文件流的预测器状态跨块保留。NPY 保留 binary64 位型，包括无穷值、NaN 的有效载荷、带符号的零和次正规值。`FPC1` 保存原生 FILE 码流以及独立恢复需要的行数和级别。`performance.stages` 分别记录打开和关闭 FILE 流、帧封装与拆解、缓冲区复制；这些操作不计入原生编解码耗时。FILE 流内部的分配量未测。
- Greedy PLR 和 Optimal PLR 支持隐式行号、严格递增的整秒时间戳和显式 `float64` 坐标。拟合沿用 Rust 原版的分段行为，实验记录提供实际恢复误差。
- SplineOP（#66 至 #72）按隐式行号拟合有限的 `float64` 数据。可传入单列或多列；多列共同选择分段点，每个分段保存各列独立的二次曲线。`nstates`、`seed`、`data_var` 控制候选状态，`initial_speed_size` 指定估计初速度所用的窗口长度，也可用 `initial_speeds` 直接提供速度。`candidates` 可直接提供每行各候选状态；迭代选项接受 `data_states` 作为候选中心，默认使用首次拟合的恢复值。多列配置中，每个状态、中心或速度用数组按值列顺序表示。惩罚选项使用 `beta`，#67 和 #70 另有 `margin`，#72 使用 `changepoints`。单列和多列分别使用 `SPO1`、`SPO2` 保存模型；两种帧均可独立恢复。候选准备、初速度估计、迭代中心计算和模型写入单独记录。`work_bytes` 限制拟合所需的估算工作内存。
- 单变量与多变量共用算法入口的项目按原生列布局配置。并发执行若干独立实验由 `suite` 调度；套件的 `cpu_budget` 限制同时运行的原生线程总数。
- `train` 保存算法的码本、字典或模型；训练配置、推理配置和模型路径分别指定。QABBA 的训练与推理示例使用不重叠的窗口。

ZLIBH 保存原版输出的每个块，包括压缩后大于输入的块。FSE、Huff 与 ZLIBH 的 FEC1 实验分别报告上下文初始化、帧处理和输出复制。支持的 16 位符号缓冲区转换与 ZLIBH 解码的输入缓冲区准备也单独计量。原生压缩载荷大小不含 FEC1 帧头和块目录。

## 结果与测量

`records.json` 中，`input_bytes` 表示提交压缩的输入量，`payload_bytes` 表示 `frame.bin` 实际大小；适用时单列 `native_payload_bytes`。`complete_delivery_bytes` 包括帧及其元数据。压缩率以输入量除以对应交付大小。

`performance.stages` 分别记录输入准备、编解码和已测量的适配操作。已分离的适配耗时不计入编解码吞吐率。适配阶段提供按调用统计和每轮采样，记录实际经过时间、线程 CPU 时间、输入与输出量、可确定的复制量及临时缓冲区峰值。无法独立归属的指标用 `null` 表示。已选窗口的跨列提取、缺失值填补及显式时间轴操作以 `scope: "input_transform"` 分别记录，每个窗口执行一次，结果供该窗口的各轮实验使用。`input_impute` 记录值缓冲区的分配、峰值和复制量；`filled_value_bytes` 单列替换缺失值时写入的字节。行主序表使用同一个工作缓冲区，异构表只处理含缺失值的列。窗口没有缺失值时复用原值缓冲区。资源统计以显式管理的值缓冲区为范围。`input_prepare.includes` 列出已计入输入准备总耗时的转换阶段，汇总时不重复相加。`performance.repetitions` 提供每轮编解码用时和该轮总体用时，`performance.end_to_end_ns` 表示到结果生成前的整体耗时。

运行记录还提供以下经过时间，以纳秒为单位：

- `window_to_first_frame_ns` 从开始准备窗口计至首轮压缩帧在内存中形成，包括一次性输入准备和初始化。
- `encode_window_ns_median` 和 `decode_frame_ns_median` 是各轮从已准备窗口到压缩帧、从压缩帧到恢复缓冲区的中位耗时。各轮原始值保存在 `performance.repetitions` 中，包含适用的正向或逆向转换及帧处理。
- `frame_delivery_ns` 记录创建输出目录、写入压缩帧、生成并写入帧元数据所用的时间。`window_to_validated_delivery_ns` 计至两份文件写完，包含全部实验轮次及结果校验。
- 独立 `recover` 命令的 `performance.input_to_restored_ns` 从读入帧和元数据计至恢复缓冲区就绪，`input_to_written_ns` 计至值和辅助轴文件写完。 TSXor、Gorilla 系列、NeaTS、LeaTS、Mix-Piece、Sim-Piece、ACD、Titchy、Pcodec 和 FPC 的恢复记录还分别列出原生解码以及实际执行的逆转换或拆帧阶段。Mix-Piece 和 Sim-Piece 的原生解码吞吐按恢复值字节计算，独立重建的时间轴由转换阶段单列。 Serf 报告拆帧、原生解码、块缓冲区复制及拼接，并附上实际生效的误差参数。带时间轴的 PMC-MR 和 Swing 分别测量原生解码与 `float64` 输出扩宽；HIRE 分别测量原生解码和逆归一化，并报告实际使用的线程信息。PLR 的原生解码可同时输出值和显式坐标，随后的坐标复制或时间轴还原单独计量。Piecewise 的原生解码输出值，显式坐标从帧中另行提取；若坐标表示时间，还单独计量整数时间轴还原。隐式行号模式不报告这些逆转换。ELF 分别计量块位长或片段长度缓冲区的准备、解码及输出复制。Chimp 和 ChimpN 使用原帧缓冲区解码各块，输出块复制及多块拼接单列。ALP 分别计量头部读取、解码及输出复制，并记录实际执行的解码路径。Sprintz 分别记录压缩块提取、C/C++ 工作缓冲区分配、带填充的输入准备、原生解码、C/C++ 输出复制、Python 输出复制和多块拼接；单块无需拼接。ZFP 分别记录适用的帧载荷复制、压缩数组载入和原生解码；独立恢复使用串行 CPU 后端。ABBA、CAMEO、COF、SplineOP、APCA 和变换类算法分别计量原生解码与恢复值复制。QABBA 的字节压缩符号模式另列帧拆解与符号编号恢复，原生解码明细区分符号字节解压和模型恢复。CORAD 和 ACTSD 分别计量原生解码及实际执行的布局转换；ACTSD 另列时间轴与值的分离。Kangaroo 和 PBEPLA-RR 分别记录原生解码和输出复制。字节算法的恢复记录另列实际执行的字典或编码表初始化；对于 LZ4 连续块，解码字节数只计算字典前缀之后的输出。

`report` 将运行记录中的上述五项指标写入 CSV，编解码吞吐率仍使用原生编解码用时。 `report --stages` 从单项或套件结果导出阶段明细，每行对应一个测量阶段。报告保留方向、统计方式、调用次数、耗时、缓冲区用量及 `includes`；未测字段留空。未执行阶段测量的用例保留状态和原因。导出仅读取现有记录。 `report --stage-samples` 将每次观测单独导出，`repetition` 从 1 开始。窗口准备只执行一次时，该列留空，`reused_by` 保留复用范围。原生编解码的观测包含每轮耗时、CPU 时间和调用次数；仅保存在阶段汇总中的缓冲区数据不在观测行中重复填写。

无损模式检查恢复值、类型布局及适用的时间轴。有损选项记录最大绝对误差，并按相应模式检查声明的容差。套件的报告保留每项的状态及原因，性能汇总使用成功的运行。


套件用例可用 `expect_rejection` 指定原生输入拒绝原因中应包含的文本。兼容检查返回 `source-input-reject` 且原因含指定文本时，记为 `rejected_as_expected`。配置无效、文件读取或解析错误、输入获准以及原因不匹配均记为 `failed`。指定 `skip_reason` 的用例记为 `skipped`，无需提供运行配置。预期拒绝和跳过均不运行编解码，也不进入批量吞吐统计；它们的原因保留在两种 CSV 报告中。只有跳过用例的套件记为 `skipped`；任何非预期失败会使命令以非零状态退出。

## libdeflate 独立块

DEFLATE（#34）支持 `params.variant: "raw"`、`"zlib"` 和 `"gzip"`，默认为 `"raw"`。后两种模式为每个独立块生成一个原生 zlib 流或 gzip 成员。`block_bytes` 指定未压缩块大小；`level` 指定 libdeflate 压缩级别。独立恢复根据帧元数据中的块长度和格式解码，保留原窗口的字节次序。见 [zlib 示例](../examples/deflate-zlib-blocks.json)和 [gzip 示例](../examples/deflate-gzip-blocks.json)。

## Snappy 独立块

Snappy（#38）的 `params.level` 可设为 `1` 或 `2`；省略或设为 `0` 时使用原生默认级别 `1`。两种级别共用原生 Snappy 解码入口。`block_bytes` 控制每个独立块的未压缩字节数。见[级别 2 示例](../examples/snappy-level2.json)。

## LZ4 连续块

选择 #35，并设置 `params.operation` 为 `continuation`。`variant` 可选 `fast` 和 `hc`：前者用 `acceleration` 控制搜索，后者可配置 `level`（1 至 12）。`prefix_bytes` 和 `block_bytes` 默认为 16384，各自可设为 1 至 65536。输入前缀作为初始字典，其后的数据逐块压缩，同一会话保留前块历史。可直接输入字节文件；使用 `serialization: "row-major"` 可将同类型的多列数值按行序列化为小端字节。参见 [LZ4 连续块示例](../examples/lz4-continuation.json)。

`L4C1` 帧保存字典前缀、块目录和原生 LZ4 载荷。恢复无需原输入或外部字典。字典和目录计入完整交付大小。阶段报告分别记录字典准备和恢复、编码端保存历史、载荷复制、组帧与拆帧、恢复值复制。编解码时间只计入原生压缩和解压调用，吞吐率按后续块的未压缩字节数计算。

## 字节与熵编码的原生参数

字节模式接收原始字节流。读取数值文件时，单列使用其声明或推断的类型；多列须具有相同类型，并设置 `params.serialization: "row-major"`。数值按行和选定列顺序排列，多字节值使用小端字节序。`check`、`run` 和 `recover` 通过 `input_representation` 区分原始字节、单列数值和数值表，并用 `byte_value_schema` 报告数值的类型、列顺序和字节布局。`recover` 输出按该格式排列的二进制值。

`byte_input_window_read` 记录数值窗口读取阶段的经过时间、线程 CPU 时间和生成的值缓冲区大小。文本解析直接生成数值字节，NPY 读取直接取得或整理数值缓冲区；该阶段包含读取和准备两者，并包含在 `input_prepare` 中，每个窗口计量一次。编解码复用该缓冲区，两个阶段均不计入 codec 耗时。读取期间未单独测量的分配和复制数据量留空。FSE 的 `symbols16` 使用独立的原生 `uint16` 输入模式。

`params.operation: "stream"` 将整个输入窗口作为一次原生流处理。Brotli、Bzip2、XZ、Zstandard 支持流式帧；LZ4 还需设置 `variant: "frame"`。指定 `operation: "block"` 时使用独立块。可设置 `block_bytes`，默认 65536；LZ4 独立块有 `fast`（`acceleration`）和 `hc`（`level`）变体，LZSSE8 有 `optimal` 和 `fast` 变体。详细参数名由算法登记给出。

九种默认字节块算法直接从输入缓冲区读取各块。阶段报告单独记录原生会话初始化、输出缓冲区分配、结果复制，以及编码时多个压缩块的拼接。解码将各块直接写入最终缓冲区；独立恢复使用同样的计量方式。

使用额外原生参数的独立块及流式模式直接读取输入缓冲区。阶段报告单独记录流输出缓冲区分配、原生输出复制及有多个片段时的拼接。字典初始化和帧内字典的写入、提取仍分别计量。

LZSSE2 和 LZSSE8 直接保存原生块，压缩后的块长度记录在 `frame.json`。编码和解码的计时与缓冲区分配、输出复制及块拼接分开记录。LZSSE8 可用 `variant: fast` 选择原生快速解析。

Zstandard（#40）的 `params.variant: "magicless"` 选择无起始魔数的原生帧，可用于独立块或整个窗口的流式压缩。帧元数据保存格式，独立恢复据此选择原生解码模式。使用 `variant: "frame"` 时默认生成标准 Zstandard 帧。见[无魔数流示例](../examples/zstd-magicless.json)。

LZ4 独立块使用 `operation: "block"`，`variant` 可为 `"fast"` 或 `"hc"`。可用 `model` 载入原始字典，或用 `dictionary_prefix_bytes` 从当前窗口提取字典。每个块重新加载同一字典，不继承前一块的内容；字典前缀仍属于被压缩的窗口。字典字节随压缩块保存，原生载荷大小单独报告，字典加载和块初始化耗时与编解码时间分开。见[字典块示例](../examples/lz4-block-dictionary.json)。

LZ4 字典帧使用 `operation: "stream"`、`variant: "frame"`。通过 `params.model` 或 `run --model` 提供原始字典字节，也可通过 `dictionary_prefix_bytes` 从窗口开头取出字典；两种方式只能选一种。字典前缀仍属于被压缩的窗口。原生字典最多使用所供字节的末尾 65,536 字节，链接块和独立块均支持字典。`content_size` 省略或设为 `0` 时不在原生帧头保存长度；若提供非零值，则须等于输入窗口的字节数。`frame.bin` 先保存字典字节，再保存原生 LZ4 帧；`native_payload_bytes` 只统计原生帧。恢复从交付帧读取字典，无需字典文件。字典读取或提取、正反向初始化及交付帧封装与拆解分别计量，初始化的空间字段记录字典相关缓冲区。参见 [LZ4 字典帧示例](../examples/lz4-frame-dictionary.json)。

Brotli 支持 `window`、`mode`、`lgblock`、`dictionary_prefix_bytes` 及外部字典。Bzip2 支持 `work_factor` 与 `small`。XZ 默认独立块调用 lzbench 使用的 `lzma_stream_encoder_mt`，设置一个工作线程且不写入校验值。XZ 流式模式支持滤波器链（`filter0` 至 `filter2`）、`dict_size`、`preset`、`check`、`threads`。例如 `filter0: 3`、`filter0_distance: 1` 使用 Delta 滤波器。Zstandard 支持 `strategy`、`window_log`、`workers`、`job_size`，`workers` 与原生参数 `param.400` 都表示后台工作线程数，CPU 预算还包括调用线程。两个算法均记录原生作业数和实际处理作业的线程数。

Brotli 支持在一个流内拼接片段。在 `operation: "stream"` 下设置 `fragment_bytes`（1 至 67,108,864 字节）；每段使用独立编码器和相同参数，流偏移量由前面各段的未压缩字节数确定。在末段之前调用 `BROTLI_OPERATION_FLUSH`，末段调用 `BROTLI_OPERATION_FINISH`。拼接后得到一个原生流，可由标准 Brotli 流解码器直接读取，恢复不需要片段边界。`param.9` 省略或设为零，后续片段的偏移量由程序计算。参见[流片段示例](../examples/brotli-fragments.json)。

Brotli 外部字典通过 `params.model` 提供，`dictionary_type: 0` 表示原始字节，`dictionary_type: 1` 表示 Brotli 序列化字典。恢复从交付帧读取字典。`native_context_initialize` 分别记录编码和解码初始化的经过时间、线程 CPU 时间，以及字典副本和原生字典结构占用的空间。`allocated_bytes` 统计整个初始化阶段的累计分配量，`temporary_peak_bytes` 统计同一时刻占用的最大字节数，`copied_bytes` 记录输入字典的副本大小。独立块共用一次编码字典准备；解码按块附加字典，峰值空间不累加。参见[原始字典示例](../examples/brotli-dictionary.json)和[包含词表及词条变换的序列化字典示例](../examples/brotli-serialized-dictionary.json)。

Bzip2 的 `level` 为 1 至 9，控制原生块大小；`work_factor` 为 0 至 250，控制编码器的排序策略，其中 0 使用库默认值。`small: 1` 使用低内存解码器，同一个原生流可由两种解码方式恢复。基准程序的 `block_bytes` 用于划分独立 Bzip2 流。见 [Bzip2 低内存解码示例](../examples/bzip2-small-memory-stream.json)。

XZ 的 `block_size` 指定原生容器内的块大小，与基准程序的 `block_bytes` 分开设置。`timeout_ms` 控制单次 liblzma 调用的等待时间；等待后可继续处理同一帧。见 [XZ 多线程滤波示例](../examples/xz-mt-filters.json)。

Zstandard 的 `pledged_size` 为每个原生帧声明未压缩的字节数；省略或设为 `-1` 时由编码器确定。流模式使用整个窗口的字节数。独立块模式若存在长度不同的尾块，应省略该参数。参见 [Zstandard 字典流示例](../examples/zstd-stream-dictionary.json)。

Zstandard 的 `dictionary_type` 使用原生枚举：`0`（默认）根据字典头识别格式，`1` 将字典视为原始字节，`2` 要求传入完整的 Zstandard 字典。编码和独立恢复使用同一种解释方式。见[原始字典示例](../examples/zstd-raw-dictionary.json)。

设置 Zstandard 的 `reference_prefix: 1` 后，编码和解码在每个原生帧开始时调用原生前缀接口，引用 `model` 或 `dictionary_prefix_bytes` 提供的字节。该模式默认按原始字节解释前缀，也可显式设置 `dictionary_type`。帧随附前缀内容，独立恢复时无需原文件。见[原生前缀示例](../examples/zstd-reference-prefix.json)。

`train` 也支持 #28、#29 和 #40，分别生成 ETB1 熵编码表或原生 Zstandard 字典。FSE/Huff 的独立字节块可配置 `max_symbol` 与 `table_log`。`max_symbol: 0` 使用原版上限 255；`table_log` 可设为 0 至 12，0 使用原版默认值，非零值由各块的原生编码器按实际符号分布和块长调整。训练窗口须为 2 至 32768 字节且包含至少两种不同的字节。预建表按训练窗口的实际频数构建；`check` 和 `run` 会拒绝含有表中未出现字节的输入。FSE 表的 `table_log` 可省略或设为 `0`（原版默认值），显式值须为 5 至 12 且满足 `FSE_normalizeCount` 对该频数表的要求。Huff 的训练可选择 `huffman_streams: 1` 或 `4`。Huff 训练得到覆盖 256 个字节且码长均为 8 位的表时，`ETB1` 只保存表头，数据块按原始字节保存。Zstandard 的 `training.capacity` 和 `training.sample_bytes` 分别指定字典容量和每个训练样本的长度。训练后的 `model.bin` 使用 `run --model` 或 `params.model` 传入。交付帧包括实际模型，恢复不访问训练目录。训练、模型读取与原生状态初始化分别计量。训练时，FSE/Huff 的表序列化、Zstandard 的样本长度表与输出缓冲区准备，以及共同的字节复制与文件写入均在 `dictionary_fit` 之外记录。使用 ETB1 表编解码时，模型封装、块处理和输出复制分别计量。块处理包含描述字段的读写及输出缓冲区分配。原生载荷字节数排除模型和各块的 9 字节描述字段。同类型多列数值训练输入使用 `params.serialization: "row-major"`；训练记录保存 `byte_value_schema`，并分别记录数值窗口读取与 `dictionary_fit`。FSE 的 `symbols16` 在压缩时为各块生成编码表。

## ACD 配对与 Titchy 查询

ACD 可读取一列 `int64`，也可将一列 `float64` 的 binary64 位模式直接作为 64 位字传给原生编解码器，并按原始类型恢复。浮点输入示例见 `examples/acd-float64.json`。ACD 可通过 `params.pair_layout` 接收两个 binary32 列。`packed` 按符号、指数和尾数字段拼接，`morton` 交错两列的比特，`concat` 对应原版 `COrderEncodeFloat`，默认将第一列置于高 32 位、第二列置于低 32 位。`packed` 使用原版 `IEEEDecodeFloat` 的恢复规则，清除两列的符号位。`morton754` 对应原版 `ZOrderEncodeFloat754` 和 `ZOrderDecodeFloat754`。使用默认位数时，大于 `2^63` 的值恢复为位型 `0xffffffff` 的 NaN，小于 `-2^63` 的值恢复为正零，区间内的有限值保留位型。可能发生位丢失的布局均按原始输入报告位型是否一致，绝对误差与均方根误差只对两端均有限的分量计算，其他分量单独计数。`concat`、`morton`、`morton754` 接受 `pair_bits`（1 至 64，默认 32），并将其与布局一同保存。`concat` 按该位数移位及提取两列；`morton` 和 `morton754` 最多交错每列 32 位。非默认位数可能丢失部分位，恢复结果按原版位运算计算。每种布局分别记录正向配对和逆配对的耗时与缓冲区用量。

两列 `int64` 可选择 `pair_layout: "concat-int"`（`COrderEncodeInt` / `COrderDecodeInt`）或 `"morton-int"`（`ZOrderEncodeInt` / `ZOrderDecodeInt`）。`pair_bits` 默认 32，范围为 1 至 64，与布局一同保存，供独立恢复使用。整数拼接先左移第一列，再与未掩码的第二列按位或；拆分时按原版规则对第一列执行算术右移。整数交错使用两列的低位，64 位压缩字容纳的交错位最多每列 32 位；逆转换按原版的有符号位移规则执行。输入超过配对字可表示的范围时，恢复值可能与输入不同，运行报告会记录这一差异。每行的原始表数据和恢复结果各占 16 字节；原生编解码处理每行 8 字节的配对字，吞吐量按这部分字节计算。

`params.block_values` 设置 ACD 每块的 64 位字数，默认 512，最大 1,048,576。双列配对时每行产生一个字，末块按实际行数编码。若原生块的段目录无法写入单字节长度字段，应减小块长。`records.json` 的 `acd_blocks` 列出各块的行数、原生字节数和分段数；外层长度字段计入 `frame_block_directory_bytes`。配对缓冲区直接送入原生编码器，逆配对阶段计入恢复表缓冲区的分配和结果复制。以 1,024 行为块长的用法见 `examples/acd-block-extents.json`。

Titchy 的 `TCHY` 帧支持 `params.queries`，其中 `samples`、`bits` 为索引数组，`ranges` 为 `[起始样本, 样本数]` 数组。位索引按样本从最高位开始计数。查询在原生索引读取器中执行，时间及实际读取字节、调用次数写入 `performance.native_queries`。

`params.operation: "collect"` 使用流式编码器生成原生数据包，再按 `StreamCollector` 的规则将字典和编码对写入可索引的 `TCHY` 帧。收集过程不恢复样本，也不重新编码样本。`params.chunks_per_packet` 控制分包；`titchy_collect_packets` 单独统计收集耗时及缓冲区用量，`performance.stream` 报告首包位置和原生数据包字节数。见 `examples/titchy-collect-u64.json`。

### Titchy 原始字节

`input.source.format: "bytes"` 可在 `batch`、`stream` 或 `collect` 模式读取文件字节，`skip_rows` 和 `max_rows` 此时分别表示起始字节偏移和最多读取的字节数。`params.bits_per_sample` 可设为 8 至 64 位之间的任一整字节宽度，窗口必须包含整数个样本。`params.endian` 取 `0`（小端，默认）或 `1`（大端）。查询以该窗口划分出的样本为单位，`bits` 仍按每个样本的最高位开始计数。

`input_bytes` 是原始窗口的字节数，`native_input_bytes` 是传给编解码器的 `uint64` 样本缓冲区字节数。转换和逆转换分别记录为 `titchy_unpack_raw_samples`、`titchy_pack_raw_samples`，其中包括经过时间、CPU 时间、输入和输出字节数及缓冲区大小。编解码耗时不包含这两个阶段。`recover` 根据 `frame.json` 选择字节输出。批量和数据包收集模式从 `TCHY` 读取样本宽度和字节序；流式模式从 `TSTR` 读取样本宽度及原始样本数，从 `frame.json` 读取字节序。

`examples/titchy-raw-bytes.json` 和 `examples/titchy-stream-raw-bytes.json` 从示例 CSV 中直接读取 1,539 个文件字节，作为 513 个 24 位大端样本进行压缩，不解析 CSV 的行和列。批量配置还执行样本和位查询；流式配置记录首包发出时的样本数。

QABBA 的 `train` 可在主输入之外通过 `training.series` 指定其他训练窗口，每个窗口使用与 `input` 相同的配置结构。各序列在原值域独立分段，再对分段长度和增量进行缩放，拟合共享 `QCB2` 码本。`training.method` 可选 `agg`（默认）、`kmeans`、`sampled-kmeans`。`training.n_jobs` 控制并行处理的序列数；`-1` 使用配置的 CPU 预算。训练记录列出各序列长度、分段数和实际参加分段的线程数。每个序列至少包含两个值，总长度不超过 4096。

## 套件执行与 CPU 预算

套件先合并单项配置及该项的 `execution`、`params` 和 `input` 覆盖值，再将执行字段转换成原生参数。例如 Zstandard 将两个 `native_threads` 映射为一个额外 `workers`；套件将 `native_threads` 改为 1 时，原生 `workers` 随之变为 0。显式设置的原生参数须与合并后的执行字段一致。

套件指定的训练在编解码调度前依次执行。训练使用套件与训练配置中较小的 CPU 预算；QABBA 的 `n_jobs: -1` 按该预算选择线程，超过预算的显式线程数会返回错误。训练记录分别列出有效预算、请求和实际使用的分段线程数。编解码任务在新启动的工作进程中运行。

调度使用每项编码和解码所需的较大线程数作为预留量。套件记录 `peak_external_tasks` 和 `peak_reserved_native_threads`，分别表示同时执行的任务数峰值和调度预留的原生线程数峰值。实际后端及可观测的工作线程数据见单项记录。

## 参数预设

实验配置可以通过 `preset` 指定 `configs/presets/<selection>/` 中的一份具名配置。预设提供算法参数；实验中的 `params` 字段可覆盖相应值。`list` 列出有预设的选项。所有预设通过与普通配置相同的参数检查与执行入口运行。

DFT、Haar DWT、WaveletPacket、系数阈值、DST-II、Hartley、PMC-MR、PAA 和 Swing 使用 BaseBench 的 TSF2 格式交付系数或分段模型。频域变换按每个块的实际长度计算；Haar 按所选边界模式延拓。帧写入与读出单独计量。PMC-MR 和 Swing 另有显式时间轴入口。

选项 54–57 的 TSF2 接收一列 `float32` 或 `float64`，按输入精度对每个块逐层执行 Haar 边界延拓。帧保存系数精度与边界模式，单精度系数占 4 字节，独立恢复保留原输入类型。输入、保留系数和恢复值须在对应精度的有限范围内；硬阈值和软阈值的 `epsilon` 为该精度可表示范围内的非负数。`params.boundary` 默认是 `symmetric`，可设置为 `zero`、`constant`、`symmetric`、`periodic`、`smooth`、`periodization`、`reflect`、`antisymmetric` 或 `antireflect`。每个块按实际行数选择默认层数 `floor(log2(行数))`；`level: 0` 保留输入层。对 `reflect` 和 `antireflect`，每次分解至少需要两个值。解码按各层实际长度裁剪并恢复每块的原始行数。

DWT 从最低频近似系数开始保留指定比例；WaveletPacket 按频率排列叶节点，再按系数绝对值选择。同幅度系数优先保留索引较小者。硬阈值和软阈值仅施加于细节系数，`DWT-soft` 使用 `epsilon: 0` 时，零值细节系数会使原算法产生非有限结果；TSF2 在此情况下拒绝编码。Haar 分解及其边界延拓计入编解码阶段。 `tsf2_prepare_haar_input` 单独测量输入块的缓冲区准备与复制。`examples/waveletpacket-periodic.json` 用带时间戳数据演示显式移除时间轴和奇数长度分块。


### DCT 的窗口与系数保留

选项 53 接收一列有限 `float32` 或 `float64` 值。原生实现按输入精度对整个窗口执行正交 DCT-II，以 `floor(行数 × fraction)` 计算置零的高频系数数目。`fraction` 取值为 0 至 1，默认 0.9。沿用所选 CAMEO `DWTCompressor` 的切片语义：计算结果为零时也将全部系数置零。`COF1` 保存保留区间的连续系数；`float32` 每个系数占 4 字节，`float64` 每个系数占 8 字节。独立恢复先补齐零系数，再按原窗口长度和精度执行正交逆变换。 `dct_frame_pack` 原地写入帧头，无需复制系数；`dct_frame_unpack` 将保留系数复制到解码缓冲区并补零，逆变换在同一缓冲区内执行。两个帧处理阶段均单独记录时间和缓冲区用量。参见 [float32 NPY 示例](../examples/dct-f32.json)和 [float64 长窗口示例](../examples/dct-long-window.json)。

### DFT、DST-II 与 Hartley 的块长和归一化

选项 52、58、59 的 TSF2 接收一列 `float32` 或 `float64`，直接按输入精度变换每块的实际行数。帧保存浮点精度和尾块长度；每个实系数分量分别占 4 或 8 字节，独立恢复保留原输入类型。DFT 对 `float32` 使用复数单精度系数，按实部和虚部分量存储。 TSF2 接收对应类型的有限输入；保留系数或恢复值超出该精度的有限范围时，实验报错。`params.norm` 可选 `backward`（默认）、`ortho` 和 `forward`。DST-II 的 `params.orthogonalize` 独立于归一化方式，省略时仅在 `norm: "ortho"` 下启用。固定版本的 SciPy 1.11.1 对首项系数施加正交化因子。DFT 和 DST-II 分别保留低频复系数与低阶实系数；Hartley 采用 `Re(FFT) - Im(FFT)` 的符号定义，并保留包含直流项的双侧频带。

`examples/dst-ii-orthogonalized.json` 演示长度为 175、175 和 163 的三个数据块，并启用 `forward` 归一化和正交化。[DFT](../examples/dft-f32.json)、[DST-II](../examples/dst-ii-f32.json)和 [Hartley](../examples/hartley-f32.json)均提供 `float32` 示例。

TSF2 的频域与 Haar 模式分别用 `tsf2_pack_coefficients` 和 `tsf2_unpack_coefficients` 报告稀疏系数写入、读取和补零。各块的经过时间与线程 CPU 时间按一次实验窗口合计，临时缓冲区按实际分配并在各块之间复用。默认编解码计时包含变换及系数选择，不包含帧处理。

### PLR 的显式坐标列

Greedy PLR 和 Optimal PLR 的 `unique-v1` 接受 `input.coordinate_column`，从 CSV、TXT 或 NPY 的两列 `float64` 数据中选择横坐标列。横坐标必须有限、严格递增，并小于 `float64` 的最大有限值，该值用于标记末段终点；可包含小数，行间距无需相同。显式坐标列不能与时间轴同时使用。

`PLRXY2` 保存分段模型和原始坐标。`recover` 输出恢复值，并将坐标另存为同名的 `.x.bin` 文件，保存为小端 `float64`。`split_plr_columns` 和 `copy_float64_coordinates` 分别记录从交错输入拆列和逆向输出坐标的耗时及缓冲区用量。`examples/plr-63-coordinates.json` 和 `examples/plr-64-coordinates.json` 使用同一份示例数据。

`unique-v1` 可设置 `params.operation: "stream"`，按输入顺序逐点拟合并记录每个分段的发出位置。`codec_options.segment_emission_rows` 从窗口内第 0 行计数；等于窗口行数的记录表示在输入结束时发出。此前准备的隐式行号、时间轴或显式坐标以相同规则传入。运行器读取完整实验窗口，`stream` 与 `batch` 保存相同的帧，发出位置仅写入运行记录。示例为 `examples/plr-63-stream.json` 和 `examples/plr-64-stream.json`。

### PAA 的固定分段数

选项 61 可通过 `params.segments` 直接指定与原版 `PiecewiseAggregateApproximation` 相同的分段数。省略 `block_rows` 时，以整个输入窗口作为一个数据块；指定后，每块使用相同的分段数。每块的行数都必须不少于分段数，包括最后一块。`segments` 与 `keep_fraction` 分别用于固定分段数和按比例分段。

`TSF2` 的固定分段数和保留比例模式均接收有限的 `float64` 输入。分段均值使用原版的累加次序；分段均值或恢复值超出有限范围时，实验报错。帧保存实际分段数和各块行数。 两种模式均直接从输入窗口读取各块。`tsf2_pack_coefficients` 和 `tsf2_unpack_coefficients` 分别测量分段均值的序列化与读入，不计入默认编解码耗时。解码时按行区间与分段的重叠比例展开均值。`examples/paa-segments.json` 将一个 513 行窗口拆成 175、175、163 行三块，每块生成 31 个均值。

### PMC-MR 的显式时间轴

选项 60 接收至少一行浮点值。提供时间轴时，PMC-MR 按输入顺序以 `float32` 计算常量分段。`epsilon` 可取 `float32` 有限范围内的非负值。时间戳不参与分段判断，重复、非等间隔的时间戳按输入顺序保存。`PMT1` 帧包含原始 Unix 毫秒时间戳、各段行数和常量值；每段的实际起止时间可由该段首末行取得。`recover` 输出恢复值并另存原始时间轴。

`float32` 值直接传给编解码器。`float64` 的输入窄化和恢复后的扩展分别记为 `pmc_float32_input` 和 `pmc_float64_result`，不计入默认编解码耗时。`examples/pmc-mr-timestamped.json` 演示这一用法；无时间轴时使用按行分段的 `TSF2`。

### Swing 的显式时间轴

选项 62 接收至少两行单列浮点值及可选时间轴。有时间轴时，Unix 毫秒时间戳须严格递增，可使用不等间隔采样。`epsilon` 为拟合容差，可取 `float32` 有限范围内的非负值。按 Java 原版以 `float32` 计算容差上下界，斜率和截距使用 `float64`；容差上下界超出有限范围时，编码报错。`SWT1` 帧包含时间戳和线段参数，`recover` 在原始时间戳上求值并另存时间轴。

`float32` 输入直接进入编解码器。对 `float64` 输入，编解码前后的值域转换分别记录为 `swing_float32_input` 和 `swing_float64_result`；这两个阶段不计入编解码耗时。`examples/swing-timestamped.json` 演示从带时间戳的 CSV 读取值并生成 `SWT1` 帧。未提供时间轴时，使用隐式行号和 `TSF2`。

### PMC-MR 与 Swing 的阶段报告

`PMT1` 和 `SWT1` 将时间轴读写记录为 `timed_model_pack_axis` 和 `timed_model_unpack_axis`，将分段模型读写记录为 `timed_model_pack_segments` 和 `timed_model_unpack_segments`。模型按段直接写入和读取，无需分配完整的中间模型缓冲区。`timed_model_copy_frame` 和 `timed_model_copy_output` 分别记录压缩帧输出复制及恢复值与时间轴的输出复制。常规运行与独立恢复使用相同的阶段定义。

默认编码吞吐率按模型读取的字节计算：PMC-MR 使用 `float32` 值，Swing 还使用 `int64` 时间戳。默认解码吞吐率按生成的 `float32` 值计算。无时间轴的 `TSF2` 使用 `tsf2_pack_model` 和 `tsf2_unpack_model` 记录模型及帧头的读写。

### CAMEO 的自相关阈值与恢复

选项 44 至 47 使用一列有限 `float64` 值。在原始数值尺度计算点的移除评分，`params.lags`、`params.hops` 和 `params.threshold` 分别控制滞后数、重新评分的邻点范围和算法的停止阈值。选项 44 对应 `LineSimplification.compress` 的 SIP 入口，`params.kappa` 可按完整分组裁剪输入，规则见下节。选项 45、47 的 `params.kappa` 指定计算自相关时的均值分组长度，末尾不足一组的行保留原值。选项 46 不使用 `params.kappa`。FG 变体使用 `params.native_threads` 并行计算邻点评分，实际线程数和评分任务数记录在 `codec_options` 中。

`CAM1` 保存保留点的窗口内行号及工作序列的值，解码在保留点之间执行线性插值。阈值用于停止移除候选点，恢复序列的实际自相关误差可能高于该阈值。

默认编解码计时分别测量保留点选择和线性插值。`cameo_frame_pack`、`cameo_copy_encoded_frame` 和 `cameo_frame_unpack` 分别记录封装、帧输出复制和拆解的时间与缓冲区用量，`copy_decoded_values` 记录恢复值的输出复制。帧直接保存整列工作序列时，拆解即可得到恢复值，此时原生解码调用次数为零，解码吞吐率留空。独立恢复使用同样的阶段划分。

### VW、PIP、TP 与 SWAB 的点选择和恢复范围

选项 48（VW）、49（PIP）和 50（TP）在原始数值尺度计算自相关，分别按三角形面积、点到邻点连线的垂直距离和转折点重要性选择移除候选点。`params.lags` 和 `params.acf_threshold` 控制参与比较的滞后数与停止阈值。`COF1` 保存保留点的窗口内行号及工作序列中的值，解码在保留点之间执行线性插值。

TP 的首个转折点若与窗口起点相隔多行，使用这两个点之间的插值误差，按两点的行号间距计算重要性。

选项 44、48、49、50 及选项 51 的 SWAB 滑动窗口操作接受 `params.kappa`。按该值分组，仅将最大完整分组前缀交给算法。省略该参数或设为零时使用整个窗口。窗口不足一组时拒绝运行。发生裁剪时，`cameo_line_prefix` 单独记录耗时、输入和输出字节数、复制及分配的字节数；编码吞吐率按实际交给算法的字节数计算。示例 `examples/cameo-sip-kappa.json` 将 143 行窗口裁剪为 128 行。

选项 51（SWAB）使用 `params.swab_error` 作为原始数值尺度上线性拟合残差平方和平方根的阈值。解码从窗口首行恢复到最后一个保留点。`quality.input_rows` 和 `quality.recovered_rows` 分别记录原始窗口行数和实际恢复行数。发生裁剪时，`quality.codec_input_rows` 和 `quality.discarded_input_rows` 另记有效输入行数和裁剪行数。实际恢复行数与有效输入行数不同时，`quality.comparison` 为 `different_sample_count`，不计算逐点误差。`recover` 返回实际行数，默认示例位于 `examples/swab-f64.json`。

`params.operation: "bottom_up"` 直接在整个窗口内合并相邻分段。初始分段每两个相邻点一组，奇数行窗口的最后一个点单独成段。仅当合并后的拟合残差小于 `params.swab_error` 时才合并；阈值为零时保留全部原始值。恢复范围包含窗口的首末两行。用法见 `examples/swab-bottom-up.json`。

### Piecewise 拟合与坐标恢复

选项 #73 至 #78 使用 `(x, y)` 拟合分段多项式。单列 `float64` 输入采用 `xᵢ = (i + 1) / n`，其中 `i` 从零开始，`n` 为窗口行数。也可以通过 `input.coordinate_column` 在两列 `float64` 数据中指定坐标，另一列作为拟合值。CSV、TXT 和二维 NPY 均可提供这两列。NPY 使用 `input.source.columns` 为两列命名。坐标须为有限值，按原行序和浮点位型传入。坐标列不能与时间轴、`input.value_column` 或缺失值填补同时使用。

时间戳须为可精确表示的整秒坐标，拟合使用相对于窗口首行的秒数。隐式坐标的模型保存为 `piecewise-model-v1`，显式坐标或时间戳的模型保存为 `PLX2`。`recover` 在恢复值文件旁写入 `.x.bin`（小端 `float64` 坐标）或 `.time.bin`（小端 `int64` Unix 毫秒）。

`params.budget` 控制多项式拟合的系数预算。#73、#76 可通过 `degree_min` 和 `degree_max_exclusive` 限定次数，支持常数、线性和二次多项式；`degree_max_exclusive` 不包含其上界。`check` 和 `run` 共用工作内存估算，`params.work_bytes` 指定上限。结果分别记录列拆分、坐标准备与提取、时间戳逆转换及模型写入的经过时间、CPU 时间和缓冲区字节数。这些操作不计入编解码耗时。拟合吞吐率按实际传入的坐标和值计算，显式坐标计入原始输入量和实际交付大小。参见 `examples/piecewise-coordinates.json`。

### Mix-Piece 与 Sim-Piece

输入时间轴须由严格递增的非负 `int32` 坐标组成，允许不等间隔。编码按原始时间戳计算段内位置，压缩载荷保留绝对坐标。解码按原版逐一求值，从首个时间戳恢复到末个时间戳，每个整数坐标输出一行，每个窗口最多恢复 1,000,000 行。存在间隔时，误差只在输入原有时间戳上比较；`quality.interpolated_rows` 报告其余行数，独立恢复仍输出全部值和时间戳。无时间轴的窗口使用从零开始的行号。示例 `examples/mix-piece-irregular-timestamp-f64.json` 从 4 行输入恢复 13 行。

`params.epsilon` 指定正的绝对误差参数；也可改用 `params.epsilon_ratio`，按原版实验入口以 `(最大值 - 最小值) × epsilon_ratio` 计算。两者均省略时比例为 `0.005`。常量窗口须指定正的绝对误差参数。

模型使用 Java 原版的默认 Zstandard 级别。误差参数准备及压缩帧复制单独计量。单位步长输出时间轴由起点和恢复行数生成，缓冲区直接传给解码器；将时间轴写入输出缓冲区时另计复制时间和空间。使用隐式行号时不创建时间轴缓冲区。原算法的模型序列化和 Zstandard 编解码仍计入原生编解码时间。

### APCA 的模型与恢复

选项 65 接收不带时间轴的单列 `float64`。`params.window` 指定预测窗口长度（1 至 4096，默认 3）。`params.seed` 可指定 0 至 4,294,967,295 的整数，以重现实验的初始权重。未指定时，每次实验生成一个种子并写入实验记录，各次重复使用同一个种子。`apca_initialize_weights` 单独记录生成权重的耗时和缓冲区用量。

原生载荷使用 pickle 和 zlib，保存残差、最终权重及偏置。恢复从帧内的最终模型开始，将每个恢复值裁剪到 `[-1e6, 1e6]` 后用于更新模型。该算法不保证精确恢复，报告包括最大绝对误差和均方根误差。独立恢复从实验元数据读取窗口长度和种子。预测按对照环境中 NumPy 1.24.3、MKL 2023.1 的 AVX2 点积求和顺序执行；Single 使用标量计算，无需 MKL 或 AVX2。见 `examples/apca-seeded-f64.json`。

### Pcodec 编码方式与分页

Pcodec 保留 NPY 输入的 binary16、binary32 和 binary64 位型，包括无穷值、NaN 的有效载荷、带符号的零及次正规值。

选项 11 直接接收原始类型的单列值。`params.route` 可选 `standalone`（默认）、`dict`、`conv1` 和 `wrapped`。`dict` 尝试字典编码；词频相同时按原生有序整数值升序排列。`conv1` 使用原生卷积预测，要求值类型不超过 32 位。带时间轴的输入可显式设置 `input.time_axis.op: "drop"`，只编码值列。

`params.compression_level` 的范围为 0 至 12，默认 8。数值型 `int8` 和 `uint8` 输入须显式设置 `params.enable_8_bit: true`。

`params.mode` 可选择 `auto`、`classic`、`int_mult`、`float_mult`、`float_quant` 或 `dict`。`int_mult` 需要 `int_base`；原版按相应整数位宽转换该无符号参数，转换后不得为零。`float_mult` 需要 `float_base`，转换为输入浮点类型后须为有限非零值。`float_quant` 需要 `quant_bits`，其范围为 1 至该类型的尾数字段位数（binary16、binary32、binary64 分别为 10、23、52）。这些模式均保留原始值。原版的大小限制仍可能使该块采用 `Classic`。

`params.delta` 可选择 `auto`、`none`、`consecutive`、`lookback` 或 `conv1`。`consecutive` 需要 `delta_order`（0 至 7），0 表示停用差分；`lookback` 根据块长度选择回看窗口。`route: "dict"` 选择字典模式，`route: "conv1"` 选择卷积差分。`codec_options` 记录请求的模式、差分策略及相关参数，实际采用的模式和差分策略保存在原生块元数据中。

`params.conv1_order` 指定预测阶数，取值为 0 至 32。卷积差分默认使用 6 阶，0 阶停用差分；该策略仅接受位宽不超过 32 位的值。训练只使用具有完整前驱的值；页长小于阶数时，保存页内初始值并以零填充剩余预测状态。`codec_options.conv1_order` 记录请求的阶数。`examples/pcodec-conv1-f32.json` 对 531 行 `float32` 数据请求 32 阶预测。

`params.page_rows` 指定每页最多多少行，范围为 1 至 16,777,216，默认 262,144。分页使用满足上限的最少页数，余数依次分给前面的页。也可用 `params.page_counts` 明确指定各页行数，例如 `[1, 257, 513]`；各项必须为正整数且总和须等于输入行数。两个参数互斥，`codec_options` 记录用户指定的分页参数和页数。`standalone`、`dict` 和 `conv1` 每页生成一个独立的原生块；零行输入生成只有文件头和结束标记的原生流，此时可指定 `page_counts: []`。`wrapped` 要求输入为 1 至 16,777,216 行，对同一个块生成一份原生共享元数据，再分别编码各页。`examples/pcodec-wrapped-multipage-f32.json` 将 513 行分成三个 171 行的页。

独立流可设置 `params.uniform_type: true`，在原生文件头写入输入类型，格式与原版 `standalone::simple_compress_into` 一致。默认采用 `standalone::simple_compress` 的文件头格式。两种格式均支持零行输入，并由同一解码入口恢复。

`native_payload_bytes` 统计 Pcodec 原生共享元数据和原生页载荷。`payload_bytes` 另含 BaseBench 头部及多页目录。`pcodec_frame` 单列封装和拆解的经过时间、线程 CPU 时间及可独立计算的缓冲区字节数；这些时间不计入 `codec_encode` 与 `codec_decode`。`recover` 从已保存的单页或多页帧恢复原始值。

### ABBA 家族的缺失值处理与聚类

ABBA 家族、`COF1` 和 `TSF2` 的适配器将原生编码结果复制到交付缓冲区，分别记为 `abba_copy_encoded_frame`、`cof_copy_encoded_frame` 和 `transform_copy_encoded_frame`。复制的时间与字节单列，不计入默认编码耗时。

选项 42 的 `params.fillm` 支持 `zero`、`mean`、`median`、`ffill` 和 `bfill`。`mean` 和 `median` 只使用已有观测值；`ffill` 将无法前向填补的开头位置设为零，`bfill` 对无法后向填补的末尾位置执行同样的处理。`mean` 和 `median` 要求至少有一个观测值。`fabba_fillna` 单独记录原生填补时间；误差和独立恢复对应填补后的序列。`examples/fabba-mean.json` 和 `examples/fabba-median.json` 使用含缺失值的 CSV 窗口。

选项 42 在原始值域计算分段误差。`params.partition` 指定分区数，也可通过 `params.partition_rate` 按 `int(exp(1 / rate)) × execution.native_threads` 计算分区数；两者择一。分区数不超过输入行数减一，相邻分区共享边界样本。各分区独立计算分段，合并后拟合一份码本。`execution.native_threads` 控制分段阶段的线程数；结果同时列出请求数、实际分区数和参与编码的线程数，解码使用单线程。用法见 `examples/fabba-partitioned.json`。

选项 41 在分段前按上游示例 `examples/UCRClassificationArchive.py` 先减均值，再除以中心化序列的总体标准差。标准差不大于双精度机器精度时采用 1。帧保存均值与实际使用的标准差；普通恢复和补丁恢复均在解码后通过这两个参数还原到输入值域。记录中的 `abba_normalize` 和 `abba_denormalize` 分别报告正向和逆向转换，不计入默认编解码时间。

选项 41 的 `params.clustering.method` 可设为 `incremental` 或 `kmeans`，默认使用 `kmeans`。`incremental` 支持设置 `weighted` 和 `symmetric`。`kmeans` 在 `scl: 0` 时对增量进行一维聚类，在 `scl: "inf"` 时对长度进行一维聚类；有限正值用于缩放长度并执行二维聚类。二维聚类使用 k-means++ 初始化和 Elkan 迭代，默认随机种子为 0。可以将 `dtol` 设为 `0`。符号按出现次数降序排列，次数相同时按首次出现顺序排列。用法见 `examples/abba-incremental.json`。

选项 43 的 `params.clustering.method` 支持 `agg`（默认）、`kmeans` 和 `sampled-kmeans`。后两种使用一次 KMeans++ 初始化，可设置 `symbols`、`max_iter` 和 32 位无符号 `seed`（默认 42）。`sampled-kmeans` 使用 `sample_rate`（默认 0.5），按原分段顺序拟合抽中的分段，为其余分段分配标签，再用所有分段重新计算聚类中心。`train` 中的 `training.method` 遵循相同规则。用法见 `examples/qabba-kmeans.json`、`examples/qabba-sampled-kmeans.json` 和 `examples/qabba-multi-train.json`。

选项 41、42 的 `params.reconstruction: "patches"` 将各原始分段插值到对应聚类中心的整数长度。ABP1 保存 ABF 模型与各符号的平均补丁。独立解码读取该帧并记录恢复行数；原始序列与恢复序列行数相同时报告逐值误差。用法见 `examples/abba-patches.json` 和 `examples/fabba-patches.json`。

选项 43 使用 `params.fill_value` 选择 `ffill`（默认）、`bfill`、`zero`、`mean` 或 `median`。填补步骤在分段前独立计量，结果用 `qabba_fill` 记录。`length_bits` 和 `increment_bits` 分别控制码本长度和增量的量化位数。`QAF1` 保存量化中心和符号；指定字节压缩器时，`QSB1` 保存同一模型及压缩后的符号编号。恢复使用原始首值和解码后的分段长度；当恢复点数与输入不同，结果保留原生恢复点数，不计算逐点误差。原始首值缺失时，恢复值保留该缺失语义。

选项 43 的 `params.symbol_codec` 支持 `fixed`、`zlib`、`gzip`、`bz2`、`lzma` 和 `zstd`。`fixed` 使用 ABF 内的固定宽度符号；其余使用相应算法压缩小端符号 ID，级别依次为 9、9、9、9 和 19。QSB1 保存原量化码本及符号载荷；Gzip 帧的修改时间字段为零。符号 ID 提取、恢复、`QSB1` 封装和拆解分别记录耗时、CPU 时间及缓冲区用量。默认编解码时间只包含模型编解码和符号字节编解码。只估算码长的符号存储方法单列在原版实验中。

### Kangaroo 历史窗口

选项 #86 接收一列 `float64`。`params.history_window` 指定历史窗口大小，范围为 1 至 65,536，默认 32；连续的相同位模式作为一段处理，共用一个历史槽。`reference_mode` 支持 `fast`（默认）和 `compact`。`use_erasure` 默认为 1，设为 0 时关闭擦除。`KANG` 帧保存解码所需的窗口和模式信息。NPY 中的正负零、次正规数、无穷大和 NaN 位模式可以逐位恢复。见 [历史窗口示例](../examples/kangaroo-history.json)。

Kangaroo、PBEPLA-RR 和 ACTSD 的 CSV 读取支持文件开头的 UTF-8 BOM，并在划分窗口前跳过空行及以 `#` 开头的注释行。`skip_rows` 和 `max_rows` 只计算数据行；注释行前可以有空白。Kangaroo 和 PBEPLA-RR 的无表头单列 CSV 默认按 `float64` 读取。

零行输入可生成独立可解码的 `KANG` 帧。设置 `input.source.header` 说明 CSV 或 TXT 是否包含表头。有表头的空 CSV 或空 TXT 需要声明 `float64`；空 NPY 由数组头声明类型及形状。

### PBEPLA-RR 分层配置

选项 #87 接收一列有限的 `float64` 值。`params.epsilons` 指定严格递减的绝对误差界，`params.percent` 指定相对于原生值域跨度的百分比，两者择一。默认百分比为 `[5, 1, 0.5]`，单层对称模式默认为 `[5]`。声明 `source_range` 时使用声明值域的跨度，否则使用窗口的实际跨度；对常量窗口使用 `max(abs(常量), 1)`。百分比换算到绝对误差界的时间、CPU 时间和缓冲区用量在 `epsilon_prepare` 阶段单独记录。`resolutions` 为每个编码层指定一个 0 至 30 的整数，省略时由原生算法选择网格分辨率。`source_range: [min, max]` 声明值域，窗口中的所有值都须在该区间内；省略时使用窗口的实际值域。`max_delay` 的范围为 1 至 65,536。`symmetric_band: 1` 使用原生单层对称模式，只使用一个误差界。`layers` 决定恢复时使用的层数。`records.json` 的 `codec_options.pbepla_layers` 记录各层实际采用的误差界、分辨率和载荷位数。见 [自定义网格示例](../examples/pbepla-explicit-grid.json)。

`stored_layers` 选择交付帧保留的前几层，默认保留全部。原生编码完成后提取独立可解码的 PBEP 前缀，`pbepla_frame_prefix` 单独记录封装耗时和输入输出字节。`frame.bin` 的大小及压缩率按实际交付的前缀计算。`target_epsilon` 与 `layers` 二选一：使用目标误差界时，原生解码器选取满足该界的最短前缀；如已保存的层不足，则使用全部已保存层，并返回 `bound_met: false`。`run` 和 `recover` 均报告 `layers_used` 与 `bound_met`。见 [前缀交付示例](../examples/pbepla-prefix-approximate.json)。 已保存的帧可以用 `recover --layers 2` 或 `recover --target-epsilon 1.5` 重新选择恢复精度，无需重新压缩。省略这两个选项时沿用运行时保存的恢复设置。

`params.mode` 默认为 `batch`；设为 `stream` 时，编码器重读同一个 `float64` 窗口，解码器从完整 PBEP 帧逐值恢复。两种模式均支持层数、前缀和目标误差配置。`codec_options.replay` 记录编码器的 `source_passes`（原生输入遍数）、`numerical_retries`（数值重试次数）和 `buffer_slots`（算法报告的缓冲槽数）。缓冲槽数不包括基准程序持有的完整输入、压缩帧和恢复缓冲区，也不代表进程内存。见 [流式编解码示例](../examples/pbepla-stream.json)。

可直接检查或截取已保存的原生 PBEP 文件，无需实验元数据或原始输入：

```sh
./bin/basebench inspect --frame runs/pbepla/frame.bin
./bin/basebench inspect --frame runs/pbepla/frame.bin --segments
./bin/basebench prefix --frame runs/pbepla/frame.bin --layers 2 --output runs/pbepla-two-layers.pbep
```

`inspect` 返回容器字段和各层误差界、分辨率与实际存储层的载荷位数。`--segments` 另按存储层顺序输出 `[start, stop, start_index, stop_index]`：前两个字段为包含端点的样本位置，后两个字段为端点的原生网格索引。`prefix` 输出独立可解码的 PBEP 文件，层数须在 1 到实际存储层数之间，输出路径须为新文件。

### ACTSD 坐标映射和分段

选项 #88 原生 `ACTS` 模式接收两列 `float32`，可附加 Unix 毫秒时间轴。NPY 中的正负零、次正规数、无穷大和 NaN 位模式可以逐位恢复。 原版解码器生成的 `x,y,x_bits,y_bits` CSV 可直接读回。十六进制位列作为坐标的实际输入，保留 NaN 载荷和带符号的零；若文件含 `t` 列，可用 `input.source.time` 声明时间轴。

对于两列或三列的无表头 CSV，设置 `input.source.header: false`；默认取最后两列作为 `float32` 坐标。对于 `t,x,y` 三列，可用 `input.source.time: {"column": 0, "unit": "unix_ms"}` 保存第一列时间戳。零行 CSV 可以编码为 `ACTS` 帧。直接读取 CSV 时，`params.missing` 控制空坐标：`reject`（默认）拒绝空坐标，`nan` 将空坐标写为 binary32 的 `0x7fc00000`，`drop` 跳过含空坐标的整行及其时间戳。文本中的 `NaN` 和无穷大按浮点值读取。`actsd_missing_nan` 和 `actsd_missing_drop` 分别记录实际执行的转换耗时、CPU 时间和缓冲区用量，单列于编解码性能之外。

`params.sfc` 接受 `z`（默认）、`c`、`num`；`rule` 接受 `front`（默认）、`ham`；`profile` 接受 `paper`（默认）、`author2023`。`phi` 和 `theta` 须同时为 `-1`（自动选择，默认）或同时在 0 至 65 之间。`sample_size` 默认 1000，设为 0 时使用全部行搜索参数；`block_rows` 默认 8192，设为 0 时使用单个容器。`segmentation` 和 `seg_fallback` 默认均为 1，设为 0 时分别关闭分段及退回整容器编码。`ACTS` 的 `codec_options.actsd_stats` 记录实际选用的阈值、容器数、分段数和时间轴载荷字节数。见 [自定义原生参数示例](../examples/actsd-parameters.json)。

`./bin/basebench inspect --frame runs/actsd/frame.bin` 检查原生 `ACTS` 帧是否可解码，并按容器列出分段目录。输出包括帧行数和各分段的首个编码值 `first`、载荷字节数 `len`、原生类型编号 `type`、行数 `count` 及载荷偏移 `offset`。该操作只读取帧文件。

使用 `./bin/basebench decode-segment --frame runs/actsd/frame.bin --container 0 --segment 0 --output runs/segment.bin` 解码指定分段。两个索引均从 0 开始，按 `inspect` 输出的顺序编号。输出文件保存小端 `uint64` 空间填充曲线编码值，与原版 `decode_segment` 的返回值一致。该操作解析帧目录，只解码选中分段的载荷；如需坐标和时间轴，使用 `recover`。

### HIRE 分层恢复

选项 81、82 的熵编码后端要求 `x86-64-v3`。可在 `execution.backend` 中指定 `x86-64-v3`，或使用默认值 `auto`。`check`、`run` 和 `recover` 会检查主机是否支持该指令集。

选项 81、82 的 `params.block_values` 可取窗口范围内的二次幂，包括 1；仍须满足原版完整块的舍入规则。编码 `epsilon` 须使 `ceil(1 / (2 * epsilon))` 落在 1 至 32,767，以便用原版 `int16` 量化。选项 81、82 可用 `params.decode_requests` 指定同一压缩帧的多个恢复请求，例如 `[0.01, 0.05, 0.1]`。每个恢复阈值须为有限非负数。若请求低于编码 `epsilon`，仍使用原版的编码精度停止条件，得到与请求编码 `epsilon` 相同的恢复值。首项用于默认解码性能、恢复质量和 `recover`；各请求的解码耗时、原生线程使用情况和实际误差分别写入 `performance.hire_layers`。附加请求计入整次实验耗时。`hire_normalize` 记录正向归一化和多列布局转换；`hire_denormalize` 记录首项恢复的逆归一化和实际写入范围。额外请求的逆归一化单列在各请求的采样中。纯编解码时间排除这些转换，编码吞吐率使用进入分层编码器的归一化缓冲区大小。只需要一次解码时，可以使用 `params.decode_epsilon`；省略时使用编码 `epsilon`。

`params.block_values` 指定分块行数。HIRE 将窗口行数除以分块行数后舍入到最接近的整数，中点取偶数。舍入后的数量须对应至少一个完整块；若舍入需要一个不完整块，应缩短窗口或修改分块行数。舍入后未编码的尾部在归一化域恢复为零，逆归一化后为各列的最小值。列归一化仍使用整个输入窗口。

`params.threads` 控制编码线程，`params.decode_threads` 控制恢复线程，省略时使用编码线程数。单次实验的 CPU 预算取两者中的较大值。`examples/hire-layers.json` 演示四列联合编码和三个恢复请求。

### CORAD 模型训练与复用

`examples/corad-train.json` 设置 `training.tricklet`、`atoms`、`solver`、`max_iter`、`alpha` 和 `solver_tolerance`。还可通过 `training.seed` 设置 0 至 `2^32 - 1` 的字典原子重采样种子，通过 `training.training_columns` 的位掩码选择用于拟合字典的列，第 0 位对应输入的第一列。推理使用 `--model` 或 `params.model` 加载生成的 CRD1 模型，并可配置 `params.nonzero`。默认 `params.mode: "correlation"` 按 `params.threshold` 选择相关引用；`params.mode: "sparse-only"` 调用原版 TRISTAN 路径对应的独立稀疏编码，每列单独执行 OMP，不计算相关矩阵，也不接受 `params.threshold`。同一模型可用于列顺序一致的多个推理窗口；每次推理按当前输入窗口的整列计算总体均值和标准差，并将它们与字典一同保存供独立恢复。常量列无法按原版 z-score 生成有限值，因此拒绝编码。CORAD 只编码完整的 tricklet，末尾不足一个 tricklet 的行不进入压缩帧；窗口不足一个完整 tricklet 时，检查和运行均拒绝该输入。报告分别列出输入行数、恢复行数和舍弃行数，误差只在实际编码的行上计算。
