/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef HW_SSI_QCOM_SM8250_GENI_SPI_H
#define HW_SSI_QCOM_SM8250_GENI_SPI_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_QCOM_SM8250_GENI_SPI "qcom-sm8250-geni-spi"
OBJECT_DECLARE_SIMPLE_TYPE(QcomGeniSpiState, QCOM_SM8250_GENI_SPI)

#define QCOM_GENI_SPI_BASE UINT64_C(0x00880000)
#define QCOM_GENI_SPI_SIZE UINT32_C(0x4000)
#define QCOM_GENI_SPI_IRQ 373
#define QCOM_GENI_SPI_STREAM_ID 0x63
#define QCOM_GENI_SPI_FIFO_WORDS 16
#define QCOM_GENI_SPI_WRAPPER_VERSION_ADDRESS UINT64_C(0x008c0004)
#define QCOM_GENI_SPI_WRAPPER_WINDOW_BYTES UINT32_C(4)
/* Explicit 2.5.0 reference personality, not captured silicon state. */
#define QCOM_GENI_SPI_WRAPPER_VERSION UINT32_C(0x20050000)
#define QCOM_GENI_SPI_PROFILE UINT32_C(0x47535032)

/* Wrapper 2 SE0, called SE14 by the original device tree. */
enum { QCOM_GENI_SPI_SE, QCOM_GENI_SPI_M_AHB, QCOM_GENI_SPI_S_AHB,
       QCOM_GENI_SPI_CLOCKS };

#endif
