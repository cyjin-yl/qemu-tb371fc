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
- The board retains eight application processors. The auxiliary Cortex-M3
  has a separate CPU index, and MTTCG capacity includes that auxiliary CPU.

Register and instruction contracts were checked against Mesa 25.1.9 and
the [TB371FC vendor kernel at a fixed revision](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
Private firmware files remain external test inputs.

## Verification at the first integrated compute checkpoint

The integrated binary built from local source checkpoint `c1041fb5ec4ac69a19d202c420e45827706d7359`
has SHA-256 `29d2ce727aa9d2c34ef28ffa65cf9c852861e436a51121f7d3a0f1ee8338ff8d`.
That local checkpoint identifies the tested source snapshot; the public
branch carries the same source delta on the real PR #76 ancestry.

An isolated board fixture installs the captured original CP_EXEC_CS handler
and invokes it through the native CP. IR3 STG.S32 and END write twelve bytes
through SID 0 / context bank 2 to a nonaligned guest output address. Both
guards remain intact, one invocation completes, and the CP returns to
WAITIN without manufacturing an IRQ or fence. The same fixture with a
read-only output PTE produces a real CP AHB fault (`0x20`), leaves the output
unchanged, and records zero completed dispatches.

This fixture deliberately isolates the command path from secure bootstrap.
It is not evidence that the full original SQE startup, Android graphics or
the physical GPU has passed. Separately, the original SQE startup executes
its initialization instructions and stops explicitly at unsupported
SETSECURE mode 2. The original GMU firmware has executed its initial DCache
and ICache maintenance and reached a further unimplemented interrupt-control
register. Neither run publishes firmware-ready or an HFI reply on its behalf.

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
```

## Remaining boundaries

Authenticated PAS/ZAP loading and SETSECURE transitions, several internal
SQE controls, complete shader/texture/raster operations, and DPU/DSC/DSI
scanout remain incomplete. The SMMUv2 API currently checks read/write
permissions; separate shader execute/XN enforcement is not claimed.
Instruction interpretation runs on the host CPU. A host-GPU acceleration
backend is not implemented.

The six-LUN Android diagnostic reaches init but currently encounters repeated
failures of the original Keymaster service. Existing board reference
properties used by that diagnostic still have their documented scope; their
presence is not physical-peripheral validation. The GPU DVFS governor failure
disables automatic scaling but is not, by itself, fatal to KGSL probe.

No Android rendered frame, completed physical display path, real-device
pass, or full graphics-acceleration result is claimed by these tests.
