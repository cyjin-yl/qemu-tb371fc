/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_SSI_QCOM_SM8250_GENI_SPI_H
#define HW_SSI_QCOM_SM8250_GENI_SPI_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_GENI_SPI "qcom-sm8250-geni-spi"
OBJECT_DECLARE_SIMPLE_TYPE(QcomGeniSPIState, QCOM_SM8250_GENI_SPI)

/* Original DT placement; FIFO/revision/profile values are explicit references. */
#define QCOM_GENI_SPI_BASE UINT64_C(0x00880000)
#define QCOM_GENI_SPI_SIZE 0x4000
#define QCOM_GENI_SPI_IRQ 373
#define QCOM_GENI_SPI_FIFO_WORDS 16
#define QCOM_GENI_SPI_FIFO_BYTES (4 * QCOM_GENI_SPI_FIFO_WORDS)
#define QCOM_GENI_SPI_PROFILE UINT32_C(0x47535031) /* GSP1, virtual ABI */

#endif
