# Qualcomm SMB1396 (`SMB1398_V3`) synthetic-reference endpoint on GENI SE16

Opt-in machine property: `-machine tb371fc,smb1396-reference=on` (default `off`,
immutable after machine creation).

Adding SE16 (`0x00888000`, I2C address `0x34`) completes coverage across all
**9 of 9** original-DT enabled SM8250 GENI I2C buses on Lenovo TB371FC.

## Hardware basis and framing

Live read-only TB371FC stock kernel/DT observations (Round 7/8, `TB371FC-6.12`
PR #67/#68) bind `qcom,smb1396@34` (`qcom,i2c-pmic`) on Android adapter 7
(mainline GENI SE16 `0x00888000`, wrapper 2 S2, SPI 584, SMMU SID `0x63`) with:

- `qcom,periph-map = <0x06 0x26 0x27>`
- `MODEL_NAME = SMB1398_V3` (`CHIP_VERSION = 3`, `REVID_REVISION4 = 0x03`)
- `PARALLEL_MODE = 1`, `PARALLEL_OUTPUT_MODE = 2`, DT `qcom,div2-cp-min-ilim-ua = <750000>` (`0x0f * 50 mA`)
- Active-low summary interrupt routed on physical hardware to PM8150B GPIO 6 (`irq-n` output line exposed on `/machine/smb1396`, independent of `pmic-io-reference`).

I2C transactions follow `drivers/mfd/qcom-i2c-pmic.c` (`.reg_bits = 16`,
`.val_bits = 8`, big-endian 2-byte pointer `[addr_hi, addr_lo]` with
auto-incrementing bulk reads/writes up to 16 data bytes).

## GENI and VMState profiles

- GENI SE16 profile: `GI2D` (`0x47493244`), `"smb1396-bus-v1"`, `slave_count = 1`, `max_rx_goal = 16`.
- Device child path: `/machine/smb1396` (`TYPE_SMB1396_REFERENCE`), VMState v1, profile `SM96` (`0x534d3936`).
- Default-off SE16 remains `GI21` (`0x47493231`); empty-bus `geni-i2c-enabled=on` remains `GI22` (`0x47493232`). Cross-profile migrations and reserved-bit stream corruptions are rejected cleanly.

## Register groups modeled

| Address range | Driver source | Access | Notes |
| --- | --- | --- | --- |
| `0x0100..0x0105`, `0x0108`, `0x0160`, `0x01f1..0x01f2` | `qpnp-revid.c` | RO | `REV4 = 0x03`, `TYPE = 0x51`, synthetic subtype `0x23` |
| `0x0550` | `qcom-i2c-pmic.c` | RO | Summary IRQ status (`BIT(0..2)` -> `0x06/0x26/0x27`) |
| `{0x06,0x26,0x27}00..05` | `smb1398-charger.c` | RO | Per-peripheral revision/type (`REV4 = 0x03`) |
| `{0x06,0x26,0x27}10..1b`, `e0..e1` | `qcom-i2c-pmic.c` | RO/RW | Full IRQ block incl. `INT_LATCHED_CLR` W1C, `INT_EN_SET/CLR`, and `INT_TEST` |
| `0x2609`, `0x2641..0x2646` | `smb1398-charger.c` | RO | `INPUT_STATUS`, live `MODE_STATUS`, win/vin/fault/regulation status |
| `0x2630..0x2639`, `0x2652..0x2683`, `0x27c3` | `smb1398-charger.c` | RW | `DIV2_CP` control, OVP, protection, and masked `IIN`/`ICHG`/`VOUT` DACs |

## Explicit non-claims

- `synthetic-reference-only = true`
- `analog-power-modeled = false` (no switching, flying-capacitor, or current/voltage regulation loop)
- `thermal-physics-modeled = false` (no die temperature rise or ADC5 IIO coupling)
- No captured physical register dump is embedded; `REVID_SUBTYPE` (`0x23`) is a documented synthetic value.

## Verification

```sh
python3 -B tests/functional/aarch64/test_smb1396_reference.py \
  --qemu /path/to/qemu-system-aarch64 \
  --out /path/to/out
```

Also supports TAP mode (`QEMU_TEST_QEMU_BINARY=... python3 -B tests/functional/aarch64/test_smb1396_reference.py`, 8/8 checks).
