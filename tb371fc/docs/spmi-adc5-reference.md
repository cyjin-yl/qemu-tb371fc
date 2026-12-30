# SPMI PMIC5 ADC5 Synthetic-Reference Calibration and Sampling Model

`qcom-spmi-adc5-reference` (`/machine/spmi/adc5`) provides an explicit,
default-`off` digital conversion, End-of-Conversion (EOC) interrupt, and
calibration/thermistor reference model for the three Qualcomm PMIC5 `vadc@3100`
(`qcom,spmi-adc5`) endpoints and the `PM8150B` `adc5-cal-base` (`0x3700`)
peripheral on Lenovo `TB371FC` (`SM8250`).

## Scope and Non-Claims

All 16-bit conversion codes published by `adc5-reference=on` are deterministic
**`synthetic-reference`** values chosen to satisfy the software calibration,
IIO scaling, and thermal-zone registration contracts of mainline Linux 6.12
`drivers/iio/adc/qcom-spmi-adc5.c`, `drivers/iio/adc/qcom-vadc-common.c`, and
`drivers/thermal/qcom/qcom-spmi-temp-alarm.c`.

- **Not silicon measurements**: None of the returned codes represents a
  captured physical voltage, current, battery state, or silicon/skin
  temperature from a `TB371FC` tablet.
- **Default `off` compatibility**: `-M tb371fc` defaults to `adc5-reference=off`
  (and `qcom-spmi-pmic-arb` defaults to `adc5-reference=off`). When `off`, the
  arbiter `profile_key`, machine `tb371fc/pmic-io-reference-config` bitmask,
  APID map, `usb-reference=on` `adc-samples` fixture behavior, and VMState wire
  streams are byte-for-byte unchanged.
- **Fail-closed boundaries**: Unknown or analog-only registers (`0x02..0x03`,
  `0x06..0x07`, `0x17`, `0x1a..0x41`, `0x48..0x4f`, `0x54..0xff`), reserved
  control bits, cross-boundary writes, and unmapped channels on a given PMIC
  SID fail atomically with `ARB_DONE | ARB_FAILURE` without partial state
  mutation or zero-filled stub fabrication.

## Enabling the Reference Model

Enable via the immutable `-M tb371fc` board option (requires
`spmi-profile=reference`):

```sh
-M tb371fc,spmi-profile=reference,adc5-reference=on
```

