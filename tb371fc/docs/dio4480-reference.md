# DIO4480 USB2/SBU digital reference endpoint

The new R7 display kernel reaches Fedora login, but its FSA4480 driver reports
`FSA4480 not found` while reading register 0 on GENI SE19, address 0x42. In
Linux 6.12.114 this message means the I2C read failed; the driver does not
compare the returned identity against 0x09. The QEMU bus previously had no
slave at this address.

`-machine tb371fc,dio4480-reference=on` attaches a DIO4480 digital register
endpoint at the observed controller/address, `0x894000 / 0x42`. Acknowledgment
also requires `-global dio4480-reference.firmware-powered=on`, an explicit
reference handoff declaring settled VCC and ENN low. This does not claim that
the board's power supplier or ENN wiring has been measured or modeled.

## Identity and sources

The DIO4480 identity is **0xf1**. The original port's documented 0xf1 read at
0x42 supports selecting this variant for investigation, but it is not a fresh
identity measurement in this change. The physical Android node names the
FSA4480 family. ONsemi FSA4480 has a different documented identity, 0x09;
this implementation never substitutes that value to satisfy a driver.

- [DIO4480 Rev. 1.2 manufacturer data sheet](https://dioo.com/uploads/product/20210601/dafc4c3d5b4e9ae99623913b1a101d30.pdf), register map and descriptions.
- [ONsemi FSA4480 Rev. 4](https://www.onsemi.com/pdf/datasheet/fsa4480-d.pdf), identity comparison and USB2/SBU routing definitions.
- [Original TB371FC port handoff](https://github.com/oproskyrin/TB371FC-6.12/blob/d157b92721fbeeab823f56a677b3593babf3afe6/experimental/community-handoff/README.md), earlier 0xf1 observation.
- [Linux v6.12.114 FSA4480 consumer](https://github.com/gregkh/linux/blob/v6.12.114/drivers/usb/typec/mux/fsa4480.c), probe writes and USB/DP transitions.
- [SM8250 upstream DT](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi), SE19 and QUP wrapper 2 DMA SID **0x63**.

## Implemented behavior

The endpoint implements ID, switch enable/select, derived USB2/SBU status,
slow/delay configuration registers, and software reset. USB2 routing and both
SBU orientations follow the programmed enable and select bits; status is not
a constant success response. Register-pointer writes survive STOP and repeated
START, and data transfers increment the pointer. Writes to ID/status and
unknown registers are rejected without committing them. A reset restores
documented defaults and clears its own command bit.

The controller uses an independent `dio4480-bus-v1` profile. Both FIFO and
SE-DMA use the existing clock, IRQ and SMMU implementation. DMA is connected
through wrapper 2 SID 0x63. Receive preflight refuses unsupported register
bytes before QEMU's byte-only I2C receive callback can fabricate a value.
Default-off buses keep their existing profile and have no new slave.

Audio/SENSE routes, automatic jack/moisture detection, overvoltage events,
analog transfer characteristics and physical display output are outside this
endpoint. Writes that activate L/R audio paths are rejected based on the
combined enable/select registers; disabled L/R selections may be retained.
The same invariant is checked when loading migrated state. MIC/AGND/SENSE
enable and automatic-detection requests are rejected.

Timing configuration bytes are retained as raw latches, not simulated analog
timing. In particular, the actual Linux 6.12.114 FSA4480 probe writes zero to
MIC slow-turn-on register 0x0a, while DIO4480 Rev. 1.2 describes this value as
**Not Valid**. The endpoint retains zero with slow turn-on disabled, reports
`mic-slow-setting-valid=false`, and never claims this is a valid DIO timing
configuration. `analog-timing-modeled` is always false. Values 251–255 remain
rejected for the slow-turn-on registers. This distinction allows the original
driver's digital probe sequence to be observed without validating its analog
initialization on DIO hardware. A successful component test or Linux probe
does not establish a working physical USB-C/DisplayPort connection.

## Verification

Run the actual board/controller/endpoint fixture with a built binary:

```sh
python3 tb371fc/tests/test_dio4480_reference.py \
  --qemu /path/to/qemu-system-aarch64 --out /new/result-directory
```

It checks the explicit power handoff, reset values, Linux's probe sequence,
USB2 and both SBU orientations, sequential/repeated-START transfers, rejected
accesses, reset, nonidentity DMA through SID 0x63, and idle/active-write
migration. The fixture creates and normally reaps only its own QEMU children.
It does not execute a guest CPU or claim physical hardware output.

## Native Linux comparison and unresolved integration risk

A bounded 240-second comparison used the same frozen build, R7 Image,
device tree, native-display initramfs and Fedora root filesystem. The guest
kept 8 GiB and 8 vCPUs; each container used a 2-CPU quota and 2560 MiB cap.
This cap differs from the older native03 run's 10 GiB limit, but neither
member of this new pair hit a memory limit or OOM.

With the endpoint enabled, Linux reported `probe of 19-0042 returned 0`.
The model observed 23 transmitted bytes, one received byte and 11 register
writes, matching the original probe sequence. The final USB status was 5;
the invalid MIC slow-zero setting remained explicitly identified.

The enabled run reached systemd's SELinux initialization but did **not**
reach a login prompt within the window. The disabled control returned the
original `FSA4480 not found` error, then reached multi-user.target and a
login prompt. Both runs received QMP quit acknowledgments, exited zero,
were reaped, and left input metadata unchanged. An exit status of zero
therefore describes normal observation cleanup, not successful guest boot.

The enabled run's final CPU0–7 PCs map to `cpu_do_idle+0xc`; this observation
alone does not establish a broken timer or explain the difference. The
disabled control ended at __arm_smccc_smc+0x8 after reaching login. The
single pair leaves an unresolved integration risk when the endpoint is
enabled. GIC pending/enable/wake registers and a direct guest clock were not
captured in these runs; they should be collected in the next combined
observation. The component's 11 passing checks do not replace this native
integration work. Type-C/display-bridge readiness and physical output
remain unverified. See `native-comparison.json` beside the component
receipt for frozen input hashes, serial evidence and cleanup results.
