# Sources and changes

ACD source: https://github.com/DragonChen10455/ACD/tree/master
Commit: 5f2312af9894891c1956acf153baa534d762c680 (2024-09-23).
The default main branch only contains LICENSE; algorithm files come from master.
The root Apache-2.0 license is copied from the same repository's main commit
ed19a95a7c06e0781eb34c1990a4377d9520d7e9, since master does not include it.
All upstream files under upstream/ are unchanged. SOURCE_MANIFEST.json records
individual hashes. Native src/, include/, CLI and benchmark/test tools were
newly implemented for this port on 2026-11-02.

C11 and C++17 have independent split/selection/payload encoding implementations.
They share the validated C11 format decoder, ZigZag helpers, pair helpers and
Zstd context infrastructure. C++ uses vector/RAII; C uses bounded stack buffers.
Native IEEE decoding fixes sign restoration; original Morton encoding/decoding
is used for the paired benchmark. The original single-byte container-header
limit is respected by a 512-word block API rather than changing its wire format.

Zstandard 1.5.6 source in third_party/zstd-1.5.6 comes from the exact go.mod-pinned
valyala/gozstd v1.21.1 module used by the original implementation. See its LICENSE
and COPYING. The native build compiles this source, links it statically and
retains its license. It does not link to a JVM, Go or Python runtime.

third_party/oracle-vendor is the output of go mod vendor using the unchanged
upstream go.mod and go.sum. Each dependency retains its LICENSE and attribution;
see vendor/modules.txt for versions. The oracle uses CGO and the module's shipped
linux amd64 Zstd static library. This vendor directory also includes the upstream
module's static archives for other operating systems/architectures. They are
original dependency artifacts, not generated native-port build products.

The benchmark adapter suppresses Go diagnostic output by redirecting stdout to
/dev/null, without editing source. Formatting and write syscall costs remain in
the original timings. No claim that performance differences arise solely from
language or solely from the compression kernel is made.

fix2 extends the explicit context limit without changing the original payload.
C large-block work arrays are retained in the context; C++ retains its vector
encoder. Header overflow is rejected, never wrapped. Default 512-word behavior
and the upstream source/dependency hashes remain unchanged. New layout benchmark
results have a separate ACP1 adapter and include conversion costs.
