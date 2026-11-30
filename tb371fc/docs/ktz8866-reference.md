# KTZ8866 digital endpoint and SE5/SE11 byte transport

## Observed blocker and scope

The native Linux run at QEMU source 97a1ee49 reached both DSI host probes,
MDSS and systemd. Its primary backlight probe then returned ENXIO at
5-0011. SE5 and SE11 were still the explicit empty-bus GENI profile:
address commands set FAILURE | NACK before any payload byte was sent.
The secondary driver's successful probe did not prove a transfer: its
probe does not write when the shared primary backlight is absent.

This change adds the optional machine property
`ktz8866-reference=on`. It creates two independent I2C slaves at 0x11,
on SE5 (0x994000) and SE11 (0xa8c000). It reuses the existing real GENI
FIFO/SE-DMA byte path. The DMA address spaces use the actual QUP wrapper
SIDs, respectively 0x5a3 and 0x43. Other addresses still receive NACK.
The default-off controller topology, GI21/GI22 behavior and wire fields
are unchanged. The new transport profile identity is GI25 (0x47493235);
the native-SE4 profile already uses GI24.

The supported chip subset is the actual TB371FC Linux driver's three
registers: 0x04, 0x05 and 0x08. Unsupported register selection/data bytes
receive NACK as a **finite reference policy**, not a claim about silicon
reserved-address behavior. Reads are one byte, supporting both combined
write/read and pointer-write followed by repeated START or STOP/read.
No flags, identity with unspecified reserved bits, PWM, LED current,
LCD bias voltage, protection circuit or display pixels are synthesized.

## Source contract

