# Native A650 supplied-sequence event fences

This slice adds the supplied-DWORD form of A6xx `CACHE_FLUSH_TS` to the
existing software A650 pipeline. A matched native event writes its sequence
number through the GPU SMMU and only then raises `CP_CACHE_FLUSH_TS`
(`RBBM_INT_0_STATUS` bit 20), when requested. Reading a ring pointer, entering
an idle loop, executing a cache invalidation, or accepting a descriptor does
not complete a fence.

The interface is based on QEMU baseline
`b5620e3756b90c91b6a11f00e4906d591116d09a`. This document defines source
contracts and test scope; it is not a runtime acceptance receipt.

## Source contracts

| Source | Contract used here |
| --- | --- |
| Linux v6.12 [`adreno_gpu.h`](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/gpu/drm/msm/adreno/adreno_gpu.h) | Native type 4/type 7 packet headers and odd parity. |
| Linux v6.12 [`adreno_pm4.xml`](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/gpu/drm/msm/registers/adreno/adreno_pm4.xml) | `CP_EVENT_WRITE=0x46`; `CACHE_FLUSH_TS=0x04`; packet event bits 0–7, TIMESTAMP bit 30, IRQ bit 31. `CP_MEM_WRITE=0x3d` is a separate memory command. |
| Linux v6.12 [`a6xx_gpu.c`](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/gpu/drm/msm/adreno/a6xx_gpu.c) and [`a6xx.xml`](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/gpu/drm/msm/registers/adreno/a6xx.xml) | Supplied-sequence event submission, native ring registers, interrupt status/mask/W1C handling, and `CP_CACHE_FLUSH_TS` bit 20. |
| Mesa 25.1.9 [`adreno_pipe_regs.xml`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/registers/adreno/adreno_pipe_regs.xml) | Internal SQE pipe event commands and fields in the table below. The inspected release blob is `6f37342769d948463a0ac6d4c8bfd91287f55148`, obtained through the source mirror [`chaotic-cx/mesa-mirror`](https://github.com/chaotic-cx/mesa-mirror/blob/mesa-25.1.9/src/freedreno/registers/adreno/adreno_pipe_regs.xml). |
| Mesa [Freedreno driver documentation](https://docs.mesa3d.org/drivers/freedreno.html) | SQE native firmware and the ordered HLSQ/PC event pipeline. |
| UniXNU [`NativeAdrenoRing.cpp`](https://github.com/cyjin-yl/UniXNU-tb371fc/blob/2ceeb32cbbb153b8a02cf1ac224f2f9b4c063e5b/drivers/Adreno650/NativeAdrenoRing.cpp) | Generation 6 `emitFence()` writes `CP_SCRATCH_REG(2)`, then event `0x80000004`, memptrs + 4 (64-bit IOVA), and the supplied sequence. `emitPrologue()` emits single-word events `0x31`, `0x18`, `0x19`. |

The pipe addresses are **internal SQE DWORD addresses**, not CPU MMIO
offsets. Hardware constants are taken from the cited descriptions.

| Pipe register | Address | Relevant source fields |
| --- | --- | --- |
| `EVENT_CMD` | `0xe7` | EVENT_TYPE bits 0–1 (`EVENT=1`), TS_WRITE bit 2, CACHE_FLUSH_PEND_DECR bit 3 |
| `EVENT_TS_ADDR` | `0xe8` / `0xe9` | 64-bit GPU virtual address |
| `EVENT_TS_CTRL` | `0xea` | TIMESTAMP bit 1, INTERRUPT bit 2, EVENT bits 8–10 (`CACHE_FLUSH=1`) |
| `EVENT_TS_DATA` | `0xeb` | Data to write when TIMESTAMP is clear |

The PM4 IRQ flag and pipe IRQ flag occupy different positions. Native SQE
firmware translates the packet's bit 31 to pipe control bit 2. The device
does not parse a fabricated fence command or reinterpret a PCI BAR as A650
registers.

## Supported behavior and limits

The bounded sequence accepted by this slice is `EVENT_CMD` with EVENT type
and TS_WRITE, followed by all four address/control/data DWORDs before
`CP_EVENT_START`. Field writes can be reordered or overwritten while the
event is armed. Every new `EVENT_CMD` invalidates the previous tuple, and
reset clears it. Preloading fields before arming, other timestamp event
sources, and a bare pending-counter decrement remain unsupported.

`EVENT_TS_CTRL` accepts `CACHE_FLUSH` with optional INTERRUPT and TIMESTAMP
clear. The address must be DWORD-aligned. HLSQ and PC must both receive the
matching `CACHE_FLUSH_TS` event in the existing pipeline order. An incomplete
front-end draw or constant upload prevents a supplied-sequence fence from
passing unexecuted work. Other unsupported pipeline work still faults.

At the matching PC event, the model validates the entire tuple and any
requested pending-counter decrement before attempting memory access. The
supported software shader/raster/NRT work is synchronous and uses coherent
SYS memory. The fence DWORD goes through the same existing DMA address space,
SMMU stream/context and ring privilege attributes. A denied or unmapped store
leaves the fence and pending counter unchanged and takes the existing CP/SMMU
fault path. Only a successful store may retire the requested SQE flush
counter and assert bit 20. The normal HLSQ/PC `CONTEXT_DONE` and `EVENT_END`
sequence remains required to finish the pipeline context. An error in a
later command does not undo a genuinely completed earlier event.

This implements a **driver sequence value**, not a hardware timestamp
counter. Setting PM4 TIMESTAMP produces pipe TIMESTAMP and is rejected.
There is no invented clock value or unconditional IRQ acknowledgment.
Masking bit 20 suppresses the IRQ line while retaining status; unmasking
asserts it and `RBBM_INT_CLEAR_CMD` clears it. `CP_INTERRUPT`/CP_SW is not used
as a substitute.

Migration of active SQE/pipeline state remains rejected by the existing
`started || sp_state_used` blocker. No migration stream layout changes are
introduced. Full OEM SQE/ZAP/GMU secure startup and a running NativeMetal
driver are outside this slice. The authored test firmware starts at the
documented instruction interpreter and installs a small native packet table;
it does not claim to complete original firmware initialization.

## Public model tests

`test_adreno_a650_pm4_fence.py` uses the existing QTest/QMP plus TCG real-SMC
harness, with `qcom-adreno-a650.sp-backend=cpu` forced. It maps independent
physical RAM with real AArch64 page tables and binds the real GPU context
bank. It never injects a completion IRQ, assigns the resulting fence from the
host, runs a Vulkan service, or changes a binary under test.

Its public authored native AFUC handles PKT4, one-DWORD `CP_MEM_WRITE`, and
the one/four-DWORD forms of `CP_EVENT_WRITE`. Ring words contain the exact
seven-DWORD generation 6 fence and three native single-word prologue events.
Values and addresses are consumed from the ring by the SQE. A preceding
`CP_MEM_WRITE` checks actual ordered memory effects. Reading the native flush
counter into a diagnostic scratch register checks retirement without a
host-side model-state write.

The cases cover changing sequence values in separate submissions, a >4 GiB
fence IOVA, no-IRQ writeback, a stream with no fence event, IRQ masking and
W1C, read-only/unmapped fence targets with CB2 fault address checks, unaligned
addresses, unsupported timestamp mode, invalid control, missing/stale event
data, counter underflow, a published but unexecuted draw, and malformed PM4
parity. Fault tests retain the preceding PM4 memory/scratch writes and fence
guard values. The existing authored raster readwrite/readonly gate remains a
separate regression for real shader output and SMMU failures.

Run in a cloud build/CI workspace only, using output directories outside the
source repository:

```sh
python3 -B tb371fc/tests/test_adreno_a650_pm4_fence.py \
  --qemu "$RUNNER_TEMP/qemu-build/qemu-system-aarch64" \
  --out "$RUNNER_TEMP/adreno-pm4-fence"

cc -std=c11 -O2 -Wall -Wextra -Werror -fsanitize=undefined \
  -fno-sanitize-recover=all -DQCOM_ADRENO_SQE_STANDALONE -Iinclude \
  hw/arm/qcom-adreno-sqe.c tb371fc/tests/test_adreno_sqe_register_stream.c \
  -o "$RUNNER_TEMP/adreno-sqe-register-stream"
"$RUNNER_TEMP/adreno-sqe-register-stream"

python3 -B tb371fc/tests/test_adreno_a650_raster_afuc.py \
  --qemu "$RUNNER_TEMP/qemu-build/qemu-system-aarch64" \
  --out "$RUNNER_TEMP/adreno-raster-afuc"
```

The first command supports `--case native-ring-low-iova` for a narrow initial
probe. `.github/workflows/tb371fc.yml` runs the complete new suite and SQE
counter regressions next to the existing authored raster gate. These tests
exercise a software A650 model; the reims PCIe device and its `0x70000000` BAR
aperture are not an acceptance route for this interface.
