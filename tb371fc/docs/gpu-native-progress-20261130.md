# Native A650 execution and physical alignment — 2026-11-30

The original `CP_DRAW_INDX_OFFSET` handler now executes native vertex and
fragment shaders, writes the actual SMMU-backed render target, and returns
to WAITIN. All 26 preserved physical comparison cases pass through that
handler. The same 26 cases also pass through the authored AFUC diagnostic.
This supersedes the draw and color failures recorded on 2026-11-29.

The final integrated binary has SHA-256
`435ec988e62aab84144b4119a188dd678bd04156fc47ab859122370b56bd7ae9`.
It combines the register-stream, color-conversion and bounded GMU
configuration changes with every previous PR96 object override. Both
26-case paths were rerun on this final binary. The isolated incremental
build retained the baseline objects unchanged; it was not a clean full
QEMU rebuild. The preceding graphics-only integration was
`b3f3d9a65d2a7c0e939adc51676e4d8c3ff7ab933858e74c44cc188e4e554e16`.

See the [integrated result](../tests/results/gpu-native-progress-20261130.json),
[full original-handler comparison](../evidence/gpu-native-20261130/original26-summary.json),
and [authored-AFUC comparison](../evidence/gpu-native-20261130/authored26-summary.json).
The source base for this continuation is PR96 commit
`3142cebdd40c6b53e89eb9d26d572f73eeb764e1`.

## Original command execution

The old failure at SQE PC `0x267`, raw descriptor `0x00309e0b`, came from
treating control flags as part of a GPU register address. The implementation
now distinguishes ordinary consecutive access, fixed-port access, and the
tagged draw-parameter stream. It preserves the complete 18-bit register
address, rejects the unknown mode and reserved flags, and retains completed
prefixes when a later operation fails.

Mode 3 assembles `PC_DRAW_INITIATOR`, instance count and index count in a
separate bounded front-end descriptor. Control command `0x05c=0x30` publishes
that descriptor. `PC_DRAW_CMD` consumes it only when the event sequence and
publication state are valid. Actual shader and color-store completion is
separate from publication. A pending descriptor keeps the GPU busy; a fault
does not discard it or manufacture a completed draw.

The firmware's preemption save/restore pair provides an independent
constraint on the sequence accounting: each saved delta is reconstructed by
one published draw followed by skipped entries, including batches encoded
as `(N << 8) | 0x20`. Unknown preemption command `0x40`, reads of the
unestablished command register, and full preemption remain unsupported.

