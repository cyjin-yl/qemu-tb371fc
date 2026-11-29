# Native Linux GENI I2C SE4 topology

The Linux board DT enables an additional GENI I2C controller at 0x00990000.
The captured vendor Android DT describes that serial engine but disables its
I2C and SPI nodes. The original nine-controller reference therefore remains
the default. Linux consumers can explicitly request:

    -machine tb371fc,geni-i2c-enabled=on,geni-i2c-native-se4=on

The native option is rejected without the existing I2C enable option, and
cannot be changed after machine creation. It does not enable a peripheral.

## Wiring

| Field | Explicit native SE4 |
| --- | --- |
| MMIO window | 0x00990000–0x00993fff |
| GIC SPI | 605 |
| Wrapper | 0 |
| Mainline GCC SE clock | 95, gcc_qupv3_wrap0_s4_clk |
| Mainline GCC master/slave AHB clocks | 131/132, gcc_qupv3_wrap_0_m_ahb_clk / gcc_qupv3_wrap_0_s_ahb_clk |
| Wrapper reset | 24, GCC QUPv3 wrapper 0 BCR at GCC + 0x17000 |
| SE vote | GCC + 0x52008, bit 14 |
| AHB votes | GCC + 0x52008, bits 6 and 7 |

The controller uses the complete existing GENI I2C reference implementation:
clock availability and reset fanout, firmware protocol registers, configuration,
FIFO state, address-phase NACK, IRQ gating, and DMA reset state. No slave is
attached. Address commands report NACK; no successful data transfer, DMA payload,
physical firmware execution or silicon capture is claimed. Virtual board
clock carriers retain their existing reference meaning.

The default immutable nine-instance table and instance order are unchanged:
1, 3, 5, 9, 11, 13, 15, 16, 19. The native topology appends instance 4.
The original migration profile identity remains 0x47493231. Every controller
in the native topology uses 0x47493431, so the existing immutable profile guard
rejects both cross-topology directions before accepting device state.
The device wire body remains 305 bytes and its profile remains 64 bytes.
Same-topology migration preserves clocks, pending NACK, FIFO and reset state.

## Actual gate

    python3 tb371fc/tests/test_geni_i2c_native_se4.py       --qemu /absolute/path/to/qemu-system-aarch64       --out /new/absolute/evidence-directory

The test starts owned QEMU children and reaps each one. It checks the default
mapping and actual invalid read of 0x00990068, the exact ten-window native
mapping, cold driver register sequence, empty-bus NACK and IRQ behavior,
SE/master/slave clock gates, access width/alignment/read-only rejection,
the distinct existing SE5 and unmapped SE2 windows, shared wrapper reset with the existing HS
consumer, independence from wrappers 1 and 2, real migration and byte-exact
instance ordering, cross-topology rejection and a corrupted SE4 SPI profile.
A qtest accelerator exercises the device model and does not run guest CPU code.
Actual Linux boot progress is a separate runtime result.

## Reproduction evidence

The observed Linux09 abort was a read at GENI firmware revision offset 0x68 in
geni_i2c_probe. Its enabled i2c@990000 node supplies GCC clock 95 and SPI 605.
The development DT has SHA-256
c0df167f539e3f68d7aed019a27ac323109c276c016cf5db6ba67326c0e11e49;
only its existing debug UART status, serial0 alias and chosen stdout differ
from the Linux input DT. The I2C node was already enabled in that input.
This topology option is explicitly separate from the original Android DT.

The owned source receipt binds all three changed C/header files and the
unchanged generated nine-instance table. Compiled gate and Linux10 receipts
must identify the new binary; source preparation alone is not a pass.
