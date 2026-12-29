# TLMM pin-map audit against the real device

Audit date: 2026-12-30. It covers the register map, the dedicated pads, the
per-pin field positions, the per-pin mux positions, the generated device-tree
node and the board wiring of `qcom-tb371fc-tlmm`, after the SDCC2 host and its
GPIO 14 card detect were advertised in the generated FDT (#296).

No TLMM MMIO register was read or written on the tablet for this audit. Every
offset below is source-derived; the real-device inputs are the published
device-tree evidence and one read-only `kexec` observation.

## Sources

| Input | Identity |
| --- | --- |
| Model | `hw/gpio/qcom-tb371fc-tlmm.c`, `hw/gpio/qcom-tb371fc-tlmm-map.h`, `include/hw/gpio/qcom-tb371fc-tlmm.h` |
| Upstream Linux v6.12.114 | `drivers/pinctrl/qcom/pinctrl-sm8250.c` SHA256 `a9f70c0a1e59a076b071492a7fc8c285c9c2c7f1b5a5f1f48099dbb1469cc5a5`, `pinctrl-msm.c`, `arch/arm64/boot/dts/qcom/sm8250.dtsi` |
| Vendor kernel mirror | `tem423/android_kernel_lenovo_tb371fc` commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`, `drivers/pinctrl/qcom/pinctrl-kona.c` SHA256 `87014b0ea67da00fb7c78f543c0030647a546797a15f3192657d0ca5840820ff` |
| Real device tree | [power-device-tree.json](../evidence/power-topology-20261123/power-device-tree.json) and [android-device-inventory.json](../evidence/expansion-20261123/android-device-inventory.json) |
| Real silicon note | [tb371fc-real-silicon-handoff-deltas.md](../../docs/tb371fc-real-silicon-handoff-deltas.md): `GPIO14 = 1` (card present) |

The vendor mirror is a public kernel-source mirror. It is not asserted to be
the exact source of the running binary.

## Reproduce

~~~sh
python3 tb371fc/scripts/generate_tlmm_map.py \
  --linux-source /path/to/linux-6.12.114 \
  --header hw/gpio/qcom-tb371fc-tlmm-map.h \
  --receipt /outside/the/repo/tlmm-map-source.json --check
python3 -m unittest discover -s tb371fc/tests -p test_tlmm_map.py -v
python3 tb371fc/scripts/audit_tlmm_pinmap.py \
  --header hw/gpio/qcom-tb371fc-tlmm-map.h \
  --model-source hw/gpio/qcom-tb371fc-tlmm.c \
  --public-header include/hw/gpio/qcom-tb371fc-tlmm.h \
  --linux-source /path/to/linux-6.12.114 \
  --vendor-source /path/to/vendor/pinctrl-kona.c \
  --device-inventory tb371fc/evidence/expansion-20261123/android-device-inventory.json \
  --device-dt tb371fc/evidence/power-topology-20261123/power-device-tree.json \
  --out /outside/the/repo/tlmm-pinmap-audit.json --check
python3 tb371fc/tests/test_tlmm_pinmap_sweep.py \
  --qemu /path/to/qemu-system-aarch64 --out /outside/the/repo/tlmm-sweep
~~~

`audit_tlmm_pinmap.py` fails only on a model-versus-source mismatch. Device
tree oddities are reported as notes. The audit report and the sweep receipt are
run evidence and stay outside the repository.

## Results

### 1. Ordinary pin offsets: 180 of 180 match

The model header, the pinned upstream source and the vendor source agree on
every one of the 180 ordinary pin offsets, all 4 KiB aligned and unique inside
the 16 MiB window at `0x0f000000`. The WEST, SOUTH and NORTH tile bases
(`0x100000`, `0x500000`, `0x900000`) are the upstream `sm8250.dtsi` ranges and
the vendor tile constants. The device tree region `0x0f000000 + 0x01000000` and
the summary interrupt GIC SPI 208, level high, match the model.

### 2. Per-pin register fields: match, with one vendor-only field

| Field | Model | Upstream | Vendor |
| --- | --- | --- | --- |
| Pull | `[1:0]` | `pull_bit 0` | `pull_bit 0` |
| Mux | `[5:2]` | `mux_bit 2` | `mux_bit 2` |
| Drive | `[8:6]` | `drv_bit 6` | `drv_bit 6` |
| Output enable | bit 9 | `oe_bit 9` | `oe_bit 9` |
| Input / output | io bit 0 / bit 1 | `in_bit 0`, `out_bit 1` | same |
| Interrupt | enable 0, polarity 1, detection `[3:2]`, raw 4, target `[7:5]`, KPSS 3 | same | same |
| EGPIO | not implemented, reads 0 | absent | `egpio_present 11`, `egpio_enable 12` |

### 3. Dedicated pads: match

| Pad | Model | Upstream group | Vendor group |
| --- | --- | --- | --- |
| `ufs_reset` | `0x0f5b8000` control (mask `0x1f`), `0x0f5b8004` output bit 0 | 180 | 183 |
| `sdc2_clk`, `sdc2_cmd`, `sdc2_data` | shared `0x0f9b7000` (mask `0xdfff`) | 181, 182, 183 | 180, 181, 182 |

The three SDC2 pads share one control register with pull at bits 14, 11 and 9
and drive at bits 6, 3 and 0 in both sources. Bit 13 is unassigned in both, so
the model's `0xdfff` mask drops nothing. The UFS_RESET mask `0x1f` is exactly
the pull (`[4:3]`) and drive (`[2:0]`) fields of both sources.

The GPIO abstraction differs between the two kernels: upstream exports 181
GPIO lines (line 180 is `ufs_reset`), the vendor kernel exports 180 and keeps
`ufs_reset` out of the GPIO chip. The generated FDT uses the upstream
numbering (`gpio-ranges = <&tlmm 0 0 181>`, UFS `reset-gpios = <&tlmm 180 1>`).

### 4. Mux positions: identical on all 180 pins

Every pin has the same number of mux positions in the same order in both
sources, and position 0 is GPIO mode in both. Seventy-nine positions differ in
name only, all of them debug or test functions that upstream collapsed:
`qdss_gpio` versus `qdss_gpioN`, `phase_flag` versus `phase_flagN`, and
`atest` versus `atest_usbNN` / `atest_charN`. No functional position differs.

The model stores the mux field and drives the pad only for GPIO mode. It has
no table that maps a position to a peripheral, so this comparison is between
the two sources, not against the model.

### 5. Real device tree against the model

| Item | Real device | Model / generated FDT |
| --- | --- | --- |
| Node | `/soc/pinctrl@f000000`, `qcom,kona-pinctrl`, one 16 MiB region | `/soc/pinctrl@f100000`, `qcom,sm8250-pinctrl`, three 3 MiB ranges inside the same window |
| Summary interrupt | GIC SPI 208, level high | same |
| Wakeup | `wakeup-parent` = PDC, `irqdomain-map` with 79 GPIO to PDC entries | none |
| GPIO consumers | 47 distinct pins | 18 wired, 29 not wired |
| Pinctrl states | 643 states naming 138 `gpioNN` pins, `sdc2_clk`, `sdc2_cmd`, `sdc2_data`, `ufs_reset` | no states generated |

All pin names used by the device tree resolve to model pins, except two
device-tree defects: one state lists the pin name `13` instead of `gpio13`
(`qupv3_se5_spi_pins/qupv3_se5_spi_sleep`), and one state uses the function
name `func2` (GPIO 32), which is absent from both function tables.

Twenty-six of the 47 consumer pins are in the device PDC wake map. Twelve
device wake pins are absent from the upstream v6.12.114 `sm8250_pdc_map`:
147, 150, 157, 158, 160, 162, 164, 166, 167, 175, 177 and 179. The vendor
source has all 79. For the pins present in both maps the PDC input numbers are
identical.

#### GPIO 14 (SDCC2 card detect)

- Device tree: `cd-gpios = <14 0>` on both `/soc/sdhci@8804000` and
  `/soc/simtray`; state `storage_cd` sets `gpio14`, function `gpio`,
  `bias-pull-up`, `drive-strength = <2>`; PDC wake input 44.
- The same pin is also listed in the SE5 SPI sleep state
  `qupv3_se5_spi_pins/qupv3_se5_spi_sleep` together with GPIO 12, the
  malformed `13` and GPIO 15.
- Model: `hw/arm/lenovo-tb371fc.c` connects the SDCC2 `card-present` output to
  TLMM `gpio-in` 14, and the offset `0x0f90e000` is the model's NORTH-tile
  entry for GPIO 14.
- The real SDCC2 node also has `pwr-gpios = <75 0>`. The board does not wire
  GPIO 75, and the generated SDCC2 node (#296) declares neither `cd-gpios`
  nor `pwr-gpios`.

#### GPIO consumers and board wiring

| Pin | Flags | Real-device consumer | QEMU board |
| ---: | --- | --- | --- |
| 1 | 0x0 | modem `qcom,mdm2ap-errfatal-gpio` | not wired |
| 3 | 0x0 | modem `qcom,mdm2ap-status-gpio` | not wired |
| 14 | 0x0 | SDCC2 and simtray `cd-gpios` | in: SDCC2 card-present |
| 19 | 0x0 | `qup_uart@998000` `interrupts-extended` | not wired |
| 20 | 0x0 | QCA6390 `wlan-en-gpio` | not wired |
| 21 | 0x0 | QCA6390 `qcom,bt-en-gpio`, vendor `qca,bt-reset-gpio` | not wired |
| 23 | 0x0 | fingerprint `interrupts`, `qcom,ipc-gpio` | not wired |
| 39 | 0x0 | `qup_uart@a94000` `interrupts-extended` | not wired |
| 51 | 0x0 | RTC6226 `fmint-gpio` | in: RTC6226 FMINT |
| 54 | 0x0 | both KTZ8866 `ktz8866,hwen-gpio` | out: both KTZ8866 HWEN |
| 55 | 0x0 | `qup_uart@88c000` `interrupts-extended` | not wired |
| 56 | 0x0 | touch `novatek,reset-gpio`, modem `qcom,ap2mdm-status-gpio` | out: touch reset |
| 57 | 0x0 | modem `qcom,ap2mdm-errfatal-gpio` | not wired |
| 59 | 0x0 | `qup_uart@890000` `interrupts-extended` | not wired |
| 65 | 0x0 | DP `qcom,usbplug-cc-gpio` | not wired |
| 66 | 0x0 | primary panel `qcom,platform-te-gpio` | in: NT36532 TE |
| 67 | 0x0 | secondary panel `qcom,platform-te-gpio` | not wired |
| 68 | 0x2001 | touch `novatek,irq-gpio` | in: touch IRQ |
| 69 | 0x0 | panel `qcom,platform-reset-gpio` | out: NT36532 reset |
| 75 | 0x0 | SDCC2 `pwr-gpios`, simulation panels reset | not wired |
| 77 | 0x0 | both KTZ8866 `ktz8866,enp-gpio` | not wired |
| 78 | 0x0 | both KTZ8866 `ktz8866,enn-gpio` | not wired |
| 79 | 0x0 | PCIe0 `perst-gpio` | out: PCIe0 PERST |
| 81 | 0x0 | PCIe0 and PCIe1 `wake-gpio` | not wired |
| 82 | 0x0 | PCIe1 `perst-gpio` | not wired |
| 84 | 0x0 | CTN730 `rst-gpios` | out: CTN730 reset |
| 85 | 0x0 | PCIe2 `perst-gpio` | not wired |
| 87 | 0x0 | PCIe2 `wake-gpio` | not wired |
| 92, 95 | 0x0 | camera sensor 2 and EEPROM 2 `gpios` | not wired |
| 93, 94 | 0x0 | camera sensor 0 and EEPROM 0 `gpios` | not wired |
| 101, 102 | 0x0 | CCI0 `gpios` | not wired |
| 105, 106 | 0x0 | CCI1 `gpios` | not wired |
| 108 | 0x0 | keyboard MCU `mcu_resume_gpio` | out: MCU resume |
| 110 | 0x0 | keyboard MCU `interrupts` | in: MCU IRQ |
| 111 | 0x0 | CTN730 `interrupt-gpios`, `interrupts` | in: CTN730 IRQ |
| 114 | 0x0 | keyboard MCU `mcu_rst_gpio` | out: MCU reset |
| 115 | 0x0 | TFA9894 `0x34` `reset-gpio` | out: TFA9894 `0x34` reset |
| 116 | 0x0 | TFA9894 `0x37` `reset-gpio` | out: TFA9894 `0x37` reset |
| 117 | 0x0 | TFA9894 `0x35` `reset-gpio` | out: TFA9894 `0x35` reset |
| 118 | 0x0 | TFA9894 `0x36` `reset-gpio` | out: TFA9894 `0x36` reset |
| 124 | 0x0 | QCA6390 `qcom,sw-ctrl-gpio`, vendor `qca,bt-sw-ctrl-gpio` | not wired |
| 158 | 0x0 | hall sensor `hall,irq-gpio` | not wired |
| 160 | 0x0 | CTN730 `enable-gpios` | out: CTN730 enable |

Every pin the board wires is a real-device consumer pin, and each is wired
with the direction the device tree implies. The 29 unwired pins are board
wiring gaps, not model pin-map gaps. Flags `0x2001` on GPIO 68 are bit 0
(`GPIO_ACTIVE_LOW`) and bit 13, which the vendor `dt-bindings/gpio/gpio.h`
does not define.

### 6. Full-map runtime sweep

`tb371fc/tests/test_tlmm_pinmap_sweep.py` drives the compiled model through
QTest with the offsets parsed from the generated header. It checks, for all
180 pins, the four register offsets, unique control and interrupt patterns
that must not alias between pins, the driven-level readback rule for GPIO
mode, the `gpio-out` and `gpio-oe` wires one pin at a time, the dedicated pad
masks, and every unmapped page of the 16 MiB window. An unmapped read is
confirmed through the model's `LOG_UNIMP` line for that exact offset, because
QTest does not report `MemTxResult`.

The existing C QTest keeps its design of not including the generated header;
the sweep is a separate Python acceptance test.

Recorded run, 2026-12-30, TCG build of commit `e12448851f`: the sweep passed
7/7 checks (3921 unmapped probes, one `LOG_UNIMP` line per offset), the C
QTest passed 25/25, and the audit reported no problems. The receipts are kept
outside the repository.

## Gaps

| # | Gap | Evidence | Effect |
| --- | --- | --- | --- |
| 1 | No measured reset values | All model registers reset to zero; no silicon readback exists | Guest sees a defined virtual state, not the tablet's power-on state |
| 2 | No EGPIO | Vendor `egpio_present 11`, `egpio_enable 12` | Reads of those bits return zero; a guest that requires EGPIO will not find it |
| 3 | No wake map or PDC routing | Device `irqdomain-map` with 79 entries in `0x1b4000`, `0x5b4000`, `0x9b4000`, `0x9b4004`; generated FDT has no `wakeup-parent` | No GPIO wakeup; 12 of the 79 pins are also missing from the pinned upstream map |
| 4 | No I3C mode registers | Vendor `0x9bb000`, `0x9bc000`, `0x5ba000`, `0x5bb000` | Accesses fail as unimplemented |
| 5 | No alternate-function fabric | 52 function names in the device tree; model only drives GPIO mode | UART, SPI, I2C, display, camera and audio pin functions are not created by the TLMM |
| 6 | No electrical behavior | Device tree uses `bias-pull-up`, `bias-pull-down`, `bias-disable` and drive strengths 2, 6, 8 and 16 mA | Pull and drive bits are stored only; an undriven input reads zero regardless of pull |
| 7 | Only the KPSS interrupt target routes | Model routes target 3 to SPI 208 | Other targets are stored and never delivered |
| 8 | Upstream GPIO numbering in the generated FDT | Upstream 181 lines, vendor 180 | A vendor-kernel guest does not get the vendor `qcom,kona-pinctrl` node or numbering |
| 9 | 29 device-tree GPIO consumers are not wired | Table above | Includes SDCC2 `pwr-gpios` 75, KTZ8866 77 and 78, PCIe0 `wake-gpio` 81, and the QUP UART interrupt lines 19, 39, 55 and 59 |
| 10 | No pinctrl states in the generated FDT | Device tree has `sdc2_clk_on` / `sdc2_cmd_on` / `sdc2_data_on`, `storage_cd`, `ufs_dev_reset_assert` / `deassert` | A guest cannot select the SDC2 pad fields or the UFS reset states from the generated tree; the registers themselves exist |
| 11 | Device-tree defects | Pin name `13`; function `func2` | Not model gaps; a strict guest pinctrl lookup of those states fails on the real tree as well |
| 12 | Reserved GPIO 28-31 ownership unknown | `gpio-reserved-ranges = <28 4>`; device wake map contains 28 and 31 | The model can refuse the accesses, but what the pads are is still unknown |

## Not verified

- Silicon register offsets. The 180 offsets agree between two independent
  kernel sources and the device tree confirms the window, the interrupt and
  the pin count, but no register address was read on the tablet.
- Reset values, EGPIO presence, drive or pull behavior, and pad timing.
- PDC wake behavior and any interrupt target other than KPSS.
- Any guest driver. The sweep and the C QTest execute no guest CPU.
