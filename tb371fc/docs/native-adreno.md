# Native A650 execution

For the latest original-handler draws, 26/26 physical comparisons and
measured color conversion, see [native A650 progress on 2026-11-30](gpu-native-progress-20261130.md).
The [2026-11-29 alignment record](gpu-physical-alignment.md) retains the
earlier IR3/SDS corrections, GPU RSC service and original GMU startup boundary.
Earlier binary checkpoints below retain their historical validation scope.

This implementation executes guest A650 SQE/AFUC and IR3 instructions. GPU
memory transactions use the board's SMMUv2 translation and permissions. It
does not substitute virtio-gpu, VirGL, a software Android graphics HAL, or
precomputed output for the Adreno command stream.

## Implemented path

- The native CP consumes ring words, updates the real read pointer and its
  DMA shadow, decodes PM4 through guest SQE firmware, and applies CP_PROTECT
  to user register writes. Register addresses retain their complete DWORD
  address, including the privileged CP context-bank aperture.
- The CP aperture SCM operation binds the requested SMMU context bank. It
  does not alias arbitrary RAM or expose other context banks. Command and
  shader memory accesses perform actual SMMU transactions.
- SQE execution includes ALU operations, carry, branch delay slots, repeated
  instructions, calls, indirect buffers, packet parity, native memory
  commands and banked draw-state header/address RAM. Unimplemented hardware
  controls fault instead of becoming ordinary zero-filled registers.
- HLSQ/SP compute derives its program, workgroup shape and register mapping
  from native GPU registers. It executes supported IR3 arithmetic, branches,
  shared-memory stores, barriers, and global-memory LDG/STG forms. Register
  and local-memory storage persists between workgroups. Completion requires
  each invocation to execute END.
- The SP backend is the CPU instruction model. The historical Vulkan
  executor is disabled, and the validation launcher rejects host graphics
  and other hardware forwarding. Its earlier results are kept only in the
  explicitly retired historical section below.
- Native dispatch and cache events require the matching event type, state
  identifier, HLSQ/PC sequence and actual work completion. Ring exhaustion
  does not generate a fabricated interrupt or timestamp. A DMA fault retains
  any bytes already committed, faults the command and prevents completion.
- GMU firmware executes on QEMU's Cortex-M3 CPU model with ITCM/DTCM, its SMMU streams,
  interrupt registers and watchdog. Firmware-ready and HFI replies are not
  synthesized. Cache maintenance completes against QEMU's coherent memory
  model; there is no independent dirty-line cache in this implementation.
- A bounded native raster pipeline fetches VFD vertices and VS/FS IR3 programs,
  executes those programs, rasterizes triangle lists, and writes the RB color
  target through the same GPU DMA interface. Its device submission requires
  the matching native DRAW event sequence. Both the authored AFUC diagnostic
  and the captured original CP_DRAW_INDX_OFFSET handler complete this bounded
  path through an explicit diagnostic bootstrap; authenticated secure startup
  remains unsupported.
- The native DPU SSPP source reader decodes linear RGBA/XRGB, crop, stride,
  component order and X/Y flips from the vendor register format. It is a
  tested source-fetch module, not yet a connected DPU/DSI display device.
- The board retains eight application processors. The auxiliary Cortex-M3
  has a separate CPU index, and MTTCG capacity includes that auxiliary CPU.

