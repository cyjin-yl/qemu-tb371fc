# Native A650 alignment with physical behavior

For the later **same-program VS/FS continuation** on 2026-11-30, see
[the captured-program device report](gpu-vsfs-progress-20261130.md). It adds
original HLSQ constant loads, declared register limits and XY clipping, while
keeping new physical-device acceptance explicitly incomplete.

For the **2026-11-30 continuation**, including 26/26 physical comparisons
through the original draw handler, measured RGBA8 conversion and continuous
draw/LABEL execution, see [the current progress report](gpu-native-progress-20261130.md).
The results below preserve the **2026-11-29 checkpoint**; its four color
failures and original draw frontier are superseded by that continuation.

This continuation of PR #90 corrects native instruction, command-source and
coverage behavior, adds the GPU RSC request path, and preserves measured
TB371FC pixels as reproducible comparisons. It does not establish complete
original-driver GPU startup or an Android rendered frame.

The integrated validation binary has SHA-256
`8f5dbd589a2c1b7c788a4639d9c022abc36a0f41acf7b62a2b4fe4bbdea5dd90`.
The [validation record](../tests/results/gpu-physical-alignment-20261129.json)
contains source hashes, individual results, pixel differences and the actual
GMU reply/fault snapshot. The source base is
`fb269d665caafb2337d53fc569471778ef0e25f7`.

## Corrected native execution

Cat2 IR3 arithmetic now applies source-type result precision before conversion
to a full-width destination. Half unsigned arithmetic wraps at 16 bits,
signed results extend appropriately, bit operations retain their unsigned
result type, and half floating arithmetic rounds to half before widening.
Saturation precedes conversion. MUL.S24/MUL.U24 retain their 32-bit-result
exception, with half inputs zero-extended to the 24-bit operation.

