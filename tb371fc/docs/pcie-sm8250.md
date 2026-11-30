# SM8250 RC0 digital initialization without an endpoint

The `tb371fc,pcie-reference=on` profile supplies the controller interfaces used
by the fixed Lenovo PCIe initialization path. It is disabled by default. There
is no attached PCIe endpoint, packet transport, DMA, Wi-Fi firmware or physical
PHY calibration. A correctly configured controller therefore reaches the
driver's ordinary link-initialization failure and cleanup path; XMLH link-up,
DLL link-active and endpoint interrupts remain clear.

## Source contract and observed fault

The primary contract is
[pci-msm.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/pci/controller/pci-msm.c)
(Git blob `89656663fa328c577134c5fa1d78afa58fa87346`) and
[kona-pcie.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona-pcie.dtsi)
(Git blob `230f2b50a990525d654ea328927c4e32c8cac2df`). The RC0 node contains 99
distinct PHY register writes. The accompanying `tb371fc/data/pcie-sm8250-phy.json`
preserves their public source order, values and delays. Read-only comparison
against the delivered DT found the same RC0 resources and all 99 triples.

The preceding original-input boot, using binary SHA256
`47e43bb92b40d11f55cf55c4d40bbc6f633cc55c00029241b6b20245c6e1be88`,
aborted at guest time 8.538662 in `msm_pcie_enable+0xc3c`, called through
`msm_pcie_enumerate` and `cnss_pci_init`. The unmapped write was
`0x01c01000 = 4`, the RC `PARF_DEVICE_TYPE` write. This observation identifies
a missing controller interface; it does not establish that Wi-Fi firmware ran
or that a PCIe endpoint was detected.

The existing QEMU DesignWare host was examined before creating this device.
Its root config reads force a link-up debug bit, force the speed-change bit and
return `0xdeadbeef` for port-link control. Its parent also instantiates that
fixed root type. Reusing those behaviors would contradict an absent endpoint.
This model follows the common register layout and PCI read-only/configuration
semantics without introducing a second bus or those forced-success reads.

## Mapped resources and access rules

| Region | Physical base | Mapped bytes | Contract |
|---|---:|---:|---|
| PARF | `0x01c00000` | `0x3000` | Explicit control/status whitelist |
| PHY | `0x01c06000` | `0x1000` | 99 byte-wide fields, accessed as aligned words; PCS status |
| DBI | `0x60000000` | `0xf20` | Named root configuration and initialization registers |
| ELBI | `0x60000f20` | `0xa8` | SYS_CTRL reset zero and derived SYS_STTS |
| iATU | `0x60001000` | `0x1000` | Eight bounded CFG0/CFG1 register windows |
| Configuration | `0x60100000` | `0x100000` | Absent functions read all ones; writes cannot create a device |

The source DT declares DBI size `0xf1d`. The mapping rounds its final word to
`0xf20` to allow aligned 32-bit accesses; this does not make every offset a
defined register. Undefined PARF/PHY/DBI/ELBI/iATU words, reserved control bits,
read-only device status writes, invalid access widths and gated accesses return
`MEMTX_ERROR` and produce a diagnostic. PARF/PHY/ELBI/iATU use 32-bit aligned
transactions. PCI configuration uses aligned 8-, 16- or 32-bit transactions.

The reference root identity is `17cb:0108`, an ID supported by the pinned
`pci-msm-rc` driver, not a register dump from a tablet. Standard read-only PCI
configuration fields ignore writes. This matters because the fixed driver's
`msm_pcie_write_mask(dev->dm_core, PCIE_GEN3_EQ_CONTROL, 0x20)` passes its second
argument as a **clear mask**: the actual write is to DBI offset zero, not EQ
offset `0x8a8`. The device preserves VID/DID for that call. Gen3 preset writes
require the explicit DBI RO-write-enable bit.

