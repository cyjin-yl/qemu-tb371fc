# PM8150-family digital I/O reference

This extension adds a bounded digital register model for the PMIC GPIOs,
power-key/reset-key inputs, and thermal alarm interrupts needed by Linux on
TB371FC. Select it explicitly:

```text
-M tb371fc,spmi-profile=reference
-global qcom-spmi-pmic-arb.io-reference=on
```

The default remains off. It works independently of `usb-reference`; enabling
both preserves the existing RTC, ADC and USB APIDs. There are no board-file,
device-tree, driver timeout, firmware, CPU or DSP-ready changes.

## Observed failure and source contract

The native Linux run after the USB and GPU-parent corrections still reports
four `qcom-spmi-gpio ... read 0x4 failed` probes (SID 0/2/4/a), three thermal
IRQ translations for peripheral 0x24, and power-key/reset-key IRQ translations
for SID 0 peripheral 0x08. Its raw serial is 251,764 bytes, SHA-256
`9f99a2b51236c8074a978e6826ee2f24f8e73145395f6668994b3d22251166f4`.
RTC and ADC probes already succeed in that run. They are not reimplemented.

On baseline QEMU `6af27223cc5c7b2d5595c443702405bf2d26bff9`, those GPIO,
PON and thermal PPIDs have no APID entries. Linux's v5 lookup returns
`-ENODEV` before a GPIO type read or IRQ transaction reaches a peripheral.
Adding only a table entry would expose further missing register/IRQ behavior;
this extension supplies the digital endpoints as well.

The register definitions and driver sequences are from the actual Linux
6.12.114 build's `drivers/spmi/spmi-pmic-arb.c`,
`drivers/pinctrl/qcom/pinctrl-spmi-gpio.c`,
`drivers/input/misc/pm8941-pwrkey.c`, and
`drivers/thermal/qcom/qcom-spmi-temp-alarm.c`. Source ranges of interest are
GPIO populate/config/get and parent IRQ translation; PON revision/subtype,
pull/debounce and RT status; thermal identity, state, shutdown/alarm control;
and the arbiter's mask/unmask/ACK sequence.

| Actual Linux source | SHA-256 |
| --- | --- |
| `pinctrl-spmi-gpio.c` | `1740c07e5232519813f5277cd762da2e9bf021baa48630b62985fd30c4328e9a` |
| `spmi-pmic-arb.c` | `00627b9e861efcd6e9e5d2e99066910add9ab0edc8cadffdfe7f501f461a6efb` |
| `pm8941-pwrkey.c` | `a6294dcb20e933aa7d8f2a878283111e5ac9b592575e393455d4ed624655df20` |
| `qcom-spmi-temp-alarm.c` | `f5793935629e46ce1bdcece4396e3f77ec787f46f940f69c9f731e2af0a0cd6c` |

The original Android evidence in
`tb371fc/evidence/power-topology-20261123/android-spmi-gpio-bindings.json`
establishes device binding and chip counts only. It contains no GPIO values,
APID ownership, per-pad subtype or reset-register capture. This model does
not convert those software observations into claims of measured registers.

## Explicit profile and register behavior

APIDs 0–20 retain their original meaning. The new range is fixed:

| APIDs | PPIDs | Digital endpoint |
| --- | --- | --- |
| 21–30 | 0x0c0–0x0c9 | PM8150 Linux GPIO indices 1–10 |
| 31–42 | 0x2c0–0x2cb | PM8150B Linux GPIO indices 1–12 |
| 43–54 | 0x4c0–0x4cb | PM8150L Linux GPIO indices 1–12 |
| 55–58 | 0xac0–0xac3 | PM8009 Linux GPIO indices 1–4 |
| 59–60 | 0x008, 0xa08 | PM8150 / PM8009 PON |
| 61–63 | 0x024, 0x224, 0x424 | PM8150 / PM8150B / PM8150L thermal alarm |

Each new entry has reference write/IRQ owner EE0. The 38 GPIO register
indices include reserved indices in the mainline driver; this is not a
claim that the tablet has 38 bonded PMIC pads. The captured Android GPIO
counts differ because its driver exposes a compact set. GPIO type 0x10,
MV subtype 0x11, PON GEN2 revision/subtypes and thermal GEN2 revision 1.0
are declared reference identities, not native reset captures.

Each peripheral implements the standard RT status, trigger, high/low
polarity, W1C latch, enable-set/clear, latched status and pending status
registers. GPIO IRQ mask is bit 0; PON uses bits 0 and 1; thermal alarm
uses bit 0. Unsupported interrupt bits are rejected. Peripheral latches
and the arbiter latch remain separate; the Linux arbiter-first,
peripheral-second ACK order is exercised.

