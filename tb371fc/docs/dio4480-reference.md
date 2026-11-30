# DIO4480 finite digital I2C reference

## Scope and provenance

`tb371fc,dio4480-reference=on` attaches one explicitly selected digital
endpoint at SE19, 7-bit address `0x42`. It defaults off. SE19 is at
`0x00894000`, uses wrapper2 SE-DMA SID `0x63` and GIC SPI 587. Its GCC
clock inputs and wrapper2 reset use the existing provider connections.
This option also works without enabling the other empty I2C buses.

The register/protocol source is the manufacturer's [DIO4480 Rev 1.0
datasheet](https://www.dioo.com/uploads/product/20200824/f8cc1e8e8afb8b4a2715265729ae3f91.pdf),
particularly pp. 15-26. The current consumer is the actual Linux
6.12.114 `drivers/usb/typec/mux/fsa4480.c`, SHA256
`096be0aed78e9964065f53bc14b5ea8e58edfede2d676ab7eb1a00036a76ce97`.
The matching upstream source is [gregkh/linux v6.12.114](https://github.com/gregkh/linux/blob/v6.12.114/drivers/usb/typec/mux/fsa4480.c).
Placement and DMA routing follow the current native DT and
[sm8250.dtsi v6.12.114](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi).

The R234 author report in the TB371FC Linux project's
`experimental/community-handoff/README.md` reports an FSA-family device at
`0x42` returning ID `0xf1`. The DIOO primary document independently lists
`0xf1` for DIO4480; the onsemi FSA4480 reset ID is different (`0x09`).
This supports choosing a DIO-family digital reference. It is not a new
physical-device capture or a claim that the complete USB BOM is confirmed.
The older captured PS5169 USB/DP redriver does not by itself exclude a
separate SBU analog switch. No PS5169 or NB7 hardware behavior is added here.

Native03, using the previous QEMU source `739b2ec4` and new matching
Linux/media, actually reached `FSA4480 not found` on `19-0042`, while
PM8150B Type-C, the auxiliary bridges and DP continued deferring.
NB7's successful probe consumed no I2C payload; it did not identify an IC.
These observations motivate this next digital endpoint. They are not
execution evidence for the new DIO implementation.

## Implemented register contract

| Register | Reset | Supported access | Meaning in this model |
|---|---:|---|---|
| `00` | `F1` | Read only | Manufacturer device ID |
| `04` | `98` | Read/write, all 8 bits | Switch-enable control byte |
| `05` | `18` | Read/write, bits 6:0 | Switch-selection control byte |
| `08` through `0C` | `01` each | Read/write, all 8 bits | Timing control bytes |
| `0D` through `10` | `00` each | Read/write, all 8 bits | Timing control bytes |

Registers `01..03`, `06`, `07`, `11..1F` and all other addresses are
unsupported. In particular, `06/07` switch status, protection/detection
results and `1E` software reset are not synthesized. The public document
does not establish enough reset scope/timing for `1E` in this implementation.

Writing `05` with bit 7 set is an explicit unsupported-reference refusal.
The datasheet's Reserved label alone does not establish how silicon would
ACK that write. Writes to read-only `00` and unsupported addresses also
fail under this finite reference policy. Writes of `00` to `0A` are accepted
as digital register writes: Linux performs this operation, and the
manufacturer's warning about its analog timing value does not specify an
I2C data NACK. No analog timing or ready state is inferred from the latch.

## Real byte transport

GI26 (`0x47493236`, `dio4480-bus-v1`) selects the existing clock-driven GENI
FIFO/SE-DMA engine with an endpoint-specific receive qualifier. GI21,
MM8013 GI22, native-topology GI24 and KTZ8866 GI25 retain their existing
identities and wire fields. The new reference cannot be combined with
KTZ8866 on one controller. It requires enabled SE19 and an explicit DMA
address space. No peripheral is attached by default.

A write START accepts the address only when reference VCC is present. The
first accepted payload byte selects a supported register. Each subsequent
accepted data byte commits immediately, then advances the pointer. A later
unsupported byte fails without undoing that committed prefix. One-past
pointers `06` and `11` are consequently reachable and valid saved states;
they do not make those registers readable or writable.

The pointer survives STOP. Repeated START reads and current-pointer reads
use that pointer. Consecutive reads traverse the implemented contiguous
regions, including `04..05` and `08..10`; a hole aborts only when that next
byte is requested. The receive callback qualifies each byte before QEMU's
I2C `recv`, which has no error return. A failed qualification produces
`CMD_FAILURE | GP_IRQ_0`, not a claimed physical slave data NACK. Previously
received complete FIFO words remain observable. An incomplete short tail is
retained without RX_LAST and is not exposed as a readable word; it prevents
another command until a real sequencer CANCEL/ABORT/reset clears the FIFO.
No transaction completion is reported. A fresh pointer is required after POR
because the initial pointer value is not specified by the source.

The final master-NACK pointer position is not established by the public
source. This reference retains the last delivered register address; it
advances only when the master requests another byte. It never wraps at a
fabricated register-bank boundary and never returns a fixed ID for all reads.

The slave's `tx-bytes` counts only accepted pointer/data bytes, and
`register-writes` counts committed data bytes. Slave `rx-bytes` counts bytes
actually delivered on the modeled I2C bus. These are distinct from DMA
memory delivery: TX DMA reads memory before sending a byte, while RX obtains
a slave byte before attempting the guest-memory write. An RX translation
fault can therefore increment the endpoint's receive count without
incrementing GENI's RX payload/memory-delivery count or asserting DMA_DONE.
Address ACK, FIFO starvation and a DMA descriptor alone never complete a
payload transfer. Unknown I2C addresses remain NACKed.

## VCC, ENN and reset boundaries

The board option explicitly supplies reference VCC and selects ENN low.
There is no invented TLMM connection or physical supply claim. Named
`vcc` and `enn` inputs permit component-level power/control tests.

VCC transitions reset the digital bank to its documented reset values and
invalidate the pointer under an explicit reference POR convention. VCC off
rejects address access; restoration permits a fresh START_WRITE immediately.
No DIO VCC-to-I2C delay was established, so the KTZ8866 150-microsecond rule
is not reused. These choices do not model an analog ramp or retention limit.

ENN is documented as an active-low analog-switch control with an internal
pulldown. In this reference it changes neither I2C access nor register
contents. It does not generate switch-ready, OVP, detection, HPD, CC/VBUS,
USB/DP partner or PHY-ready responses. `analog-output-modeled` is always false.

A VCC cycle can interrupt a held transfer before its next byte. The
`transfer-power-aborted` state preserves that pending failure across
migration, even if VCC has already returned. Feeding an old pending byte
still fails. STOP releases it; a fresh START_WRITE also establishes a new
protocol boundary. Restoring power does not reconstruct the old transaction.

QUP reset aborts the master transaction without resetting the external
register bank. System/CPU reset clears the endpoint's protocol state while
retaining its powered bank and diagnostic counters. Only the declared
reference VCC transition applies the digital POR defaults.

## Migration and observations

The endpoint has an independent version-1 VMState profile. The receiver
cross-checks the GENI bus-held/address/direction/progress state, the external
VCC/ENN inputs, finite register values and reachable contiguous byte prefixes.
Idle, held, partial TX/RX and power-interrupted held states are represented.
A target with a different reference profile rejects the stream; no existing
GI21/22/24/25 VMState layout changes are made.

Read-only QOM state is under `/machine/dio4480`:

- Digital controls: `device-id`, `switch-enable-register`,
  `switch-select-register`, `timing-registers-hex` (nine bytes, `08..10`).
- Protocol/power: `register-pointer`, `pointer-valid`, `vcc-present`,
  `enn-high`, `i2c-powered`, `transfer-power-aborted`.
- Counters: `tx-bytes`, `rx-bytes`, `register-writes`, `address-nacks`,
  `rejected-writes`, `rx-aborts`, `power-resets`.
- Scope: `analog-output-modeled=false`.

The existing `/machine/geni-i2c-se19` payload, DMA, progress, active/held
and IRQ fields remain available. A zero payload count does not mean there
was no address attempt.

## Compiled-device validation

`tb371fc/tests/test_dio4480_reference.py` runs the compiled QEMU devices
under the existing owned-process QTest transport. It records every command
and verifies normal process wait/reap. It executes no guest CPU.

Its exact Linux probe replay is two messages for `W[00]`, repeated START
`R1`, then eleven independent writes:
`08..0F=00`, `10=09`, `05=18`, `04=98`.
Acceptance requires 13 messages, TX 23 bytes, RX 1 byte and 11 committed
register writes, including the five timing bytes changing from `01` to `00`
and `10` changing from `00` to `09`. The Linux driver ignores the return
values of these writes; a successful probe by itself is insufficient.

The fixture also checks sequential reads/writes, current pointers, partial
prefix retention, unknown addresses, unsupported controls, power/ENN behavior,
clock-timed FIFO consumption, wrapper/system reset, SID `63` nonidentity DMA
with read/write faults and canaries, and real idle/held/partial migration.
A separate migration case preserves the interrupted power-cycle state before
any FIFO byte is supplied. The failed FIFO-read case also migrates its accepted
one-byte hidden tail and pending error IRQ, then verifies that W1C alone does
not permit a new command. Real CANCEL clears the tail without rolling back
accepted-byte counters, after which a fresh read succeeds.
Default-off and incompatible incoming profiles
are checked. The public functional workflow requires this compiled-device
fixture alongside the existing KTZ test.

A component PASS is not a DP link, DRM frame, panel prepare or physical
switch validation. Any native run must separately record its exact source,
binary and matching Linux media and inspect actual transactions and registers.
