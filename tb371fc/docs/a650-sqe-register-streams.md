# A650 SQE tagged register streams and original draw execution

## Scope

The model executes the externally supplied A650 firmware's original
CP_DRAW_INDX_OFFSET handler and native vertex/fragment instructions. It keeps
the Adreno command and register interfaces, routes GPU memory through the GPU
SMMU, and only records raster completion after the shader execution and color
stores succeed.

The diagnostic bootstrap installs the original handler entry from the firmware
dispatch table. It does **not** complete secure firmware startup. The bootstrap
words, the input firmware SHA256, and the actual diagnostic instruction image
SHA256 are included in each result. No firmware image is stored in the repository.

This increment does not claim complete Adreno, Android display, asynchronous
cluster execution, full context switching, or complete secure startup.

## Why the high bits are not a plain GPU address

The former implementation passed REG_WRITE_ADDR directly to the GPU register
callback. With the captured firmware below, its original draw reached PC 0x267,
instruction 0xa8020025, with REG_WRITE_ADDR=0x00309e0b. Treating that descriptor
as a GPU DWORD address caused a fault before any vertex or fragment execution.

The source evidence supports distinct access forms:

| Descriptor mode in bits 21:20 | Observed use | Implemented behavior |
| --- | --- | --- |
| 0 | Ordinary direct register sequence | Full 18-bit address; increment after a successful write |
| 1 | Repeated access to an indexed hardware data port | Full 18-bit address; keep the port address fixed |
| 3 | Ordered front-end draw parameter stream | Separate device callback; collect and validate the three-word draw descriptor |
| 2, or unknown descriptor bits | No established semantics | Fault before any register alias or completion |

The full 18-bit address is retained. In particular, CP-selected SMMU context
apertures around DWORD 0x2a000 are not folded into low GPU registers.

The firmware used for this investigation is 31,632 bytes, with SHA256
b4c27420fd6a5c6b511b254cc0fad8cdd40eea38ceb3418f895a1084f4460487.
Its actual instruction words establish the following contexts:

- PC 0x24c–0x24e construct and install 0x00309e0b. PCs 0x267, 0x268 and
  0x269 write the initiator, instance count and index count in that order.
  Mesa identifies the corresponding registers as 0x9e0b, 0x9e0c and 0x9e0d.
- PCs 0x1d2a–0x1d2f configure 0x0010090f and perform 0x80 repeated writes.
  The next two blocks repeat 0x50 and 0xe8 words through CP_MEM_POOL_DBG_DATA.
  A mask followed by ordinary increment would write neighboring registers.
- PCs 0x1abf onward configure 0x00109217 for 0x100 writes to VPC_SO_PROG.
  This is independent evidence for the fixed-port access form.
- The matching save path reads CP_MEM_POOL_DBG_DATA with the same mode-1
  descriptor. The register-read path therefore also retains the port address.

These are behavioral inferences from multiple firmware routines, not a claim
that every possible descriptor mode has been identified. In particular, the
model does not assign an independent meaning to bit 21 outside the observed
mode-3 front-end stream.

Mesa's emulator still labels the upper REG_WRITE_ADDR bits as unknown and
masks them down to 16 bits before incrementing. That behavior is not used here.
Mesa's QRisc documentation separately explains that the control-register
write path bypasses the per-cluster register queues and is used for front-end
registers that have their own queues.

## Publication is separate from completion

A mode-3 stream does not alias direct MMIO. The A650 device stages exactly the
ordered PC_DRAW_INITIATOR / PC_DRAW_NUM_INSTANCES / PC_DRAW_NUM_INDICES words.
An out-of-order word, an unsupported port, or a second outstanding descriptor
fails without replacing the successful prefix.

The implemented synchronous pipeline has one in-flight descriptor. This is a
model scope limit, not an assertion about the hardware's queue capacity.

Control register 0x05c is a command, not an arbitrary storage register:

- 0x30 publishes a complete staged draw and advances the front-end sequence.
- 0x20 advances one skipped sequence entry.
- (N << 8) | 0x20 advances N skipped entries, for N from 1 through 255.
- 0x40 preemption setup/reset and other command forms remain unsupported.
- Reads of 0x05c remain unsupported; no invented command readback is provided.

The firmware's preemption routines provide an inverse check for this
interpretation. The save path records successive draw-sequence deltas after
reading GPU register 0x820. The restore path reconstructs each delta D with
one 0x30 followed by D-1 skipped entries, broken into batches of up to 255.
The model does not thereby claim support for reading/draining 0x820 or the
remaining preemption queues.

PC_DRAW_CMD only executes a tagged descriptor after publication. A complete
descriptor remains staged if the actual raster operation faults. Incomplete
or queued work keeps the GPU busy. A successful publication is never counted
as a successful draw, and it never emits an interrupt, timestamp, or fence.
The newly stateful paths also prohibit unsupported active-state migration.

## LABEL and consecutive draws

Event 0x3f is A6xx LABEL. Mesa emits FD_LABEL to roll the register context,
including its FS/CS instruction-length workaround. It is not included in the
cache-flush statistic.

The supported synchronous model processes LABEL through the existing ordered
EVENT_CMD / CP_EVENT_START / HLSQ_EVENT_CMD / PC_EVENT_CMD /
CONTEXT_DONE / CP_EVENT_END state machine. The rollover is recorded only
after the matching end. Previously written configuration remains available,
and a staged draw descriptor is not consumed by LABEL. There is no timestamp
write or fence.

