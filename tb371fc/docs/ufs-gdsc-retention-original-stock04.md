> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# UFS retained power collapse and original stock04

The original Android kernel now passes the UFS runtime failure seen in stock03.
The single stock04 run still fails before Android userspace: its first fatal
access is the previously unmapped GENI SPI protocol register, followed by an
actual PID 1 panic. All six original LUNs remain backing-only behind fresh
QCOW2 overlays.

## Root cause and implementation

The captured UFS GDSC node declares register retention. The actual original
`gdsc_enable` asserts RETAIN_FF_ENABLE (bit 11), while collapse preserves that
bit. `ufshcd_ungate_work` restores the HBA supply and clocks, then requests
HIBERN8_EXIT without rebuilding HCE or its request queues. The old model stored
bit 11 in GCC but passed only the power level to UFS, which cold-reset the HCI
on the falling edge. A synthetic-disk reproduction on the stock03 binary
confirmed the resulting HCE/HCS/queue loss; clock gating alone did not lose it.

The tested fix sends the retention signal before the power signal. UFS retains
quiescent HCI/PHY state across retained collapse while isolating interrupts and
denying unavailable MMIO/DMA. Cold collapse, BCR, HCE=0 and removal of retention
while powered off preserve their reset semantics. Busy UIC or storage work
uses the existing cancellation/reset path. Restore recomputes interrupts and
PHY/ICE/AHIT timing. An optional migration subsection records and validates the
powered-off retained state; active or inconsistent checkpoints are rejected.

The exact tested source delta and independent fixture are preserved in
[`ufs-gdsc-retention-diagnostic.patch`](../patches/ufs-gdsc-retention-diagnostic.patch).
This is a diagnostic patch with five precisely hashed preimages, not a change
to this branch's default build. The UFS preimages come from the qualified
full05 overlay; GCC and board preimages come from the stock03/build04 snapshot.
Do not apply it over the canonical branch's separate retention/provider-state
implementation. That implementation and the remaining component integration
are maintained independently.

## Verification

All 119 affected checks passed on the unchanged build05 binary:

| Suite | Checks |
| --- | ---: |
| Retained power collapse, recovery, translated I/O and migration | 9 |
| UFS controller/PHY/storage behavior | 65 |
| UFS migration and negative checkpoint behavior | 21 |
| GCC register behavior | 19 |
| GCC migration | 5 |

The retention fixture uses three sequential small qtest processes and a new
synthetic disk. It tests actual HIBERN8 exit and nonidentity-SMMU reads/writes,
power-off isolation, explicit reset, cold collapse, retained-off migration and
a malformed checkpoint. It neither executes a guest CPU nor opens physical
LUN inputs. Before the successful run, an isolated test-context preparation
omitted the existing PHY-register JSON file. That failure executed zero model
checks and is retained; copying the unchanged data fixed the fixture setup.
No model or test source changed to obtain the pass.

## Original boot result

The next original run changes only the binary relative to stock03. Kernel,
ramdisk, complete DT, bootargs and machine options stay the same. The old
UFS Controller-not-ready/HIBERN8 failure is not observed before the new fatal
boundary. This is progress past the earlier boundary, not a claim that every
possible UFS power cycle or Android storage use has been tested.

The real MM8013 driver succeeds at 9.634760 seconds, SDHC2 registers at
9.767318 seconds, and SPSS selects its `nospss` path at 11.488038 seconds.
Primary USB port 0 also enters and exits low power without its previous abort.
At 11.705968 seconds, `get_se_proto+0x4` reads physical address `0x00880068`
from the unmapped GENI SPI engine during the Novatek touchscreen probe.
At 11.710268 seconds the kernel reports `Attempted to kill init!`.
The host observer then requests QMP quit; QEMU exits 0 and no child remains.
The guest panic is a real failure despite that normal host-driven exit.

[The machine-readable evidence](evidence/2026-11-29/ufs-retention-original-stock04.json)
binds source, test, binary and terminal-run hashes and records the exact next
SPI boundary. This was a direct original-kernel boot; OEM PBL/XBL/ABL did not
execute, Android first-stage init was not observed, and no factory-clean or
AVB-verification claim is made for the captured inputs.
