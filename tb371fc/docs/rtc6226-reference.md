# Richwave RTC6226 FM Radio Tuner (`rtc6226-reference`)

Opt-in machine property `-machine tb371fc,rtc6226-reference=on` (default `off`)
enables SM8250 GENI SE15 (`0x00884000`, QUPv3 wrapper 2 S1, SPI 583) and
attaches the `rtc6226-reference` synthetic-reference FM radio tuner endpoint at
7-bit I2C address `0x64` (`/machine/rtc6226`), matching the live physical
TB371FC stock binding alongside quad `tfa9894@34..37` and optional
`nb7vpq904m@1c`.

## Wire & Register Contract (`drivers/media/radio/rtc6226/`)

- **I2C framing**: 8-bit register pointer + 16-bit big-endian data (`[reg, hi, lo]`
  on write; `[reg]` + `2 * N` big-endian bytes on read with auto-incrementing
  register pointer, supporting both single-register 2-byte reads and
  `rtc6226_get_all_registers()` 32-byte burst reads across `0x00..0x0f`).
- **Registers**:
  - `0x00 DEVICEID`: reads `0x1688`; writing `0x16aa` performs soft-reset to POR
    (`soft-resets++`, `core-enabled=false`), and writing `0x96aa` boots the
    digital core (`wakeups++`, `core-enabled=true`).
  - `0x01 CHIPID` (RO): `0x1120` (synthetic RTC6226 revision 4 in bits `[15:10]`).
  - `0x02 MPXCFG` (RW): `DIS_SMUTE`, `DIS_MUTE`, `MONO`, `DEEM`, `VOLUME`.
  - `0x03 CHANNEL` (RW): setting `TUNE (0x8000)` while core-enabled & powered
    latches `CH (0x7fff)`, raises `STATUS.STD (0x4000)` + `STATUS.SI (0x0400)`
    (stereo when `!MPXCFG.MONO`), and increments `tune-count`; clearing `TUNE`
    clears `STATUS.STD`.
  - `0x04 SYSCFG` (RW): `RDSIRQEN`, `STDIRQEN`, `DIS_AGC`, `RDS_EN`.
  - `0x05 SEEKCFG1` (RW): setting `SEEK (0x8000)` while powered advances or
    decrements the synthetic tuned channel per `SEEKUP (0x4000)`, raises
    `STATUS.STD`, and increments `seek-count`; clearing `SEEK` clears `STATUS.STD`.
  - `0x06 POWERCFG` (RW, POR `0x4000` disabled): setting `DISABLE (0x4000)`
    clears `ENABLE (0x8000)` and clears `STATUS.STD`/`SI`; setting `ENABLE`
    powers on the tuner.
  - `0x0a STATUS` (RO): derived `STD (0x4000)` and `SI (0x0400)`.
  - `0x0b RSSI` (RO): deterministic synthetic `0x0048` when powered & tuned,
    `0x0000` otherwise.
  - `0x0c..0x0f BA_DATA..BD_DATA` (RO): `0x0000`.
  - `0x07..0x09`, `0x12..0x15`, `0x1c`, and vendor init patch slots `0x40`
    (`0x0038`) and `0x8e` (`0xc100`): 16-bit big-endian RW retention.

## FM Interrupt (`fmint`)

The stock DT binds `fmint-gpio = <&tlmm 51 0>`, and the stock driver requests a
falling-edge interrupt. A completed synthetic tune or seek therefore asserts the
`fmint` output low and latches a TLMM GPIO51 interrupt. The stock handler's write
that clears `CHANNEL.TUNE` or `SEEKCFG1.SEEK` releases `fmint` high; power-down and
soft reset also release it. The output is wired only in the opt-in RTC6226 profile
and remains high when the endpoint is absent or idle.

## SE15 Multi-Slave Coexistence & VMState Isolation

All combinations of `tfa9894-reference` (`0x34..0x37`), `nb7vpq904m-reference`
(`0x1c`), and `rtc6226-reference` (`0x64`) coexist cleanly on GENI SE15 without
changing any existing profile IDs when `rtc6226-reference=off`:

| Enabled SE15 slaves | GENI `profile` | Identity | `attached-slaves` |
|---|---|---|---|
| `rtc6226` only | `rtc6226-bus-v1` | `0x47493246` (`GI2F`) | 1 |
| `tfa9894 + rtc6226` | `se15-tfa9894-rtc6226-bus-v1` | `0x47493247` (`GI2G`) | 5 |
| `nb7vpq904m + rtc6226` | `se15-nb7vpq904m-rtc6226-bus-v1` | `0x47493248` (`GI2H`) | 2 |
| `tfa9894 + nb7vpq904m + rtc6226` | `se15-tfa9894-nb7vpq904m-rtc6226-bus-v1` | `0x47493249` (`GI2I`) | 6 |

The GENI controller supports at most `GENI_I2C_MAX_REF_SLAVES = 8` address-keyed
reference receive endpoints. SE15 uses at most six: four TFA9894 endpoints at
`0x34..0x37`, one NB7VPQ904M endpoint at `0x1c`, and one RTC6226 endpoint at
`0x64`, so the full coexistence profile remains below that bound.

## Verification & Non-Claims

Verified by `tests/functional/aarch64/test_rtc6226_reference.py` (9 AArch64
bare-metal TCG + QMP + VMState migration gates covering default-off isolation,
standalone `GI2F` wakeup/patch/tune/seek/32-byte burst read + migration,
`fmint` falling-edge IRQ through TLMM GPIO51, active READ/WRITE migration at
legal byte-progress boundaries, full 6-slave SE15 `GI2I` coexistence + migration,
pairwise identities, mismatch/corrupted stream rejection, and harness startup /
GDB EOF failure paths).

This endpoint exposes `synthetic-reference-only=true` and explicitly does not
model or claim any of the following:

- RF demodulation or FM baseband recovery;
- antenna reception or RF front-end behavior;
- RDS broadcast frames or RDS decoding;
- I2S PCM audio streaming.
