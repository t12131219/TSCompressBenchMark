# Provenance and modifications

Native implementation and benchmark additions, 2026, distributed under
Apache-2.0, following the included LICENSE.

Mix-Piece / Sim-Piece algorithms and original Java source:
Xenophon Kitsios, Panagiotis Liakos, Katia Papakonstantinopoulou, Yannis Kotidis.
https://github.com/xkitsios/Mix-Piece_Sim-Piece
Commit f4e875c346d5986660a05d54a9d167a1cdfe023e, exported from a pre-existing clean
local clone with git archive; no claim that this is the current remote HEAD.
Original source files are unchanged in upstream/. Native code is a port of
those algorithms, with the changes documented in README.md and FORMAT.md.
The original variable-byte coding credits Daniel Lemire's JavaFastPFOR.

Zstandard 1.5.4 source is included under third_party/zstd-1.5.4; its LICENSE
(BSD) and COPYING (GPL alternative) are retained. Download source:
https://codeload.github.com/facebook/zstd/tar.gz/refs/tags/v1.5.4

Java baseline dependency is the exact pom.xml artifact zstd-jni 1.5.4-2:
https://repo.maven.apache.org/maven2/com/github/luben/zstd-jni/1.5.4-2/zstd-jni-1.5.4-2.jar
zstd-jni is BSD-2-Clause; it bundles native Zstandard libraries. The jar is a
third-party runtime artifact, not a native port build output. Its license is
retained in this directory; file hashes are in SOURCE_MANIFEST.json.

OracleBench is an adapter calling actual upstream public APIs. The main benchmark uses the strict unmodified source. The optional sized
variant changes only decompression buffer sizing; exact unified patch is in
results/oracle-buffer-size.patch. The strict variant remains available. The
benchmark resets the upstream static globalMinB before each compression to
avoid cross-series/cross-repetition historical state. There are no changes to
Java segmentation, merging, binary serialization or Zstd compression level.
