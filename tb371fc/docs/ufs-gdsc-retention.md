# UFS idle Hibern8 register retention

The captured TB371FC vdd-hba supply uses the UFS GDSC at GCC `0x77004`.
Its device-tree node has `qcom,retain-regs`. The fixed Lenovo driver sets
`RETAIN_FF_ENABLE_MASK` (GDSCR bit 11), enters Hibern8, disables the PHY and
clocks, and permits this regulator to collapse. Its ungate path enables the
regulator and clocks and sends Hibern8 exit; it does not initialize HCE again.

The reference model now carries the actual GDSCR retention request to UFS.
This is a bounded digital register-retention contract. It does not simulate
analog retention, electrical power collapse, or a measured hardware delay.

## Pinned consumer evidence

All driver references use `tem423/android_kernel_lenovo_tb371fc` commit
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

| Source | Relevant behavior | SHA-256 |
| --- | --- | --- |
| `drivers/clk/qcom/gdsc-regulator.c` | `retain-regs` selects bit 11; collapse changes bit 0 without clearing retention | `e2f0e4269e1a81b2680deb15cc2c3b11ed55611831640b0432d3772293d777e7` |
| `drivers/scsi/ufs/ufshcd.c` | idle H8, clocks off, vdd-hba LPM; ungate restores regulator/clocks and exits H8 | `8a3d1cd8e32d2384ea2d11e320a378a1d83c56c026b8daf9d7662859a94c399e` |
| `drivers/scsi/ufs/ufs-qcom.c` | major 2+ permits H8 collapse; clock callbacks manage PHY and device reference | `5914361ac55598d1e2ffb6105bbe161d93536aba7144310cc67cb94d400ac739` |
| `drivers/phy/qualcomm/phy-qcom-ufs.c` | PHY power-on restores power and clocks without replaying full calibration | `ac872b44edd9c672b035d9f47f08a3248fe833cd1daac651ee8d1bf0b90b92f0` |

The captured `/soc/qcom,gdsc@177004` has `reg = <0x177004 0x4>`,
`regulator-name = "ufs_phy_gdsc"`, `qcom,retain-regs`, and phandle `0x76`.
The UFS controller's `vdd-hba-supply` resolves to that node. Explicit
device reset is a separate low/high pulse of the dedicated TLMM pad.

## State transitions

GCC publishes each domain's `retain-regs` feedback before its `power` feedback.
The retention signal is derived from the already serialized GDSCR register.
UFS retains context only on a real falling power edge when all of these hold:

- GDSCR bit 11 is asserted and neither controller nor device reset is asserted.
- HCE is enabled and the link has entered Hibern8.
- Legacy request queues are idle, no UIC command is active, and no UIC deadline
  is pending.

That qualified transition preserves HCI registers, vendor configuration, DME
values, and the digital PHY register configuration/coverage. It removes PHY
readiness and symbol clocks, inhibits ICE engine admission, and cancels
PHY/AHIT/ICE activity. The generic UFS idle timer retains its existing contract;
the implementation does not claim that every allocated timer disappears.

Writes to inaccessible HCI registers cannot start work. Retained interrupt
status cannot drive an unpowered controller's IRQ. Restoring power alone does
not complete a command or make the PHY ready: real clock and PHY power inputs,
the existing 10 microsecond virtual readiness delay, and a successful Hibern8
exit precede resumed block DMA.

No retention request, an active link, pending UIC work, explicit GCC/device
reset, or clearing bit 11 while collapsed preserves no usable controller
context. Repeating an unchanged power level is not a second collapse edge.

## Migration

The existing v1 UFS main-body wire layout is unchanged. A nonzero retention
request emits the optional `qcom-sm8250-ufs/gdsc-retention` subsection. Its byte
must match GCC's restored retention feedback. A nonserialized provider-power
value also binds the incoming UFS `power_on` byte to GCC's real feedback; the
snapshot cannot manufacture an available supply.

Retained off-state requires the same idle H8 qualification. Missing or invalid
retention selection, inconsistent power, an active or reset link, nonidle
queues, and impossible PHY readiness are rejected before resume. The test
uses a same-version retention-disabled stream as an independent positive
control; it makes no promise of older whole-machine snapshot compatibility.

## Executable checks

```sh
python3 tb371fc/tests/test_ufs_gdsc_retention.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --qemu-sha256 SHA256_OF_THAT_BINARY \
  --source /absolute/path/to/its/frozen/source \
  --out /absolute/path/to/a/new/output-directory
```

The suite uses one 128 MiB QTest guest at a time and a fresh 64 MiB disk.
It checks the real GCC/PHY/TLMM path, latched IRQ behavior, retained nonzero HCI
and DME values, actual translated write/read/flush and host-media readback,
destructive boundaries, a collapsed H8 migration round trip, and nine precise
bad-stream rejections. Mutation offsets are derived from explicit VMState
fields and bound to live register values. All children are reaped; binary and
source hashes are checked again at the end. Python optimization is rejected.

The old coherent02 binary
`7b423554aaaaf0cd0503b067edbfd48be3bf32f87af42598fb85c7f7e658987c`
was actually tested on 2026-11-29. Baseline translated DMA and media readback
passed. Idle H8 with GDSCR `0x80000800`, followed by PHY/clocks off and GDSCR
`0x801`, lost the controller context. After restoring supplies and clocks,
HCE/IE/list/vendor registers remained zero and the PHY was not ready. The
2.428 second, one-child receipt explicitly records
`expected_failure_reproduced=true` and `retention_contract_passed=false`.
The old source and result are preserved; after-build qualification belongs
to its separate binary-bound test receipt.
