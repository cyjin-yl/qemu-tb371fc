> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# SPI source02 wiring review

Reviewed read-only on 2026-11-29. No compile, QTest or guest was launched.

## Reviewed inputs

- Board SHA256: `c1da74052a0249ab9599542a529b30a56966675e5304658090a5b17d0079acf9`.
- Controller SHA256: `ba166f46f214b2587712fb00993217283356a7c3de738dc6de17f56bd8a36eb5`.
- Header SHA256: `251e8f979f54cdd6baa48dc98c04e6393673db891c7b5446627d9d0459b61f33`.
- Correction helper SHA256: `c9a4f49d449d428d9c55f4ecae4ab1583373053665cac5852dc333e8132b549d`.

## Findings

No blocking issue in the correction delta. The pinned Lenovo source revision
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1` defines DT clock IDs 120, 136 and 137
as wrapper 2 SE0, wrapper 2 master AHB and wrapper 2 slave AHB. The actual GCC
provider table uses indices 119, 135 and 136. Its reset 26 is register `0x1e000`.
The pinned branch definitions vote through `0x52010` with bits 4, 2 and 1;
these are separate namespaces from the DT IDs and match the corrected board.

The new `geni-spi-wrap2-s0` child uses those three clock outputs and all three
hardware-request indices. Wrapper 2 AHB parents and its version register are
created when either I2C or SPI is enabled, covering SPI alone. Reset 26 is
connected once through the shared reset sink when either profile is enabled.
The sink counts only enabled I2C engines in wrapper 2 and the optional SPI;
SPI alone therefore has one valid destination, and I2C plus SPI retains all
destinations. Wrapper 1 legacy UART handling is unchanged.

The explicit board profile changes from 1 to 2 when SPI is enabled and remains
0 when disabled. The equality field rejects the earlier diagnostic wiring.
The controller delta adds diagnostic clock/reset state to rejected accesses;
its transaction, FIFO, IRQ and migration algorithms are unchanged.

`correct_spi_board.py` edits guarded unique snippets and does not rewrite the
I2C descriptor accessor or controller table. Its corrections can therefore be
used after the isolated canonical addon has been adapted to the canonical
GI21/GI22 accessors. The reviewed source02 board is the diagnostic postimage;
this review does not claim that a canonical SPI addon has been applied or
qualified. Preserve the qualified canonical source and integrate deltas only.

## Evidence locations

- `spi-reference02/vendor/include/dt-bindings/clock/qcom,gcc-kona.h`:
  clock declarations 120/136/137 and reset declaration 26.
- `spi-reference02/vendor/drivers/clk/qcom/gcc-kona.c`:
  `gcc_qupv3_wrap2_s0_clk`, `gcc_qupv3_wrap_2_m_ahb_clk`,
  `gcc_qupv3_wrap_2_s_ahb_clk`, and `GCC_QUPV3_WRAPPER_2_BCR`.
- `ufs-runtime01/source/hw/misc/qcom-sm8250-gcc-data.inc`:
  provider entries 119/135/136 and reset entry 26.

The independent runtime fixture and corrected build remain root-owned.
