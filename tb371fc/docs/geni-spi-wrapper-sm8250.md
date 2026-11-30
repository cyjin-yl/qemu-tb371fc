# GENI wrapper 2 common version reference

This extends the SPI reference master with the common wrapper interface reached
by the original driver's hardware preparation path. It is enabled by the same
`geni-spi-reference=on` option. The board maps only the four bytes at
`0x008c0004`; the surrounding wrapper resource remains unimplemented.

## Source contract and reused implementation

The fixed downstream helper is
[`drivers/platform/msm/qcom-geni-se.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/platform/msm/qcom-geni-se.c),
Git blob `032143296522fdc9696d173e7840b8484922caa3`.
Apart from mapping and unmapping, its only access through
`geni_se_dev->base` is the read of `QUPV3_HW_VER` in
`geni_se_qupv3_hw_version`. The corresponding fixed
[`include/linux/qcom-geni-se.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/linux/qcom-geni-se.h)
defines the offset as `0x4`. The helper decodes major bits 31:28, minor bits
27:16, and step bits 15:0. No other wrapper register behavior is inferred from
the size of its device-tree resource.

The implementation follows the existing
[HS UART wrapper view](../../hw/char/qcom-geni-uart.c): a bounded read-only
version word qualified by the two AHB clocks and the shared reset. The HS UART
maps a different wrapper at `0x009c0004`, so there is no alias or competing
owner. Existing UART/I2C state, configuration and migration layouts are not
changed. The SPI controller supplies region 1 using its existing clock/reset
inputs and existing build configuration.

## Explicit reference version

The value is `0x20050000`, meaning **2.5.0**. This is a reference personality,
not a captured hardware value. Linux v6.12 names exactly this encoding
`QUP_SE_VERSION_2_5` in
[`include/linux/soc/qcom/geni-se.h`](https://github.com/torvalds/linux/blob/v6.12/include/linux/soc/qcom/geni-se.h),
Git blob `2996a3c28ef3eb289ba9c3bd9a286e483bb0a997`. The existing HS UART
reference uses the same version. These sources establish the encoding and a
consistent emulator profile; they do not establish the physical tablet's
silicon revision.

| Access condition | Behavior |
|---|---|
| Aligned 32-bit read, both AHB clocks running, reset released | Returns `0x20050000` |
| Serial-engine clock stopped, both AHB clocks still running | Version remains readable |
| Either AHB clock stopped, or shared wrapper reset held | Memory transaction error |
| Write, subword access, unaligned access | Memory transaction error; no mutable version state |
| Address before or after the four-byte mapping | Remains unmapped |

The version word describes a wrapper configuration, so it has no transfer
timer, completion status, IRQ, firmware-loaded flag, or touchscreen response.
Reset release restores access to the same immutable reference value.

## Version-dependent SPI preparation

The fixed
[`spi-geni-qcom.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/spi/spi-geni-qcom.c),
Git blob `6b2fcc8ce50f7ce21eaff0d6bdd81b25974b7677`, keeps oversampling at one
for this version. Its optional sampling branch for version 2.5 and later
updates `SE_GENI_CFG_REG108` at `0x2b0`, `SE_GENI_CFG_REG109` at `0x2b4`, and
`SE_GENI_CFG_SEQ_START` at `0x84`. The optional sideband delay updates bits
21:20 of `0x2b0` and contributes to the pre-command delay at `0x274`.

These SE registers were already part of the SPI controller's strict register
set. The extended fixture now follows those reads and writes explicitly with
synthetic sampling value 3 and sideband delay 2, checks their readback, then
verifies that a command with pre-delay waits for its clocked data before
completion. Configuration retention is modeled; analog sampling and physical
calibration are not claimed.

## Migration and verification

The SPI profile identity changes from `GSP1` (`0x47535031`) to `GSP2`
(`0x47535032`) because the guest-visible reference interface has changed. Its
serialized field order is unchanged. An incoming `GSP1` identity must be
rejected rather than silently accepting the older interface. Existing
off/on board profile checks remain active in both directions.

The updated concentrated fixture retains the complete FIFO, DMA, clock,
reset and migration checks. It adds exact mapping/read-width/read-only
boundaries, separate AHB and serial-clock behavior, version-dependent
configuration and delay, version access after paused migration, and rejection
of the pre-wrapper profile identity.

The earlier [full07 runtime evidence](../evidence/geni-spi-reference-runtime.json)
records 78 passing checks for `GSP1`; its separate native observation stops at
the common version read. That record is preserved.

The extended fixture passed **97 checks** on full08, SHA-256
`e52e6c33e00ae983b9471e9e21d4d3735545c7cd1ef05e038acc1cf03ba1b315`,
in 11.194 seconds. Source, test and binary hashes remained unchanged. Both
actual FIFO/DMA migrations completed, and all eight intentional incoming-load
failures occurred before resumption: five malformed controller states, two
off/on mismatches and one old profile identity. The count also includes four
ordinary and eight intentionally failed process exit checks. Exact check names,
hashes and migration outcomes are in the
[full08 runtime evidence](../evidence/geni-spi-wrapper-runtime.json).

## Unmodified native observation

The same full08 binary progressed beyond the common version read. At guest
time 10.446390 seconds the original driver reported the FIFO parameters. It
then performed three groups of five identification attempts; all fifteen
logged six-byte results were zero. At 10.875757 seconds it reported that the
chip was not identified, and at 10.890214 seconds the SPI device probe failed
with error `-22`.

This matches the fixed SPI
[`nt36532/nt36xxx.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532/nt36xxx.c)
failure path, Git blob `dc4217bac854ebe20695d9f136b46ca7d7296dfe`.
None of the 36 entries in its fixed
[`nt36xxx_mem_map.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532/nt36xxx_mem_map.h)
ID table, blob `b2f48face5e6f49b5b581530c903c3a545a76e3a`, accepts all zero
bytes. Identification failure returns `-EINVAL` and cleans up the allocated
buffers, GPIO setup and mutexes before input-device and interrupt registration.
The subsequent driver-init `finished` message refers to driver registration,
not successful touchscreen identification. This is source-correlated evidence,
not a claim that the source and production binary are byte-for-byte identical.

The next native failure was the RPMh BUS completion timeout in the
`msm_bus_device_late_init` call chain, followed by an init panic at 21.242945
seconds. The native log and receipt hashes are recorded with the runtime
evidence. No touchscreen identity, firmware, touch event or Android userspace
success is supplied by this interface.
