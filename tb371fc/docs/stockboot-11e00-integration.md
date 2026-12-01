# Integration of the early original-Android device stack

The stacked history in PRs #78, #81, #83 and #84 is reconciled with default
`tb371fc` commit `b74bd21ff9f890b85991e6d261b8b9c85b83891f`. The active models,
headers, build selections, runners, tests and workflows remain identical to
that default commit. The remaining additions preserve the original native
observations, source pins and diagnostic patches from the `11e00` branch.
The older source implementations remain available in the imported Git history.

## Retained current implementations

| Area | Current implementation retained | Reason |
| --- | --- | --- |
| SDHC2 | [SDCC2 empty-slot reference](sdcc2-empty-reference.md) and `hw/sd/qcom-sm8250-sdhci.c` | Retains the later clock, reset, power-request, sparse-access and no-media DMA handling. A clock-enable request does not manufacture analog DLL lock. |
| USB primary GDSC and absent SPU | The existing GCC retain-FF generator and [SPSS integration](spss-mainline-integration.md) | The old SPSS device and header already match the current implementation; there must be one register owner. |
| MM8013 and GENI I2C | [GENI/MM8013 reference](geni-i2c-mm8013.md) | Retains explicit raw samples, UNKNOWN battery identity, the current transport and migration checks. The old hard-coded 50 percent battery sample is not imported as hardware truth. |
| GENI SPI | [SPI model](geni-spi-sm8250.md) and [wrapper topology](geni-spi-wrapper-sm8250.md) | Retains the SSI endpoint, 8/16/32-bit transfer formats, timed FIFO/DMA, SMMU, and wrapper-2 reset/clock routing. |

The original wrapper-2 route is present: `gcc_qupv3_wrap2_s0_clk`,
`gcc_qupv3_wrap_2_m_ahb_clk`, `gcc_qupv3_wrap_2_s_ahb_clk`, GCC requests
119/135/136 and the wrapper-2 reset fanout. The SPI device owns the wrapper
version word while enabled, avoiding a duplicate mapping from the I2C fallback.

## Preserved observations

- [Native031 six-LUN enumeration and mount evidence](native031-six-lun-mount-evidence.md).
- [Full14 QSEE userspace boundary](full14-qsee-userspace-review.md).
- Earlier SPI/MM8013 probe results, original clock/DT/function pins, and the
  UFS-retention and USB pre-emphasis diagnostic patches.

The JSON observations and patch payloads retain their original bytes. Imported
Markdown reports have a historical-scope notice; their results still belong to
the exact old sources and binaries identified in each record. The diagnostic
patches are archival inputs and are not applied by this integration. In
particular, the old SDHC2/MM8013/SPI test entry points describe their historical
branch, while the current fixtures and CI remain those of the default models.
This source merge performs no new original-Android or physical-device boot.
