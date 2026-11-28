# 来源及对照边界

上游 https://github.com/andybbruno/TSXor ，提交
bdb19021751cbfa314376afeb948b317f469424a（2025-02-19），2026-11-02下载。
原作者：Andrea Bruno, Franco Maria Nardini, Giulio Ermanno Pibiri, Roberto Trani,
Rossano Venturini。upstream/ 的103份文件来自git archive，未修改，SHA256见清单。
上游未含 LICENSE 文件或明确源码授权条款，本移植不创造授权条款或替其赋予许可证。

## 参数化源码基线

原始lib/Window.cpp固定 `#define WINDOW_SIZE 127`。虽然构造器接受dim，但
getCandidate扫描的次数仍硬编码为WINDOW_SIZE，不能只传较小dim来构建小窗口。
上游benchmark/compute_results_xor.sh及历史结果列出xor10/25/50/75/100，
但是对应可执行文件的生成源文件与Makefile目标缺失。
本项目保留原版127窗口源码作为主基线；其余五个参数基线在oracle/w*/中复制所需
五份源码，仅替换Window.cpp中的宏数值。所有其他算法语句与原文件一致。
生成脚本为tools/prepare_oracle.py，验证脚本同时检查原始与参数化文件。
它们是窗口参数变体的源码构建，不能宣称是下载到了缺失的历史xor10等可执行程序。

## 保留与修复范围

- 保留零初始化窗口、按零位数选候选、最近并列优先和三条编码分支。
- 保留原时间戳编码分支、位流字块对齐和133位结束码；不篡改压缩率。
- 原版用C++指针重解释访问double位模式，且Zigzag有带符号左移；统一编译
  -fno-strict-aliasing -fwrapv，原生移植使用memcpy和无符号移位。
- 拒绝超出原时间差32位编码域的输入，避免源代码release构建静默截断。
- 文件适配器修复deque被当成连续数组读写的问题，逐uint64字块处理。
- 原版解码接口复制流且含非拥有curr_bucket指针；适配器保持输入流存活，
  并按已知n行解码，不调用hasNext读取额外结束行。源码仍不修改。
- 原版解码器缺少完整载荷边界校验，仅用于测试中已验证的自生成帧；
  对不可信输入应使用具有长度/索引检查的移植版解码器。
- C/C++分别实现数值编解码，不互相调用；时间戳和容器辅助函数共用。
- 没有移植附带的对照算法FPC/Gorilla，或把Python CSV测试脚本算成算法移植。

文件工具兼容性测试会在临时驱动副本中去掉未使用的CSVReader.cpp include，
避免二进制文件测试隐式要求Boost头文件；不修改任何算法、格式语句或原始文件。
原版独立CSV工具本身仍需要该Boost依赖。
