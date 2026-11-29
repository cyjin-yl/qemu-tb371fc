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