LABEL (`0x3f`) uses the complete START/HLSQ/PC/CONTEXT_DONE/END sequence and
counts a register-context rollover only after the matching END. It is
separate from a cache flush and generates no timestamp or fence. This
matches the purpose of Mesa's `FD_LABEL` instruction-length workaround and
the [documented register-context pipeline](https://docs.mesa3d.org/drivers/freedreno.html#pipelining-a6xx).
The supported synchronous pipeline preserves the preceding register state
across that rollover; concurrent cluster execution is not implemented.

The [register-stream report](a650-sqe-register-streams.md) records the exact
firmware dataflow, unsupported forms, negative tests and reproduction.

## Physical color conversion

The previous four mismatches were not repaired by changing expectations.
The original triangle fixture and all three physical manifests remain
byte-for-byte unchanged. The old binary still produces 22 passes and the
same four failures on that corpus; the new conversion produces 26 passes.

A separate ES 3.00 experiment explicitly uses highp fragment outputs and
simultaneously reads RGBA8, RGBA32F and RGBA32UI. All float and bit-pattern
exports equal the input bits. The captured driver fragment program contains
only full-width float moves and END. This resolves the earlier uncertainty
introduced by ES 1.00's built-in `gl_FragColor` precision.

The physical experiment samples all 255 RGBA8 transition neighborhoods at
five adjacent binary32 values, reproduces the five original color cases,
and checks finite clamping and endpoint values. The native conversion uses
the measured monotone mapping

```text
d = 0x010101 / 2^24 = 0x1.0101p-8
x <= 0: 0
x >= 1: 255
otherwise: floor(x / d + 0.5), evaluated in binary64
```

This describes observable output, not a claim that the silicon performs a
binary64 division. The same rule matches every measured transition. An
exact threshold analysis compares monotone candidate models over the full
nonnegative binary32 domain from 0 through 1; it does not claim exhaustive
hardware sampling. Non-finite input remains explicitly unsupported.

The [color report](adreno-a650-unorm8.md) contains the original probes,
readbacks, program binary, transition proof and old/new comparison. The C
regression executes 328 literal captured RGBA vectors (1312 channels,
including one packing value) through the actual fragment and memory-write
path under UBSan and warnings-as-errors.

## Integrated execution results

| Executed check | Result |
| --- | --- |
| Original CP_DRAW handler against preserved physical corpus | 26/26; zero failures or timeouts |
| Authored AFUC against the same physical corpus | 26/26; zero failures or timeouts |
| Two consecutive original draws | 2 draws, 8 fragments, 52 IR3 instructions, 32 color bytes |
| Explicit LABEL branch coverage | Same pixel work; 1 rollover and 0 cache events |
| Original-handler read-only target | Actual DMA fault, no completed draw, no color bytes, full target retained |
| Authored-AFUC read-only target | Actual DMA fault, no completed draw, full target retained |
| Original CP_EXEC_CS and native IR3 | Read/write and read-only checks pass |
| Captured UNORM8 evidence and threshold verification | Pass |
| Physical runner's integrity/orchestration checks | 8/8; separate from GPU execution evidence |
| GMU disabled LM configuration MMIO and reset | 8/8 |
| GMU configuration migration, including both legacy directions | 4/4 |
| GPU RSC MMIO, resources and migration | 13/13 |
| Default and explicit-conditional original GMU fault-frontier checks | Both reproduce the expected bus fault; neither completes startup |

The double-draw case consumes eight ring DWORDs and writes back the same
RPTR. The final target and padding match every expected byte. CP and RBBM
interrupts are zero and the device becomes idle only after the work returns
to WAITIN. The read-only case retains all three published descriptor words,
reports the actual DMA fault, and remains busy.

The default diagnostic bootstrap does not enable the firmware's LABEL
tracking condition. A separate branch-coverage run explicitly initializes
scratch control `0x16b=1`; its metadata records that initialization. The
original draw-handler instructions remain unchanged in both cases.

## GMU configuration and the next startup fault

The six words at `0x1f966..0x1f96b` now retain accepted disabled LM
configuration. Each word has a separate validity bit. Uninitialized reads
still fault; unsupported enable writes and a nonzero third word fault
before altering the previous value or validity. No sampling, interrupt or
completion is generated by storing configuration.

The main migration record keeps its existing version 2 fields and order.
An optional subsection carries established validity. Loading an old stream
clears any validity previously present in the receiving device. Actual
two-process migration checks cover the default new-to-old path, old-to-new
with a prewritten destination, sparse validity and all six valid words.

| Original GMU firmware run | Observed boundary | Previous ACKs | CORE_FW_START ACK |
| --- | --- | ---: | --- |
| Default initial state | Read `0x1f966` at PC `0x79ee` | 7 | None |
| Explicit 24-byte diagnostic initial state | Six original initialization stores, then read `0x1f8d0` at PC `0x6b7a` | 7 | None |

Both runs were repeated on the final integrated binary. The second run
reports architectural CFSR `0x8200` and BFAR `0x1807e340`. Its input values
are firmware branch sentinels, not measured silicon reset values. A
separate GMU-branch run with non-sentinel overrides also establishes that
the original firmware preserves five existing words and initializes only
the third word; that run identifies its own binary hash in the evidence.
The reconstructed command-db input retains its existing provenance and is
not described as a live RAM capture.

`0x1f8d0` is the SPTPRAC power/clock status register. The pinned vendor
debug clock mux distinguishes GX GMU and GX graphics clocks, so the existing
`gpu_cc_gx_gmu_clk` signal is not sufficient evidence for `GX_HM_CLK_OFF`.
The older SPTPRAC GDSC sequence also does not apply to A650 according to
the driver's platform check. Unknown power/clock fields remain errors.

See the [GMU configuration report](gmu-lm-config-20261130.md), its
[raw results and input provenance](../tests/results/gmu-lm-config-20261130/README.md),
and the [power/clock source investigation](../tests/results/gmu-lm-config-20261130/power-clock-frontier/README.md).

## Reproduce the comparison

Use a new output directory and the externally supplied captured SQE image:

```sh
python3 tb371fc/tests/test_adreno_a650_physical.py \
  --qemu /path/to/qemu-system-aarch64 \
  --sqe /path/to/a650_sqe.fw \
  --out /path/to/new-comparison
```

The default required firmware hash is
`b4c27420fd6a5c6b511b254cc0fad8cdd40eea38ceb3418f895a1084f4460487`.
A different image requires an explicit `--sqe-sha256`. The runner checks
the image before execution and verifies the child test's reported hash;
failed cases do not suppress later cases. Omitting `--sqe` runs the authored
AFUC path and records that distinction in the result.

## Remaining whole-system boundary

These are native GPU execution diagnostics. Their bootstrap installs the
original packet handler without authenticating ZAP or completing secure
firmware startup. Full captured SQE bootstrap still stops at SETSECURE
mode 2. Original GMU CORE_FW_START, power/clock startup, textures, depth,
blending, MSAA, UBWC and DPU/DSI scanout are not established by these tests.
No complete Android graphics startup, rendered Android frame or performance
acceleration result is claimed.
