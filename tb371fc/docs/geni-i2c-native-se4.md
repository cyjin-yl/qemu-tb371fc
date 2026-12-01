# Explicit native R7 GENI I2C SE4

`-M tb371fc,geni-i2c-enabled=on,geni-i2c-native-se4=on` appends the actual
empty-bus SE4 controller required by the native R7 device tree. The native
option defaults off and requires the I2C controller option. It is fixed after
machine creation. This is a topology selection, not a no-op compatibility alias.

The existing nine instances retain their realization order with the option
off, for both enabled and disabled I2C. Their GI21 migration profile and the
SE3 MM8013 GI22 `data-bus-v1` profile are unchanged. The explicit native topology
uses GI24 (`0x47493234`, `empty-bus-native-se4-v2`) for every non-data instance,
including original SE1.
The existing immutable profile guard therefore rejects mismatched native-on
and native-off streams in both directions, even if an incoming stream omits
the new SE4 device. MM8013 keeps its GI22 profile and data subsection.

The public native branch used GI22 for a different ten-instance *empty-bus*
topology. This implementation does not claim stream interchange with that
branch; it keeps the existing full17 GI22 data model unambiguous.

The earlier GI23 candidate omitted the wrapper2 version word when SPI was
absent. GI24 changes this guest-visible MMIO contract, so its existing profile
guard also rejects GI23 checkpoints in both directions. There are no new
mutable migration fields. GI21 and MM8013 GI22 retain their original wire
formats and identities.

## Reused source contract

The SE4 placement and clock/reset identifiers are from published commit
[`e2d335f9e75b2460db0cc1c44252379e97135b98`](https://github.com/cyjin-yl/qemu-tb371fc/commit/e2d335f9e75b2460db0cc1c44252379e97135b98),
`hw/misc/qcom-sm8250-geni-i2c-data.inc`. That change records the stock-declared,
stock-disabled controller enabled in native R7:

| Resource | Value |
| --- | --- |
| Serial engine / wrapper | SE4 / wrapper 0 |
| MMIO | `0x00990000`, length `0x4000` |
| GIC SPI | `605` |
| SE / M-AHB / S-AHB clock indices | `95` / `131` / `132` |
| SE clock branch / RCG | `0x174cc` / `0x174d0` in GCC |
| SE vote | GCC `0x52008`, bit 14 |
| Shared wrapper reset | GCC index `24`, register `0x17000` |

The existing GCC already has these SE4 clock definitions. The board adds SE4
to the existing wrapper0 reset fanout and hardware-clock requests. MM8013
remains on wrapper0 SE3, and NT36532 remains on wrapper2 SPI; their transport
implementations and shared-reset ownership are retained.

SE4 follows the existing honest empty-bus contract: protocol identity and
registers are available with real clocks, supported address commands produce
NACK plus IRQ, and no slave payload or DMA success is manufactured.

## Shared wrapper2 version word

Native R7 enables I2C engines under the original `geniqup@8c0000` parent.
Its driver reads `HW_VER` at offset 4 before completing probe. The initial
integrated candidate mapped that address only when the SPI reference was
enabled, and an I2C-only R7 boot faulted in `geni_se_get_qup_hw_version`.

For native I2C with SPI absent, the board reuses the four-byte compatibility
leaf from published commit
[`ab3a1bb87f8c4e88a859fc4010631d9967e20e0b`](https://github.com/cyjin-yl/qemu-tb371fc/commit/ab3a1bb87f8c4e88a859fc4010631d9967e20e0b):
aligned 32-bit reads at `0x008c0004` return the declared synthetic 2.5.0 identity
`0x20050000`, independent of the serial-engine clocks. Writes, short accesses
and neighboring addresses remain rejected. This is an immutable reference
identity, with no assertion about captured silicon or firmware execution.

The fallback is selected only by `geni-i2c-native-se4=on` with
`geni-spi-reference=off`. The default nine-engine GI21 profile gains no new
window. With SPI on, the SPI device remains the single owner of this address;
its existing AHB clock qualification is retained, including when native I2C
is also selected. The native option does not enable SPI as a side effect.

## Validation

```sh
python3 tb371fc/tests/test_geni_i2c_native_se4.py \
    --qemu /absolute/path/to/qemu-system-aarch64 \
    --out /new/path/to/se4-acceptance
```

The test reuses the independent public I2C operation fixture. It checks the
default nine-device topology, preserved GI21/MM8013 GI22 identities, the
native SE4 MMIO and NACK/IRQ acknowledgement, wrapper0 reset including SE3,
continued NT SPI identity reads, same-topology file migration, and rejection
of on/off migration in both directions. All sockets use short temporary paths.

It additionally checks the I2C-only wrapper version read, its exact-width and
read-only boundaries, absence in old GI21, and SPI ownership with SE versus AHB
clock gating. An optional `--legacy-qemu /absolute/path/to/frozen-GI23-qemu`
adds the original missing-read reproduction and two real, unmodified-stream
GI23/GI24 rejection checks. Public CI requires only the current binary; the
receipt states whether this separate old-binary comparison was performed.

Console WRAP1 wiring, GCC boot seed and CPU/GIC behavior are separate board
integration contracts and still need a full native R7 boot validation.