The iATU registers preserve staging separately from activation. An active
window must be CFG0 or CFG1, lie wholly in the configuration aperture and have
page-aligned base/target and inclusive page-end limit. Active windows must be
disabled before reprogramming. There are no MEM/IO translations, system-memory
aliases or DMA. Full-width scalar registers remain full-width where the pinned
driver provides no bit-width contract; they do not grant unimplemented side
effects or make unknown registers accessible.

## Power, clocks, resets and link behavior

The device at `/machine/pcie0` consumes `power`, `core-reset`, `phy-reset` and
`perst-n` GPIOs. The board connects the PCIe0 GDSC, core/PHY BCRs and TLMM GPIO79.
IRQ0 is connected to GIC SPI140. The eight `gate` inputs and corresponding Clock
inputs use the following order:

| Index | Clock input | GCC branch | Enable source |
|---:|---|---|---|
| 0 | `cfg-clk` | `gcc_pcie_0_cfg_ahb_clk` | `0x52008`, bit 2 |
| 1 | `aux-clk` | `gcc_pcie_0_aux_clk` | `0x52008`, bit 3 |
| 2 | `mstr-clk` | `gcc_pcie_0_mstr_axi_clk` | `0x52008`, bit 1 |
| 3 | `slv-clk` | `gcc_pcie_0_slv_axi_clk` | `0x52008`, bit 0 |
| 4 | `slv-q2a-clk` | `gcc_pcie_0_slv_q2a_axi_clk` | `0x52008`, bit 5 |
| 5 | `ref-clk` | `gcc_pcie_wifi_clkref_en` | `0x8c004`, bit 0 |
| 6 | `refgen-clk` | `gcc_pcie0_phy_refgen_clk` | `0x6f02c`, bit 0 |
| 7 | `pipe-clk` | `gcc_pcie_0_pipe_clk` | `0x52008`, bit 4 |

These are GCC-relative register offsets. Voted clocks are enabled through the
vote register; their CBCRs are status/HWCG/flags interfaces. The gate wiring
preserves the distinction between an open local gate with an unmodeled parent
rate and a known connected clock that is stopped. CFG/master/slave gates can
be qualified without inventing frequencies. AUX, REF and REFGEN have modeled
sources and must also have nonzero input rates. The reference gate is connected
to the board XO carrier; this is a digital reference configuration.

PHY initialization requires power, released core/PHY reset, open CFG/AUX/REF/
REFGEN gates, live known source clocks, PARF PHY release, all 99 configuration
writes, POWER=3, SW_RESET=0 and START=3. A zero-valued field still has to be
written. Configuration values are stored; their analog tuning is not validated.
A 1 ms virtual event then makes the digital PHY parent clock available. This
bounded reference delay fits the driver's stabilization/poll sequence and is
not a measured lock time. An unrepresentable full delay near the signed virtual
clock limit fails closed instead of overflowing or reporting immediate ready.

