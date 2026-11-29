# Coherent QEMU build 02: executed device and userspace evidence

This frozen development build passed **527 actual device checks** and booted the Linux development image from UFS to its real root filesystem. The captured vendor Android kernel enumerated all six original UFS LUNs, then stopped at a later UFS Hibern8-exit failure. These are separate outcomes.

## Exact build

The binary SHA-256 is `7b423554aaaaf0cd0503b067edbfd48be3bf32f87af42598fb85c7f7e658987c` and its size is 69,110,192 bytes. [The build receipt](build-result.json) records a standard configure/Ninja build based on `464bd35a046e77af57403561d9e9eaf2cddd8e90`, including all compiler source hashes. No legacy ARMCPU-layout objects were imported. The tested compiler sources were preserved in snapshot commit `d6a17e19c900e52a364f68e7f59fb6096bc867bc` before the later upstream GIC/GENI/VMState merge. This evidence does not qualify those newer changes.

## Actual device checks

[The main receipt](device-suites.json) records 426 checks in 13 suites. [The SDCC2 receipt](sdcc2-result.json) adds 101 checks, including absent-card PIO/SDMA/ADMA behavior, three command access widths, real file migration, and malformed-state rejection. Tested source and binary identities stayed unchanged; all owned children were reaped.

| Suite | Checks | Result |
|---|---:|---|
| gcc | 19 | passed |
| gccmig | 5 | passed |
| qref | 47 | passed |
| ufs | 65 | passed |
| ufsref | 14 | passed |
| ice | 26 | passed |
| usb | 45 | passed |
| eud | 83 | passed |
| se4 | 11 | passed |
| pcie | 81 | passed |
| pcieempty | 7 | passed |
| pciebad | 6 | passed |
| pcieprofile | 17 | passed |
| SDCC2 | 101 | passed |

The [first SDCC2 fixture failure](sdcc2-first-fixture-failure.json) is preserved. A Python loop replaced a migration path variable with an integer. After correcting the fixture, the entire suite was rerun; the model and binary were unchanged.

## Real root userspace

[Linux12's exact receipt](linux12-userspace-result.json) records responses at guest uptimes 173.79, 206.27 and 238.64 seconds: **64.85 guest seconds** of observed continued execution. Each response checked the UFS-backed `/dev/sda` EXT4 read/write root, systemd PID 1 in `init_t`, SELinux enforcement, module signature enforcement, and seven active service/target units. The probe checked 177 runtime files, including 80 module files. No failed units were reported. The launcher and QEMU exited normally, inputs stayed unchanged, and cleanup used no terminate or kill.

This exact binary used the public `psci-cpuidle-reference` option with a paused-machine QOM readback. Neither `cpuidle.off` nor `clk_ignore_unused` was used. The development profile uses a derived debug-UART DT and a Fedora root with a read-only acceptance service. A reached `graphical.target` does not qualify graphical output or physical tablet operation.

The Linux probe, unit, root derivation and collector are maintained in [TB371FC-6.12 PR37](https://github.com/cyjin-yl/TB371FC-6.12/pull/37), commit `b3fa62140685e1b04cf2b0084da685668a35b24e`. This repository retains exact result identities without maintaining a second script copy.

## Captured vendor kernel and six original LUNs

[Captured-boot progress](captured-boot-progress.json) records all six Direct-Access LUN enumerations and the next failure. The earlier SDCC2 access at `0x0880420c` no longer aborted. At guest 9.841380 seconds the UFS driver found the controller not ready for Hibern8-exit command `0x18`; its subsequent error dump hit an unmapped PHY diagnostic read and aborted. The first failure remains the required repair boundary.

The kernel, captured ramdisk, full captured DT and boot arguments stayed unchanged. Original raw LUNs remained read-only behind fresh QCOW2 overlays. Completed producer hashes were reused with file-identity checks; the 128 GB base was not redundantly rescanned. The captured ramdisk already contained Magisk before this work. This run does not qualify pristine factory Android userspace, AVB, Boot ROM, XBL or ABL execution.

## Migration scope

Current-version normal migrations and precise malformed-state rejection passed. Old full07 whole-machine streams are not qualified: their camera GDSC mapping was `0x18` bytes versus the current `0x30` bytes after adding CFG_GDSCR words, and the equality guard correctly rejects that layout.

PCIe missing-profile tests remove one checked 52-byte section from a current-version real stream. SDCC2 default-off streams naturally lack its optional sections. Each has a valid off-to-off load and exact mandatory-GCC rejection for an enabled destination. This proves the missing-profile boundary without claiming old whole-machine ABI compatibility.
