# Opt-in ON Semi NB7VPQ904M GENI I2C15 Reference Endpoint (`nb7vpq904m-reference`)

## Summary

`-machine tb371fc,nb7vpq904m-reference=on` enables `GENI SE15` (`0x00884000`,
QUPv3 wrapper 2 S1, GIC SPI 583, SMMU SID `0x63`) and attaches the ON Semi
`NB7VPQ904M` USB Type-C / DisplayPort Alt Mode linear redriver synthetic-reference
endpoint at I2C address `0x1c` (`/machine/nb7vpq904m`), matching mainline Linux
6.12 `sm8250-lenovo-tb371fc.dts` (`&i2c15` `onnn,nb7vpq904m@1c`).

Note: On the live physical `TB371FC` board, `SE9 @ 0x28` (`hq_redriver,ps5169`,
already modeled via `ps5169-reference`) is the fitted and bound USB-C/DP
redriver, whereas `SE15 @ 0x1c` (`onnn,nb7vpq904m`) is unbound on live hardware
(Kona QRD DT remnant) and is provided as an explicit opt-in endpoint for
mainline Linux 6.12 DTS parity alongside quad `tfa9894@34..37`.

## GENI SE15 Profile & Coexistence Contract

| Machine Flags | SE15 `profile` | `reference-identity` | `attached-slaves` | Attached I2C Addresses |
| --- | --- | --- | --- | --- |
| Default (`off`) | `disabled` | `0x47493231` (`GI21`) | `0` | none |
| `geni-i2c-enabled=on` | `empty-bus-v2` | `0x47493232` (`GI22`) | `0` | none |
| `tfa9894-reference=on` | `tfa9894-bus-v1` | `0x47493238` (`GI28`) | `4` | `0x34..0x37` (unchanged) |
| `nb7vpq904m-reference=on` | `nb7vpq904m-bus-v1` | `0x47493241` (`GI2A`) | `1` | `0x1c` |
| `tfa9894-reference=on,nb7vpq904m-reference=on` | `se15-tfa9894-nb7vpq904m-bus-v1` | `0x47493242` (`GI2B`) | `5` | `0x1c`, `0x34..0x37` |

## Register Map (`drivers/usb/typec/mux/nb7vpq904m.c`, `max_register = 0x1f`)

- `0x00` `GEN_DEV_SET_REG` (RW, POR `0xfb`): `CHIP_EN` (bit 0), `OP_MODE` (bits
  3:1: `0=DP_CC2`, `1=DP_CC1`, `2=DP_4LANE`, `5=USB`), `CHNA..D_EN` (bits 4..7).
- `0x01/0x03/0x05/0x07` `EQ_SETTING_REG(0..3)` (RW, POR `0x00`).
- `0x02/0x04/0x06/0x08` `OUTPUT_COMPRESSION_AND_POL_REG(0..3)` (RW, POR `0x00`).
- `0x09` `AUX_CC_REG` (RW, POR `0x02`: disconnected / USB safe; `0x00` normal
  DP AUX; `0x01` reverse DP AUX).
- `0x0a..0x16` reserved (RO `0x00`; writes ignored, non-zero rejected by VMState).
- `0x17` `CHIP_VERSION_REG` (RO `0x01`; writes ignored, mutated value rejected
  by VMState).
- `0x18/0x1a/0x1c/0x1e` `FLAT_GAIN_REG(0..3)` (RW, POR `0x00`).
- `0x19/0x1b/0x1d/0x1f` `LOSS_MATCH_REG(0..3)` (RW, POR `0x00`).
- `>= 0x20` out of range (NACK).

## Scope and Non-Claims

- `synthetic-reference-only = true`, `analog-signal-modeled = false`,
  `dp-aux-phy-modeled = false`.
- Models strictly the digital 8-bit register pointer + 8-bit register I2C
  storage contract, `VMStateDescription` v1 serialization (`NB79` /
  `0x4e423739`), cross-profile rejection across `GI21`/`GI22`/`GI28`/`GI2A`/`GI2B`,
  and standalone + SE15 coexistence with quad `TFA9894`.
- Does not emulate high-speed USB 3.2 / DisplayPort 1.4 analog equalization,
  eye margins, SBU/AUX electrical waveforms, or Type-C CC orientation detection.
