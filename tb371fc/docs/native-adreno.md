# Native A650 execution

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
- Native dispatch and cache events require the matching event type, state
  identifier, HLSQ/PC sequence and actual work completion. Ring exhaustion
  does not generate a fabricated interrupt or timestamp. A DMA fault retains
  any bytes already committed, faults the command and prevents completion.
- GMU firmware executes on a real Cortex-M3 with ITCM/DTCM, its SMMU streams,
  interrupt registers and watchdog. Firmware-ready and HFI replies are not
  synthesized. Cache maintenance completes against QEMU's coherent memory
  model; there is no independent dirty-line cache in this implementation.
- A bounded native raster pipeline fetches VFD vertices and VS/FS IR3 programs,
  executes those programs, rasterizes triangle lists, and writes the RB color
  target through the same GPU DMA interface. Its device submission requires
  the matching native DRAW event sequence. An authored SQE diagnostic has
  completed this path; the original SQE draw handler still stops earlier.
- The native DPU SSPP source reader decodes linear RGBA/XRGB, crop, stride,
  component order and X/Y flips from the vendor register format. It is a
  tested source-fetch module, not yet a connected DPU/DSI display device.
- The board retains eight application processors. The auxiliary Cortex-M3
  has a separate CPU index, and MTTCG capacity includes that auxiliary CPU.

Register and instruction contracts were checked against Mesa 25.1.9 and
the [TB371FC vendor kernel at a fixed revision](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
Private firmware files remain external test inputs.

## Integrated compute and current build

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
The latest compiled checkpoint is `4c857746ca287abbf68d7d11b1c77f62efe9d095`,
binary SHA-256 `c396716d195189c201065e5fb097d254885d3e8cd12c1d1d064143263bfa8900`.
Its additional change supplies the original driver's A650 power inputs in
the GMU diagnostic harness; it does not alter the shader implementation.

This fixture deliberately isolates the command path from secure bootstrap.
It is not evidence that the full original SQE startup, Android graphics or
the physical GPU has passed. Separately, the original SQE startup executes
its initialization instructions and stops explicitly at unsupported
SETSECURE mode 2.

## Raster execution and the original draw frontier

The standalone raster tests execute actual vertex and fragment programs.
Changing a native VS ADD moves the covered pixels; changing a guest palette
read by native FS LDG changes their color. The tests check exact pixels and
padding, write-only targets, denied/unmapped input, and retention of a real
partial color write before a fault. The initial subset is single-instance,
automatic-index triangle lists, float4 vertices, one POSITION output, no
varyings, and linear single-sample RGBA8. Textures, UBWC, MSAA, depth, blending,
clipping/perspective division, on-edge ownership and ambiguous rounding ties
remain explicit unsupported cases.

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

This is a native model integration check, not an original-driver acceptance
test. The authored program intentionally exercises the implemented protocol;
it cannot establish the missing semantics in the original handler below.

The integrated original CP_DRAW_INDX_OFFSET diagnostic does **not** pass.
It uses GPU addresses above 4 GiB and actual SID 0 / CB2 page tables, but
stops at original SQE PC `0x267`, instruction `0xa8020025`, attempting a write
through raw REG_WRITE_ADDR `0x00309e0b`. The target remains unchanged and no
draw completes. Its reproduction requires complete output and exits with an
error at this frontier; it is not marked as an expected pass:

```sh
python3 tb371fc/tests/test_adreno_a650_raster.py \
  --qemu /path/to/qemu-system-aarch64 --sqe /path/to/private/a650_sqe.fw \
  --fixture tb371fc/tests/fixtures/adreno-a650-triangle.json \
  --out /path/to/new-draw-results
```

The high control field is not an ordinary register address and cannot simply
be discarded. The same firmware repeatedly writes CP_MEM_POOL_DBG_DATA and
VPC_SO_PROG through addresses containing bit 20; ordinary address increment
would target unrelated registers. Mesa's control-register description leaves
these flags unspecified. Their complete port/transaction semantics remain
unimplemented; a single-context test does not resolve that uncertainty.

## Actual GMU firmware progress

The unchanged original GMU firmware executes its DCache/ICache maintenance,
the captured CX interrupt-route initialization, and external instructions
through SID 5 SMMU translation beyond the 16 KiB ITCM. The latest run reaches
its own write of `HFI_CTRL_STATUS=1` and stops at an unimplemented read of
`GMU_AO_AHB_FENCE_CTRL` (GPU register `0x23b10`, CM3 PC `0x93e8`). Ready
`0x100` and the firmware version reply are still absent. HFI enable alone is
not successful startup. There is no actual SID 5 SMMU fault in this run.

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
Instruction interpretation runs on the host CPU. A host-GPU acceleration
backend is not implemented.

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
