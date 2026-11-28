# Attribution and license notice

This project is a modified source port of Serf by Ruiyuan Li, Zechao Chen,
Ruyun Lu, Xiaolong Xu, Guangchao Yang, Chao Chen, Jie Bao and Yu Zheng.

Upstream: https://github.com/Spatio-Temporal-Lab/Serf
Frozen revision: b38450b56825eabc96be8e25d6880127dc688c95
Paper: *Serf: Streaming Error-Bounded Floating-Point Compression* (2025),
https://doi.org/10.1145/3725353.

The upstream README declares Creative Commons Attribution-NonCommercial 4.0
International (CC BY-NC 4.0):
https://creativecommons.org/licenses/by-nc/4.0/ .
The selected source snapshot does not contain a separate top-level LICENSE file.
The original README is preserved in reference/README.md. This port preserves
that attribution and license declaration; it does not grant commercial rights
or relicense upstream code under a different license.

Modifications (2026-11-05): XOR-only standalone integration, C++/C APIs,
defined bit conversions and shifts, defined clz(0) and prefix-mask shifts, bounded bit reads, growing
output, invalid-input/overflow guards, regression tests and benchmark tooling.
Original approximation search, floating-point parameter conversion, and adaptive streaming rules are preserved.
See docs/FIXES.md and reference/PROVENANCE.json.