Register and instruction contracts were checked against Mesa 25.1.9 and
the [TB371FC vendor kernel at a fixed revision](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
Private firmware files remain external test inputs.

## Historical integrated compute and build checkpoints

The integrated binary built from local source checkpoint `c1041fb5ec4ac69a19d202c420e45827706d7359`
has SHA-256 `29d2ce727aa9d2c34ef28ffa65cf9c852861e436a51121f7d3a0f1ee8338ff8d`.
That local checkpoint identifies the tested source snapshot; the public
branch carries the same source delta on the real PR #76 ancestry.

An isolated board fixture installs the captured original CP_EXEC_CS handler
and invokes it through the native CP. Five native MOV instructions produce
the address and three distinct nonzero words; STG.S32 and END then write
`4433221188776655ccbbaa99` through SID 0 / context bank 2 at byte offset five
in a guarded guest page. Both guards remain intact, all seven instructions
execute, one invocation completes, and the CP returns to WAITIN without
manufacturing an IRQ or fence. The same program with a read-only output PTE
produces a real CP AHB fault (`0x20`), leaves the output unchanged, and records
zero completed dispatches. Both cases passed on that integrated binary.

The portable reproduction is:

```sh
python3 tb371fc/tests/test_adreno_a650_native.py \
  --qemu /path/to/qemu-system-aarch64 --sqe /path/to/private/a650_sqe.fw \
  --out /path/to/new-compute-results
```

It requires an AArch64 cross assembler and external firmware. The integrated
raster checkpoint is `67599453b6f46940ba93615a34392cd280d82e3c`, binary SHA-256
`6ce2c596e64558c4f0b638eb90efbad2e231b3989ed8526ed287a55232e0cb9c`.
It adds the raster wiring, portable draw reproduction, SSPP core and GMU
initialization updates. A successful build does not make the draw test pass.
Checkpoint `03677b0ff11d0ab7b4a3228f4ba0e41a54fd6573` additionally records the
authored AFUC diagnostic and an updated comment, with no device logic change.
The historical integrated checkpoint recorded here is `d5fde416fb5176f724bbcd6bb55618246cf2e6ad`,
binary SHA-256 `03f6e77dad36dfcdcb956b7f8839b8fcc77126696851564f266eb3d4c1d6630a`.
It includes the optional physical-GPU compute executor, the original driver's
A650 power inputs in the GMU harness, and the GMU memory-ordering operations
needed for the actual firmware/HFI result below.

This fixture deliberately isolates the command path from secure bootstrap.
It is not evidence that the full original SQE startup, Android graphics or
the physical GPU has passed. Separately, the original SQE startup executes
its initialization instructions until the model's explicit unsupported
behavior boundary. The current modeled SETSECURE and CP_CP2GMU_STATUS behavior
is described below.

## Unmodified SQE startup without a zap shader (2026-12-10)

SETSECURE asks the zap shader to switch secure mode (Mesa's qrisc.xml: it
skips the next two instructions on success). The board has no authenticated
zap shader, because no PAS 13 load is modeled. So the device now answers
"not performed" (the SQE does not skip) instead of faulting. That is the
tablet's own state before its zap load. UniXNU's `GpuProbe` mode 9 started the
SQE and ran CP_ME_INIT and a CP_MEM_WRITE on the TB371FC on 2026-10-24, and
its zap load and CP_SET_SECURE_MODE(0) come only in mode 10. The firmware
handles the failure itself: at startup it asks for mode 2, and when that is
not performed it sets bit 0 of `$05` and continues.

The rest of the startup writes seven SQE controls that Mesa does not name for
A6XX: 0x048, 0x059, 0x05a, 0x065, 0x07a, 0x087 and 0x08c. It also reads 0x0aa
as a bit mask, and writes `CP_CP2GMU_STATUS` (0x812, "layout defined by
microcode"). In this model each of the seven startup writes faults explicitly
because its hardware effect is unmodeled. A read or write of 0x0aa also faults
because its physical reset/idle value and write behavior have not been
established. The public SQE therefore stops at the first unsupported startup
write before it can reach later startup accesses, CP ring words or timestamp
logic. It does not establish real A650 startup behavior. 0x812 is written
through the SQE paths (its register queue and CP register writes); the host can
read it, and a host MMIO write is rejected and counted in `unknown-writes`.
This tests the MMIO/SQE direction only, not a stronger guarantee about
guest-authored CP commands. No GMU-side effect is modeled. These effects are
not measured on silicon.

Static analysis of the OEM image (`b4c27420…`, version `0x016dd093`) finds
0x0aa reads and writes in preemption save/restore paths, including a saved
value at record offset 0x3a4. It also finds later reads of 0x048, 0x059,
0x05a and 0x07a. These are firmware dataflow observations, not measurements
of hardware effects or reset values. The current read/write refusals mark
unimplemented model behavior; they do not define physical access direction.

### Registers that driver init only stores

`adreno_storage_only_register()` lists 67 registers of `a6xx_hw_init`: clock
gating, address mode, the secure range and GBIF QoS. The model keeps the value
and has no effect for it. `RBBM_GBIF_HALT` and `GBIF_HALT` accept only 0,
because no halt acknowledge is modelled. `0x0e12` and `RBBM_NC_MODE_CNTL` can be
read by the host and return 0, which is not a measured value. Before this,
69 of the 141 init writes of the UniXNU driver ended in a bus error.
`tb371fc/tests/test_adreno_a650_driver_init.py` checks the list; it is no
evidence about the physical GPU.

### CP_CP2GMU_STATUS test

`tb371fc/tests/test_adreno_a650_sqe_secure_status.py` runs in CI and needs no
firmware. An authored AFUC program issues SETSECURE mode 2, then writes 0x812
in the first of the two instructions a performed switch would skip. The host
must read that value, see no fault, and have its own write to 0x812 rejected.
The test fails if `secure_mode` faults (-1), skips (1), or if 0x812 is again
host-writable.

`tb371fc/tests/test_adreno_a650_firmware_boot.py` loads an unmodified
firmware as KGSL does (without its first dword). It queues what Linux's
`a6xx_cp_init` would send, then checks that the startup boundary occurs first.
With linux-firmware's `qcom/a650_sqe.fw` (version 0x016dd112, SHA-256
`c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b`), the
model must:

- fault on one of the seven unsupported startup control writes;
- leave RPTR at zero before consuming CP_ME_INIT or CP_MEM_WRITE;
- preserve the initialized output and fence pages;
- raise the explicit CP microcode fault and the corresponding CP hardware
  error interrupt.

The captured tablet image (`b4c27420…`) was not rerun for this change; this
document's earlier statement that it stops at SETSECURE mode 2 describes an
older model boundary. The tablet's GMU image is byte-identical to
linux-firmware's `qcom/a650_gmu.bin` (`df79fa84…`), but its SQE image is not
the linux-firmware one.

```sh
python3 tb371fc/tests/test_adreno_a650_firmware_boot.py \
  --qemu /path/to/qemu-system-aarch64 --sqe /path/to/a650_sqe.fw \
  --out /path/to/new-firmware-boot-results
```

No secure switch, zap shader, CP packet, CACHE_FLUSH_TS fence, rendering or
physical-GPU result follows from this.

The a6xx timestamp remains a later unsupported boundary. An earlier
linux-firmware SQE run reported that `CP_EVENT_WRITE` with CACHE_FLUSH_TS
(event 4, IRQ bit 31) stops at PC 0x161 on an unimplemented read of SQE
control 0x03b, in a helper starting at 0x15e. The captured tablet SQE is a
different image: static inspection places its corresponding helper at 0x15f,
the control read at 0x162, and the loop branch at 0x16d. No current execution
reaches this timestamp boundary because the public SQE faults earlier on an
unmodeled startup write. No OEM timestamp execution result follows from that
inspection. The OEM helper:

- reads control 0x03b, next to the documented pending counters 0x038–0x03a;
- reads `CP_SQE_STAT` index 0x2a through `CP_SQE_STAT_ADDR`/`_DATA` (0x908/0x909);
- repeats while the unsigned 32-bit sum
  `ctrl[0x3b] + ((stat >> 12) & 0xf)` is at least 4: `cmp` sets bit 2 for
  "less than", and `brne` repeats when that bit is not set;
- falls through when the sum is below 4, then writes control 0x033, next
  to the pending increments 0x030–0x032.

This establishes the OEM firmware predicate only. The independent hardware
meanings and reset/idle values of these fields remain unverified.

What these read on an idle GPU is not known, so they stay unimplemented
until the tablet's values are read. A value chosen here would decide whether
the GPU can ever signal a fence.

`test_adreno_a650_native_ring_fence.py` runs the startup boundary with the
words of UniXNU's own driver rather than authored ones. The words come from
`tb371fc/tests/native-adreno/a6xx-cpinit-ring.json`:

- `NativeAdrenoRing::attach` and `NativeAdrenoCpInit::run` (generation 6),
  built on the host and run by `generate_a6xx_cpinit_fixture.py`;
- the fixture records the UniXNU commit, the SHA-256 of each driver source
  and the harness;
- they are CP_ME_INIT, `CP_SCRATCH(2) = 1`, then CP_EVENT_WRITE
  CACHE_FLUSH_TS with IRQ to the fence page;
- the interrupt mask is the driver's A6XX mask, which enables
  CP_CACHE_FLUSH_TS.

The current public-SQE result stops at the first unsupported startup write.
The driver and Rust cases both leave RPTR at zero, leave the CP scratch,
marker and fence pages at their initialization values, and raise the explicit
CP microcode fault with CP hardware error. The test needs an external SQE file,
as the firmware boot test does:

```sh
python3 tb371fc/tests/test_adreno_a650_native_ring_fence.py \
  --qemu /path/to/qemu-system-aarch64 --sqe /path/to/a650_sqe.fw \
  --out /path/to/new-native-ring-results
```

The driver words are checked against a UniXNU checkout with:

```sh
python3 tb371fc/tests/native-adreno/generate_a6xx_cpinit_fixture.py \
  --unixnu /path/to/UniXNU-tb371fc --check
```

The same test has a second case for UniXNU's Rust encoder
(`drivers/a650-pm4`). Its words come from
`tb371fc/tests/native-adreno/a650-pm4-stream.json`:
- `generate_a650_pm4_fixture.py` builds `a650_pm4_stream.rs` against the crate
  and records the UniXNU commit and the SHA-256 of each crate source;
- `Stream::mem_write` writes a two-dword marker, then `Stream::timestamp`
  issues the a6xx CACHE_FLUSH_TS with IRQ;
- the crate has no CP_ME_INIT yet, so the case runs these words after the
  driver's own CP_ME_INIT.

The startup fault occurs before either case can consume those ring words. A
local mutant whose CP_MEM_WRITE header announces one dword fewer remains a
fixture-integrity negative case and does not establish a hardware result.
Both cases run with one command, which writes `driver/` and `rust/` under
`--out`. The encoder words are checked with:

```sh
python3 tb371fc/tests/native-adreno/generate_a650_pm4_fixture.py \
  --unixnu /path/to/UniXNU-tb371fc --check
```

The board CI's `scripts/ci_adreno_native_ring.py` independently rebuilds both
fixed producer revisions and compares the entire generated fixtures,
including provenance. It requires all ten C++ checks and twelve Rust checks
on the same board ELF, and both QEMU processes must exit normally. The
generators' payload-only `--check` mode alone is not this full provenance
check. Raw firmware and process logs remain outside
the public artifact paths; the bounded summary records both case identities
and the actual ELF digest before and after execution.

The same CI step also compiles the unchanged `NativeAdrenoIrq.cpp` and its
headers from the already verified C++ producer checkout
[`1d550afe64f50ffc7408fe387693a1b7bc3d746d`](https://github.com/cyjin-yl/UniXNU-tb371fc/tree/1d550afe64f50ffc7408fe387693a1b7bc3d746d/drivers/Adreno650).
The test-only `native-adreno/native_adreno_irq_bridge.cpp` exposes creation,
mask programming, handling and destruction through a small C ABI. The ABI
returns the real class's status and five decoded result words. It implements
no register image or replacement IRQ decoder.

When `--irq-bridge` is supplied to the existing native-ring test, the same
instance calls `programMask()` before SQE startup and `handle()` after the
original boundary checks. Its read/write callbacks use the same live QTest
connection and GPU MMIO bank as that case. A synchronous status readback
orders the acknowledgement before the cause reads. TCG CPUs are stopped
during each driver call; this checks serialized model MMIO, not ARM cache
ordering, a GIC handler, XNU interrupt dispatch or physical GPU delivery.

Six additional checks per case require the A6XX mask readback, fatal CP-error
classification without a fence flag, the actual read/acknowledge/read order,
RBBM level deassertion with the mask retained, the unchanged CP cause and
firmware stop after one further TCG interval, and the entire still-unwritten
fence page. Clearing RBBM status is not a CP reset or a completed timestamp.
This ordering agrees with the pinned
[Linux A6XX IRQ handler](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gpu.c)
and the driver's `NativeAdrenoIrq::handle()`; it supplies no values for
unknown SQE controls.

The helper keeps the original ten/twelve boundary checks and counts these
six/six consumer checks separately. It binds the compiled IRQ source/header
hashes, bridge, IOKit type shims, adapter, compiler and shared library; the
library and source identities are checked again after execution. Three
ordinary host checks ensure read, write and ordered-readback exceptions reach
the actual decoder as I/O errors and cannot become successful callbacks.
Those authored failure callbacks are not GPU observations.

The existing board job supplies its already built dedicated ELF. The helper
uses the same two QEMU processes, existing producer checkouts and single
pinned public-SQE download. Its compile products and raw output stay in the
private `RUNNER_TEMP` directory, outside artifact globs. A normal qualifying
workflow event still performs the board job's dedicated build; no workflow
gate is bypassed. Without `--irq-bridge`, the standalone test retains only
its original boundary scope and makes no IRQ-consumer claim. Actual pass/fail
receipts belong outside this source document.

The separate [NativeMetal device consumer](adreno-a650-nativemetal-device.md)
uses the fixed IR3 fixture through the real SQE, register, SMMU and SP paths.
It does not turn either public-firmware timestamp boundary into a fence pass.
A compute job submitted through the public firmware's own PM4 handlers is
covered by the default-off [IB01 reference](a650-sqe-ib-submit.md).

### Structured public-firmware boundary diagnostics

The bounded `tb371fc-public-sqe-driver-boundary-ci-v2` summary retains its
existing case/check counts and the false fence/physical-result claims. Each
validated case additionally carries the observed `firmware_instruction` and
an `execution_boundary` naming a read of SQE hardware control `0x03b`.
The exact instruction `0xb80a003b` decodes as native control-read opcode 46
with destination GPR 10. The ISA operation is implemented; the hardware
control's value and lifecycle are not. The PC, instruction, fixed firmware
SHA/version and authored fault suffix must all agree before that case is
accepted. This adds no register value, PC override or fence completion.

The input record also derives a 16-word `boundary_window` beginning at
PC `0x15e` from the same authenticated public firmware bytes. It records
little-endian words, exact byte offset/count and SHA256. The first four file
bytes are the header, so instruction PC p is at file offset `4 + 4*p`.
These are static input bytes, not evidence that every neighboring instruction
executed. No OEM bytes or firmware file are added to the source repository.

The existing host register-stream test includes three authored stop cases:
the same `0xb80a003b` instruction, a native write to undefined control
`0x033`, and an invalid instruction. It requires distinct diagnostics,
unchanged GPR/control state and pending work, no later register write,
and no more instruction fetches or steps on another run call. The initial
decoded fault still counts as one attempted step; an invalid decode does not.
The tests leave the model's current stop semantics unchanged.

[Fixed Mesa control definitions](https://github.com/chaotic-cx/mesa-mirror/blob/13a36397964c31c7642e71aa8d44c154f6eefd4e/src/freedreno/registers/adreno/adreno_control_regs.xml)
name the neighboring pending controls but do not define `0x033` or
`0x03b`; [the GPU register definitions](https://github.com/chaotic-cx/mesa-mirror/blob/13a36397964c31c7642e71aa8d44c154f6eefd4e/src/freedreno/registers/adreno/a6xx.xml)
name the SQE STAT address/data ports without defining selector `0x2a`.
Their adjacency and the firmware's wait predicate are insufficient to infer
an idle value, reset value, decrement event or completion rule. The
[Mesa a650/a660 decoder correction](https://github.com/chaotic-cx/mesa-mirror/commit/9fb6203bc13ed0e254544262279a93f7e5b3acd3)
only corrects firmware IDs in the disassembly tool and does not fill this
hardware-model gap.

## Retired historical host GPU path

**This path is disabled.** TB371FC now requires software hardware models and
prohibits graphics and all other hardware passthrough/host forwarding.
`sp-backend=vulkan`, any `vulkan-socket`, and the diagnostic below refuse
execution. The following historical description/results are retained for
provenance and are not current instructions or A650 acceptance. See
[the execution contract](model-only.md).

## Native IR3 on a physical host GPU

The default `sp-backend=cpu` retains the native instruction interpreter.
`sp-backend=vulkan` selects a bounded hybrid executor for compute: one
invocation per workgroup, full-width 32-bit MOV/COV, ADD.U/ADD.S and XOR.B.
Its emitted shader loads runtime register inputs and performs the arithmetic
on the selected physical GPU. Only written GPRs are committed after a real
Vulkan fence and a shader-to-host visibility barrier. Unsupported ALU forms,
unconfirmed GPU submissions and transport failures do not fall back to CPU
arithmetic. Native LDG/STG retain actual SMMU checks and partial writes;
raster VS/FS still run in the native CPU interpreter.

Worker compilation, private-socket setup, device selection and failure
semantics are described in [the backend README](../../contrib/adreno/README.md).
The portable integrated diagnostic is:

```sh
python3 tb371fc/tests/test_adreno_a650_vulkan.py \
  --qemu /path/to/qemu-system-aarch64 --sqe /path/to/private/a650_sqe.fw \
  --socket /private/task/adreno.sock --out /path/to/new-vulkan-results
```

It uses the same native shader with two guest input pages, then repeats it
with a read-only output page and a store crossing into a read-only page.
The test invokes the original CP_EXEC_CS handler through the diagnostic
bootstrap; it never calls the helper protocol directly. Correct output,
physical-device identity, completed GPU blocks, SMMU fault address and all
guard bytes must agree.

All four cases passed on that historical `03f6e77d` binary with an actual Intel
Arc A380 (`8086:56a5`, Vulkan physical-device type 2). Each case completed two
GPU blocks containing seven native ALU instructions, with no backend failure.
The identical shader first loads its operands from guest RAM; the two input
pairs produce different ADD/XOR results on the GPU:

| Case | Guest input words | Output bytes / fault | Committed bytes | Completed dispatches |
| --- | --- | --- | ---: | ---: |
| Read/write A | `fffffff0`, `00000030` | `20000000c0ffffff` | 8 | 1 |
| Read/write B | `11223344`, `55667788` | `ccaa8866cc444444` | 8 | 1 |
| Read-only output | Same as A | Unchanged; SMMU permission fault at `0x21ffe` | 0 | 0 |
| Cross-page store | Same as A | Prefix `2000`; permission fault at `0x22000` | 2 | 0 |

All 8 KiB of output and guard storage match in every case. Successful runs
execute all ten native instructions through END and return the CP to WAITIN;
the denied stores stop after eight completed instructions. The worker binary
SHA-256 is `e3a8a9269802df02104bff97b5426412b6f8c5fa8f80389871d01116b195a1d8`.
The compiler also passed five focused groups and four Vulkan 1.1 SPIR-V
validation cases; the default CPU SP executor passed its seven regression
groups. These results establish actual physical-host-GPU execution for this
subset. They do not establish faster execution or Android graphics acceleration.

## Raster execution and the original draw frontier

The standalone raster tests execute actual vertex and fragment programs.
Changing a native VS ADD moves the covered pixels; changing a guest palette
read by native FS LDG changes their color. The tests check exact pixels and
padding, write-only targets, denied/unmapped input, and retention of a real
partial color write before a fault. The initial subset is single-instance,
automatic-index triangle lists, float4 vertices, one POSITION output, no
varyings, and linear single-sample RGBA8. Textures, UBWC, MSAA, depth, blending,
clipping/perspective division remain explicit unsupported cases. RGBA8
conversion follows the [measured finite-input mapping](adreno-a650-unorm8.md),
including conversion boundaries. Edge ownership follows measured A650 single-sample
coverage, including clockwise/counterclockwise and shared-edge cases; see
[the physical comparison](adreno-physical-review.md).

The integrated authored-AFUC test also passes on this binary. A program
assembled and disassembled with upstream Mesa uses ordinary native register
writes and the real EVENT/START/HLSQ/PC/DONE sequence. It runs 24 SQE steps
and 26 VS/FS IR3 instructions, writes 16 bytes for four covered pixels through
actual SID 0 / CB2 mappings above 4 GiB, and matches the complete 512-byte
target including row padding. The target SHA-256 is
`59db6a7e8632fde221a5690ab71ac1abbe003a64d469982884ae54739784b508`.
The same program with a read-only target faults on its first store, preserves
all 512 bytes, and completes no draw. There is no device bypass entry point,
invented fence, original-firmware modification or OEM firmware in this test:

```sh
python3 tb371fc/tests/test_adreno_a650_raster_afuc.py \
  --qemu /path/to/qemu-system-aarch64 --out /path/to/new-afuc-results
```

This is a native model integration check. The original-handler diagnostic
provides a separate execution path through captured SQE instructions.

As of 2026-11-30, the integrated original CP_DRAW_INDX_OFFSET diagnostic
passes, including two consecutive draws and read-only-target faults. It uses
GPU addresses above 4 GiB and actual SID 0 / CB2 page tables. The former
failure at SQE PC `0x267`, raw descriptor `0x00309e0b`, is resolved by the
tagged register-stream and front-end descriptor implementation. All 26
preserved physical cases also pass through this handler. Its diagnostic
bootstrap installs the original handler without authenticating secure
startup; this is not whole-driver startup acceptance:

```sh
python3 tb371fc/tests/test_adreno_a650_raster.py \
  --qemu /path/to/qemu-system-aarch64 --sqe /path/to/private/a650_sqe.fw \
  --fixture tb371fc/tests/fixtures/adreno-a650-triangle.json \
  --out /path/to/new-draw-results
```

The high control field is interpreted explicitly: mode 0 is consecutive
access, mode 1 holds a fixed register port, and the supported mode 3 draw
stream assembles and publishes the three native parameters before execution.
Unknown mode 2, reserved bits, other tagged ports and incomplete transactions
still fault. [The register-stream report](a650-sqe-register-streams.md)
contains the independent firmware examples, LABEL sequencing and negative
tests. Full preemption and concurrent clusters remain unsupported.

## Actual GMU firmware progress

The unchanged original GMU firmware executes its DCache/ICache maintenance,
the captured CX interrupt-route initialization, and external instructions
through SID 5 SMMU translation beyond the 16 KiB ITCM. On the current binary
it writes `HFI_CTRL_STATUS=1`, writes ready `0x100` at CM3 PC `0x8cb2`, and
answers the host's real HFI FW_VER request with
`[00010401 00100201 00000000 20010008]`. The reply contains a successful status
and firmware version `0x20010008`. The isolated run exits successfully after
this round trip; its trace has no unsupported MMIO operation or SMMU fault.

```sh
/path/to/qemu-system-aarch64 -M tb371fc-gmu-harness \
  -accel tcg,thread=single -m 64M -kernel /path/to/private/a650_gmu.bin \
  -display none -serial none -monitor none -no-reboot
```

This proves firmware boot and one HFI transaction. It does not exercise the
subsequent PERF_TBL, BW_VOTE_TBL and CORE_FW_START sequence or Android's GPU
driver. The firmware image SHA-256 is
`df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c`.

The model starts with the GPU AHB bus powered and unfenced, an explicit
initial condition rather than an asserted physical reset value. ALLOW-mode
requests perform real ordering; unsupported nonzero fence modes fault
without changing control/status. The firmware's InvalidateReadBuffer command
orders the coherent RAM model before queue loads; it does not edit queue
indices, ready bits, interrupts or reply contents.

An earlier ResourceMgrInit assertion exposed omitted AP startup inputs in the
diagnostic harness. Supplying the original A650 driver's IFPC/RPMh/FAL inputs
removed that assertion without changing the firmware or device implementation.

The internal CX IRQ configuration currently supports the exact observed
initialization sequence, not arbitrary routing values. Register `0x1f811`
has no established public definition: the model accepts only the observed
zero initialization while the watchdog is disabled, rejects unsupported
readback, and does not pretend this write resets an active counter. Unknown
operations still fault. No ready, pending interrupt or HFI response is
injected to make the firmware continue.

The standalone cores can be rebuilt from the repository, in a build
environment allowed by the workspace instructions:

```sh
cc -std=c11 -Wall -Wextra -Werror -O1 -g -fsanitize=undefined \
  -Iinclude hw/display/qcom-adreno-ir3.c \
  tb371fc/tests/test_adreno_ir3.c -lm -o /tmp/test-adreno-ir3
/tmp/test-adreno-ir3

cc -std=c11 -Wall -Wextra -Werror -O1 -g -fsanitize=undefined \
  -Iinclude hw/display/qcom-adreno-ir3.c hw/display/qcom-adreno-sp.c \
  tb371fc/tests/test_adreno_sp.c -lm -o /tmp/test-adreno-sp
/tmp/test-adreno-sp

cc -std=c11 -Wall -Wextra -Werror -O1 -g -fsanitize=address,undefined \
  -DQCOM_ADRENO_SQE_STANDALONE -Iinclude hw/arm/qcom-adreno-sqe.c \
  tb371fc/tests/test_adreno_sqe_native.c -o /tmp/test-adreno-sqe
/tmp/test-adreno-sqe /path/to/private/a650_sqe.fw

cc -std=c11 -Wall -Wextra -Werror -O1 -g -fsanitize=undefined \
  -Iinclude hw/display/qcom-adreno-ir3.c hw/display/qcom-adreno-sp.c \
  hw/display/qcom-adreno-raster.c tb371fc/tests/test_adreno_raster.c \
  -lm -o /tmp/test-adreno-raster
/tmp/test-adreno-raster
```

## Remaining boundaries

Authenticated PAS/ZAP loading and SETSECURE transitions, several internal
SQE controls, complete shader/texture/raster operations, and DPU/DSC/DSI
scanout remain incomplete. The SMMUv2 API currently checks read/write
permissions; separate shader execute/XN enforcement is not claimed.
The default interpreter runs on the host CPU. The optional physical-GPU
executor covers the bounded integer compute subset above; complete shader,
graphics and display acceleration remain unimplemented.

The 600-second six-LUN Android diagnostic reaches first- and second-stage
init without an observed kernel panic, but does not reach boot completion or
a rendered frame. At 5.824 seconds, QSEE feature query SMC `0x42000603`
returns unsupported; QSEE probe fails and `/dev/qseecom` is never created.
Init later times out waiting for that node, and the original Keymaster
service repeatedly aborts. Static analysis of its original ELF finds the
matching failure path when both Keymaster secure-app loads fail. The run did
not capture the abort PC/backtrace, so that exact assertion is not claimed
as dynamically confirmed. This board has EL3 disabled and no original TEE
execution backend; a fabricated version response cannot implement those
secure services.

The captured TZ ELF itself is present (entry `0x14680000`); missing firmware
bytes are not the identified TEE bootstrap problem. Its XBL handoff contains
runtime image-verification records and callback/table pointers. Those records
are not stored as initialized data in the disk images, and TZ rejects null
handoff pointers. The existing capture contains no arbitrary-RAM handoff
snapshot or independently trusted fuse/root parameters. Internal image/hash
consistency is insufficient to invent authenticated boot records; see
[Qualcomm's secure-boot contract](https://www.qualcomm.com/content/dam/qcomm-martech/dm-assets/documents/secure-boot-and-image-authentication-version_final.pdf).
No synthetic verified-image records or replacement QSEE success replies are
used by this implementation.

The six base LUNs were unchanged; diagnostics used fresh writable overlays.
Existing board reference properties retain their documented scope and are
not physical-peripheral validation. The GPU DVFS governor failure disables
automatic scaling but is not, by itself, fatal to KGSL probe.

No Android rendered frame, completed physical display path, real-device
pass, or full graphics-acceleration result is claimed by these tests.
