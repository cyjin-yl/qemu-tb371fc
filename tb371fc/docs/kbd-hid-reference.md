# Lenovo TB371FC Keyboard Cover (`hid-over-i2c@60`) Reference Model

Opt-in machine flag: `-machine tb371fc,kbd-hid-reference=on` (default `off`).

## Hardware Contract (TB371FC DTS & Live Android Sysfs)

- **Bus**: Qualcomm SM8250 GENI I2C SE13 (`0x00a94000`, QUPv3 wrapper 1 S5, GIC SPI 358, SMMU SID `0x43`, profile `kbd-hid-bus-v1` / `0x47493239`).
- **I2C Address**: `0x60` (live Android `5-0060` `/soc/i2c@a94000/mouse@60`, mainline DTS `keyboard-cover@60`, `compatible = "hid-over-i2c"`).
- **QOM Path**: `/machine/kbd-hid` (`TYPE_TB371FC_KBD_HID_REFERENCE`, `synthetic-reference-only=true`).
- **TLMM GPIOs**:
  - `GPIO114` (`0x0f972000`): `reset-gpios = <&tlmm 114 GPIO_ACTIVE_LOW>` (physical high deasserts reset).
  - `GPIO108` (`0x0f96c000`): `wake-gpios = <&tlmm 108 GPIO_ACTIVE_HIGH>` (physical high wakes MCU).
  - `GPIO110` (`0x0f96e000`): `interrupts = <110 IRQ_TYPE_LEVEL_LOW>` (driven low while a RESET completion sentinel or synthetic key report is pending in `POWER_ON` state; driven high when idle, sleeping, reset, or detached).

## Modeled Protocol Scope

- **HID over I2C v1.0**:
  - `0x0001` (`wHIDDescRegister`): 30-byte HID descriptor (`bcdVersion=0x0100`, `wVendorID=0x17ef`, `wProductID=0x6175`, `wVersionID=0x0100`, `wReportDescLength=65`, `wMaxInputLength=11`, `wMaxOutputLength=4`).
  - `0x0002` (`wReportDescRegister`): 65-byte USB HID 1.11 boot keyboard report descriptor (Report ID 1, 8 modifier bits, 5 LED output bits, 6 keycode bytes).
  - `0x0003` (`wInputRegister`) and direct I2C read: returns 2-byte `0x0000` RESET sentinel or 11-byte `[0x0b, 0x00, 0x01, mod, 0x00, k0..k5]` input report and clears active-low INT.
  - `0x0004` (`wOutputRegister`) & `0x0005` (`wCommandRegister`): supports `RESET` (`0x01`), `GET_REPORT` (`0x02`), `SET_REPORT` (`0x03`), `SET_POWER` (`0x08`: `ON=0`, `SLEEP=1`), and LED state retention.
- **Attach/Detach & Injection**:
  - QOM `attached` bool (default `true`): setting `false` simulates pogo keyboard detachment (NACKs `0x60`, clears pending state, releases INT high).
  - QOM `inject-key-report` (16 hex chars / 8-byte boot keyboard report): queues an input report and asserts active-low INT on TLMM `GPIO110`.
- **Migration**: `VMState` v1 bound to `TB371FC_KBD_HID_PROFILE_ID` (`0x4b424448`) and `KBD_HID_PROFILE_ID` (`0x47493239`), rejecting `on`/`off` profile mismatches in both directions.

## Explicit Non-Claims

Does **not** simulate physical pogo-pin power delivery, MCU firmware execution, analog touchpad capacitive sensing, or host keyboard passthrough.