For example, half ADD.U of 0xffff and 1 now produces zero rather than 0x10000;
half NOT.B of zero produces 0xffff rather than 0xffffffff. Twenty-four fixed
native-word vectors run with both merged and separate register layouts.
The original code fails the new regression. All 17 IR3 groups pass with
warnings-as-errors and undefined-behavior sanitization. These are instruction
contract checks, not the same machine words captured running on silicon.
The contracts are in [Mesa 25.1.9 ir3.h](https://github.com/chaotic-cx/mesa-mirror/blob/mesa-25.1.9/src/freedreno/ir3/ir3.h)
and the MUL24 exception in [ir3_cf.c](https://github.com/chaotic-cx/mesa-mirror/blob/mesa-25.1.9/src/freedreno/ir3/ir3_cf.c).

SQE IB_LEVEL 3 now consumes the selected group's banked SDS_BASE/SDS_DWORDS
through the memory callback. Each of the 32 groups retains its own cursor.
RB, IB1, IB2 and each SDS group retain separate prefetched words, so changing
source after a peek cannot consume another source's data. WAITIN observes
the selected stream and dispatches IN_IB_END at actual exhaustion. Address
overflow, short input and denied DMA remain faults; completed read prefixes
are retained.

Native instruction regressions cover source/group switching, crossings of
4 GiB, peek ownership, DMA counts, partial faults, WAITIN and overflow. The
captured SQE still stops at SETSECURE mode 2; this does not authenticate its
startup. The source contract is [Mesa's Adreno control-register description](https://chromium.googlesource.com/external/gitlab.freedesktop.org/mesa/mesa/+/f6bdffbb8f936d4615ed981bf609e23d5a5c5332/src/freedreno/registers/adreno/adreno_control_regs.xml).

## Measured triangle coverage

The old raster model stopped when a sample was exactly on an edge. It now
uses the general directed-edge ownership rule measured on physical A650,
after normalization to counterclockwise winding. There are no case-specific
geometry branches or precomputed target pixels in the model.

All **21 fixed-orange geometry cases** match the captured visible bytes and
all native target padding. They cover both windings, translation, fractional
geometry, the window boundary, and horizontal, vertical and both diagonal
shared edges. The window-boundary case previously faulted; it now completes
with 28 fragments and 112 color-write bytes. The standalone suite also counts
writes across adjacent triangles to detect double ownership.

The full comparison has **22 passes and 4 failures out of 26**, with no
timeouts. Failures are fractional_color, half_color, quant_base and
quant_prev_ulp. The first two fault on unresolved conversion ties; the other
two complete but differ from physical bytes. quant_next_ulp matches.
Expectations remain the captured values and the full runner returns nonzero.

The physical side uses vendor-compiled GLSL ES 1.00 with built-in
mediump gl_FragColor; the native fixture uses hand-authored IR3 with full
outputs. The compiled physical shader was not captured. This identifies an
unresolved compiler/output/conversion boundary, not a proven general
float32-to-RGBA8 rounding formula. The [physical comparison notes](adreno-physical-review.md)
preserve exact input bits, pixels, hashes, primary sources and reproduction.

## GPU RSCC request service

The board maps GPU RSC at 0x03de0000; existing GMU aliases reach the same
physical device. Ten TCS banks use documented 2.7 register/command geometry
and a fifth independent voter in the shared typed ARC/VRM/BCM service.
Triggers, command validation, virtual deadlines and completion state drive
the IRQ output. Unknown commands remain stalled without successful replies.

[Qualcomm's A6xx GMU driver](https://android.googlesource.com/kernel/msm-modules/graphics/+/refs/heads/android-msm-eos-5.15-android14-wear/adreno_a6xx_gmu.c)
explicitly increases the count to ten for A650; an older driver polling only
four was not evidence that the other banks do not exist.
The [register header](https://android.googlesource.com/kernel/msm-modules/graphics/+/refs/heads/android-msm-eos-5.15-android14-wear/a6xx_reg.h)
defines all ten status offsets. The AMC protocol follows
[Linux v6.18 rpmh-rsc.c](https://github.com/torvalds/linux/blob/v6.18/drivers/soc/qcom/rpmh-rsc.c).

APPS retains eight TCS and Display two. The legacy migration stream still
serializes four voters and eight slots per legacy driver; an optional
subsection carries the GPU voter and ten GPU banks. Process migrations
passed new-to-new, old-to-new, and new-to-old with unused GPU state. A used
GPU subsection is not claimed compatible with an old receiver.

GPU low registers, RSC/PDC sequencers, sleep/wake handshakes and the internal
CM3 IRQ route remain unsupported. They do not alias unrelated APPS status
or become successful constant responses.

## Integrated validation

| Executed check | Result |
| --- | --- |
| New GPU RSC QTest, including three process migrations | 13/13 pass |
| Existing APPS RPMh behavior | 22/22 pass |
| Existing APPS migration | 5/5 pass |
| Existing Display RSC behavior | 11/11 pass |
| Existing Display migration | 6/6 pass |
| Original CP_EXEC_CS handler + native IR3 + SMMU | Read/write and read-only pass |
| Authored AFUC + native raster vs captures | 21/21 geometry; 22/26 overall |
| Read-only native raster target | Actual DMA fault; zero draws; all bytes retained |
| Original CP_DRAW_INDX_OFFSET handler | Still fails at SQE PC 0x267; zero shader/color work |
| Original GMU CORE_FW_START sequence | Seven successful replies; final request unacknowledged |

The RSC suites use explicit synthetic reference command databases to exercise
the device contract. They execute real QEMU MMIO, timers, IRQs and migration;
they do not validate physical rail timing or complete AOP execution. The
comparison runner's six integrity tests pass separately and do not count as
physical GPU cases.

Build validation compiled six changed QEMU objects and every existing object
dependent on the changed RPMh header, then linked the remaining 581 objects
of the complete existing build. Reused objects remained unchanged. This was
an isolated incremental build in the permitted development container, not a
clean full rebuild. The recorded hashes identify the compiled functional sources. Subsequent
source edits only clarify the harness chip-ID comment and raster API comment;
no value, declaration or executed statement changed.

Reproduce the GPU RSC check with:

```sh
python3 tb371fc/tests/test_rpmh_gpu.py \
  --qemu /path/to/new-qemu --legacy-qemu /path/to/previous-qemu \
  --work-dir /path/to/new-short-directory
```

The existing APPS and Display suites take --qemu and --work-dir, with
--migration-only for their process migration checks. The physical comparison
commands and unchanged original-handler diagnostics are documented in
[the capture notes](adreno-physical-review.md) and [native-adreno.md](native-adreno.md).

## Original GMU: observed new boundary

The harness incorporates the previously developed HFI startup-input extension
and adds rpmh-cmd-db=/path/to/image. Requests follow the real FW_VER response,
and every subsequent firmware reply is checked.

With unchanged captured GMU firmware, eight host requests are sent and seven
receive successful firmware replies: FW_VER, PERF_TBL, BW_VOTE_TBL, ACD_TBL,
two FEATURE_CTRL requests and LM_CS0. CORE_FW_START, header 0x0080020e,
remains unacknowledged. The old GPU TCS0 MSGID fault at 0x440e0d30 is gone.
The new precise bus fault is 0x1807e598, GMU DWORD 0x1f966, with CFSR 0x8200
and valid BFAR. Snapshot PC 0x506 is the exception handler, not the faulting
instruction. QMP quit returning zero does not count as firmware success.

The supplied command database is the existing AOP-derived conditional
reconstruction, SHA-256
`636e1a3fb11c28cec128241f128aabf196bb78c6de60f1ad18501e1ad7da180a`.
Its source evidence records live_command_db_captured=false and incomplete
reconstruction. It is not a physical live-RAM dump. GMU firmware remains the
captured original, SHA-256
`df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c`.

The public runner reproduced the same seven replies and precise fault with
the same binary and all input hashes. Its [complete bounded diagnostic
evidence](../evidence/gmu-core-public-002/result.json) includes the actual
unsupported read at PC 0x79ee; the directory also retains the input manifest,
QMP snapshot and original logs. Reproduce it with explicit private inputs:

```sh
python3 tb371fc/tests/test_gmu_core_fw_start.py \
  --qemu /path/to/qemu --qemu-sha256 SHA256_OF_THAT_BINARY \
  --firmware /path/to/a650_gmu.bin --hfi /path/to/startup-commands.bin \
  --cmd-db /path/to/command-db.bin --out /path/to/new-gmu-results
```

The known firmware/HFI/command-db hashes are checked by default; any different
input requires an explicit expected hash. The runner cannot disable hash
verification. Its exit status is nonzero at the recorded incomplete startup.

[The register investigation](gmu-core-start-frontier.md) records the faulting
load at PC 0x79ee and verifies the driver's chip-ID encoding.

At the 2026-11-29 checkpoint, the next work required the meaning of this
GMU access, the original draw
handler's REG_WRITE_ADDR=0x00309e0b control flags, and evidence isolating
physical shader-output precision from format conversion. Authenticated
SQE/ZAP startup, complete graphics and display scanout also remain required
for original Android graphics.

