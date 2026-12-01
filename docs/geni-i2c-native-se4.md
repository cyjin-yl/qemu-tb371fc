# Native Linux GENI I2C SE4 compatibility

The enabled I2C reference now follows upstream PR77: ten controllers with
profile GI22 (`0x47493232`), in order 1, 3, 5, 9, 11, 13, 15, 16, 19, 4.
The default disabled profile preserves the first nine devices, their order,
and GI21 (`0x47493231`); it maps none of their register windows.

`-machine tb371fc,geni-i2c-enabled=on` includes SE4 at `0x00990000`.
The retained `geni-i2c-native-se4=on` argument is a compatibility alias for
existing launchers. It still requires `geni-i2c-enabled=on` and is immutable
after creation, but adds no controller or distinct wire identity. Enabled
machines with and without the alias use the same GI22 state and can migrate
between those command lines. The device's state body remains 305 bytes,
including its existing 64-byte immutable profile.

The former independent native profile GI41 (`0x47493431`) is superseded and
rejected by the immutable profile comparison. Earlier whole-machine streams
also used GCC v3, while the merged upstream contract requires GCC v4. The
same-version GI41 fault-injection check isolates the I2C identity rejection;
it does not establish compatibility with an old development binary.

## Source-bound wiring

| Field | SE4 |
| --- | --- |
| MMIO window | `0x00990000–0x00993fff` |
| GIC SPI | 605 |
| Wrapper | 0 |
| GCC SE clock | 95, `gcc_qupv3_wrap0_s4_clk` |
| GCC master/slave AHB clocks | 131/132 |
| Wrapper reset | 24, GCC + `0x17000` |
| SE vote | GCC + `0x52008`, bit 14 |
| AHB votes | GCC + `0x52008`, bits 6 and 7 |

The native Linux DT already enables this node. The captured Android DT
declares the same serial engine and wiring with its I2C node disabled. The
controller reuses the complete GENI I2C empty-bus state machine: qualified
clocks, shared reset, register validation, FIFO state, address NACK, IRQ
gating, and DMA reset state. There is no attached slave, successful payload,
or physical firmware claim.

## Acceptance

`tb371fc/tests/test_geni_i2c_sm8250.py` is the upstream ten-controller and
disabled-nine contract. `tb371fc/tests/test_geni_i2c_native_se4.py` additionally
tests the compatibility alias, its immutable option, real SE4 clock/reset
behavior, pending NACK/FIFO migration, both alias directions, historical
GI41 identity rejection, and an actual-stream corrupt-SPI rejection. It
uses owned QTest processes and checks their cleanup; it does not execute
a Linux guest. Fresh compiled results must bind the merged binary.

Earlier Linux10/coherent02 receipts remain evidence for their explicitly
identified GI41 binaries. They are not acceptance results for GI22 or the
new ARMCPU layout.
