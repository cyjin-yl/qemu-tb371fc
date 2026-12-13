# A650 buffered IB progress reads

This increment exposes existing SQE state through the two read-only
`CP_ROQ_AVAIL_IB1/IB2` registers. It does not implement a new prefetch engine,
produce a fence, acknowledge unsupported work, or run an OEM image. The source
base is `4d1ef80939eb8b4c2c34c6f977e8174c882723be`.

## Source contract

Fixed primary Linux source is
[gregkh/linux@85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e](https://github.com/gregkh/linux/tree/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e).

| Source | Complete bytes / SHA-256 | Relevant contract |
| --- | --- | --- |
| `drivers/gpu/drm/msm/adreno/a6xx_gpu.c` | 69935 / `3dc5791c1cb88c16381ef1ca9bef42108fadc64a3a684aec2a6f9b4349bd1b45` | `a6xx_progress`, lines 2104–2135, adds the high 16 bits of these registers to each IB's remaining count. |
| `drivers/gpu/drm/msm/registers/adreno/a6xx.xml` | 307513 / `7f432c5e189f14ce559e0e7722c077ac778cfb63d64b2043c35d09b379bcd602` | Lines 2419–2425 define DWORD offsets 0x949/0x94a and REM[31:16]. |

The Linux comment describes data fetched but not yet consumed by SQE and
explicitly limits this to a progress comparison, not an exact hardware cursor.
The XML's question about whether the current word is included remains an
unknown. This implementation does not resolve that silicon question.

| Register | GX byte offset | Model value |
| --- | --- | --- |
| CP_ROQ_AVAIL_IB1 | 0x2524 | `input[1].count << 16` |
| CP_ROQ_AVAIL_IB2 | 0x2528 | `input[2].count << 16` |

The low 16 bits are model-zero reserved bits. The value is buffered occupancy,
not free slots. It is independent of the currently selected RB/IB/SDS stream.
The query performs no DMA, instruction fetch, consumption, scheduling, or IRQ
operation. Both host and SQE writes still reach the existing unsupported-write
path; neither address is added to the writable configuration allowlist.

## Existing execution and lifecycle

`prepare_fifo` in `hw/arm/qcom-adreno-sqe.c` obtains each word through the
actual data-bus callback, advances the IB base/remaining count only after a
successful read, then appends the word. The `$data` path consumes it; peek keeps
it. A later failed read retains the already fetched prefix and stops the engine.
The query does not clear or retry a fault.

Each existing InputFifo has eight storage slots. The current instruction decoder
limits XMOV/SDS to three additional words; `input_words` therefore requests at
most five words per iteration. These are software implementation bounds, not
measurements of A650 ROQ capacity or prefetch depth. This patch changes neither
bound nor the prefetch algorithm.

Cold/reset state has zero buffered words. Halt preserves the buffers. The
existing SQE start operation resets before starting a new program. A650 reset
clears SQE state without clearing guest RAM. No new state or VMState field is
introduced; the existing rejection of active SQE/SP migration is unchanged.
There is no new property or profile. Existing event-ts and 3D policies, GMU,
rendering, and completion semantics are unchanged.

## Owned checks

`tb371fc/tests/test_adreno_sqe_roq.c` directly links the production SQE C once
into a standalone test. Its only callbacks are external instruction, data and
empty-ring buses. Five fixed TAP cases exercise:

1. Cold zero state and invalid IB/null arguments with unchanged output.
2. Independent IB1/IB2 peek, repeated-query purity, stream switching and actual consumption.
3. A real five-word preflight instruction, not a manually populated FIFO.
4. First-read and fifth-read failure, preserving only the actual fetched prefix.
5. Halt retention, reset clearing and start clearing before a new program.

`tb371fc/tests/test_adreno_a650_roq.py` executes four owned cases against the
actual AArch64-system QEMU. It reuses the existing AFUC encoder and TCG SMC
mailbox, obtains the real GPU context-bank binding, and installs nonidentity
SMMU translations. The SQE executes the authored words; only that SQE program
writes its scratch observations. QTest provides code, page tables, IB/RB input
and initial guards. It never writes expected ROQ values or scratch results.

The integrated cases cover two buffered IBs while waiting on an empty RB,
actual resumed consumption, halt/reset, an unmapped first IB read, an unmapped
fifth read retaining four words, and an SQE attempt to write the read-only
register. Both the host MMIO and SQE register-read paths are exercised. A denied
host write is checked through an incremented unknown-write counter and unchanged
state. QTest's generic response is not reported as a successful bus write or as
an observed MEMTX_ERROR. The separate SQE-write case must stop through the
existing CP error path.

Each case uses at most two sets of 32 polls. GPU read/write/poll operations
check a 60-second boundary starting after QEMU setup. Existing socket/mailbox
timeouts remain in force; the workflow's 300-second command timeout also covers
setup and the borrowed binutils calls. The complete pretty-printed owned report is limited to
128 KiB. Twenty-five selected source files are read in full before and after,
alongside a clean Git HEAD/tree and the complete QEMU executable and owned
mailbox identities. This finite source set includes the entire Python import
closure used here; it is not a claim that every transitive QEMU build source is
individually enumerated. The triggering Git commit/tree binds the checkout.

## Normal CI

`.github/workflows/tb371fc-adreno-roq.yml` runs only normal first-attempt pushes
to `codex/adreno-roq-20261213-847964cc`. It uses the established minimal
AArch64-system TB371FC configure recipe with Werror, compiles both the new C
suite and unchanged register-stream suite with ASan/UBSan, runs the four owned
integration cases, and reruns all fourteen unchanged owned PM4 fence cases.
It never invokes the native SQE test entry that requires an external firmware
file. No firmware download or input is introduced.

The workflow checks exact suite names/counts and exit codes, retains the initial
and final full source/executable identities, and caps its final JSON at 64 KiB.
The new executable/query semantics remain authored until normal CI actually
executes them. Neither these fixtures nor future passes establish OEM firmware
boot, Linux graphics-driver boot, physical prefetch timing/capacity, rendering
qualification, or host GPU acceleration.
