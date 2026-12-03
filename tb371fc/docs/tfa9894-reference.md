# Opt-in Quad NXP TFA9894 GENI I2C15 Reference Endpoint (`tfa9894-reference`)

## Summary

`-machine tb371fc,tfa9894-reference=on` enables `GENI SE15` (`0x00884000`,
QUPv3 wrapper 2 S1, GIC SPI 583, SMMU SID `0x63`, profile `tfa9894-bus-v1` /
`0x47493238`, `slave_count = 4`) and attaches four `tfa9894-reference` I2C
endpoints matching the verified `TB371FC` Android `4.19` DT
(`/soc/i2c@884000/tfa98xx@34..37`) and mainline `sm8250-lenovo-tb371fc.dts`
(`&i2c15` `amplifier@34..37`):

| Channel | QOM Path | I2C Address | TLMM Reset GPIO | Polarity |
| --- | --- | --- | --- | --- |
| Primary Left | `/machine/tfa9894-34` | `0x34` | `GPIO115` (`0x0f973000`) | `GPIO_ACTIVE_HIGH` |
| Primary Right | `/machine/tfa9894-35` | `0x35` | `GPIO117` (`0x0f975000`) | `GPIO_ACTIVE_HIGH` |
| Secondary Left | `/machine/tfa9894-36` | `0x36` | `GPIO118` (`0x0f976000`) | `GPIO_ACTIVE_HIGH` |
| Secondary Right | `/machine/tfa9894-37` | `0x37` | `GPIO116` (`0x0f974000`) | `GPIO_ACTIVE_HIGH` |

By default (`tfa9894-reference=off`), `SE15` retains its unmodified legacy/empty
profile and zero `VMState` bytes change.

## Scope and Non-Claims

- `synthetic-reference-only = true`, `analog-audio-modeled = false`,
  `dsp-firmware-modeled = false`.
- Implements 8-bit register pointer + 16-bit big-endian I2C transfers,
  `REVISIONNUMBER` (`0x03` = `0x1a94`), `SYS_CONTROL0..2` (`0x00..0x02`) with
  `I2CR` self-clearing software reset, `STATUS_FLAGS0` (`0x10`),
  `STATUS_FLAGS4` (`0x14` `MANSTATE` `0/1/6/9`), `R25C` (`0xf5` = `0x1f40`),
  256x16-bit deterministic register storage, active-high TLMM hardware reset,
  and strict `VMStateDescription` v1 migration checks.
- Does not emulate analog speaker output, TDM PCM streaming, or CoolFlux DSP
  firmware execution.