GPIO supports normal digital input, output and bidirectional modes;
configuration readback; two reference voltage-source selections; pull
configuration; push-pull, open-drain and open-source output enables;
and master enable. `gpio-out` and `gpio-oe` are separate output wires, so
release/high-impedance is not treated as driving low. An explicitly
connected `gpio-in` input overrides a passive pull. An otherwise
unconnected pull-up resolves high, pull-down resolves low, and an
unconnected floating input reads a documented deterministic zero.
No analog voltage, current or signal timing is inferred from those fields.
Alternate mux/DTEST sources and analog passthrough are unimplemented and
rejected; their writes do not silently succeed.

PON `pon-in` wires represent the active digital power/reset-key states.
They are initially inactive and no event is scheduled until an input
changes. GEN2 debounce uses `2^DBC_CTL / 16384` seconds; a bounce back to
the accepted state cancels the pending transition. The two key bits are
independent. Reset/power-control bytes are retained but do not cause a
host reset or manufacture a physical PMIC power action.

Thermal `thermal-state` wires supply three bits per PMIC corresponding
to the GEN2 digital status field. Independent `thermal-alarm-in` wires
supply each alarm level; changing status alone does not create an event.
The model does not calculate a die temperature, invent an ADC conversion
or perform physical shutdown. The alarm input and alarm-enabled condition
drive the IRQ. Any fallback
temperature reported by a guest driver remains that driver's policy;
it is not a measurement provided by this model.

## Transactions, reset and migration

The arbiter retains its real delayed transaction path, observer EE checks,
write ownership checks and strict failure status. Every byte and value of
an I/O write is validated before any mutation, including writes spanning
a valid and invalid register. Failed reads publish no partial/stale data.
Read-only identity, unknown offsets, unsupported mux modes and invalid
bitfields remain failures.

Cold reset clears configuration, IRQ routing/latches and debounce timers.
External GPIO, PON and thermal input wires survive; GPIO input buffers and
thermal alarm generation are disabled until configured again. Migration
preserves GPIO configuration/input connection state, per-peripheral IRQ
state, thermal digital input and in-flight PON debounce deadlines. The
arbiter profile key includes the explicit I/O mode, so a destination with
a different profile cannot silently accept the stream. No compatibility
with an older binary lacking this child device is claimed for enabled I/O.

## Focused verification

`tb371fc/tests/test_pm8150_io.py` reuses the existing SPMI/QTest and migration
helpers. It checks the Linux probe reads and exact map, independent groups,
direction/pull/open-drain behavior, edge/level IRQ and second owner-status
word, sparse access and atomic rejection, actual debounce/bounce behavior,
externally supplied thermal state, reset, disabled/foreign-owner negatives,
pending-state migration and rejection when the destination lacks the model.

```sh
python3 tb371fc/tests/test_pm8150_io.py --qemu /path/to/qemu-system-aarch64 --out /short/new/io-result
python3 tb371fc/tests/test_spmi_pmic_arb.py --qemu /path/to/qemu-system-aarch64 --out /short/new/spmi-result
```

The new focused suite is separate from the existing 26-case default SPMI
suite. Source parsing alone is not a model-execution result. Actual test
and Linux runtime outcomes must be recorded against the resulting binary.
This extension makes no DSP firmware-execution, primary-backlight transfer,
rendered-display or physical-tablet claim.
## Board-level options, PON reboot-mode, PS_HOLD S2 policy and Volume-Up handoff

First-class machine properties expose the digital PMIC I/O extensions without
requiring `-global` overrides (while keeping `-global qcom-spmi-pmic-arb.io-reference=on`
fully compatible when machine flags remain `off`):

```text
-M tb371fc,spmi-profile=reference,pmic-io-reference=on,pon-pshold-reference=on,volume-up-handoff-reference=on
```

All three machine flags default to `off` and are immutable after machine
creation:

- `pmic-io-reference=on` requires `spmi-profile=reference` and enables `/machine/spmi/io`
  across APIDs 21–63. Both PON endpoints (`P_PON_A` at `0x008`, GEN2 shift 1;
  `P_PON_D` at `0xa08`, GEN1 shift 2) additionally implement full 8-bit R/W on
  `PON_SOFT_RB_SPARE` (`0x8f`) per upstream Linux 6.12.114
  `drivers/power/reset/qcom-pon.c` and `sm8250-lenovo-tb371fc.dts`
  `reboot-mode` cells (`recovery = 0x01`, `bootloader = 0x02`, `rtc = 0x03`,
  `dm-verity = 0x04`, `kpoc = 0x05`). Non-PON peripherals continue to fail
  accesses at `0x8f` atomically.
