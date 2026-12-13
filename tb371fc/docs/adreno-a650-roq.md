# A650 buffered IB progress and MRB cursor reads

These increments expose existing SQE state through read-only IB ROQ and MRB
cursor registers. They do not implement a new prefetch engine, produce a fence,
acknowledge unsupported work, or run an OEM image. The ROQ source base is
`4d1ef80939eb8b4c2c34c6f977e8174c882723be`; the MRB addition is based on
`626d811db0312d946f86c7e1cfb58916560cd36d`.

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
to `codex/adreno-roq-20261213-847964cc` or
`codex/adreno-mrb-20261213-847964cc`. It uses the established minimal
AArch64-system TB371FC configure recipe with Werror, compiles both the new C
suite and unchanged register-stream suite with ASan/UBSan, runs the four owned
ROQ cases and four MRB cases, and reruns all fourteen unchanged owned PM4 fence cases.
It never invokes the native SQE test entry that requires an external firmware
file. No firmware download or input is introduced.

The workflow checks exact suite names/counts and exit codes, retains the initial
and final full source/executable identities, and caps its final JSON at 64 KiB.
The MRB extension remains authored until normal CI actually executes it. Neither these fixtures nor future passes establish OEM firmware
boot, Linux graphics-driver boot, physical prefetch timing/capacity, rendering
qualification, or host GPU acceleration.

## MRB cursor addition

The fixed XML above, lines 2389–2391, explicitly associates MRB with
MEM_READ_ADDR / the SQE source interpretation of `$addr`.
The mainline diagnostic register list and actual read loop provide an independent
host-side use of these addresses:

| Fixed 85d82 source | Complete bytes / SHA-256 | Relevant contract |
| --- | --- | --- |
| `drivers/gpu/drm/msm/adreno/a6xx_gpu_state.h` | 27848 / `2dc73306931956dc42cfbbcd7d55369473c71b35b942b1e2a30f70811c4633c3` | Lines 257–270 and 303–304 include the DWORD range 0x0928–0x093e. |
| `drivers/gpu/drm/msm/adreno/a6xx_gpu_state.c` | 55451 / `5cf45822965b54a7d82dff15ca8bb086d1389fe95167ecfd9bab9fec3a28799d` | Lines 1107–1134 read each listed register. Lines 1314–1326 use CPU reads when the crashdumper is unavailable; lines 1565–1566 and 1596–1605 avoid the crashdumper when the SMMU is stalled. |

These are conditional diagnostic paths, not evidence that a driver or complete
GPU snapshot has run successfully in this model.

| Register | DWORD / GX byte offset | Existing SQE control |
| --- | --- | --- |
| CP_MRB_BASE low | 0x0931 / 0x24c4 | C_MEM_BASE, 0x018 |
| CP_MRB_BASE high | 0x0932 / 0x24c8 | C_MEM_BASE + 1, 0x019 |
| CP_MRB_REM_SIZE | 0x0933 / 0x24cc | C_MEM_SIZE, 0x01a |

Only the A650 read dispatcher changes. It returns the actual controls through
the existing const getter; it does not add a SQE abstraction, state, property or
migration field. Host and SQE writes to all three model registers remain
unsupported. The previous ROQ and event-ts policies remain unchanged.

There are two distinct read operations:

- Reading these MMIO registers is a pure state query: no DMA, consumption,
  scheduling, new IRQ, or fault retry.
- Executing a SQE `$addr` read uses the actual data bus. A peek still performs
  DMA and can fault, but leaves the cursor and count unchanged. A successful
  non-peek read increments the 64-bit cursor by four and decrements the count.
  Failed reads preserve the last committed cursor. Zero count fails before DMA.

The three added C cases are `mrb-peek-consume-carry`,
`mrb-fault-prefix`, and `mrb-halt-reset-start`.
They reuse the same fixture and production SQE, adding an owned data-base field
whose default remains the old IB address. The original five case bodies and
assertions remain intact. Real callback counts distinguish a DMA-producing peek
from a side-effect-free control query, including after a fault. Reset/start
clear the controls and halt retains them.

The four appended integration cases are `mrb-ownership`,
`mrb-first-dma-fault`, `mrb-later-dma-fault`, and
`mrb-sqe-write-refused`. The original four ROQ cases keep their original
program, predicates and five-page mappings. Only MRB cases add two IOVA pages,
0xfffff000 and 0x100000000, translated to different physical pages with the
unchanged 39-bit SMMU configuration. The real SQE first peeks at 0xfffffffc;
after a committed consume the cursor carries into 0x0000000100000000.
An absent first page makes the peek itself fault; an absent second page preserves
the successful first consume. Scratch observations come from the executed
program, including reads through the SQE register stream. Host writes never
supply expected cursor or scratch results.

The new integration checks total 13, 8, 12 and 9 respectively. Alongside the
original 36 checks this is 78 checks in eight QEMU cases; the C TAP plan is eight
cases. The unchanged register-stream and fourteen PM4 cases remain required.
Query checks preserve cursor, PC/steps, DMA-fault count, FSR/FAR and guest memory.
As in the ROQ cases, write rejection is observed through dispatch counters and
unchanged state, not a QTest bus-return claim.

The low and high cursor DWORDs are separate reads. These fixtures stop the guest
while sampling and do not establish an atomic live 64-bit snapshot. The carry
case covers the 4 GiB boundary only; the existing G_ADDR path has no general
UINT64_MAX overflow guard, and this change does not add or claim one.
CP_ROQ_MRB_STAT / CP_ROQ_AVAIL_MRB, physical prefetch, queue capacity and timing
remain unimplemented or unqualified. No completion is inferred from the MRB
cursor, RB pointer or successful memory read.
