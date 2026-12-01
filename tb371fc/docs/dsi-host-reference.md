# SM8250 DSI host command reference

The `tb371fc,dsi-host-reference=on` machine profile instantiates two independent
6G host engines at `0x0ae94000` and `0x0ae96000`. Each host owns 53 named,
four-byte register leaves within its `0x400` aperture. Undefined holes remain
unmapped. The default profile owns none of these new leaves and registers no
new host migration state.

This implementation performs command DMA through the board-supplied SMMU
address space, validates the MSM packet representation, clocks a finite
transmission, and raises a masked, guest-acknowledged interrupt. It supplies no
panel, response packet, DPU video input, DSC decoder, or display surface.
Successful command transmission does not establish a working panel or OS UI.

## Fixed sources and version selection

The mainline contract is pinned to `gregkh/linux@v6.12.114`:

| Source | Git blob | Relevant contract |
| --- | --- | --- |
| [dsi_host.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_host.c) | `cd605c75cef8e35d103ee24e5e2716e037458a94` | Version probe, reset order, DMA packet construction, IRQ acknowledgement, readback |
| [dsi_cfg.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_cfg.c) | `8bf3266d13831eec3c6c6d6e543f5692ef9a38ff` | Exact major/hardware-version dispatch and four-byte register displacement |
| [dsi_cfg.h](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_cfg.h) | `2c9ed626f790969466ae6cbd4bd624ca839a1aad` | Declared 6G version constants |
| [dsi.xml](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/registers/display/dsi.xml) | `c7a7b633d747bc281bc27845c9df858f33c8bd2a` | Register offsets, busy bits, interrupt status/enable pairs and lane fields |
| [mipi_display.h](https://github.com/gregkh/linux/blob/v6.12.114/include/video/mipi_display.h) | `b6d8b874233f8ec2c567a287808a7f60b11903f8` | Command packet data types |

The error mask routing additionally follows
[dsi_ctrl_hw_cmn.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/techpack/display/msm/dsi/dsi_ctrl_hw_cmn.c)
at vendor commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`, blob
`e3e715c2f41c46fb0bfdeef0bfd009be49fb7648`. Its explicit routing distinguishes
DMA FIFO underflow, BTA/LP/HS timeouts, clock loss and interleave contention.

The reference exposes an initially zero scratch word at physical `+0x1f0`,
layout version `0x03000000` at `+0x1f4`, and configurable-reference hardware
version `0x20040000` at `+0`. Ordinary registers begin at `+4`. The bounded
implementation currently accepts only that explicit hardware-version choice.
These values select a driver-supported 6G v2.4.0 configuration. They are not a
measurement of the tablet's host minor revision. A DT compatible alone does
not supply that missing physical register observation.

The retained native02 failure at `0x0ae961f0` established the missing DSI1
probe address. It did not establish a successful DSI host, a PHY lock, a panel
response or userspace completion. Those claims require their own run receipts.

## Board interfaces and suppliers

Each `qcom-sm8250-dsi-host` has immutable `bank`, `enabled-reference`,
`reference-hw-version` and `legacy-sw-reset-reference` properties, plus an
explicit `dma` MemoryRegion link.
The board names the objects `/machine/dsi-host0` and `/machine/dsi-host1`.

| Input/output | Board connection |
| --- | --- |
| `iface` clock | DISPCC MDSS AHB |
| `bus` clock | GCC display HF AXI, controlled by its real `+0xb034` branch |
| `byte`, `byte-intf`, `pixel`, `esc` clocks | Corresponding per-host DISPCC branches |
| `power-known`, `power-on` GPIO inputs | Existing MDSS GDSC feedback |
| `phy-ready` GPIO input | Corresponding PHY's actual reference lifecycle |
| `phy-reset` GPIO output | Corresponding PHY reset input |
| SysBus IRQ 0 | MDSS interrupt child 4 or 5, then the existing SPI83 aggregator |

The opt-in board profile connects the existing, configurable bootstrap fabric
to the otherwise unknown GCC display AXI parent. Its default 100 MHz is an
explicit virtual platform input, not an observed silicon fabric rate. The GCC
gate must still be enabled. The default-off machine keeps the old unknown
parent. Both DMA links use the board's explicit reference SID `0x820`; no
independent physical DSI SID capture is claimed.

Register access requires known power and an active interface clock. A command
additionally requires the real bus/byte/interface/escape carriers, PHY
readiness, a contiguous enabled lane set, controller and command enables, and
the internal clock gates. The pixel carrier belongs to the separate video
path and does not time this command serializer.

Same-value supplier updates preserve a pending deadline. Lost suppliers,
changed command carrier rates, mid-command lane changes, or withdrawal of
controller clock/command enable cancel the operation without `DMA_DONE`.
PHY reset is a real output and cancels command work. Software reset clears
engine/FIFO/error/readback state while retaining the timing configuration that
Linux programs before invoking it.

The public vendor `dsi_ctrl_hw_cmn_phy_sw_reset()` writes `BIT(24) | BIT(0)`.
Both bits are retained for readback, while only bit 0 asserts the reset output
or cancels a transfer. Bit 24 alone is not interpreted as a second reset or an
acknowledgement. The host output is connected to the canonical PLL
`host-reset` input; `bankN-host-reset-asserted` and `bankN-phy-reset` observe
the same input level. Legacy PLL retention and the opt-in mainline PHY
lifecycle remain separate reset profiles.

## Command and interrupt semantics

The four-byte MSM descriptor carries two parameter/word-count bytes, a
channel/data-type byte, and last/long/BTA flags. Long payloads follow that
header; the memory representation is padded to four bytes. The engine checks
alignment, a nonempty bounded DMA length, 32-bit address wrap, packet type,
word count, final-packet placement and BTA placement before sending anything.
The maximum reference transaction is 65,540 memory bytes. Pixel-stream packet
types belong to the unimplemented video/MDP producer and are rejected here.

The adapter performs actual `address_space_read` calls through its configured
SMMU link. A DMA fault discards the staged transaction, records underflow, and
never produces successful completion. The `successful-dma-bytes` counter
counts only wholly successful reads, each at most 1,024 bytes. If the QEMU
memory API returns an error after partially reading one such chunk, that
chunk's prefix is not included; this is not a physical bus-byte counter.

Validated packet bytes are captured before transmission, so later descriptor
or guest-memory changes cannot alter an active operation. Completion is
scheduled from wire-byte count and current carriers: LP uses the documented
half-escape-clock bit rate; HS uses byte-clock cycles distributed over active
lanes. These are finite digital reference timings, not claims about analog
turnaround or signal quality. Observation fields retain the last logical
header and a reflected CRC16 of its long payload; they do not represent a
peripheral acknowledgement.

Write-only traffic completes at the host serializer without requiring an ACK.
For a BTA/read request there is no attached response producer. After the
transmission, the reference waits for the programmed BTA count in escape
cycles; zero selects an explicit 1,024-cycle reference timeout policy. It then
sets BTA timeout and the corresponding unmasked error. It never fabricates
ACK, `BTA_DONE`, readback data or `DMA_DONE` for that request.

`INTR_CTRL` implements mixed status W1C and independent enable bits. Sticky
error sources reassert the error summary until acknowledged or masked. Full
status-word writebacks used by Linux are legal: derived busy, FIFO-empty and
clock-active bits are ignored on writes. The mainline error-mask literal
`0x13ff3fe0`, including bit 10, is retained without inventing a producer for
that otherwise unused mask bit.

Video and compression configuration words can be retained, but absent a
video producer they create no busy stream, timing boundary, frame, `VIDEO_DONE`
or `CMD_MDP_DONE`. The original panel's DSC configuration is not removed.

## Migration boundary

Enabled command and PHY lifecycle migration is deliberately unsupported.
Each enabled host independently registers an unmigratable VMState guard and
an outgoing blocker; both are unregistered during device teardown. The global
incoming check sees these guards before reading a legacy stream, including a
stream containing no host section. The disabled profile registers no guard.

The integration also moves the existing blocked-state check to the beginning
of disk snapshot loading, before disk rollback and machine reset. That narrow
ordering change receives source and build review in this round. **This round
does not run `loadvm` or disk A/B snapshot experiments and does not claim a
runtime proof of side-effect-free disk-snapshot rejection.**

## Focused validation

The standalone core fixture compiles with strict warnings and UBSan. Its
26 cases retain the original 19 checks covering exact deadline boundaries,
packet snapshots, malformed lengths,
DMA faults, real Linux register values, IRQ masks/W1C, supplier loss,
mid-command control changes, reset, independent banks and absence of video.
Seven additional checks adapt the useful PR97 protocol vectors: multi-packet
VC/padding, full-chain rejection including empty DCS long writes, the 64 KiB
and 65,540-byte boundaries, ACK error clearing, unsupported command modes,
unused short-header bytes and the vendor reset control word. A DCS long write
must contain a command byte, consistent with the zero-length rejection in
[`mipi_dsi_dcs_write_buffer()`](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/drm_mipi_dsi.c).

The integrated `test_dsi_host.py` entry reads `DSI_HOST_SANITIZERS`. The only
accepted values are `undefined` (the default) and `address,undefined` (CI).
It compiles this same canonical production core and records the actual
compiler command; it never sets or overrides `ASAN_OPTIONS`. There is no
second host implementation. The mapping and intentional policy differences from PR97's fifteen original
cases are documented in `dsi-host-test-integration.md`; those original cases
are not reported as having executed unchanged. The sanitizer entry does not
disable LeakSanitizer in CI. None of these core checks substitutes for the
compiled QEMU tests.

The integrated entry point is:

```sh
DSI_HOST_SANITIZERS=address,undefined python3 tb371fc/tests/test_dsi_host.py \
  --qemu /path/to/frozen/qemu-system-aarch64 \
  --out /path/to/new-owned-results \
  --cc aarch64-linux-gnu-gcc --host-cc cc \
  --legacy-qemu /path/to/genuine-pre-host-qemu
```

The 27 QEMU cases program actual PHY/GCC/DISPCC/SMMU registers, check mapped
and unmapped command IOVAs, and follow the IRQ to MDSS and GIC. Additional PHY
cases cover independent readiness, real mainline PLL subset lock, reset and
reconfiguration, a missing required PLL write, an invalid otherwise omitted
PLL byte, and revision-20 CTRL4 requirements. Diskless default migration and
enabled-profile rejection are exercised; the genuine older executable is an
optional additional comparison.

One AArch64 TCG guest authors the command bytes and all host programming,
waits for completion, observes MDSS/GIC pending state and acknowledges the
host IRQ. QTest supplies external fixtures and page tables, never the packet,
host command writes, readiness or interrupts for that proof. Every QEMU
process created by this 27-case entry has explicit cleanup receipts. Test intent and successful
execution remain separate: only a completed result with pinned source and
binary identities qualifies the QEMU runtime cases.

The completed [B14 integration qualification](../evidence/dsi-integration-9811-20261130/README.md)
binds these 26 core and 27 QEMU results to production commit
`14c60678194de01cafa6a30575656f935bc8bea7`, including the real B10 comparison.
It also records the retained legacy reset/PLL suites and the SPSS GLINK
regression separately, with their actual cleanup semantics.

The [B15 qualification](../evidence/dsi-qualification15-9811-20261130/README.md)
repeats those checks on the combined KTZ8866 production tree and adds the
[legacy software-reset compatibility policy](dsi-host-legacy-reset.md), a
behavioral negative control against frozen B14, and all 20 KTZ8866 checks.
The strict machine profile retains its BUS/local-clock reset conditions;
global-only host enablement keeps the earlier reset eligibility without
inventing a fabric carrier. Both enabled profiles keep their migration guards.
The matched [old-media native comparison](../evidence/dsi-native67-9811-20261130/README.md)
records two failed serial acceptances separately from component success.

The separate [native08 acceptance](../evidence/dsi-native08-9811-20261130/README.md)
reached Fedora multi-user and serial login using B15 and the new PR47 paired
media, with a complete 240-second observation and normal cleanup. That native
command line selects the legacy host/PLL profiles. Its packet/DMA counters
remain zero and the PHYs are not ready, so userspace acceptance does not
establish strict-profile PHY lock or a displayed frame. Changing the media
also prevents attributing the improvement solely to the reset-policy fix.

## B16 fixed-PS integration qualification

The [completed B16 component qualification](../evidence/dsi-qualification16-9811-20261130/README.md)
binds source `dc52cafc008eeba1d3e1389970a3f7b6e8529d02`, tree
`bc64f4d0e363bed62c74bc55d0261dfb2a9758a1`, to frozen executable SHA-256
`d402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd`.
It combines the accepted DSI/KTZ implementation with fixed PS merge
`efbd6e1a5b1064568b001e89df6e36ee6529bc4b`; no DIO candidate is included.

Clean-container attempt 16b passed all eight expected invocation verdicts:
the original seven B15 suites plus PS5169's original eleven-check fixture.
The host retained all 26 ASan/UBSan core checks, 27 QEMU checks and the genuine
B10 comparison. The genuine B14 negative-control result remains raw
`passed=false`; its exact RESET assertion is the required negative outcome.
The [earlier failed 16a attempt](../evidence/dsi-qualification16-9811-20261130/attempt16a/README.md)
is preserved without changing its result. The cleaner runtime addresses an
observed thread-resource failure without changing the binary, fixtures or
resource quotas; it is not a new model fix.

This is component qualification. PS5169 covers explicit digital handoff
registers and GENI byte transport, not a physical USB/DP/AUX link. Native OS
acceptance, strict module verification, native PHY lock and displayed frames
remain separately identified observations.
