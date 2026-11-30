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

These component checks do not execute the Linux driver or establish
native display success. The next native run must separately observe
the actual panel/backlight probe ordering and subsequent DRM frontier.
