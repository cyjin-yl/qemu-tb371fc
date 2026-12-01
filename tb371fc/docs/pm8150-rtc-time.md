# PM8150 RTC time source

The PM8150 RTC is available with `spmi-profile=reference,usb-reference=on`.
The existing default `rtc-epoch=0` is a stopped, deterministic counter for
device tests. Linux can register that device but initially reads 1970.

For an operating-system boot, select QEMU's configured time explicitly:

```sh
-global qcom-pm8150-usb.rtc-use-qemu-time=on \
-rtc base=utc,clock=vm
```

This starts the 32-bit RTC counter at QEMU's initial time. The standard
`-rtc base=utc|localtime|YYYY-MM-DDTHH:MM:SS` setting supplies the initial
date, and `clock=vm|host|rt` selects its clock. `clock=vm` pauses with the
guest and is useful for repeatable TCG runs. The host and real-time clocks
advance independently of virtual CPU time. RTC alarms have their own timer;
USB, ADC and charger commands retain their existing virtual clock.

In this mode, system reset preserves the RTC counter, fractional phase,
enable state, programmed alarm and its pending source. It still resets the
SPMI arbiter, so software must re-enable interrupt routing. This models a
battery-backed reference domain, rather than a captured PMIC power-on state.
Guest time programming continues to use the Linux low-byte commit sequence.

The default fixed-epoch profile retains its original reset behavior.
A nonzero `rtc-epoch` is rejected with `rtc-use-qemu-time=on`. Dates outside
the unsigned 32-bit seconds range are rejected instead of silently wrapping.

Migration carries the actual programmed RTC state, rather than the
destination's initial date. A different initial `-rtc base` is therefore
allowed, while a different clock source or fixed-epoch/automatic mode is
rejected. Host monotonic clock origins are rebased on load. Existing fixed
epoch migration field order is unchanged.

The integration test drives actual SPMI transactions, reset, interrupt
acknowledgement and QEMU migration:

```sh
python3 tb371fc/tests/test_pm8150_rtc_time.py --qemu /path/qemu-system-aarch64 --out /tmp/pm8150-rtc
python3 tb371fc/tests/test_usb_reference.py --qemu /path/qemu-system-aarch64 --out /tmp/usb-reference
```

Primary contracts:

- [QEMU RTC options](https://www.qemu.org/docs/master/system/qemu-manpage.html),
  `-rtc` base and clock semantics.
- QEMU `hw/rtc/pl031.c`, for the shared `rtc_clock` and
  `qemu_get_timedate()` time-source interfaces.
- Linux `drivers/rtc/rtc-pm8xxx.c`, for PM8941-compatible counter and alarm
  registers and the PM8150 low-byte programming sequence.

The tests establish the virtual time-source and interrupt behavior. They do
not establish physical crystal accuracy, battery retention or tablet wake.
