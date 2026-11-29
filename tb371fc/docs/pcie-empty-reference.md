# SM8250 PCIe empty-port reference

The machine option pcie-empty-reference=on exposes a bounded control-path
reference for the two enabled PCIe ports in the unchanged captured TB371FC DT.
It defaults to off. Port 2 remains absent. This model has no endpoint,
configuration bus, outbound iATU mapping, DMA engine, MSI producer or trained
link. Its purpose is to let the original vendor driver complete controller
initialization and handle the absence of a link through its normal error path.

## Provenance

The register consumer is drivers/pci/controller/pci-msm.c from
tem423/android_kernel_lenovo_tb371fc, commit
9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1. Its Git blob is
89656663fa328c577134c5fa1d78afa58fa87346, and its SHA-256 is
b6645520f1884fc76968e23aa3418d798b6c777e76c9bd091ada1dee6a26cc6a.

The original Android DT SHA-256 is
5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207.
The accompanying pcie-captured-inputs.json records the exact aperture,
clock/reset and PHY-programming properties. The PHY arrays are derived from
those captured properties, not from an invented register dump.

| Port | PARF | PHY | DBI subset | ELBI |
| --- | --- | --- | --- | --- |
| 0 | 0x01c00000 / 0x3000 | 0x01c06000 / 0x1000 | 0x60000000 / 0xf1d | 0x60000f20 / 0xa8 |
| 1 | 0x01c08000 / 0x3000 | 0x01c0e000 / 0x2000 | 0x40000000 / 0xf1d | 0x40000f20 / 0xa8 |

Only declared aligned 32-bit register accesses are accepted. Holes, unsupported
widths, unknown control bits and status writes return MEMTX_ERROR. The DBI ID is
the existing QEMU virtual DesignWare identity abcd:16c3, not a measured Qualcomm
device identity. The vendor driver's offset-zero RMW leaves it unchanged.

## Behavior

Every one of the captured 99-word and 136-word PHY programs must have been
written and must match the corresponding profile. START alone, missing words,
wrong values and initially zero-filled storage do not qualify a PHY.

Qualification also requires actual XO, GCC AUX and GCC PHY-refgen clock inputs,
powered GDSC and deasserted controller/PHY resets. The 1000 virtual-nanosecond
qualification interval is a digital ordering delay. It is not an analog lock
time. The output uses the XO period as an explicit availability carrier into
the real GCC PIPE gate; it is not a physical PIPE frequency. The PHY status
clears only when that gated PIPE output actually reaches the model input.

PIPE gating changes the reported readiness without erasing internal calibration.
AUX/refgen loss withdraws qualification. PHY reset clears programming. Controller
reset clears PARF/DBI/ELBI configuration while its separately reset PHY may retain
its program. Power collapse and machine reset clear programming. Configuration
AHB, power and controller reset govern MMIO accessibility.

LTSSM control is retained, but ELBI always reports Detect.Quiet with LINK_UP clear.
No negotiated link status, interrupt, payload or flush completion is invented.
The pinned vendor driver therefore times out its finite link polling loop and
executes its actual failed-link cleanup.

## Migration

VMState binds the port index, configuration words, per-word programming flags,
clock inputs, reset/power inputs, ready state and qualification deadline. A ready
port remains ready and a pending qualification timer completes after load.

The invariant hardening rejects states that cannot result from the register and
reset/power rules: calibration retained across power-off or PHY reset, nonzero
unwritten words, controller configuration retained while powered off or held in
reset, and eligible programming with neither ready state nor a pending deadline.

## Actual validation

test_pcie_empty_reference.py drives actual compiled QEMU MMIO, GCC clock and GPIO
paths. Its seven groups cover default-off/enabled address maps; the complete
captured vendor controller/PHY/link sequence; absent or wrong calibration;
separate clock responsibilities; 30 rejected operations and AHB gating; real
reset and power loss; and process-to-process migration of 235 PHY words with
one ready port and another qualification timer pending.

The test transport deliberately does not intercept GCC reset outputs: QEMU's
QTest output interception replaces the existing consumer. Retaining the original
wiring is necessary to test actual board resets.

test_pcie_migration_invariants.py first saves a real QEMU migration stream and
requires the untouched stream to reload. It then makes five minimal mutations
inside the bound version-1 PCIe0 VMState section. The old v2 implementation
accepts those impossible states, including requalification after restoring power
without reprogramming. The hardened model must reject every mutated stream with
a PCIe load error. This is an actual before/after migration check, not a mock.

Development evidence distinguishes the frozen binaries:
- full06 SHA-256 5b5374d57a1950dac59ca24008f84e20659fdec582d9bb2d54fad0d98e2f70b1:
  seven functional groups passed; the five malformed-state acceptances were
  reproduced before invariant hardening.
- The original-kernel six-LUN run on full06 completed PCIe0 PHY initialization
  and followed the expected finite empty-link failure path without the former
  PARF access abort. It also progressed UFS to SLOWAUTO. That run next stopped
  at an unrelated USB-secondary PHY access; it was not a userspace pass.
- A later invariant-hardened binary must carry its own normal/malformed migration
  report. The old full06 results do not certify the later binary.

QTest executes no guest CPU instructions. Original-kernel execution, Linux
root-filesystem startup and physical tablet behavior remain separate claims.