- `pon-pshold-reference=on` requires `pmic-io-reference=on` and wires
  `/machine/pshold` (`ps-hold`) to `/machine/spmi/io` (`ps-hold-in`). When
  primary `P_PON_A` (`0x008`, matching read-only `TB371FC` DT
  `/soc/qcom,spmi@c440000/qcom,pm8150@0/qcom,power-on@800` `qcom,system-reset`)
  sets `PON_PS_HOLD_RST_CTL2` (`0x5b`) bit 7 (`S2_RESET_EN`) and `PS_HOLD`
  transitions `1 -> 0`, `PON_PS_HOLD_RST_CTL` (`0x5a` low nibble) dispatches:
  `0x01` (`WARM_RESET`) and `0x07` (`HARD_RESET`) issue a guest system reset
  while retaining `PON_SOFT_RB_SPARE` (`0x8f`); `0x08` (`DVDD_HARD_RESET`)
  issues a guest system reset and clears `0x8f`; `0x04` (`SHUTDOWN`) and
  `0x05` (`DVDD_SHUTDOWN`) issue guest power-off; unsupported 4-bit S2 codes
  log `LOG_UNIMP` and increment `pshold-rejected-count` without fabricating a
  reset or shutdown. Secondary `P_PON_D` (`0xa08`, `pm8009@a` without
  `qcom,system-reset`) remains isolated from host lifecycle actions, and host
  cold `system_reset` clears `0x8f`.
- `volume-up-handoff-reference=on` requires `pmic-io-reference=on` and seeds
  `PM8150 GPIO6` (`PPID 0x0c5`, reference APID 26) on reset to digital input
  (`0x40 = 0x00`), `VIN1` (`0x41 = 0x01`), 30 uA pull-up (`0x42 = 0x00`),
  normal function (`0x44 = 0x00`), low digital drive (`0x45 = 0x01`), and
  master enable (`0x46 = 0x80`), resolving `RT_STS` (`0x10`) high (`0x01`)
  when unpressed and low (`0x00`) when active-low `gpio-in[5]` is asserted.
  This matches read-only `TB371FC` DT `/soc/gpio_keys/vol_up`
  (`gpios = <&pm8150_gpios 6 GPIO_ACTIVE_LOW>`, `bias-pull-up`,
  `power-source = <1>`) and observer-only SPMI clients such as `UniXNU`
  `Tb371fcButtons`.

Read-only `TB371FC` (`owner-android-observation`) `/proc/interrupts` shows
production firmware assigns non-sequential SPMI APIDs (`0x008` -> APID 13,
`0x0c5` -> APID 25, `0x024/0x224/0x424` -> APIDs 14/43/75); QEMU's `21–63`
mapping remains an explicit `synthetic-reference` table discovered dynamically
via `CORE + 0x900 + 4 * apid`.

## Opt-in captured-slice measurements

`-M tb371fc,...` adds a default-off `spmi-captured-slice-reference=on` option
(requiring `spmi-profile=reference`, `pmic-io-reference=on` and
`adc5-reference=on`). The default reference identities above remain declared
assumptions; captured-slice carries the measured clean-room handoff values
from [`docs/tb371fc-real-silicon-handoff-deltas.md`](../../docs/tb371fc-real-silicon-handoff-deltas.md)
section 2:

- `P_PON_A` moves to measured APID `13`, revision bytes `0x00.0x11`, type
  `0x01` (not the reference `0x08`), subtype `0x04`, and measured handover
  `RT_STS` `0x04`. The model reports that measured bit 2 on PON_A RT_STS
  while key bits 0 and 1 remain live through `pon-in`; no extra IRQ source is
  claimed for bit 2. Secondary `P_PON_D` keeps its reference identity/APID.
- `PM8150 GPIO6` moves to measured APID `25`, revision `0x02.0x01` at
  byte offsets `0x00/0x01`, with measured handover `mode=0x00`, `en=0x80`
  and `rt=0x01`. Captured-slice seeds the GPIO6 reset configuration to the
  same digital input / VIN1 / pull-up state as the volume-up handoff even
  when `volume-up-handoff-reference` is off; external `gpio-in[5]` still
  overrides it. Other GPIO pads retain reference revision behavior (offsets
  `0x00/0x01` fail) and default configuration.
- The IO child profile id gains bit `2` (`0x4`) in captured mode, and the
  machine `tb371fc/pmic-io-reference-config` gains bit `4`; reference profile
  ids and migration streams are unchanged when the option is off. Captured
  APID collisions/aliases are resolved in
  [`spmi-pmic-arb.md`](spmi-pmic-arb.md#opt-in-captured-slice-profile).

`vmstate_io` version 2 (`11,408` payload bytes) and machine section
`tb371fc/pmic-io-reference-config` serialize the profile bits, `PS_HOLD` input
state and lifecycle counters, rejecting mismatched profiles or 1-bit stream
corruptions during incoming load.

```sh
python3 tb371fc/tests/test_pm8150_pon_lifecycle.py --qemu /path/to/qemu-system-aarch64 --out /short/new/pon-lifecycle
```
