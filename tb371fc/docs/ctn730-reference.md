# Opt-in NXP CTN730 GENI I2C1 WLC-Host Stylus Charger Endpoint (`ctn730-reference`)

## Summary

`-machine tb371fc,ctn730-reference=on` enables `GENI SE1` (`0x00984000`,
QUPv3 wrapper 0 S1, GIC SPI 602, SMMU SID `0x5a3`, profile `ctn730-bus-v1` /
`0x47493243` `GI2C`, `slave_count = 1`) and attaches the NXP `CTN730` NFC
Wireless Charging Transmitter (WLC-Host) synthetic-reference endpoint at I2C
address `0x28` (`/machine/ctn730`), matching the live physical `TB371FC`
Round 7/8 verified binding (`0-0028` / `/soc/i2c@984000/ctn730@28`, `nxp,ctn730`).

## TLMM GPIO Wiring (Verified Live TB371FC Round 7/8 DT)

| Signal | TLMM GPIO | MMIO Offset | Polarity | Behavior |
| --- | --- | --- | --- | --- |
| `enable-gpios` | `GPIO160` | `0x0f1a0000` (West tile) | `GPIO_ACTIVE_HIGH` | Must be driven HIGH (`1`) to power CTN730; LOW/undriven NACKs `0x28` |
| `reset-gpios` | `GPIO84` | `0x0f954000` (North tile) | `GPIO_ACTIVE_HIGH` | Driven HIGH (`1`) holds chip in hardware reset (NACKs `0x28`, clears state); LOW (`0`) releases |
| `interrupts` | `GPIO111` | `0x0f96f000` (North tile) | `IRQ_TYPE_LEVEL_HIGH` | Driven HIGH (`1`) while response/event queue is non-empty; LOW (`0`) when drained |

## WLC-Host I2C Framing (`driver/nfc/ctn730.h`)

- Header byte 0: `[7:6] message_type` (`0=CMD`, `1=RSP`, `2=EVT`) | `[5:0] instruction`.
- Header byte 1: payload length; bytes `2..`: payload.
- Supports both split 2-byte header + N-byte payload I2C reads (exact ChromiumOS
  `ctn730.c` flow) and single `(2+N)`-byte reads.
- Implements `WLC_HOST_CTRL_RESET` (`0x00`: Normal & Download modes + boot/reset
  `EVT`), `WLC_HOST_CTRL_BIST` (`0x06`), `WLC_CHG_CTRL_ENABLE` (`0x10`, 16-bit
  polling interval), `WLC_CHG_CTRL_DISABLE` (`0x11`), `WLC_CHG_CTRL_CHARGING_INFO`
  (`0x15`), and QOM runtime stylus simulation (`pen-docked`, `pen-battery-percent`)
  emitting `DEVICE_STATE`, `CHARGING_STATE`, and `CHARGING_INFO` events.

## Scope and Non-Claims

- `synthetic-reference-only = true`, `rf-field-modeled = false`,
  `nfc-firmware-modeled = false`.
- Default `off` preserves `SE1` (`disabled` / `GI21`, `empty-bus-v2` / `GI22`)
  with zero wire-stream changes.
- Does not model 13.56 MHz NFC RF carrier, inductive power transfer, foreign
  object detection physics, or NXP Cortex-M0 firmware execution.