The generated `phy-pipe-clk` is 125 MHz. This rate comes from
[Linux v6.12 QMP PCIe](https://github.com/torvalds/linux/blob/v6.12/drivers/phy/qualcomm/phy-qcom-qmp-pcie.c),
Git blob `36aaac34e6c6c3869e737fcd8915652092b7d077`: the SM8250 Gen3x1
configuration uses the default 125 MHz PIPE interface. Generation does not
depend on the downstream PIPE gate, avoiding a clock feedback dependency.
PCS readiness additionally requires the gated PIPE input to be running.

With PCS ready, PERST released, the data gates open and LTSSM enabled, the
controller reports Detect. It never reports L0, XMLH up or DLL active because
there is no receiver. No link or MSI interrupt is invented. The fixed driver
can poll for its ordinary timeout, assert PERST, write PHY power-down zero,
immediately read that zero back, disable PIPE and ordinary clocks, and collapse
the GDSC. Power-down does not itself remove the configuration readback path;
closing the CFG gate or removing GDSC power does. Clock loss cancels readiness
and a pending event. Synchronous clock feedback is re-evaluated through a
bounded loop: a same-deadline GDSC collapse cannot leave the just-published
PIPE output running. Power loss clears both core and PHY state. Core reset
clears core/iATU state; PHY reset clears PHY configuration and its event.

## Migration and verification

Device VMState v1 saves the immutable reference profile, explicit configuration
registers, each PHY programmed flag, the gate/input state, pending absolute
deadline and input clocks. The output clock and status are derived after load.
Validation rejects reserved fields, impossible active iATU windows, invalid
deadline/ready combinations and stale configuration while power is absent or
the relevant reset is asserted. Board VMState `tb371fc/pcie-reference-config` is always
present, so both enabled-to-disabled and disabled-to-enabled transfers reject
a profile mismatch. This cannot be replaced by a device-only optional section.

Run the concentrated suite with:

```sh
python3 tb371fc/tests/test_pcie_sm8250.py --qemu /path/to/qemu-system-aarch64 --out /path/to/new-results
```

It uses synthetic, paused QTest machines, actual GCC votes/RCGs and TLMM MMIO,
the public 99-write sequence with immediate readbacks, before/after deadline
checks, 105 ms of no-endpoint polls, all clock-gate classes, the ordered failure
cleanup, real pending/ready migrations and negative incoming-state fixtures.
Unknown accesses are checked through explicit rejection diagnostics and
preserved state because QTest does not directly return `MemTxResult`.
The test preserves binary, source, baseline and helper hashes and the actual
check results in `result.json`. Source preparation alone is not a runtime pass.

The reference does not implement the driver's whole-bank diagnostic PHY dump,
RC1/RC2, analog status/calibration monitors, an external PCIe fabric, endpoint
enumeration, Wi-Fi firmware or Android userspace. A new original-input boot is
needed to establish the next native frontier after the controlled suite passes.

## Combined-tree profile selection

The independently prepared combined tree retains this RC0 model and the
existing two-port `pcie-empty-reference` model. Both options default to off;
enabling both is rejected before either model is instantiated. Their register
and PHY contracts remain distinct. The always-present board migration profile
is 0 for off, 1 for this RC0 model and 2 for the two-port empty model. New streams
bind both selection directions. The existing, always-present GCC section
also binds this selection through an optional nonzero-profile subsection.
Its pre-load defaults a missing subsection to zero. Thus older both-off streams
can load into both-off targets, while a missing legacy selection cannot silently
enable either model. Old active empty-port streams lacking that binding are not
certified as compatible. A real full07 both-off stream was rejected by the
canonical camera GDSC mapped-byte profile before reaching the selection guard;
this is an independent whole-machine ABI boundary, not a PCIe test success.
The profile-selection gate instead removes exactly the zero-valued board
section from a current, otherwise unchanged off stream. That stream must load
into both-off and fail both enabled selections with the specific GCC diagnostic.
Ordinary current cross-profile streams must fail at the board guard. Optional
legacy-binary testing remains a separate whole-machine compatibility check.
See `evidence/2026-11-29/migration-compatibility/` for the original failure. No
old whole-machine migration qualification is inferred from fault injection.

The standalone acceptance above belongs to its stated frozen owner binary.
The combined tree requires a new compile and new runtime reports; the older
binary's report is not inherited by this integration.

### Executed acceptance

The frozen binary SHA256 3bb399285414ade2445a85e44445bf255ab05d2291c1f94ed52fadec5cf3100a passed **81/81 checks** in 7.220 seconds. Binary, model/header/table and test hashes remained unchanged. Pending and ready migrations completed at both ends; the original pending deadline, same-deadline power-loss feedback, signed clock limit, both profile mismatches and invalid incoming state all passed. [Public runtime evidence](../evidence/pcie-reference-runtime.json) preserves all checks, 99 PHY write/read pairs and hashes. This controlled suite does not itself execute Android.