It composes cleanly alongside `pmic-io-reference=on` and `usb-reference=on`
(for example, in the Linux 6.12 platform-suppliers-reference boot profile where
`pm8150-thermal`, `pm8150b-thermal`, and `pm8150l-thermal` bind
`temp-alarm@2400` and read `ADC5_DIE_TEMP` `0x06`, eliminating the 15
`Invalid data:0x8000` errors and 3 `thermal_zone0..2` `-22` registration errors
observed in [TB371FC-6.12 PR #61](https://github.com/cyjin-yl/TB371FC-6.12/pull/61)
when `vadc@3100` returns uncalibrated `0x8000`). Passing a non-empty
`-global qcom-pm8150-usb.adc-samples=...` together with `adc5-reference=on` is
rejected at realize time to prevent ambiguous ownership of `APID 16..19`.

## Opt-in Captured-Slice Profile

`spmi-captured-slice-reference=on` (default off; also requires
`pmic-io-reference=on` and `adc5-reference=on`) switches the ADC5 model from
the synthetic-reference identity/codes to the measured clean-room handoff
slice in
[`docs/tb371fc-real-silicon-handoff-deltas.md`](../../docs/tb371fc-real-silicon-handoff-deltas.md)
section 2. The default `adc5-reference=on` profile above is unchanged and
still uses reference assumptions.

The measured slice uses real APIDs `15` (PM8150 SID 0), `44` (PM8150B SID 2)
and `76` (PM8150L SID 4), with these measured identity bytes:

| PMIC / SID | Measured APID | PPID | REV1 `0x00` | REV2 `0x01` | TYPE `0x04` | SUBTYPE `0x05` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PM8150 / 0 | 15 | 0x031 | `0x01` | `0x02` | `0x08` | `0x30` |
| PM8150B / 2 | 44 | 0x231 | `0x00` | `0x01` | `0x08` | `0x28` |
| PM8150L / 4 | 76 | 0x431 | `0x01` | `0x02` | `0x08` | `0x30` |

The measured live EE0 conversions are `DIE_TEMP(0x06)` raw `0x251f` (9503,
scaling to `35,122 mdegC`) and `VPH_PWR(0x83)` raw `0x5018` (20504, scaling
to `3,990,828 uV` at 1:3). The captured-slice profile returns those measured
codes for channels `0x06` and `0x83` on all three ADC5 slots because the
handoff slice does not attribute the live conversion to a single SID. All
other channels keep their declared synthetic-reference codes and remain
explicitly not measured. The PM8150B calibration-control endpoint at APID
`17` (`0x237`) is not part of the captured slice and keeps its reference
identity (REV `0x00.0x01`, subtype `0x0a`). The three old reference ADC5
APIDs `16`, `18` and `19` are absent in captured-slice mode so the measured
PPIDs are not exposed twice.

Captured mode is distinguished in migration state: the ADC5 VMState
`profile_id` becomes `0xc1444335`, `synthetic-reference-only` reads `false`,
arbiter `profile_key` adds bit `14`, IO child profile id adds bit `2`
(`0x4`), and machine `tb371fc/pmic-io-reference-config` adds bit `4`. The
serialized payload size remains `1,110` bytes with the same validation rules;
a captured stream is rejected by a reference destination and vice versa.

## Read-Only TB371FC DeviceTree and Mainline 6.12 Alignment

Read-only structural inspection of the `TB371FC` DeviceTree
(`/sys/firmware/devicetree/base/soc/qcom,spmi@c440000`) and mainline
`pm8150.dtsi`, `pm8150b.dtsi`, and `pm8150l.dtsi` establishes the three PMIC
ADC5 peripherals (`qcom,adc-vdd-reference = <1875>` mV, rising-edge EOC IRQ bit
`0` routed via SPMI -> PDC input `1` -> GICv3 `SPI 481` / `INTID 513`):

| APID | PPID | PMIC / SID | Peripheral Role | IRQ Mask | Mapped Channels |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `16` | `0x231` | `pm8150b@2` (SID 2) | `vadc@3100` (`ADC5_USR`) | `0x01` | 15 (`13` TB371FC DT + `0x02`, `0x82`) |
| `17` | `0x237` | `pm8150b@2` (SID 2) | `adc5-cal-base` (`0x3700`) | `0x00` | N/A (`0x44` timer cal control) |
| `18` | `0x031` | `pm8150@0` (SID 0) | `vadc@3100` (`ADC5_USR`) | `0x01` | 10 (`8` TB371FC DT + `0x02`, `0x82`) |
| `19` | `0x431` | `pm8150l@4` (SID 4) | `vadc@3100` (`ADC5_USR`) | `0x01` | 9 (`7` TB371FC DT + `0x02`, `0x82`) |

### Register Map (`0x031`, `0x231`, `0x431`)

- `0x00..0x01` (`ADC5_USR_REVISION1..2`, R): `0x03`, `0x05` (digital controller
  revision `5.3`, selecting `hw_settle_2` in `qcom-spmi-adc5.c` when DT child
  nodes declare `qcom,hw-settle-time`).
- `0x04..0x05` (`PERPH_TYPE`, `PERPH_SUBTYPE`, R): `0x08` (`ADC`), `0x09`
  (`ADC5_USR`); `0x237` reports `0x00=0x00`, `0x01=0x01`, `0x04=0x08`,
  `0x05=0x0a` (`ADC5_CAL`) and R/W `0x44` (`BIT(7)`).
- `0x08` (`ADC5_USR_STATUS1`, R): `0x00` idle, `0x02` (`REQ_STS`) while a
  conversion is in flight, `0x01` (`EOC`) when complete.
- `0x09` (`ADC5_USR_STATUS2`, R): `0x20` while a conversion sequence is active,
  `0x00` otherwise.
- `0x0f` (`ADC5_USR_IBAT_MEAS`, R): `0x00` (`0x52..0x53` `IBAT_DATA0..1` remain
  `0x8000`).
- `0x10..0x16`, `0x18..0x19`: SPMI peripheral interrupt controller (`mask 0x01`
  for `eoc-int-en-set`), supporting rising/falling edge and high/low level
  modes, W1C `INT_LATCHED_CLR` (`0x14`), and independent arbiter latch
  acknowledgement.
- `0x42` (`ADC5_USR_DIG_PARAM`, R/W): `CAL_VAL` `BIT(6)`, `CAL_SEL` `bits[5:4]`
  (`0..2`), `DEC_RATIO_SEL` `bits[3:2]` (`0..2`).
- `0x43` (`ADC5_USR_FAST_AVG_CTL`, R/W): `FAST_AVG_EN` `BIT(7)`, `SAMPLES`
  `bits[2:0]` (`0..4`, i.e. `1..16` samples).
- `0x44` (`ADC5_USR_CH_SEL_CTL`, R/W): channel selector (validated against the
  owning SID's mapped channel table).
- `0x45` (`ADC5_USR_DELAY_CTL`, R/W): `HW_SETTLE_DELAY` `bits[3:0]` (`0..15`).
- `0x46` (`ADC5_USR_EN_CTL1`, R/W): `ADC_EN` `BIT(7)`. Clearing `BIT(7)` cancels
  any in-flight conversion, clears `EOC`, and resets `DATA0..1` to `0x8000`.
- `0x47` (`ADC5_USR_CONV_REQ`, R/W): `REQ` `BIT(7)`. Writing `0x80` while
  `ADC_EN` is set snapshots `CH_SEL_CTL` and schedules EOC after `adc-delay-ns`
  (default `100,000` virtual ns). Re-writing `0x80` while busy preserves the
  in-flight channel and deadline.
- `0x50..0x51` (`ADC5_USR_DATA0..1`, R): little-endian 16-bit conversion code
  (`0x8000` `ADC5_USR_DATA_CHECK` on reset or after `ADC_EN=0`).

### Per-SID `synthetic-reference` Channel Codes (`full_scale = 0x70e4` / `1.875 V`)

| Channel | DT / Driver Name | SIDs | Pre-Scale | `synthetic-reference` Code | Linux 6.12 `qcom_adc5_hw_scale` Result |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `0x00` | `ref_gnd` (`ADC5_REF_GND`) | `0, 2, 4` | `1:1` | `0x0000` | `0 uV` (`0.000 V`) |
| `0x01` | `vref_1p25` (`ADC5_1P25VREF`) | `0, 2, 4` | `1:1` | `0x4b43` | `1,250,021 uV` (`~1.250 V`) |
| `0x02` | `vref_vadc` (`ADC5_VREF_VADC`) | `0, 2, 4` | `1:1` | `0x70e4` | `1,875,000 uV` (`1.875 V`) |
| `0x06` | `die_temp` (`ADC5_DIE_TEMP`, `pm8150*-thermal`) | `0, 2, 4` | `1:1` | `0x24bf` | `32,007 mdegC` (`32.007 degC`) |
| `0x07` | `usb_in_i_uv` (`ADC5_USB_IN_I`) | `2` | `1:1` | `0x0000` | `0 uV` (unattached reference) |
| `0x08` | `usb_in_v_div_16` (`ADC5_USB_IN_V_16`) | `2` | `1:16` | `0x0000` | `0 uV` (unattached reference) |
| `0x09` | `chg_temp` (`ADC5_CHG_TEMP`) | `2` | `1:1` | `0x53b1` | `29,993 mdegC` (`~30.0 degC`) |
| `0x0e` | `smb1390_therm` (`ADC5_AMUX_THM2`) | `2` | `1:1` | `0x5399` | `1,388,473 uV` nominal voltage |
| `0x1e` | `chg_mid` (`ADC5_MID_CHG_DIV6`) | `2` | `1:6` | `0x0000` | `0 uV` (unattached reference) |
| `0x4b` | `bat_id` (`ADC5_BAT_ID_100K_PU`) | `2` | `1:1` | `0x3872` | `937,500 uV` (`100 kOhm` ID divider) |
| `0x4c` | `xo_therm` (`ADC5_XO_THERM_100K_PU`) | `0` | `1:1` | `0x3872` | `25,000 mdegC` (`25.000 degC`) |
| `0x4d` | `skin_therm` (SID 0) / `camera_flash_therm` (SID 4) | `0, 4` | `1:1` | `0x3872` | `25,000 mdegC` (`25.000 degC`) |
| `0x4e` | `pa_therm1` (0) / `smb1355_therm` (2) / `skin_msm_therm` (4) | `0, 2, 4` | `1:1` | `0x3872` | `25,000 mdegC` (`25.000 degC`) |
| `0x4f` | `conn_therm` (SID 2) / `pa_therm2` (SID 4) | `2, 4` | `1:1` | `0x3872` | `25,000 mdegC` (`25.000 degC`) |
| `0x82` | `vref_vadc_div_3` (`ADC5_VREF_VADC5_DIV_3`) | `0, 2, 4` | `1:3` | `0x25a1` | `1,874,934 uV` (`~1.875 V`) |
| `0x83` | `vph_pwr` (`ADC5_VPH_PWR`) | `0, 2, 4` | `1:3` | `0x4c44` | `3,800,085 uV` (`~3.800 V`) |
| `0x85` | `vcoin` (`ADC5_VCOIN`) | `0` | `1:3` | `0x3c35` | `2,999,934 uV` (`~3.000 V`) |
| `0x99` | `chg_sbux` (`ADC5_SBUx`) | `2` | `1:3` | `0x0000` | `0 uV` (unattached reference) |

## VMState Migration and Verification

`vmstate_spmi_adc5` (`qcom-spmi-adc5-reference`, version `1`, `1,110` payload
bytes, `profile_id = 0x41444335`) serializes `profile_id`, `adc_delay_ns`, the
four peripheral IRQ blocks, register banks, in-flight conversion deadlines,
snapshotted channels, pending flags, conversion counters, and the virtual-clock
timer, while `qcom-spmi-pmic-arb` bit `13` and
`tb371fc/pmic-io-reference-config` bit `3` bind the machine/arbiter profile.
`adc5_post_load` validates IRQ masks, reserved register bits, mapped channel
selectors, `IBAT_DATA` markers, and pending/deadline/status consistency before
the destination VM can resume.

Run the standalone acceptance suite:

```sh
python3 tb371fc/tests/test_spmi_adc5_reference.py \
  --qemu build-tb371fc/qemu-system-aarch64 \
  --out /tmp/spmi-adc5-reference
```