The captured draw handler additionally requires scratch control 0x16b bit 0
to enter its LABEL path. The ordinary diagnostic bootstrap leaves this scratch
at zero. Two default draws therefore do not prove LABEL branch coverage.

The optional --label-tracking diagnostic initializes 0x16b=1 using a native
CWRITE in the bootstrap, leaves the original handler unchanged, and records
that exact initial state in bootstrap_initialized_control. This explicitly
stimulated branch test is distinct from stock secure startup.

## Validation

The standalone test_adreno_sqe_register_stream.c distinguishes:

- Fixed-port writes from accidental writes to adjacent registers.
- Full CP context-aperture addresses from 16-bit aliases.
- Fixed-port reads and the successfully consumed prefix of a failed read.
- Mode-3 routing and argument order from direct-MMIO fallbacks.
- A second-word failure from complete descriptor publication.
- Unknown mode 2 / unknown bits from silent masking.
- Unsupported draw-command reads from invented latch contents.

The device-level test_adreno_a650_frontend.py executes authored native AFUC
through the QEMU SQE and checks eight cases: fixed-port neighboring-register
guards, published-but-unexecuted busy state, out-of-order parameters,
premature publication, attempted execution before publication, mode-2 alias
rejection, skipped-sequence batches, and unsupported preemption reset.
Every case checks that no shader or color work was fabricated.

The original-handler test_adreno_a650_raster.py runs native VS/FS and compares
the entire guarded render target, not just a ring pointer. Its read-only SMMU
case must preserve every target byte, report the real DMA fault, and keep
the draw incomplete.

Example commands, run inside the development container:

    PYTHONPATH=/work/qemu-native-adreno-cf805-001/tb371fc/tests \
      python3 tb371fc/tests/test_adreno_a650_raster.py \
      --qemu /path/to/qemu-system-aarch64 --sqe /path/to/a650_sqe.fw \
      --fixture tb371fc/tests/fixtures/adreno-a650-triangle.json \
      --out /path/to/new-result-directory --draws 2

    PYTHONPATH=/work/qemu-native-adreno-cf805-001/tb371fc/tests \
      python3 tb371fc/tests/test_adreno_a650_raster.py \
      --qemu /path/to/qemu-system-aarch64 --sqe /path/to/a650_sqe.fw \
      --fixture tb371fc/tests/fixtures/adreno-a650-triangle.json \
      --out /path/to/new-label-result-directory --draws 2 --label-tracking \
      --mode readwrite

## Recorded results (2026-11-30)

The frozen implementation and its tests ran in the doesvm CT102 development
container, with one QEMU VM per test and a human-observable tmux job.

| Check | SQE instructions | Completed draws | Completed fragments | IR3 instructions | Written color bytes | Rollover events |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Two original draws, default bootstrap | 223 | 2 | 8 | 52 | 32 | 0 |
| Same original handler, read-only target | 86 | 0 | 0 | 11 | 0 | 0 |
| Two original draws, explicit 0x16b=1 diagnostic initialization | 268 | 2 | 8 | 52 | 32 | 1 |

Both successful draw cases compare the entire target, including padding, to
the expected native shader output. Its SHA256 is
59db6a7e8632fde221a5690ab71ac1abbe003a64d469982884ae54739784b508.
Both return to WAITIN, with ring/shadow pointers 8, no CP or RBBM interrupt,
zero busy state, and no staged descriptor. The LABEL case records zero cache
events.

The read-only case records one DMA fault and one raster fault, preserves the
entire target, keeps the three-word published descriptor, and remains busy.
Its eleven real shader instructions before the failed store are retained in
the diagnostic counter; no fragment or draw completion is invented.

The existing native SQE regression and new tagged-register standalone test
pass. All eight device-level front-end cases pass. Original secure bootstrap
continues to stop at SETSECURE mode 2, PC 0x3c; this increment does not bypass
that remaining boundary.

## Primary sources

- Mesa 25.1.9 A6xx register definitions, PC_DRAW_INITIATOR and adjacent counts:
  https://github.com/chaotic-cx/mesa-mirror/blob/mesa-25.1.9/src/freedreno/registers/adreno/a6xx.xml
- Mesa 25.1.9 event and CP_REG_WRITE definitions:
  https://github.com/chaotic-cx/mesa-mirror/blob/mesa-25.1.9/src/freedreno/registers/adreno/adreno_pm4.xml
- Mesa 25.1.9 context-rollover workaround, tu_cmd_buffer.cc:
  https://github.com/chaotic-cx/mesa-mirror/blob/mesa-25.1.9/src/freedreno/vulkan/tu_cmd_buffer.cc
- Mesa QRisc register-write documentation (inspected blob
  c22e6ba1b30a3bc47810cbca3906ac67c114351f):
  https://github.com/chaotic-cx/mesa-mirror/blob/main/src/freedreno/qrisc/README.rst
- Mesa QRisc emulator (inspected blob
  6765a0d502cf52d05524e99bd469d205f44202b7):
  https://github.com/chaotic-cx/mesa-mirror/blob/main/src/freedreno/qrisc/emu-regs.c
- Mesa architecture, a6xx pipelining and register contexts:
  https://docs.mesa3d.org/drivers/freedreno.html

No proprietary firmware is included in the patch. The small standalone AFUC
test programs are authored instruction sequences.
