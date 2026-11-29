# Explicit native R7 GENI I2C SE4

`-M tb371fc,geni-i2c-enabled=on,geni-i2c-native-se4=on` appends the actual
empty-bus SE4 controller required by the native R7 device tree. The native
option defaults off and requires the I2C controller option. It is fixed after
machine creation. This is a topology selection, not a no-op compatibility alias.

The existing nine instances retain their realization order with the option
off, for both enabled and disabled I2C. Their GI21 migration profile and the
SE3 MM8013 GI22 `data-bus-v1` profile are unchanged. The explicit native topology
uses GI23 (`0x47493233`) for every non-data instance, including original SE1.
The existing immutable profile guard therefore rejects mismatched native-on
and native-off streams in both directions, even if an incoming stream omits
the new SE4 device. MM8013 keeps its GI22 profile and data subsection.

The public native branch used GI22 for a different ten-instance *empty-bus*
topology. This implementation does not claim stream interchange with that
branch; it keeps the existing full17 GI22 data model unambiguous.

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

This targeted change does not import the native branch's separate console
WRAP1 wiring, GCC boot seed, retained-idle wake, or CPU/GIC changes. Those
contracts must be assessed independently for a complete native R7 boot.