The manufacturer [KTZ8866-04c datasheet](https://kinet-ic.com/uploads/web/KTZ8866/KTZ8866-04c.pdf)
(pp. 17, 25, 26, 28) defines the digital rules implemented here:
HWEN low resets the register bank and disables I2C; the high input must
settle for 150 microseconds. The LSB field is three bits and takes effect
when the MSB register is written. Reset values are 07/FF/3F, with a
2047 brightness code and the backlight enable bit clear. BL_EN bit 7
takes reset priority and self-clears. Accepted write data increments the
register pointer. Data is applied at each acknowledged byte, so an
unsupported later byte does not roll back earlier writes.

The public [stock device-tree capture](https://github.com/cyjin-yl/TB371FC-6.12/blob/main/docs/research/2026-11-23/evidence/android-stock.json)
(blob dc3d20c3c233286b751b9e5534c4849330b08a64) records
`ktz8866,hwen-gpio = <101 54 0>` for both chips; phandle 101 is TLMM.
Both therefore share active-high GPIO54. This is pre-existing passive
capture evidence, not a new physical-device measurement.
The [stock consumer](https://github.com/smith-dog/kernel-tb371fc/blob/c3df39c507c11eebb124224bd34e3ab701b6d1f3/drivers/video/backlight/ktz8866b.c)
also uses pointer-write/read with a STOP between the operations.

The exact native input is Linux v6.12.114 from the R7 build
`r7-rpmh-clock-psci-domain-cf805-01`. Its
`drivers/video/backlight/tb371fc-ktz8866.c` sets a level by writing
(04, level & 7), (05, level >> 3), (08, level ? 7f : 00).
Default level 128 is therefore 04=00, 05=10, 08=7f.
The decoded native DTB SHA256 is
`e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1`.
Its backlight nodes do not declare a VIN regulator or HWEN GPIO. Its
panel display-active pinctrl state drives GPIO54 high. Guest probe
ordering and the backlight supplier link still decide whether this
happens before the first transfer; the model does not pre-assert HWEN.

## Power, transaction and reset boundaries

The board explicitly supplies virtual VIN when this reference profile
is selected. This is a declared digital handoff assumption; it is not an
emulated regulator or an assertion of physical bias power. Both TLMM
GPIO54 output and output-enable/mux qualification are split to both
chips. The endpoint uses out && oe; an undriven HWEN has the documented
internal pulldown. Changing to an alternate function or dropping OE
therefore removes HWEN as well as writing the latch low.

The slave acknowledges its address only after VIN, qualified HWEN and
the 150-microsecond deadline. If virtual time cannot represent the full
interval, the endpoint remains unavailable (ready-at-ns = -1) instead of
overflowing or shortening the wait. An acknowledged address cannot complete
a payload command: GENI remains active until each byte reaches the slave
callback at its clock-derived deadline. FIFO padding is not transmitted.
DMA completion follows successful memory translation, byte reads/writes
and accepted slave operations.

QEMU's ordinary I2C receive callback cannot return an error. The new
reference endpoint therefore binds a per-byte receive qualification
callback. Loss of power or protocol validity before the receive byte
causes a diagnosed **reference RX abort**, FAILURE | GP0 and no receive
byte or completion. This is not called a physical slave data-NACK; in
a physical read the master owns the data acknowledge cycle.

HWEN/VIN loss resets both register and protocol state. QUP reset cancels
its own timers/bus transaction and leaves the external chip's already
acknowledged register writes intact. Software reset affects one chip,
preserves the current acknowledged I2C transaction, and does not add an
undocumented 150-microsecond delay. System reset restores defaults and
restarts qualification without overwriting externally owned pin inputs.

Read-only QOM properties expose the three register values, the **latched
brightness code**, enable configuration bit, accepted byte/write counts,
VIN/HWEN inputs and ready-at-ns. None is an optical brightness, analog
voltage, physical lock or panel-ready result. The two endpoint banks never
mirror writes automatically; the Linux driver is responsible for writing
both.

The ordinary v1 endpoint migration section retains digital state and
checks restored TLMM/VIN inputs, register bounds and the GENI transaction
phase. GI25 guards reject normal profile mismatches through the existing
controller section. No unrelated transport or default-off migration
section is added.

## Verification

Run the component test against a binary built from this source:

```sh
python3 tb371fc/tests/test_ktz8866_reference.py \
  --qemu /absolute/path/qemu-system-aarch64 \
  --out /absolute/path/new-ktz-result-directory
```

The fixture uses actual owned QEMU processes, TLMM/GENI/SMMU MMIO, virtual
clock advancement and I2C callbacks. It covers the 150-microsecond boundary,
FIFO starvation/padding, the exact Linux initialization, independent
halves, shadow latching, reset priority, partial writes, pointer reads,
unknown addresses/registers, pin/mux/VIN loss, mapped and faulting DMA,
QUP cancellation, ordinary migration and the default-off empty bus.

### Recorded component result

The [2026-11-30 receipts](../evidence/ktz8866-20261130-91bf/README.md)
record a complete build and **20/20 passing component checks** in 8.451301 s.
The compiled production source is
`739b2ec474a4300897dee7ac8018a0702a23036b`; its 70,535,848-byte binary is
SHA256 `ddd50c108721ab7d3879cefc83a488cfc8f184f2dedcaaa470d217b511526b61`.
The test file used for run03 was then committed as `9eb4b987` and imported
unchanged as `ad8cd4e2`. The test-source digest was recorded after execution.
Neither the test fix nor these receipts claim a newly compiled binary.

The test includes real idle migration and migration after the pointer byte
was acknowledged (`tx-progress=1`), followed by exactly one remaining data
byte. Both actual QUP wrapper reset routes work when only the KTZ machine
property enables the two engines. A startup interval that would exceed
INT64_MAX leaves the endpoint unavailable. All five owned QEMU fixtures
exited 0 and were actually waited for and reaped.

Two earlier attempts corrected test isolation: run01 left the intentional
SE5 fault pending in the context shared with SE11; run02 incorrectly expected
FSR to become zero after W1C. Run03 verifies fault address 0x30000 and
`FSR=0x402 -> 0x400`, preserving the read-only AArch64 FORMAT bit. These fixes
change only the test. The final component result is
[qtest.json](../evidence/ktz8866-20261130-91bf/qtest.json).

### Native02: backlight and panel probe complete

The same binary then ran the unchanged research7 Linux kernel, initrd,
DTB and rootfs for 240.396559 seconds. The only added hardware profile was
`ktz8866-reference=on`; output paths changed for the new run. The input
digests were reused from earlier preflight, with matching file metadata
before and after the run. Native02 did not freshly hash these input files.
Exact arguments and input identity notes are in the
[native receipt](../evidence/ktz8866-20261130-91bf/native-linux.json).

Linux drove GPIO54 itself. Its final CTL/IO pair was `0x201` / `0x3`, which
selects GPIO output with OE asserted and a high latch/readback. Both KTZ
endpoints changed from HWEN low, unavailable and zero writes to ready with
`04=00`, `05=10`, `08=7f` and latched code 128. Each endpoint recorded **6
register writes and 12 TX bytes**, matching its GENI controller's accepted
TX byte count. The native driver used **FIFO**; both DMA byte counts stayed
zero. Translated DMA was validated by the separate component fixture.

| Native event | Guest time |
|---|---:|
| Primary 5-0011 probe returned 0 | 110.485967 s |
| Secondary 11-0011 probe returned 0 | 110.999058 s |
| Panel ae94000.dsi.0 probe returned 0 | 113.822077 s |

The backlight systemd service completed, and Linux reached multi-user
and the serial login prompt. The observer issued no host MMIO writes,
IRQ injections or QOM setters. It paused and quit its own VM at the
observation deadline, received the quit acknowledgement, and reaped exit 0.
Boot progress is established by the recorded guest milestones, separately
from this process cleanup result.

### Remaining DRM frontier

Panel probe success resolves backlight acquisition and attachment to both
DSI hosts. In the actual R7 `panel-novatek-nt36523.c`, probe calls
`drm_panel_of_backlight()` and `devm_mipi_dsi_attach()`; the initialization
sequence belongs to `nt36523_prepare()` and is not run by probe.

The DP controller and `aux_bridge.aux_bridge.0` still deferred after the
panel probe completed. Actual R7 `drivers/gpu/drm/msm/dp/dp_display.c`
returns the deferred error from `devm_drm_of_get_bridge(..., 1, 0)` before
`component_add()`. `drivers/gpu/drm/bridge/aux-bridge.c` is waiting for its
next bridge, while `msm_drv.c` includes the enabled DP interface in the
master component match. This is the next observed software dependency
frontier. Kconfig and hardware-identity work on that graph are separate
from the KTZ endpoint.

Both DSI hosts ended with **zero transactions, packets and failures**.
`phy-ready` and `transport-bound` stayed false; neither PLL bank acquired
a complete recipe or lock. No DSI initialization, display frame, analog
backlight current or LCD bias result is claimed by native02.
