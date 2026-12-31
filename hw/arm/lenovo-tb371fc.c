/*
 * Experimental Lenovo TB371FC / Qualcomm SM8250 functional board model.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * This is a deliberately incomplete hardware model, not a virt-board alias.
 * The RAM aperture, MPIDRs, GIC, timer frequency/interrupts and active console
 * addresses come from an Android device-tree capture of a rooted TB371FC.
 *
 * CPU0..3 still use upstream Cortex-A55 as a Kryo surrogate. CPU4..7 use
 * the separately verified Cortex-A77 r1p0 model, with observed REVIDR 3.
 * Cache geometry and CPU timing are not tablet measurements. PSCI is QEMU's
 * SMC service, not Qualcomm secure firmware. GCC implements digital clock,
 * reset and power controls; its AHB parent is an explicit bootstrap input
 * until the RPMh/interconnect clock producers are implemented.
 *
 * The QUP wrapper's version register is a synthetic compatibility aid for the
 * upstream Linux GENI driver, not an emulation of the complete QUP wrapper.
 * Other wrapper register accesses return a bus error. All other absent SoC
 * peripherals remain unmapped.
 */

#include "qemu/osdep.h"
#include <libfdt.h>
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "migration/vmstate.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/units.h"
#include "qobject/qlist.h"
#include "qom/object.h"
#include "hw/arm/boot.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/arm/qcom-adreno-smmu.h"
#include "hw/arm/qcom-adreno-a650.h"
#include "hw/arm/tb371fc-gmu.h"
#include "hw/display/qcom-sm8250-dp-host.h"
#include "hw/misc/qcom-sm8250-gmu-rpmh-config.h"
#include "hw/arm/qcom-smmuv500.h"
#include "hw/arm/qcom-sm8250-tbu.h"
#include "hw/arm/machines-qom.h"
#include "hw/char/qcom-geni-uart.h"
#include "hw/core/boards.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/split-irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/display/tb371fc-firmware-fb.h"
#include "hw/intc/arm_gicv3.h"
#include "hw/intc/arm_gicv3_common.h"
#include "hw/intc/qcom-pdc.h"
#include "hw/misc/qcom-sm8250-gcc.h"
#include "hw/misc/qcom-sm8250-pcie-empty.h"
#include "hw/pci-host/qcom-sm8250-pcie.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/i2c/i2c.h"
#include "hw/i2c/tfa9894-reference.h"
#include "hw/i2c/tb371fc-kbd-hid-reference.h"
#include "hw/i2c/nb7vpq904m-reference.h"
#include "hw/i2c/ctn730-reference.h"
#include "hw/i2c/smb1396-reference.h"
#include "hw/i2c/rtc6226-reference.h"
#include "hw/misc/qcom-sm8250-gpucc.h"
#include "hw/misc/qcom-sm8250-npucc.h"
#include "hw/misc/qcom-npu-smp2p.h"
#include "hw/misc/qcom-sm8250-camcc.h"
#include "hw/misc/qcom-sm8250-dispcc.h"
#include "hw/display/qcom-dpu-linear.h"
#include "hw/display/qcom-sm8250-dsi-host.h"
#include "hw/display/qcom-dsi-panel-nt36532.h"
#include "hw/misc/qcom-sm8250-mdss-ubwc.h"
#include "hw/misc/qcom-sm8250-mdss-rsc.h"
#include "hw/misc/qcom-sm8250-videocc.h"
#include "hw/misc/qcom-sm8250-dsi-pll.h"
#include "hw/display/qcom-sm8250-dsi-host.h"
#include "hw/misc/qcom-sm8250-dp-pll.h"
#include "hw/misc/qcom-sm8250-llcc.h"
#include "hw/misc/qcom-sm8250-bwmon.h"
#include "hw/misc/qcom-noc-qos.h"
#include "hw/misc/qcom-pshold.h"
#include "hw/misc/qcom-dcc.h"
#include "hw/misc/qcom-eud.h"
#include "hw/misc/qcom-scm-mem-assign.h"
#include "hw/misc/qcom-aoss-stats.h"
#include "hw/pci-host/qcom-sm8250-pcie.h"
#include "hw/sd/qcom-sm8250-sdhci.h"
#include "hw/sd/sd.h"
#include "hw/ssi/qcom-sm8250-geni-spi.h"
#include "hw/ssi/ssi.h"
#include "hw/misc/arm-coresight-tmc.h"
#include "hw/misc/arm-coresight-replicator.h"
#include "hw/misc/arm-coresight-funnel.h"
#include "hw/misc/arm-coresight-stm.h"
#include "hw/misc/arm-coresight-etm.h"
#include "hw/misc/qcom-coresight-tpda.h"
#include "hw/misc/qcom-coresight-tpdm.h"
#include "hw/misc/qcom-ipcc.h"
#include "hw/misc/qcom-qsee-irq.h"
#include "hw/misc/qcom-sm8250-spss-irq-mask.h"
#include "hw/misc/qcom-sm8250-spss-utils.h"
#include "hw/misc/qcom-sm8250-rpm-stats-offset.h"
#include "hw/misc/qcom-sm8250-ddr-stats-offset.h"
#include "hw/misc/qcom-sm8250-qce-bam.h"
#include "hw/misc/qcom-sm8250-qce-bam-sha256.h"
#include "hw/misc/qcom-tcsr-mutex.h"
#include "hw/misc/qcom-tsens24xx.h"
#include "hw/misc/qcom-cpufreq-hw.h"
#include "hw/misc/qcom-devfreq-fw.h"
#include "hw/misc/qcom-noc-sbm.h"
#include "hw/misc/qcom-smem-handoff.h"
#include "hw/misc/qcom-aop-msgram.h"
#include "hw/misc/qcom-aop-qmp.h"
#include "hw/misc/qcom-refgen.h"
#include "hw/misc/qcom-gpu-cx-gdsc.h"
#include "hw/misc/qcom-gdsc.h"
#include "hw/misc/qcom-camera-gdsc.h"
#include "hw/misc/qcom-mdss-gdsc.h"
#include "hw/misc/qcom-npu-gdsc.h"
#include "hw/misc/qcom-video-gdsc.h"
#include "hw/misc/qcom-spmi-pmic-arb.h"
#include "hw/usb/qcom-sm8250-usb.h"
#include "hw/misc/qcom-sm8250-spmi-debug-fuse.h"
#include "hw/misc/qcom-sm8250-qfprom-gpu.h"
#include "hw/gpio/qcom-tb371fc-tlmm.h"
#include "hw/misc/qcom-sm8250-rpmh.h"
#include "hw/misc/qcom-sm8250-sde-rsc.h"
#include "hw/ufs/qcom-sm8250-ufs.h"
#include "hw/core/smccc-provider.h"
#include "hw/timer/arm-arch-timer-mmio.h"
#include "hw/timer/qcom-mpm2-sleep-counter.h"
#include "hw/watchdog/qcom-kpss.h"
#include "system/address-spaces.h"
#include "system/device_tree.h"
#include "system/qtest.h"
#include "system/system.h"
#include "system/reset.h"
#include "system/tcg.h"
#include "target/arm/cpu.h"
#include "target/arm/internals.h"
#include "target/arm/gtimer.h"
#include "tb371fc-dsu-pmu.h"
#include "tb371fc-secure-boot.h"
#include "tb371fc-paravirt-pcie.h"
#include "tb371fc-tpm.h"
#include "hw/misc/qcom-sm8250-prng.h"

#define TYPE_TB371FC_MACHINE MACHINE_TYPE_NAME("tb371fc")
OBJECT_DECLARE_SIMPLE_TYPE(TB371FCMachineState, TB371FC_MACHINE)

#define TB371FC_PANEL_ID_GPIO 82
#define TB371FC_CPUS             8
#define TB371FC_RAM_BASE         UINT64_C(0x80000000)
#define TB371FC_RAM_MAX          (8 * GiB)
#define TB371FC_RAM_HOLE_BASE    UINT64_C(0xbbb00000)
#define TB371FC_RAM_HOLE_END     UINT64_C(0xc0000000)
#define TB371FC_GIC_DIST_BASE    UINT64_C(0x17a00000)
#define TB371FC_GIC_DIST_SIZE    UINT64_C(0x10000)
#define TB371FC_GIC_REDIST_BASE  UINT64_C(0x17a60000)
#define TB371FC_GIC_REDIST_SIZE  UINT64_C(0x100000)
#define TB371FC_UART_BASE        UINT64_C(0x00a90000)
#define TB371FC_UART_SIZE        UINT64_C(0x4000)
#define TB371FC_UART_SPI         357
#define TB371FC_QUP_BASE         UINT64_C(0x00ac0000)
#define TB371FC_QUP_SIZE         UINT64_C(0x6000)
#define TB371FC_QUP_I2C_VERSION  UINT64_C(0x008c0004)
#define TB371FC_TIMER_HZ         19200000
#define TB371FC_GCC_BASE         UINT64_C(0x00100000)
#define TB371FC_PRNG_BASE        UINT64_C(0x00793000)
#define TB371FC_GCC_XO_HZ        19200000
#define TB371FC_SLEEP_HZ         32000
#define TB371FC_UFS_BASE         UINT64_C(0x01d84000)
#define TB371FC_UFS_PHY_BASE     UINT64_C(0x01d87000)
#define TB371FC_UFS_ICE_BASE     UINT64_C(0x01d90000)
#define TB371FC_UFS_ICE_SIZE     UINT64_C(0x8000)
#define TB371FC_UFS_SPI          265
#define TB371FC_SDCC2_HC_SPI     204
#define TB371FC_SDCC2_PWR_SPI    222
#define TB371FC_SDCC2_CD_GPIO    14
#define TB371FC_WATCHDOG_BASE    UINT64_C(0x17c10000)
#define TB371FC_MMIO_TIMER_BASE  UINT64_C(0x17c20000)
#define TB371FC_APPS_SMMU_BASE   UINT64_C(0x15000000)
#define TB371FC_KGSL_SMMU_BASE   UINT64_C(0x03da0000)

/* Linux qcom,gcc-sm8250 binding IDs, not native rate measurements. */
/* 0xa90000 is wrapper 1 SE4 in both mainline and captured vendor DTs. */
#define TB371FC_GCC_UART_CLK     113
#define TB371FC_GCC_QUP_M_AHB    133
#define TB371FC_GCC_QUP_S_AHB    134
#define TB371FC_GCC_QUP_RESET    25
#define TB371FC_GCC_SDCC2_AHB    137
#define TB371FC_GCC_SDCC2_APPS   138

/*
 * Model capacity, not a captured GICD_TYPER value. 960 SPIs cover the SM8250
 * interrupt space without advertising the architecturally reserved IDs.
 */
#define TB371FC_NUM_SPI          960
#define TB371FC_PPI_SEC_TIMER    13
#define TB371FC_PPI_PHYS_TIMER   14
#define TB371FC_PPI_VIRT_TIMER   11
#define TB371FC_PPI_HYP_TIMER    12
#define TB371FC_PPI_MAINT        9

#define TB371FC_QUP_VERSION      0x20050000

#define TB371FC_MEMORY_NODE "/memory@80000000"
#define TB371FC_GCC_NODE "/soc/clock-controller@100000"
#define TB371FC_SDCC2_NODE "/soc/sdhci@8804000"
#define TB371FC_UFS_NODE "/soc/ufshc@1d84000"
#define TB371FC_UFS_PHY_NODE "/soc/phy@1d87000"
#define TB371FC_WATCHDOG_NODE "/soc/watchdog@17c10000"
#define TB371FC_MMIO_TIMER_NODE "/soc/timer@17c20000"
#define TB371FC_APPS_SMMU_NODE "/soc/iommu@15000000"
#define TB371FC_KGSL_SMMU_NODE "/soc/iommu@3da0000"
#define TB371FC_GIC_NODE "/soc/interrupt-controller@17a00000"
#define TB371FC_QUP_NODE "/soc/geniqup@ac0000"
#define TB371FC_UART_NODE TB371FC_QUP_NODE "/serial@a90000"

/*
 * Real-device DT identity of the WCD938x split SoundWire codec, taken from
 * tb371fc/evidence/expansion-20261123/android-device-inventory.json. Only
 * node paths, compatibles, interrupt numbers and slave reg cells are known;
 * no LPASS macro, SoundWire master or codec register value was measured.
 */
#define TB371FC_WCD938X_APR_NODE "/soc/qcom,msm-audio-apr"
#define TB371FC_WCD938X_Q6_NODE TB371FC_WCD938X_APR_NODE "/qcom,q6core-audio"
#define TB371FC_WCD938X_BOLERO_NODE TB371FC_WCD938X_Q6_NODE "/bolero-cdc"
#define TB371FC_WCD938X_RX_MACRO_NODE \
    TB371FC_WCD938X_BOLERO_NODE "/rx-macro@3200000"
#define TB371FC_WCD938X_RX_SWR_NODE \
    TB371FC_WCD938X_RX_MACRO_NODE "/rx_swr_master"
#define TB371FC_WCD938X_RX_SLAVE_NODE \
    TB371FC_WCD938X_RX_SWR_NODE "/wcd938x-rx-slave"
#define TB371FC_WCD938X_TX_MACRO_NODE \
    TB371FC_WCD938X_BOLERO_NODE "/tx-macro@3220000"
#define TB371FC_WCD938X_TX_SWR_NODE \
    TB371FC_WCD938X_TX_MACRO_NODE "/tx_swr_master"
#define TB371FC_WCD938X_TX_SLAVE_NODE \
    TB371FC_WCD938X_TX_SWR_NODE "/wcd938x-tx-slave"
#define TB371FC_WCD938X_CODEC_NODE TB371FC_WCD938X_BOLERO_NODE "/wcd938x-codec"

#define TB371FC_WCD938X_RX_MACRO_BASE 0x03200000
#define TB371FC_WCD938X_TX_MACRO_BASE 0x03220000
#define TB371FC_WCD938X_RX_SWR_SPI    298
#define TB371FC_WCD938X_TX_SWR_SPI    297
#define TB371FC_WCD938X_SLAVE_DEVNUM  13
#define TB371FC_WCD938X_RX_SLAVE_ID   0x01170224
#define TB371FC_WCD938X_TX_SLAVE_ID   0x01170223

/* IRQ routing is captured in android-device-inventory.json, not sequential. */
static const unsigned tb371fc_apps_smmu_spis[] = {
    64, 65, 97, 98, 99, 100, 101, 102, 103, 104, 105, 106,
    107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118,
    181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 191, 192,
    315, 316, 317, 318, 319, 320, 321, 322, 323, 324, 325, 326,
    327, 328, 329, 330, 331, 332, 333, 334, 335, 336, 337, 338,
    339, 340, 341, 342, 343, 344, 345, 395, 396, 397, 398, 399,
    400, 401, 402, 403, 404, 405, 406, 407, 408, 409, 412, 418,
    419, 421, 423, 424, 425, 690, 691, 692, 693, 694, 695, 696,
    697, 707,
};

static const unsigned tb371fc_kgsl_smmu_spis[] = {
    672, 673, 678, 679, 680, 681, 682, 683, 684, 685,
};

struct TB371FCMachineState {
    MachineState parent_obj;
    ARMCPU *cpu[TB371FC_CPUS];
    DeviceState *gic;
    DeviceState *dsu_pmu;
    DeviceState *prng;
    QcomGeniUartState uart;
    QcomGeniUartState uart_hs;
    DeviceState *geni_i2c[QCOM_GENI_I2C_INSTANCE_COUNT];
    bool firmware_framebuffer;
    uint64_t firmware_framebuffer_base;
    bool geni_i2c_enabled;
    bool geni_i2c_native_se4;
    bool paravirt_pcie;
    /* The lane's room past its BAR window (tb371fc_pool_room). */
    uint64_t pool_room_base;
    uint64_t pool_room_size;
    bool mm8013_reference;
    bool ktz8866_reference;
    bool dio4480_reference;
    bool ps5169_reference;
    bool ps5169_stock_seq;
    bool tfa9894_reference;
    bool wcd938x_reference;
    uint32_t wcd938x_profile;
    uint32_t tpm_profile;
    bool kbd_hid_reference;
    bool nb7vpq904m_reference;
    bool ctn730_reference;
    bool smb1396_reference;
    bool rtc6226_reference;
    DeviceState *ktz8866[2];
    DeviceState *tfa9894[TFA9894_QUAD_COUNT];
    DeviceState *kbd_hid;
    DeviceState *nb7vpq904m;
    DeviceState *ctn730;
    DeviceState *smb1396;
    DeviceState *rtc6226;
    DeviceState *geni_spi;
    bool geni_spi_reference;
    uint32_t geni_spi_profile;
    bool nt36532_reference;
    uint32_t nt36532_profile;
    QcomSm8250GccState gcc;
    DeviceState *ufs;
    DeviceState *usb[2];
    bool usb_reference;
    uint32_t usb_profile;
    DeviceState *pcie0;
    bool pcie_reference;
    bool qca6390;
    uint32_t pcie_profile;
    bool pcie_perst_latch, pcie_perst_oe;
    bool sdcc2_reference;
    char *sdcc2_drive;
    uint32_t sdcc2_profile;
    bool spss_absent_reference;
    uint32_t spss_profile;
    bool spcom_reference;
    bool spss_glink_reference;
    DeviceState *dsi_pll;
    DeviceState *dsi_host[2];
    DeviceState *dsi_panel_nt36532;
    DeviceState *dp_host;
    bool dp_host_reference;
    bool dsi_host_reference;
    bool nt36532_panel_reference;
    bool dpu_dsc_reference;
    bool adreno_3d_g1;
    bool adreno_3d_g2;
    bool adreno_3d_g3;
    bool adreno_3d_g4;
    bool adreno_3d_g5;
    DeviceState *dp_pll;
    DeviceState *mdss_ubwc;
    DeviceState *mdss_rsc;
#ifdef CONFIG_PIXMAN
    DeviceState *dpu_linear;
#endif
    DeviceState *llcc;
    DeviceState *bwmon[QCOM_SM8250_BWMON_COUNT];
    bool bwmon_reference;
    bool bwmon_control_plane;
    bool qce_sha256_reference;
    bool qce_hmac_sha256_reference;
    bool qce_native_hash_reference;
    uint32_t qce_sha256_reference_sid;
    DeviceState *apps_smmu, *kgsl_smmu, *mmio_timer, *rpmh, *watchdog;
    DeviceState *adreno_smmu;
    DeviceState *adreno;
    DeviceState *gmu;
    bool gmu_rpmh_config_reference;
    DeviceState *tlmm;
    DeviceState *pdc;
    DeviceState *eud;
    bool eud_reference;
    DeviceState *scm_mem_assign;
    bool scm_mem_assign_reference;
    bool tlmm_reserved_gpio_reference;
    bool aoss_stats_reference;
    uint32_t eud_profile;
    MemoryRegion imem;
    Clock *board_xo;
    char *rpmh_profile, *rpmh_cmd_db;
    char *spmi_profile;
    bool pmic_io_reference;
    bool pon_pshold_reference;
    bool volume_up_handoff_reference;
    bool adc5_reference;
    bool spmi_captured_slice_reference;
    uint32_t pmic_io_profile;
    bool spmi_debug_fuse_enabled;
    char *spmi_debug_fuse_word;
    bool qfprom_gpu_enabled;
    char *qfprom_gpu_speed_bin_byte;
    char *qfprom_gpu_speed_bin_word;
    char *qfprom_gpu_isense_slope_word;
    char *smem_profile;
    bool npu_smp2p_reference;
    DeviceState *npucc;
    DeviceState *npu_gdsc;
    DeviceState *npu_ipcc;
    char *aop_profile;
    char *tbu_profile;
    bool rpmh_boot_configured;
    bool sde_rsc_init_reference;
    MemoryRegion qtest_dma_alias;
    MemoryRegion qtest_gpu_dma_alias[2];
    bool gpu_smmuv500_reference;
    bool gpu_power_probe;
    bool psci_cpuidle_reference;
    uint32_t psci_cpuidle_profile;
    uint32_t gpu_smmuv500_profile;
    MemoryRegion qtest_tbu_dma_alias[QCOM_SM8250_TBU_COUNT];
    bool pcie_empty_reference;
    DeviceState *pcie[2];
    bool enable_ufs;
    bool ufs_crypto_reference, ufs_scm_raw_key_reference;
    bool ufs_boot_handoff_reference;
    bool counter_exact;
    uint32_t hyp_timer_ppi;
    uint32_t boot_el;
    bool stm_legacy_devarch_reference;
    bool ras_zero_records_compat;
    bool dsu_pmu_cycle_only;
    bool dsu_pmu_events;
    bool dsu_pmu_frequency_set;
    uint64_t dsu_pmu_frequency_hz;
    bool prng_virtual;
    uint64_t kernel_load_base;
    Clock *xo, *sleep, *fabric;
    bool gcc_boot_configured;
    bool ufs_qref_handoff;
    bool ufs_embedded_ref_clock;
    bool ufs_smmu_handoff;
    uint64_t bootstrap_fabric_hz;
    MemoryRegion qup_version;
    MemoryRegion qup_i2c_version;
    MemoryRegion ufs_ice_probe;
    TB371FCSecureBoot secure;
    struct arm_boot_info bootinfo;
    int fdt_size;
};

static const char *tb371fc_cpu_type(unsigned int index)
{
    return index < 4 ? ARM_CPU_TYPE_NAME("kryo585-silver") :
                       ARM_CPU_TYPE_NAME("cortex-a77");
}

static MemTxResult tb371fc_qup_read(void *opaque, hwaddr offset,
                                  uint64_t *value, unsigned int size,
                                  MemTxAttrs attrs)
{
    if (offset == 4 && size == 4) {
        *value = TB371FC_QUP_VERSION;
        return MEMTX_OK;
    }

    qemu_log_mask(LOG_UNIMP,
                  "tb371fc: unimplemented QUP read at 0x%" HWADDR_PRIx "\n",
                  TB371FC_QUP_BASE + offset);
    *value = 0;
    return MEMTX_ERROR;
}

static MemTxResult tb371fc_qup_write(void *opaque, hwaddr offset,
                                   uint64_t value, unsigned int size,
                                   MemTxAttrs attrs)
{
    qemu_log_mask(LOG_UNIMP,
                  "tb371fc: unimplemented QUP write at 0x%" HWADDR_PRIx "\n",
                  TB371FC_QUP_BASE + offset);
    return MEMTX_ERROR;
}

static const MemoryRegionOps tb371fc_qup_ops = {
    .read_with_attrs = tb371fc_qup_read,
    .write_with_attrs = tb371fc_qup_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

/*
 * Native I2C engines at 0x884000/0x888000/0x894000 share QUP wrapper 2.
 * Reuse the published native profile's immutable synthetic 2.5 version word;
 * it is independent of SE clocks and does not identify captured hardware or
 * execute firmware. Other wrapper registers remain absent. The SPI profile
 * already owns this address with its AHB-qualified responder, so the board
 * maps this native-only fallback only when SPI is absent.
 */
static MemTxResult tb371fc_qup_i2c_version_read(void *opaque, hwaddr offset,
                                              uint64_t *value, unsigned size,
                                              MemTxAttrs attrs)
{
    if (offset == 0 && size == 4) {
        *value = TB371FC_QUP_VERSION;
        return MEMTX_OK;
    }

    qemu_log_mask(LOG_GUEST_ERROR,
                  "tb371fc: rejected reference QUP version read at 0x%"
                  HWADDR_PRIx " size=%u\n",
                  TB371FC_QUP_I2C_VERSION + offset, size);
    *value = 0;
    return MEMTX_ERROR;
}

static MemTxResult tb371fc_qup_i2c_version_write(void *opaque, hwaddr offset,
                                               uint64_t value, unsigned size,
                                               MemTxAttrs attrs)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  "tb371fc: rejected reference QUP version write at 0x%"
                  HWADDR_PRIx " size=%u (read-only)\n",
                  TB371FC_QUP_I2C_VERSION + offset, size);
    return MEMTX_ERROR;
}

static const MemoryRegionOps tb371fc_qup_i2c_version_ops = {
    .read_with_attrs = tb371fc_qup_i2c_version_read,
    .write_with_attrs = tb371fc_qup_i2c_version_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

/*
 * Safe, immutable ICE probe profile, not an encryption engine. The native
 * DT establishes this window, but no native ICE register value was sampled.
 * VERSION major 255 is an unsupported sentinel, rejected by upstream and
 * downstream driver version checks. It does not identify the tablet's ICE.
 * FUSE and BIST cannot accidentally suggest usable keys or a successful BIST.
 * Keep UFS CAP.CS clear and reject encrypted descriptors in the UFS core.
 */
static MemTxResult tb371fc_ice_read(void *opaque, hwaddr offset,
                                  uint64_t *value, unsigned int size,
                                  MemTxAttrs attrs)
{
    *value = 0;
    if (size == 4 && !(offset & 3)) {
        switch (offset) {
        case 0x8: /* VERSION: unsupported reference major 255. */
            *value = 0xff000000;
            return MEMTX_OK;
        case 0x10: /* FUSE_SETTING: unavailable, not a native fuse reading. */
            *value = 1;
            return MEMTX_OK;
        case 0x70: /* BIST_STATUS: never claim a completed crypto self-test. */
            *value = 0xf0000000;
            return MEMTX_OK;
        }
    }
    qemu_log_mask(LOG_UNIMP, "tb371fc-ice: unsupported read offset=0x%"
                  HWADDR_PRIx " size=%u\n", offset, size);
    return MEMTX_ERROR;
}

static MemTxResult tb371fc_ice_write(void *opaque, hwaddr offset,
                                   uint64_t value, unsigned int size,
                                   MemTxAttrs attrs)
{
    qemu_log_mask(LOG_GUEST_ERROR, "tb371fc-ice: read-only unsupported "
                  "crypto profile, write offset=0x%" HWADDR_PRIx " size=%u\n",
                  offset, size);
    return MEMTX_ERROR;
}

static const MemoryRegionOps tb371fc_ice_ops = {
    .read_with_attrs = tb371fc_ice_read,
    .write_with_attrs = tb371fc_ice_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
};

/*
 * Describe the observed RAM aperture without replacing a supplied memory
 * node: stock drivers also consume its name, phandle and vendor properties.
 * Smaller explicitly requested RAM sizes are clipped to the same aperture
 * and reserve only the intersecting part of the captured firmware hole.
 * Backing memory remains physically contiguous.
 */
static void tb371fc_fixup_memory(const struct arm_boot_info *info, void *fdt)
{
    TB371FCMachineState *s = container_of(info, TB371FCMachineState, bootinfo);
    uint64_t end = TB371FC_RAM_BASE + MACHINE(s)->ram_size;
    uint64_t low_size = MIN(end, TB371FC_RAM_HOLE_BASE) - TB371FC_RAM_BASE;
    const char *hole = "/reserved-memory/firmware-hole@bbb00000";
    int node;
    g_autofree char *memory = NULL;

    if (qemu_fdt_getprop_cell(fdt, "/", "#address-cells", NULL,
                              &error_fatal) != 2 ||
        qemu_fdt_getprop_cell(fdt, "/", "#size-cells", NULL,
                              &error_fatal) != 2) {
        error_report("tb371fc requires a DT with two root address/size cells");
        exit(1);
    }

    /*
     * One node can describe all RAM banks. Keep its original path and every
     * property except reg; copying selected properties to a new node would
     * still break consumers looking up /memory or an existing phandle.
     */
    fdt_for_each_subnode(node, fdt, 0) {
        int length;
        const char *type = fdt_getprop(fdt, node, "device_type", &length);
        const char *name = fdt_get_name(fdt, node, NULL);

        if (!strcmp(name, "memory") || g_str_has_prefix(name, "memory@") ||
            (type && length == sizeof("memory") &&
             !memcmp(type, "memory", sizeof("memory")))) {
            if (memory) {
                error_report("tb371fc: multiple memory nodes are unsupported; "
                             "describe RAM banks in one node");
                exit(1);
            }
            memory = g_strdup_printf("/%s", name);
        }
    }
    if (!memory) {
        memory = g_strdup(TB371FC_MEMORY_NODE);
        qemu_fdt_add_path(fdt, memory);
    }
    qemu_fdt_setprop_string(fdt, memory, "device_type", "memory");
    if (end > TB371FC_RAM_HOLE_END) {
        qemu_fdt_setprop_sized_cells(fdt, memory, "reg",
                                     2, TB371FC_RAM_BASE, 2, low_size,
                                     2, TB371FC_RAM_HOLE_END,
                                     2, end - TB371FC_RAM_HOLE_END);
    } else {
        qemu_fdt_setprop_sized_cells(fdt, memory, "reg",
                                     2, TB371FC_RAM_BASE, 2, low_size);
    }

    if (end > TB371FC_RAM_HOLE_BASE) {
        qemu_fdt_add_path(fdt, "/reserved-memory");
        qemu_fdt_setprop_cell(fdt, "/reserved-memory", "#address-cells", 2);
        qemu_fdt_setprop_cell(fdt, "/reserved-memory", "#size-cells", 2);
        qemu_fdt_setprop(fdt, "/reserved-memory", "ranges", NULL, 0);
        qemu_fdt_add_path(fdt, hole);
        qemu_fdt_setprop_sized_cells(fdt, hole, "reg",
                                     2, TB371FC_RAM_HOLE_BASE,
                                     2, MIN(end, TB371FC_RAM_HOLE_END) -
                                        TB371FC_RAM_HOLE_BASE);
        qemu_fdt_setprop(fdt, hole, "no-map", NULL, 0);
    }

    if (!strcmp(s->smem_profile, "reference-empty")) {
        bool reserved = false;
        int count = fdt_num_mem_rsv(fdt);

        /* Preserve supplied DT content and add only the explicit reservation. */
        for (int i = 0; i < count; i++) {
            uint64_t address, size;

            if (!fdt_get_mem_rsv(fdt, i, &address, &size) &&
                address == QCOM_SMEM_BASE && size == QCOM_SMEM_SIZE) {
                reserved = true;
                break;
            }
        }
        if (!reserved) {
            int ret = fdt_add_mem_rsv(fdt, QCOM_SMEM_BASE, QCOM_SMEM_SIZE);

            if (ret < 0) {
                error_report("tb371fc: cannot reserve reference SMEM: %s",
                             fdt_strerror(ret));
                exit(1);
            }
        }
    }
}

static uint32_t tb371fc_add_fixed_clock(void *fdt, const char *path,
                                      uint32_t frequency)
{
    uint32_t phandle = qemu_fdt_alloc_phandle(fdt);

    qemu_fdt_add_subnode(fdt, path);
    qemu_fdt_setprop_string(fdt, path, "compatible", "fixed-clock");
    qemu_fdt_setprop_cell(fdt, path, "#clock-cells", 0);
    qemu_fdt_setprop_cell(fdt, path, "clock-frequency", frequency);
    qemu_fdt_setprop_cell(fdt, path, "phandle", phandle);
    return phandle;
}


static void tb371fc_add_watchdog_fdt(TB371FCMachineState *s, void *fdt)
{
    uint32_t frequency = object_property_get_uint(OBJECT(s->watchdog),
                                                   "frequency", &error_fatal);
    uint32_t clock = tb371fc_add_fixed_clock(fdt, "/watchdog-clock", frequency);

    qemu_fdt_add_subnode(fdt, TB371FC_WATCHDOG_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_WATCHDOG_NODE, "compatible",
                            "qcom,kpss-wdt");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_WATCHDOG_NODE, "reg",
                                 2, TB371FC_WATCHDOG_BASE,
                                 2, QCOM_KPSS_WATCHDOG_SIZE);
    qemu_fdt_setprop_cells(fdt, TB371FC_WATCHDOG_NODE, "interrupts", 0, 0, 4);
    qemu_fdt_setprop_cell(fdt, TB371FC_WATCHDOG_NODE, "clocks", clock);
    qemu_fdt_setprop_string(fdt, TB371FC_WATCHDOG_NODE, "qemu,model-note",
                            "Vendor-driver reference frequency; native clock "
                            "rate unmeasured; bite uses QEMU watchdog action");
}

static void tb371fc_add_ufs_fdt(TB371FCMachineState *s, void *fdt,
                                 uint32_t gcc, uint32_t xo, uint32_t smmu,
                                 uint32_t rpmh, uint32_t tlmm)
{
    uint32_t phy = qemu_fdt_alloc_phandle(fdt);
    uint32_t ufs = qemu_fdt_alloc_phandle(fdt);
    const char compatible[] = "qcom,sm8250-ufshc\0qcom,ufshc\0jedec,ufs-2.0";
    const char names[] = "core_clk\0bus_aggr_clk\0iface_clk\0"
                         "core_clk_unipro\0ref_clk\0tx_lane0_sync_clk\0"
                         "rx_lane0_sync_clk\0rx_lane1_sync_clk";
    const char phy_names[] = "ref\0ref_aux\0qref";

    qemu_fdt_add_subnode(fdt, TB371FC_UFS_NODE);
    qemu_fdt_setprop(fdt, TB371FC_UFS_NODE, "compatible",
                     compatible, sizeof(compatible));
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_UFS_NODE, "reg",
                                 2, TB371FC_UFS_BASE,
                                 2, QCOM_SM8250_UFS_HCI_SIZE);
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "interrupts",
                           0, TB371FC_UFS_SPI, 4);
    qemu_fdt_setprop_cell(fdt, TB371FC_UFS_NODE, "phandle", ufs);
    qemu_fdt_setprop_cell(fdt, TB371FC_UFS_NODE, "#reset-cells", 1);
    qemu_fdt_setprop_cell(fdt, TB371FC_UFS_NODE, "lanes-per-direction", 2);
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "iommus",
                           smmu, 0xe0, smmu, 0x4e0);
    qemu_fdt_setprop_cell(fdt, TB371FC_UFS_NODE, "phys", phy);
    qemu_fdt_setprop_string(fdt, TB371FC_UFS_NODE, "phy-names", "ufsphy");
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "resets", gcc, 33);
    qemu_fdt_setprop_string(fdt, TB371FC_UFS_NODE, "reset-names", "rst");
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "power-domains", gcc, 4);
    qemu_fdt_setprop(fdt, TB371FC_UFS_NODE, "clock-names", names,
                     sizeof(names));
    if (rpmh) {
        qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "clocks",
                               gcc, 162, gcc, 6, gcc, 161, gcc, 171, rpmh, 0,
                               gcc, 170, gcc, 168, gcc, 169);
    } else {
        qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "clocks",
                               gcc, 162, gcc, 6, gcc, 161, gcc, 171, xo,
                               gcc, 170, gcc, 168, gcc, 169);
    }
    /* Upstream group 180 is the dedicated output-only UFS_RESET pad. */
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "reset-gpios", tlmm, 180, 1);
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_NODE, "freq-table-hz",
                           37500000, 300000000, 0, 0, 0, 0,
                           37500000, 300000000, 0, 0, 0, 0, 0, 0, 0, 0);
    if (s->ufs_crypto_reference) {
        const char ice_name[] = "core_clk_ice";
        const char reg_names[] = "ufs_mem\0ufs_ice";
        uint32_t ice_clock[] = { cpu_to_be32(gcc), cpu_to_be32(164) };
        uint32_t ice_rates[] = {
            cpu_to_be32(37500000), cpu_to_be32(300000000),
        };
        int node;

        qemu_fdt_setprop_sized_cells(fdt, TB371FC_UFS_NODE, "reg",
                                     2, TB371FC_UFS_BASE,
                                     2, QCOM_SM8250_UFS_HCI_SIZE,
                                     2, TB371FC_UFS_ICE_BASE,
                                     2, TB371FC_UFS_ICE_SIZE);
        qemu_fdt_setprop(fdt, TB371FC_UFS_NODE, "reg-names",
                         reg_names, sizeof(reg_names));
        node = fdt_path_offset(fdt, TB371FC_UFS_NODE);
        if (fdt_appendprop(fdt, node, "clock-names",
                           ice_name, sizeof(ice_name)) < 0 ||
            fdt_appendprop(fdt, node, "clocks",
                           ice_clock, sizeof(ice_clock)) < 0 ||
            fdt_appendprop(fdt, node, "freq-table-hz",
                           ice_rates, sizeof(ice_rates)) < 0) {
            error_report("tb371fc: cannot append generated ICE reference DT");
            exit(EXIT_FAILURE);
        }
    }
    qemu_fdt_setprop_string(fdt, TB371FC_UFS_NODE, "qemu,model-note",
        s->ufs_crypto_reference ?
        "Digital UFS/ICE reference with real AES-XTS; no OEM secure firmware, "
        "wrapped keys, RPMB or analog calibration" :
        "Digital UFS host/PHY profile; unknown native HCI revision uses "
        "configurable reference default; ICE probe reports unsupported; "
        "no inline encryption, RPMB or analog calibration");

    qemu_fdt_add_subnode(fdt, TB371FC_UFS_PHY_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_UFS_PHY_NODE, "compatible",
                            "qcom,sm8250-qmp-ufs-phy");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_UFS_PHY_NODE, "reg",
                                 2, TB371FC_UFS_PHY_BASE,
                                 2, QCOM_SM8250_UFS_PHY_SIZE);
    qemu_fdt_setprop_cell(fdt, TB371FC_UFS_PHY_NODE, "phandle", phy);
    qemu_fdt_setprop_cell(fdt, TB371FC_UFS_PHY_NODE, "#phy-cells", 0);
    if (rpmh) {
        qemu_fdt_setprop_cells(fdt, TB371FC_UFS_PHY_NODE, "clocks",
                               rpmh, 0, gcc, 166, gcc, 148);
    } else {
        qemu_fdt_setprop_cells(fdt, TB371FC_UFS_PHY_NODE, "clocks",
                               xo, gcc, 166, gcc, 148);
    }
    qemu_fdt_setprop(fdt, TB371FC_UFS_PHY_NODE, "clock-names", phy_names,
                     sizeof(phy_names));
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_PHY_NODE, "resets", ufs, 0);
    qemu_fdt_setprop_string(fdt, TB371FC_UFS_PHY_NODE, "reset-names", "ufsphy");
    qemu_fdt_setprop_cells(fdt, TB371FC_UFS_PHY_NODE, "power-domains", gcc, 4);
}


static uint32_t tb371fc_add_smmu_fdt(void *fdt, const char *path,
                                    hwaddr base, hwaddr size,
                                    const unsigned *spis, unsigned count)
{
    const char compatible[] = "arm,smmu-v2";
    uint32_t phandle = qemu_fdt_alloc_phandle(fdt);
    g_autofree uint32_t *interrupts = g_new(uint32_t, count * 3);

    qemu_fdt_add_subnode(fdt, path);
    qemu_fdt_setprop(fdt, path, "compatible", compatible, sizeof(compatible));
    qemu_fdt_setprop_sized_cells(fdt, path, "reg", 2, base, 2, size);
    qemu_fdt_setprop_cell(fdt, path, "phandle", phandle);
    qemu_fdt_setprop_cell(fdt, path, "#iommu-cells", 1);
    qemu_fdt_setprop_cell(fdt, path, "#global-interrupts", 2);
    qemu_fdt_setprop(fdt, path, "dma-coherent", NULL, 0);
    for (unsigned i = 0; i < count; i++) {
        interrupts[i * 3] = cpu_to_be32(0);
        interrupts[i * 3 + 1] = cpu_to_be32(spis[i]);
        interrupts[i * 3 + 2] = cpu_to_be32(4);
    }
    qemu_fdt_setprop(fdt, path, "interrupts", interrupts,
                     count * 3 * sizeof(uint32_t));
    qemu_fdt_setprop_string(fdt, path, "qemu,model-note",
                            "Architectural SMMUv2 stage-1 AArch64 4K walks; "
                            "reference IDRs; apps TCU/TBU require explicit reference profile");
    return phandle;
}

static void tb371fc_add_mmio_timer_fdt(void *fdt)
{
    qemu_fdt_add_subnode(fdt, TB371FC_MMIO_TIMER_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_MMIO_TIMER_NODE, "compatible",
                            "arm,armv7-timer-mem");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_MMIO_TIMER_NODE, "reg",
                                 2, TB371FC_MMIO_TIMER_BASE, 2, 0x1000);
    qemu_fdt_setprop_cell(fdt, TB371FC_MMIO_TIMER_NODE, "clock-frequency",
                          TB371FC_TIMER_HZ);
    qemu_fdt_setprop_cell(fdt, TB371FC_MMIO_TIMER_NODE, "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, TB371FC_MMIO_TIMER_NODE, "#size-cells", 2);
    qemu_fdt_setprop(fdt, TB371FC_MMIO_TIMER_NODE, "ranges", NULL, 0);
    for (unsigned i = 0; i < 7; i++) {
        hwaddr base = TB371FC_MMIO_TIMER_BASE + 0x1000 + i * 0x2000;
        g_autofree char *path = g_strdup_printf(
            TB371FC_MMIO_TIMER_NODE "/frame@%" HWADDR_PRIx, base);

        qemu_fdt_add_subnode(fdt, path);
        qemu_fdt_setprop_cell(fdt, path, "frame-number", i);
        if (i == 0) {
            qemu_fdt_setprop_sized_cells(fdt, path, "reg",
                                         2, base, 2, 0x1000,
                                         2, base + 0x1000, 2, 0x1000);
            qemu_fdt_setprop_cells(fdt, path, "interrupts", 0, 8, 4, 0, 6, 4);
        } else {
            qemu_fdt_setprop_sized_cells(fdt, path, "reg", 2, base, 2, 0x1000);
            qemu_fdt_setprop_cells(fdt, path, "interrupts", 0, 8 + i, 4);
            qemu_fdt_setprop_string(fdt, path, "status", "disabled");
        }
    }
}


static uint32_t tb371fc_add_rpmh_fdt(TB371FCMachineState *s, void *fdt)
{
    const char *path = "/soc/rsc@18200000";
    const char *db = "/reserved-memory/command-db@80860000";
    const char *clocks = "/soc/rsc@18200000/clock-controller";
    uint32_t clock_phandle = qemu_fdt_alloc_phandle(fdt);
    uint32_t xo = tb371fc_add_fixed_clock(fdt, "/rpmh-xo", 38400000);
    const char names[] = "drv-0\0drv-1\0drv-2";

    qemu_fdt_add_path(fdt, "/reserved-memory");
    qemu_fdt_setprop_cell(fdt, "/reserved-memory", "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, "/reserved-memory", "#size-cells", 2);
    qemu_fdt_setprop(fdt, "/reserved-memory", "ranges", NULL, 0);
    qemu_fdt_add_subnode(fdt, db);
    qemu_fdt_setprop_string(fdt, db, "compatible", "qcom,cmd-db");
    qemu_fdt_setprop_sized_cells(fdt, db, "reg",
                                 2, 0x80860000, 2, RPMH_CMD_DB_SIZE);
    qemu_fdt_setprop(fdt, db, "no-map", NULL, 0);
    qemu_fdt_setprop_string(fdt, db, "qemu,profile", s->rpmh_profile);

    qemu_fdt_add_subnode(fdt, path);
    qemu_fdt_setprop_string(fdt, path, "compatible", "qcom,rpmh-rsc");
    qemu_fdt_setprop_sized_cells(fdt, path, "reg",
                                 2, 0x18200000, 2, RPMH_DRV_SIZE,
                                 2, 0x18210000, 2, RPMH_DRV_SIZE,
                                 2, 0x18220000, 2, RPMH_DRV_SIZE);
    qemu_fdt_setprop(fdt, path, "reg-names", names, sizeof(names));
    qemu_fdt_setprop_cells(fdt, path, "interrupts",
                           0, 3, 4, 0, 4, 4, 0, 5, 4);
    qemu_fdt_setprop_cell(fdt, path, "qcom,drv-id", 2);
    qemu_fdt_setprop_cell(fdt, path, "qcom,tcs-offset", 0xd00);
    qemu_fdt_setprop_cells(fdt, path, "qcom,tcs-config",
                           2, 2, 0, 3, 1, 3, 3, 1);
    qemu_fdt_setprop_string(fdt, path, "qemu,model-note",
                            "Typed digital RSC resources; command-db profile "
                            "is explicit; AOP CPU/QMP and PDC are not modeled");
    qemu_fdt_add_subnode(fdt, clocks);
    qemu_fdt_setprop_string(fdt, clocks, "compatible", "qcom,sm8250-rpmh-clk");
    qemu_fdt_setprop_cell(fdt, clocks, "#clock-cells", 1);
    qemu_fdt_setprop_cell(fdt, clocks, "phandle", clock_phandle);
    qemu_fdt_setprop_cell(fdt, clocks, "clocks", xo);
    qemu_fdt_setprop_string(fdt, clocks, "clock-names", "xo");
    return clock_phandle;
}


static uint32_t tb371fc_add_tlmm_fdt(void *fdt)
{
    const char *path = "/soc/pinctrl@f100000";
    const char names[] = "west\0south\0north";
    uint32_t phandle = qemu_fdt_alloc_phandle(fdt);

    qemu_fdt_add_subnode(fdt, path);
    qemu_fdt_setprop_string(fdt, path, "compatible", "qcom,sm8250-pinctrl");
    qemu_fdt_setprop_sized_cells(fdt, path, "reg",
                                 2, 0x0f100000, 2, 0x300000,
                                 2, 0x0f500000, 2, 0x300000,
                                 2, 0x0f900000, 2, 0x300000);
    qemu_fdt_setprop(fdt, path, "reg-names", names, sizeof(names));
    qemu_fdt_setprop_cells(fdt, path, "interrupts", 0, 208, 4);
    qemu_fdt_setprop_cell(fdt, path, "phandle", phandle);
    qemu_fdt_setprop(fdt, path, "gpio-controller", NULL, 0);
    qemu_fdt_setprop_cell(fdt, path, "#gpio-cells", 2);
    qemu_fdt_setprop(fdt, path, "interrupt-controller", NULL, 0);
    qemu_fdt_setprop_cell(fdt, path, "#interrupt-cells", 2);
    qemu_fdt_setprop_cells(fdt, path, "gpio-ranges", phandle, 0, 0, 181);
    /*
     * The retail TB371FC cannot safely expose these pads to Linux pinctrl.
     * Advertise the consumer reservation. tlmm-reserved-gpio-reference=on
     * also makes the accesses fail for a tree that forgot it.
     */
    qemu_fdt_setprop_cells(fdt, path, "gpio-reserved-ranges", 28, 4);
    qemu_fdt_setprop_string(fdt, path, "qemu,model-note",
                            "180 GPIO pads plus upstream dedicated UFS_RESET "
                            "group 180; no PDC wakeup or alternate-function fabric");
    return phandle;
}


static void tb371fc_add_smem_fdt(TB371FCMachineState *s, void *fdt)
{
    const char *region = "/reserved-memory/smem_region@80900000";
    const char *syscon = "/soc/syscon@1f40000";
    const char *hwlock = "/soc/hwlock";
    const char *smem = "/soc/qcom,smem";
    uint32_t region_phandle, syscon_phandle, lock_phandle;

    if (strcmp(s->smem_profile, "reference-empty")) {
        return;
    }
    region_phandle = qemu_fdt_alloc_phandle(fdt);
    syscon_phandle = qemu_fdt_alloc_phandle(fdt);
    lock_phandle = qemu_fdt_alloc_phandle(fdt);
    qemu_fdt_add_path(fdt, "/reserved-memory");
    qemu_fdt_setprop_cell(fdt, "/reserved-memory", "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, "/reserved-memory", "#size-cells", 2);
    qemu_fdt_setprop(fdt, "/reserved-memory", "ranges", NULL, 0);
    qemu_fdt_add_path(fdt, region);
    qemu_fdt_setprop_sized_cells(fdt, region, "reg",
                                2, QCOM_SMEM_BASE, 2, QCOM_SMEM_SIZE);
    qemu_fdt_setprop(fdt, region, "no-map", NULL, 0);
    qemu_fdt_setprop_cell(fdt, region, "phandle", region_phandle);
    qemu_fdt_add_path(fdt, syscon);
    qemu_fdt_setprop_string(fdt, syscon, "compatible", "syscon");
    qemu_fdt_setprop_sized_cells(fdt, syscon, "reg",
                                2, 0x01f40000, 2, 0x20000);
    qemu_fdt_setprop_cell(fdt, syscon, "phandle", syscon_phandle);
    qemu_fdt_add_path(fdt, hwlock);
    qemu_fdt_setprop_string(fdt, hwlock, "compatible", "qcom,tcsr-mutex");
    qemu_fdt_setprop_cell(fdt, hwlock, "#hwlock-cells", 1);
    qemu_fdt_setprop_cell(fdt, hwlock, "phandle", lock_phandle);
    qemu_fdt_setprop_cells(fdt, hwlock, "syscon", syscon_phandle, 0, 0x1000);
    qemu_fdt_add_path(fdt, smem);
    qemu_fdt_setprop_string(fdt, smem, "compatible", "qcom,smem");
    qemu_fdt_setprop_cell(fdt, smem, "memory-region", region_phandle);
    qemu_fdt_setprop_cells(fdt, smem, "hwlocks", lock_phandle, 3);
    qemu_fdt_setprop_string(fdt, smem, "qemu,model-note",
                            "Explicit empty SMEM v12 reference handoff; "
                            "no captured SBL, socinfo or remote services");
}

/*
 * Enumeration-only QOM view of the WCD938x placeholder. It carries the
 * real-device DT identity of one endpoint and nothing else: no register,
 * no SoundWire transfer and no interrupt exists behind it.
 */
#define TYPE_TB371FC_WCD938X_REFERENCE "tb371fc-wcd938x-reference"
OBJECT_DECLARE_SIMPLE_TYPE(TB371FCWcd938xReferenceState,
                           TB371FC_WCD938X_REFERENCE)

typedef struct TB371FCWcd938xEndpoint {
    const char *role;
    const char *dt_path;
    const char *compatible;
    uint32_t swr_master_spi;
    uint32_t device_number;
    uint32_t slave_id;
} TB371FCWcd938xEndpoint;

/* The codec node itself is not a SoundWire slave; its three numbers are 0. */
static const TB371FCWcd938xEndpoint tb371fc_wcd938x_endpoints[] = {
    { "rx-slave", TB371FC_WCD938X_RX_SLAVE_NODE, "qcom,wcd938x-slave",
      TB371FC_WCD938X_RX_SWR_SPI, TB371FC_WCD938X_SLAVE_DEVNUM,
      TB371FC_WCD938X_RX_SLAVE_ID },
    { "tx-slave", TB371FC_WCD938X_TX_SLAVE_NODE, "qcom,wcd938x-slave",
      TB371FC_WCD938X_TX_SWR_SPI, TB371FC_WCD938X_SLAVE_DEVNUM,
      TB371FC_WCD938X_TX_SLAVE_ID },
    { "codec", TB371FC_WCD938X_CODEC_NODE, "qcom,wcd938x-codec", 0, 0, 0 },
};

struct TB371FCWcd938xReferenceState {
    Object parent_obj;
    const TB371FCWcd938xEndpoint *endpoint;
};

static char *tb371fc_wcd938x_get_role(Object *obj, Error **errp)
{
    (void)errp;
    return g_strdup(TB371FC_WCD938X_REFERENCE(obj)->endpoint->role);
}

static char *tb371fc_wcd938x_get_dt_path(Object *obj, Error **errp)
{
    (void)errp;
    return g_strdup(TB371FC_WCD938X_REFERENCE(obj)->endpoint->dt_path);
}

static char *tb371fc_wcd938x_get_compatible(Object *obj, Error **errp)
{
    (void)errp;
    return g_strdup(TB371FC_WCD938X_REFERENCE(obj)->endpoint->compatible);
}

#define TB371FC_WCD938X_NUMBER_GETTER(field)                             \
static void tb371fc_wcd938x_get_##field(Object *obj, Visitor *v,         \
                                        const char *name, void *opaque,  \
                                        Error **errp)                    \
{                                                                        \
    uint32_t value = TB371FC_WCD938X_REFERENCE(obj)->endpoint->field;    \
                                                                         \
    (void)opaque;                                                        \
    visit_type_uint32(v, name, &value, errp);                            \
}

TB371FC_WCD938X_NUMBER_GETTER(swr_master_spi)
TB371FC_WCD938X_NUMBER_GETTER(device_number)
TB371FC_WCD938X_NUMBER_GETTER(slave_id)

static void tb371fc_wcd938x_reference_init(Object *obj)
{
    TB371FCWcd938xReferenceState *s = TB371FC_WCD938X_REFERENCE(obj);

    /*
     * The machine selects the endpoint before attaching the object. The
     * codec entry is the safe default because it claims no bus identity.
     */
    s->endpoint =
        &tb371fc_wcd938x_endpoints[ARRAY_SIZE(tb371fc_wcd938x_endpoints) - 1];
    object_property_add_str(obj, "role", tb371fc_wcd938x_get_role, NULL);
    object_property_add_str(obj, "dt-path", tb371fc_wcd938x_get_dt_path,
                            NULL);
    object_property_add_str(obj, "compatible",
                            tb371fc_wcd938x_get_compatible, NULL);
    object_property_add(obj, "swr-master-spi", "uint32",
                        tb371fc_wcd938x_get_swr_master_spi, NULL, NULL,
                        NULL);
    object_property_add(obj, "device-number", "uint32",
                        tb371fc_wcd938x_get_device_number, NULL, NULL, NULL);
    object_property_add(obj, "slave-id", "uint32",
                        tb371fc_wcd938x_get_slave_id, NULL, NULL, NULL);
}

static const TypeInfo tb371fc_wcd938x_reference_type = {
    .name = TYPE_TB371FC_WCD938X_REFERENCE,
    .parent = TYPE_OBJECT,
    .instance_size = sizeof(TB371FCWcd938xReferenceState),
    .instance_init = tb371fc_wcd938x_reference_init,
};

static void tb371fc_wcd938x_reference_register_types(void)
{
    type_register_static(&tb371fc_wcd938x_reference_type);
}

type_init(tb371fc_wcd938x_reference_register_types)

static const VMStateDescription vmstate_tb371fc_tpm_config = {
    .name = "tb371fc/tpm-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(tpm_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_tb371fc_wcd938x_config = {
    .name = "tb371fc/wcd938x-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(wcd938x_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

/*
 * Declare the captured codec nodes and nothing else. No memory region is
 * created here: the macro, SoundWire master and codec registers stay
 * unmapped, so every access to them aborts in the guest.
 */
static void tb371fc_add_wcd938x_fdt(void *fdt)
{
    static const char *const paths[] = {
        TB371FC_WCD938X_APR_NODE, TB371FC_WCD938X_Q6_NODE,
        TB371FC_WCD938X_BOLERO_NODE, TB371FC_WCD938X_RX_MACRO_NODE,
        TB371FC_WCD938X_RX_SWR_NODE, TB371FC_WCD938X_RX_SLAVE_NODE,
        TB371FC_WCD938X_TX_MACRO_NODE, TB371FC_WCD938X_TX_SWR_NODE,
        TB371FC_WCD938X_TX_SLAVE_NODE, TB371FC_WCD938X_CODEC_NODE,
    };

    for (unsigned i = 0; i < ARRAY_SIZE(paths); i++) {
        qemu_fdt_add_path(fdt, paths[i]);
    }
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_APR_NODE, "compatible",
                            "qcom,msm-audio-apr");
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_APR_NODE,
                            "qemu,wcd938x-reference-note",
                            "Enumeration-only WCD938x placeholder from the "
                            "real-device DT: no LPASS macro, SoundWire "
                            "master or codec register is mapped, no "
                            "interrupt is generated and every access to "
                            "those addresses aborts");
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_Q6_NODE, "compatible",
                            "qcom,q6core-audio");
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_BOLERO_NODE, "compatible",
                            "qcom,bolero-codec");

    /* The captured macro reg is one address and a zero size. */
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_RX_MACRO_NODE, "compatible",
                            "qcom,rx-macro");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_WCD938X_RX_MACRO_NODE, "reg",
                                 2, TB371FC_WCD938X_RX_MACRO_BASE, 2, 0);
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_TX_MACRO_NODE, "compatible",
                            "qcom,tx-macro");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_WCD938X_TX_MACRO_NODE, "reg",
                                 2, TB371FC_WCD938X_TX_MACRO_BASE, 2, 0);

    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_RX_SWR_NODE, "compatible",
                            "qcom,swr-mstr");
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_TX_SWR_NODE, "compatible",
                            "qcom,swr-mstr");
    for (unsigned i = 0; i < 2; i++) {
        const char *swr = i ? TB371FC_WCD938X_TX_SWR_NODE :
                              TB371FC_WCD938X_RX_SWR_NODE;

        qemu_fdt_setprop_cell(fdt, swr, "#address-cells", 2);
        qemu_fdt_setprop_cell(fdt, swr, "#size-cells", 0);
        qemu_fdt_setprop_cells(fdt, swr, "interrupts", 0,
                               i ? TB371FC_WCD938X_TX_SWR_SPI :
                                   TB371FC_WCD938X_RX_SWR_SPI, 4);
        qemu_fdt_setprop_string(fdt, swr, "interrupt-names",
                                "swr_master_irq");
    }

    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_RX_SLAVE_NODE, "compatible",
                            "qcom,wcd938x-slave");
    qemu_fdt_setprop_cells(fdt, TB371FC_WCD938X_RX_SLAVE_NODE, "reg",
                           TB371FC_WCD938X_SLAVE_DEVNUM,
                           TB371FC_WCD938X_RX_SLAVE_ID);
    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_TX_SLAVE_NODE, "compatible",
                            "qcom,wcd938x-slave");
    qemu_fdt_setprop_cells(fdt, TB371FC_WCD938X_TX_SLAVE_NODE, "reg",
                           TB371FC_WCD938X_SLAVE_DEVNUM,
                           TB371FC_WCD938X_TX_SLAVE_ID);

    qemu_fdt_setprop_string(fdt, TB371FC_WCD938X_CODEC_NODE, "compatible",
                            "qcom,wcd938x-codec");
}

static void tb371fc_create_wcd938x_reference(TB371FCMachineState *s)
{
    for (unsigned i = 0; i < ARRAY_SIZE(tb371fc_wcd938x_endpoints); i++) {
        const TB371FCWcd938xEndpoint *e = &tb371fc_wcd938x_endpoints[i];
        g_autofree char *name = g_strdup_printf("wcd938x-%s", e->role);
        Object *obj = object_new(TYPE_TB371FC_WCD938X_REFERENCE);

        TB371FC_WCD938X_REFERENCE(obj)->endpoint = e;
        object_property_add_child(OBJECT(s), name, obj);
    }
}

/*
 * The guest's DTB travels in RAM while the QOM objects do not. Register the
 * profile in both configurations: a destination with a different setting
 * must refuse the stream instead of silently restoring the source DTB.
 */
static void tb371fc_register_wcd938x_config(TB371FCMachineState *s)
{
    s->wcd938x_profile = s->wcd938x_reference ? 1 : 0;
    vmstate_register(NULL, 0, &vmstate_tb371fc_wcd938x_config, s);
}

static void tb371fc_create_fdt(TB371FCMachineState *s)
{
    MachineState *ms = MACHINE(s);
    const char compatible[] = "qemu,tb371fc\0lenovo,tb371fc\0qcom,sm8250";
    const char qup_clock_names[] = "m-ahb\0s-ahb";
    const char gcc_clock_names[] = "bi_tcxo\0bi_tcxo_ao\0sleep_clk";
    uint32_t gic_phandle, gcc_phandle, xo_clock, sleep_clock, apps_smmu;
    uint32_t rpmh_clock = 0, tlmm;
    void *fdt = create_device_tree(&s->fdt_size);

    if (!fdt) {
        error_report("tb371fc: could not allocate device tree");
        exit(1);
    }
    ms->fdt = fdt;
    qemu_fdt_setprop_cell(fdt, "/", "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, "/", "#size-cells", 2);
    qemu_fdt_setprop(fdt, "/", "compatible", compatible, sizeof(compatible));
    qemu_fdt_setprop_string(fdt, "/", "model",
                            "QEMU experimental Lenovo TB371FC functional subset");
    qemu_fdt_setprop_string(fdt, "/", "qemu,cpu-model-note",
                            "CPU0-3 Cortex-A55 Kryo surrogate; CPU4-7 "
                            "Cortex-A77 r1p0 REVIDR 3; reference cache "
                            "geometry; no timing fidelity");
    qemu_fdt_setprop_string(fdt, "/", "qemu,qup-model-note",
                            "GCC gates and reset connected to GENI UART; "
                            "synthetic QUP 2.5 version; FIFO only");
    qemu_fdt_setprop_string(fdt, "/", "qemu,clock-model-note",
                            "GCC XO 19.2 MHz from board XO divided by two; "
                            "AHB rate is configurable bootstrap fabric input, "
                            "not a measured tablet frequency");
    qemu_fdt_setprop_u64(fdt, "/", "qemu,bootstrap-fabric-hz",
                         s->bootstrap_fabric_hz);

    qemu_fdt_add_subnode(fdt, "/chosen");
    qemu_fdt_setprop_string(fdt, "/chosen", "stdout-path",
                            TB371FC_UART_NODE ":115200n8");
    qemu_fdt_add_subnode(fdt, "/aliases");
    qemu_fdt_setprop_string(fdt, "/aliases", "serial0", TB371FC_UART_NODE);

    qemu_fdt_add_subnode(fdt, "/cpus");
    qemu_fdt_setprop_cell(fdt, "/cpus", "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, "/cpus", "#size-cells", 0);
    for (unsigned int i = 0; i < TB371FC_CPUS; i++) {
        g_autofree char *path = g_strdup_printf("/cpus/cpu@%x", i << 8);

        qemu_fdt_add_subnode(fdt, path);
        qemu_fdt_setprop_string(fdt, path, "device_type", "cpu");
        qemu_fdt_setprop_string(fdt, path, "compatible",
                                s->cpu[i]->dtb_compatible);
        qemu_fdt_setprop_u64(fdt, path, "reg", i << 8);
        if (!s->secure.enabled) {
            qemu_fdt_setprop_string(fdt, path, "enable-method", "psci");
        }
    }

    /* Native EL3 firmware owns any PSCI service; do not advertise one. */
    if (!s->secure.enabled) {
        qemu_fdt_add_subnode(fdt, "/psci");
        qemu_fdt_setprop_string(fdt, "/psci", "compatible", "arm,psci-1.0");
        qemu_fdt_setprop_string(fdt, "/psci", "method", "smc");
    }
    if (s->scm_mem_assign_reference) {
        static const char scm_compat[] = "qcom,scm-sm8250\0qcom,scm";

        qemu_fdt_add_subnode(fdt, "/firmware");
        qemu_fdt_add_subnode(fdt, "/firmware/scm");
        qemu_fdt_setprop(fdt, "/firmware/scm", "compatible", scm_compat,
                         sizeof(scm_compat));
        qemu_fdt_setprop_cell(fdt, "/firmware/scm", "#reset-cells", 1);
    }

    xo_clock = tb371fc_add_fixed_clock(fdt, "/gcc-bi-tcxo",
                                     TB371FC_GCC_XO_HZ);
    sleep_clock = tb371fc_add_fixed_clock(fdt, "/sleep-clock",
                                        TB371FC_SLEEP_HZ);

    qemu_fdt_add_subnode(fdt, "/soc");
    qemu_fdt_setprop_string(fdt, "/soc", "compatible", "simple-bus");
    qemu_fdt_setprop_cell(fdt, "/soc", "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, "/soc", "#size-cells", 2);
    qemu_fdt_setprop(fdt, "/soc", "ranges", NULL, 0);
    if (s->rpmh) {
        rpmh_clock = tb371fc_add_rpmh_fdt(s, fdt);
    }
    tlmm = tb371fc_add_tlmm_fdt(fdt);

    gcc_phandle = qemu_fdt_alloc_phandle(fdt);
    qemu_fdt_add_subnode(fdt, TB371FC_GCC_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_GCC_NODE, "compatible",
                            "qcom,gcc-sm8250");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_GCC_NODE, "reg",
                                 2, TB371FC_GCC_BASE,
                                 2, SM8250_GCC_MMIO_SIZE);
    qemu_fdt_setprop_cell(fdt, TB371FC_GCC_NODE, "#clock-cells", 1);
    qemu_fdt_setprop_cell(fdt, TB371FC_GCC_NODE, "#reset-cells", 1);
    qemu_fdt_setprop_cell(fdt, TB371FC_GCC_NODE, "#power-domain-cells", 1);
    qemu_fdt_setprop_cell(fdt, TB371FC_GCC_NODE, "phandle", gcc_phandle);
    qemu_fdt_setprop(fdt, TB371FC_GCC_NODE, "clock-names",
                     gcc_clock_names, sizeof(gcc_clock_names));
    if (rpmh_clock) {
        qemu_fdt_setprop_cells(fdt, TB371FC_GCC_NODE, "clocks",
                               rpmh_clock, 0, rpmh_clock, 1, sleep_clock);
    } else {
        qemu_fdt_setprop_cells(fdt, TB371FC_GCC_NODE, "clocks",
                               xo_clock, xo_clock, sleep_clock);
    }

    gic_phandle = qemu_fdt_alloc_phandle(fdt);
    qemu_fdt_setprop_cell(fdt, "/", "interrupt-parent", gic_phandle);
    qemu_fdt_add_subnode(fdt, TB371FC_GIC_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_GIC_NODE, "compatible", "arm,gic-v3");
    qemu_fdt_setprop(fdt, TB371FC_GIC_NODE, "interrupt-controller", NULL, 0);
    qemu_fdt_setprop_cell(fdt, TB371FC_GIC_NODE, "#interrupt-cells", 3);
    qemu_fdt_setprop_cell(fdt, TB371FC_GIC_NODE, "#address-cells", 0);
    qemu_fdt_setprop_cell(fdt, TB371FC_GIC_NODE, "#redistributor-regions", 1);
    qemu_fdt_setprop_u64(fdt, TB371FC_GIC_NODE, "redistributor-stride",
                         0x20000);
    qemu_fdt_setprop_cell(fdt, TB371FC_GIC_NODE, "phandle", gic_phandle);
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_GIC_NODE, "reg",
                                 2, TB371FC_GIC_DIST_BASE,
                                 2, TB371FC_GIC_DIST_SIZE,
                                 2, TB371FC_GIC_REDIST_BASE,
                                 2, TB371FC_GIC_REDIST_SIZE);
    qemu_fdt_setprop_cells(fdt, TB371FC_GIC_NODE, "interrupts",
                           1, TB371FC_PPI_MAINT, 4);

    qemu_fdt_add_subnode(fdt, "/timer");
    qemu_fdt_setprop_string(fdt, "/timer", "compatible", "arm,armv8-timer");
    qemu_fdt_setprop_cell(fdt, "/timer", "clock-frequency", TB371FC_TIMER_HZ);
    qemu_fdt_setprop_cells(fdt, "/timer", "interrupts",
                           1, TB371FC_PPI_SEC_TIMER, 8,
                           1, TB371FC_PPI_PHYS_TIMER, 8,
                           1, TB371FC_PPI_VIRT_TIMER, 8,
                           1, s->hyp_timer_ppi, 8);
    qemu_fdt_setprop(fdt, "/timer", "always-on", NULL, 0);

    tb371fc_add_mmio_timer_fdt(fdt);
    tb371fc_add_watchdog_fdt(s, fdt);
    if (s->qca6390) {
        const char *node = "/soc/pcie@1c00000";

        qemu_fdt_add_subnode(fdt, node);
        qemu_fdt_setprop_string(fdt, node, "compatible", "qemu,tb371fc-rc0-ecam");
        qemu_fdt_setprop_string(fdt, node, "status", "okay");
        qemu_fdt_setprop_sized_cells(fdt, node, "reg",
            2, QCOM_SM8250_PCIE_PARF_BASE, 2, QCOM_SM8250_PCIE_PARF_SIZE,
            2, QCOM_SM8250_PCIE_PHY_BASE, 2, QCOM_SM8250_PCIE_PHY_SIZE,
            2, QCOM_SM8250_PCIE_DBI_BASE, 2, 0x2000,
            2, QCOM_SM8250_PCIE_CONF_BASE, 2, QCOM_SM8250_PCIE_CONF_SIZE,
            2, QCOM_SM8250_PCIE_MEM_BASE, 2, QCOM_SM8250_PCIE_MEM_SIZE,
            2, QCOM_SM8250_PCIE_ECAM_BASE, 2, QCOM_SM8250_PCIE_ECAM_SIZE);
    }
    if (s->paravirt_pcie) {
        tb371fc_paravirt_pcie_fdt(fdt, gic_phandle);
    }
    apps_smmu = tb371fc_add_smmu_fdt(fdt, TB371FC_APPS_SMMU_NODE,
        TB371FC_APPS_SMMU_BASE, 0x100000, tb371fc_apps_smmu_spis,
        ARRAY_SIZE(tb371fc_apps_smmu_spis));
    tb371fc_add_smmu_fdt(fdt, TB371FC_KGSL_SMMU_NODE,
        TB371FC_KGSL_SMMU_BASE, 0x10000, tb371fc_kgsl_smmu_spis,
        ARRAY_SIZE(tb371fc_kgsl_smmu_spis));

    qemu_fdt_add_subnode(fdt, TB371FC_QUP_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_QUP_NODE, "compatible",
                            "qcom,geni-se-qup");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_QUP_NODE, "reg",
                                 2, TB371FC_QUP_BASE, 2, TB371FC_QUP_SIZE);
    qemu_fdt_setprop_cell(fdt, TB371FC_QUP_NODE, "#address-cells", 2);
    qemu_fdt_setprop_cell(fdt, TB371FC_QUP_NODE, "#size-cells", 2);
    qemu_fdt_setprop(fdt, TB371FC_QUP_NODE, "ranges", NULL, 0);
    qemu_fdt_setprop(fdt, TB371FC_QUP_NODE, "clock-names", qup_clock_names,
                     sizeof(qup_clock_names));
    qemu_fdt_setprop_cells(fdt, TB371FC_QUP_NODE, "clocks",
                           gcc_phandle, TB371FC_GCC_QUP_M_AHB,
                           gcc_phandle, TB371FC_GCC_QUP_S_AHB);

    qemu_fdt_add_subnode(fdt, TB371FC_UART_NODE);
    qemu_fdt_setprop_string(fdt, TB371FC_UART_NODE, "compatible",
                            "qcom,geni-debug-uart");
    qemu_fdt_setprop_sized_cells(fdt, TB371FC_UART_NODE, "reg",
                                 2, TB371FC_UART_BASE, 2, TB371FC_UART_SIZE);
    qemu_fdt_setprop_cells(fdt, TB371FC_UART_NODE, "interrupts",
                           0, TB371FC_UART_SPI, 4);
    qemu_fdt_setprop_string(fdt, TB371FC_UART_NODE, "clock-names", "se");
    qemu_fdt_setprop_cells(fdt, TB371FC_UART_NODE, "clocks",
                           gcc_phandle, TB371FC_GCC_UART_CLK);
    qemu_fdt_setprop_cell(fdt, TB371FC_UART_NODE, "current-speed", 115200);
    qemu_fdt_setprop_string(fdt, TB371FC_UART_NODE, "status", "okay");

    if (s->sdcc2_reference) {
        const char irq_names[] = "hc_irq\0pwr_irq";
        const char clock_names[] = "iface\0core\0xo";

        qemu_fdt_add_subnode(fdt, TB371FC_SDCC2_NODE);
        qemu_fdt_setprop_string(fdt, TB371FC_SDCC2_NODE, "compatible",
                                "qcom,sdhci-msm-v5");
        qemu_fdt_setprop_sized_cells(fdt, TB371FC_SDCC2_NODE, "reg",
                                     2, QCOM_SM8250_SDCC2_BASE,
                                     2, QCOM_SM8250_SDCC2_SIZE);
        qemu_fdt_setprop_cells(fdt, TB371FC_SDCC2_NODE, "interrupts",
                               0, TB371FC_SDCC2_HC_SPI, 4,
                               0, TB371FC_SDCC2_PWR_SPI, 4);
        qemu_fdt_setprop(fdt, TB371FC_SDCC2_NODE, "interrupt-names",
                         irq_names, sizeof(irq_names));
        qemu_fdt_setprop_cells(fdt, TB371FC_SDCC2_NODE, "clocks",
                               gcc_phandle, TB371FC_GCC_SDCC2_AHB,
                               gcc_phandle, TB371FC_GCC_SDCC2_APPS, xo_clock);
        qemu_fdt_setprop(fdt, TB371FC_SDCC2_NODE, "clock-names",
                         clock_names, sizeof(clock_names));
        qemu_fdt_setprop_cell(fdt, TB371FC_SDCC2_NODE, "bus-width", 4);
        qemu_fdt_setprop_cells(fdt, TB371FC_SDCC2_NODE, "cd-gpios",
                               tlmm, TB371FC_SDCC2_CD_GPIO, 0);
        qemu_fdt_setprop(fdt, TB371FC_SDCC2_NODE, "no-mmc", NULL, 0);
        qemu_fdt_setprop(fdt, TB371FC_SDCC2_NODE, "no-sdio", NULL, 0);
    }

    if (s->ufs) {
        tb371fc_add_ufs_fdt(s, fdt, gcc_phandle, xo_clock, apps_smmu,
                            rpmh_clock, tlmm);
    }

    tb371fc_add_smem_fdt(s, fdt);
#ifdef CONFIG_TB371FC_LIBTPMS
    if (s->tpm_profile) {
        tb371fc_tpm_fdt(fdt);
    }
#endif
    if (s->wcd938x_reference) {
        tb371fc_add_wcd938x_fdt(fdt);
    }
    tb371fc_fixup_memory(&s->bootinfo, fdt);
}

static void *tb371fc_get_dtb(const struct arm_boot_info *info, int *size)
{
    TB371FCMachineState *s = container_of(info, TB371FCMachineState, bootinfo);

    *size = s->fdt_size;
    /* The loader may free this buffer when an ELF leaves no room for it. */
    return g_memdup2(MACHINE(s)->fdt, *size);
}

static const CPUArchIdList *tb371fc_possible_cpu_arch_ids(MachineState *ms)
{
    if (!ms->possible_cpus) {
        ms->possible_cpus = g_malloc0(sizeof(CPUArchIdList) +
                                     TB371FC_CPUS * sizeof(CPUArchId));
        ms->possible_cpus->len = TB371FC_CPUS;
        for (unsigned int i = 0; i < TB371FC_CPUS; i++) {
            CPUArchId *id = &ms->possible_cpus->cpus[i];

            id->type = tb371fc_cpu_type(i);
            id->arch_id = i << 8;
            id->props.has_socket_id = true;
            id->props.socket_id = 0;
            id->props.has_core_id = true;
            id->props.core_id = i;
            id->props.has_thread_id = true;
            id->props.thread_id = 0;
        }
    }
    return ms->possible_cpus;
}

static CpuInstanceProperties tb371fc_cpu_index_to_props(MachineState *ms,
                                                       unsigned int index)
{
    const CPUArchIdList *cpus = tb371fc_possible_cpu_arch_ids(ms);

    if (index == TB371FC_CPUS) {
        /* The embedded M3 is not an application CPU or hotplug slot. */
        return (CpuInstanceProperties) { 0 };
    }
    assert(index < cpus->len);
    return cpus->cpus[index].props;
}

static void tb371fc_create_dsu_pmu(TB371FCMachineState *s)
{
    if (s->dsu_pmu_cycle_only && s->dsu_pmu_events) {
        error_report("tb371fc: dsu-pmu-events and dsu-pmu-cycle-only are exclusive");
        exit(1);
    }
    if (s->dsu_pmu_frequency_set && !s->dsu_pmu_events) {
        error_report("tb371fc: dsu-pmu-frequency-hz requires dsu-pmu-events=on");
        exit(1);
    }
    if (s->secure.enabled && (s->dsu_pmu_cycle_only || s->dsu_pmu_events)) {
        error_report("tb371fc: synthetic DSU PMU profiles require EL3 off");
        exit(1);
    }
    /* Always present so migration can reject enabled/disabled mismatches. */
    s->dsu_pmu = qdev_new(TYPE_TB371FC_DSU_PMU);
    object_property_add_child(OBJECT(s), "dsu-pmu", OBJECT(s->dsu_pmu));
    qdev_prop_set_bit(s->dsu_pmu, "enabled",
                      s->dsu_pmu_cycle_only || s->dsu_pmu_events);
    qdev_prop_set_bit(s->dsu_pmu, "cpu-cycles-events", s->dsu_pmu_events);
    qdev_prop_set_uint64(s->dsu_pmu, "reference-frequency-hz",
                         s->dsu_pmu_events ? s->dsu_pmu_frequency_hz :
                         UINT64_C(1000000000));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->dsu_pmu), &error_fatal);
}

/* The PSCI policy is fixed for the whole machine, including the off profile. */
static const VMStateDescription vmstate_tb371fc_psci_cpuidle_config = {
    .name = "tb371fc-psci-cpuidle-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(psci_cpuidle_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_create_cpus(TB371FCMachineState *s, MemoryRegion *sysmem)
{
    const CPUArchIdList *cpus = tb371fc_possible_cpu_arch_ids(MACHINE(s));

    /* Profile 3 combines latched GIC wake with retained CPU wait state. */
    s->psci_cpuidle_profile = s->psci_cpuidle_reference ? 3 : 0;
    vmstate_register(NULL, 0, &vmstate_tb371fc_psci_cpuidle_config, s);
    for (unsigned int i = 0; i < TB371FC_CPUS; i++) {
        g_autofree char *name = g_strdup_printf("cpu%u", i);
        Object *obj = object_new(cpus->cpus[i].type);

        s->cpu[i] = ARM_CPU(obj);
        s->cpu[i]->tb371fc_psci_cpuidle_reference = s->psci_cpuidle_reference;
        CPU(obj)->cpu_index = i;
        object_property_add_child(OBJECT(s), name, obj);
        object_property_set_int(obj, "mp-affinity", cpus->cpus[i].arch_id,
                                &error_abort);
        object_property_set_int(obj, "cntfrq", TB371FC_TIMER_HZ, &error_abort);
        object_property_set_bool(obj, "cntfrq-exact", s->counter_exact,
                                 &error_abort);
        object_property_set_bool(obj, "tb371fc-ras-zero-records-compat",
                                 s->ras_zero_records_compat, &error_abort);
        /* REVIDR_EL1 as read from the tablet: 0x1f on CPU0-3, 0x3 on 4-7. */
        object_property_set_int(obj, "revidr", i < 4 ? 0x1f : 3, &error_abort);
        object_property_set_bool(obj, "has_el3", s->secure.enabled,
                                 &error_abort);
        object_property_set_bool(obj, "has_el2", true, &error_abort);
        object_property_set_bool(obj, "tb371fc-boot-el1", s->boot_el == 1,
                                 &error_abort);
        object_property_set_bool(obj, "start-powered-off",
                                 i != 0 && !s->secure.release_all,
                                 &error_abort);
        object_property_set_int(obj, "psci-conduit", s->secure.enabled ?
                                QEMU_PSCI_CONDUIT_DISABLED :
                                QEMU_PSCI_CONDUIT_SMC, &error_abort);
        object_property_set_link(obj, "memory", OBJECT(sysmem), &error_abort);
        if (s->secure.enabled) {
            object_property_set_link(obj, "secure-memory",
                                     OBJECT(&s->secure.memory), &error_abort);
        }
        qdev_realize(DEVICE(obj), NULL, &error_fatal);
        tb371fc_dsu_pmu_attach_cpu(s->dsu_pmu, s->cpu[i]);
        object_unref(obj);
    }
}

static void tb371fc_create_gic(TB371FCMachineState *s)
{
    SysBusDevice *busdev;
    QList *redists = qlist_new();
    const struct {
        unsigned int output;
        unsigned int ppi;
    } timer_irqs[] = {
        { GTIMER_PHYS, TB371FC_PPI_PHYS_TIMER },
        { GTIMER_VIRT, TB371FC_PPI_VIRT_TIMER },
        { GTIMER_HYP, s->hyp_timer_ppi },
        { GTIMER_SEC, TB371FC_PPI_SEC_TIMER },
    };

    s->gic = qdev_new(TYPE_ARM_GICV3);
    object_property_add_child(OBJECT(s), "gic", OBJECT(s->gic));
    qdev_prop_set_uint32(s->gic, "revision", 3);
    qdev_prop_set_uint32(s->gic, "num-cpu", TB371FC_CPUS);
    qdev_prop_set_uint32(s->gic, "num-irq", TB371FC_NUM_SPI + 32);
    qdev_prop_set_bit(s->gic, "has-security-extensions", s->secure.enabled);
    qdev_prop_set_bit(s->gic, "has-lpi", false);
    qdev_prop_set_bit(s->gic, "wakeup-reference", s->psci_cpuidle_reference);
    qlist_append_int(redists, TB371FC_CPUS);
    qdev_prop_set_array(s->gic, "redist-region-count", redists);
    busdev = SYS_BUS_DEVICE(s->gic);
    sysbus_realize_and_unref(busdev, &error_fatal);
    sysbus_mmio_map(busdev, 0, TB371FC_GIC_DIST_BASE);
    sysbus_mmio_map(busdev, 1, TB371FC_GIC_REDIST_BASE);

    for (unsigned int i = 0; i < TB371FC_CPUS; i++) {
        DeviceState *cpu = DEVICE(s->cpu[i]);
        unsigned int ppi_base = TB371FC_NUM_SPI + i * GIC_INTERNAL + 16;

        for (unsigned int j = 0; j < ARRAY_SIZE(timer_irqs); j++) {
            qemu_irq irq = qdev_get_gpio_in(s->gic,
                                            ppi_base + timer_irqs[j].ppi);

            qdev_connect_gpio_out(cpu, timer_irqs[j].output,
                                  irq);
        }
        qdev_connect_gpio_out_named(cpu, "gicv3-maintenance-interrupt", 0,
                                    qdev_get_gpio_in(s->gic, ppi_base +
                                                     TB371FC_PPI_MAINT));
        sysbus_connect_irq(busdev, i, qdev_get_gpio_in(cpu, ARM_CPU_IRQ));
        sysbus_connect_irq(busdev, i + TB371FC_CPUS,
                           qdev_get_gpio_in(cpu, ARM_CPU_FIQ));
        sysbus_connect_irq(busdev, i + 2 * TB371FC_CPUS,
                           qdev_get_gpio_in(cpu, ARM_CPU_VIRQ));
        sysbus_connect_irq(busdev, i + 3 * TB371FC_CPUS,
                           qdev_get_gpio_in(cpu, ARM_CPU_VFIQ));
        if (s->psci_cpuidle_reference) {
            qdev_connect_gpio_out_named(s->gic, "wake-request", i,
                qdev_get_gpio_in_named(cpu, "psci-wake-request", 0));
        }
    }
}


static void tb371fc_create_rpmh(TB371FCMachineState *s)
{
    DeviceState *dev;

    if (!strcmp(s->rpmh_profile, "off")) {
        if (s->rpmh_cmd_db && *s->rpmh_cmd_db) {
            error_report("tb371fc: rpmh-cmd-db requires rpmh-profile=file");
            exit(1);
        }
        return;
    }
    if ((!strcmp(s->rpmh_profile, "file") &&
         (!s->rpmh_cmd_db || !*s->rpmh_cmd_db)) ||
        (!strcmp(s->rpmh_profile, "reference") &&
         s->rpmh_cmd_db && *s->rpmh_cmd_db)) {
        error_report("tb371fc: select either an explicit reference RPMh profile "
                     "or file profile with rpmh-cmd-db");
        exit(1);
    }
    dev = qdev_new(TYPE_QCOM_SM8250_RPMH);
    s->rpmh = dev;
    object_property_add_child(OBJECT(s), "rpmh", OBJECT(dev));
    qdev_prop_set_bit(dev, "reference-cmd-db",
                      !strcmp(s->rpmh_profile, "reference"));
    qdev_prop_set_bit(dev, "boot-configured", s->rpmh_boot_configured);
    if (s->rpmh_cmd_db && *s->rpmh_cmd_db) {
        qdev_prop_set_string(dev, "cmd-db-file", s->rpmh_cmd_db);
    }
    s->board_xo = clock_new(OBJECT(s), "xo-board");
    clock_set_hz(s->board_xo, 38400000);
    qdev_connect_clock_in(dev, "xo-board", s->board_xo);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    for (unsigned i = 0; i < RPMH_DRVS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), i, 0x18200000 + i * RPMH_DRV_SIZE);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), i,
                           qdev_get_gpio_in(s->gic, 3 + i));
    }
    /* A read-only firmware-owned region overlays the reserved physical RAM. */
    sysbus_mmio_map_overlap(SYS_BUS_DEVICE(dev), 3, 0x80860000, 1);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), RPMH_DISPLAY_MMIO, 0x0af20000);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), RPMH_DISPLAY_DRV,
                       qdev_get_gpio_in(s->gic, 129));
    /*
     * GMU's local/GPU RSCC apertures alias this same physical TCS window.
     * Completion remains available in GPU TCS status/IRQ registers. The
     * internal CM3 IRQ route is not guessed from the APPS GIC routing.
     */
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), RPMH_GPU_MMIO, 0x03de0000);
    clock_set_source(s->xo, qdev_get_clock_out(dev, "bi_tcxo"));
}

static void tb371fc_create_sde_rsc(TB371FCMachineState *s)
{
    DeviceState *dev;

    if (!s->sde_rsc_init_reference) {
        return;
    }
    if (!s->rpmh) {
        error_report("tb371fc: sde-rsc-init-reference requires RPMh enabled");
        exit(1);
    }
    dev = qdev_new(TYPE_QCOM_SM8250_SDE_RSC);
    object_property_add_child(OBJECT(s), "sde-rsc", OBJECT(dev));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    /* Original-DT wrapper plus only non-TCS subwindows of the shared DRV. */
    qcom_sm8250_sde_rsc_map(dev, 0x0af20000, 0x0af30000);
}

static void tb371fc_create_gpu_cx_gdsc(TB371FCMachineState *s)
{
    DeviceState *gdsc;

    if (s->gpu_power_probe && !s->rpmh) {
        error_report("tb371fc: tb371fc-gpu-power-probe requires "
                     "rpmh-profile=reference or rpmh-profile=file "
                     "(rpmh-profile=%s)", s->rpmh_profile);
        exit(EXIT_FAILURE);
    }
    gdsc = qdev_new(TYPE_QCOM_GPU_CX_GDSC);
    object_property_add_child(OBJECT(s), "gpu-cx-gdsc", OBJECT(gdsc));
    if (s->gpu_power_probe) {
        qdev_prop_set_bit(gdsc, "power-probe", true);
        /* Deterministic known-collapsed software reset, not a TZ vote sample. */
        qdev_prop_set_bit(gdsc, "boot-collapsed-reference", true);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gdsc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), 0, 0x03d9106c);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), 1, 0x03d91540);
    if (s->rpmh) {
        /* Resource power[1] is cx.lvl; this is digital ARC availability. */
        qdev_connect_gpio_out_named(s->rpmh, "power", 1,
            qdev_get_gpio_in_named(gdsc, "parent-on", 0));
        /* RPMh res.* QOM properties are uint64, including 0/1 states. */
        qemu_set_irq(qdev_get_gpio_in_named(gdsc, "parent-on", 0),
            object_property_get_uint(OBJECT(s->rpmh), "res.cx.lvl.enabled",
                                     &error_fatal) != 0);
        qemu_set_irq(qdev_get_gpio_in_named(gdsc, "parent-known", 0),
            object_property_get_uint(OBJECT(s->rpmh), "res.cx.lvl.present",
                                     &error_fatal) != 0);
    }
}

static DeviceState *tb371fc_create_gpu_gx_gdsc(TB371FCMachineState *s)
{
    DeviceState *gdsc = qdev_new(TYPE_QCOM_GDSC);

    /* Only the captured GX windows; CX keeps its independent timed model. */
    object_property_add_child(OBJECT(s), "gpu-gx-gdsc", OBJECT(gdsc));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gdsc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), QCOM_GDSC_CONTROL, 0x03d9100c);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), QCOM_GDSC_CONFIG_STATUS, 0x03d91010);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), QCOM_GDSC_DOMAIN_CONTROL, 0x03d91508);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), QCOM_GDSC_SW_RESET, 0x03d91008);
    if (s->rpmh) {
        /* Kona GX parent is VDD_GFX_LEVEL, not CX. res.* has uint64 type. */
        qdev_connect_gpio_out_named(s->rpmh, "power", 4,
            qdev_get_gpio_in_named(gdsc, "parent-on", 0));
        qemu_set_irq(qdev_get_gpio_in_named(gdsc, "parent-on", 0),
            object_property_get_uint(OBJECT(s->rpmh), "res.gfx.lvl.enabled",
                                     &error_fatal) != 0);
        qemu_set_irq(qdev_get_gpio_in_named(gdsc, "parent-known", 0),
            object_property_get_uint(OBJECT(s->rpmh), "res.gfx.lvl.present",
                                     &error_fatal) != 0);
    }
    return gdsc;
}


static DeviceState *tb371fc_create_camera_gdsc(TB371FCMachineState *s)
{
    DeviceState *gdsc = qdev_new(TYPE_QCOM_CAMERA_GDSC);

    object_property_add_child(OBJECT(s), "camera-gdsc", OBJECT(gdsc));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gdsc), &error_fatal);
    for (unsigned i = 0; i < QCOM_CAMERA_GDSC_DOMAINS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), i,
                       qcom_camera_gdsc_domains[i].address);
    }
    return gdsc;
}

static DeviceState *tb371fc_create_video_gdsc(TB371FCMachineState *s)
{
    DeviceState *gdsc = qdev_new(TYPE_QCOM_VIDEO_GDSC);

    object_property_add_child(OBJECT(s), "video-gdsc", OBJECT(gdsc));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gdsc), &error_fatal);
    for (unsigned i = 0; i < QCOM_VIDEO_GDSC_DOMAINS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), i,
                       qcom_video_gdsc_domains[i].address);
    }
    return gdsc;
}

static DeviceState *tb371fc_create_mdss_and_video_gdsc(TB371FCMachineState *s,
                                                      DeviceState *camera)
{
    DeviceState *mdss = qdev_new(TYPE_QCOM_MDSS_GDSC);
    DeviceState *video;

    object_property_add_child(OBJECT(s), "mdss-gdsc", OBJECT(mdss));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(mdss), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(mdss), 0,
                   qcom_mdss_gdsc_domains[0].address);
    video = tb371fc_create_video_gdsc(s);
    if (s->rpmh) {
        DeviceState *splitter = qdev_new(TYPE_SPLIT_IRQ);
        bool present, enabled;

        /*
         * Camera, MDSS and VIDEO are siblings on DT phandle 104 (mmcx.lvl).
         * There is one RPMh output owner; never replace the camera wire with
         * a second qdev_connect_gpio_out call. The splitter has no VMState.
         * MDSS's self proxy is a software consumer, not a power-parent edge.
         */
        object_property_add_child(OBJECT(s), "mmcx-gdsc-fanout",
                                  OBJECT(splitter));
        qdev_prop_set_uint16(splitter, "num-lines", 3);
        qdev_realize_and_unref(splitter, NULL, &error_fatal);
        qdev_connect_gpio_out(splitter, 0,
            qdev_get_gpio_in_named(camera, "parent-on", 0));
        qdev_connect_gpio_out(splitter, 1,
            qdev_get_gpio_in_named(mdss, "parent-on", 0));
        qdev_connect_gpio_out(splitter, 2,
            qdev_get_gpio_in_named(video, "parent-on", 0));
        qdev_connect_gpio_out_named(s->rpmh, "power", 3,
            qdev_get_gpio_in(splitter, 0));
        enabled = object_property_get_uint(OBJECT(s->rpmh),
                                           "res.mmcx.lvl.enabled",
                                           &error_fatal) != 0;
        present = object_property_get_uint(OBJECT(s->rpmh),
                                           "res.mmcx.lvl.present",
                                           &error_fatal) != 0;
        qemu_set_irq(qdev_get_gpio_in(splitter, 0), enabled);
        qemu_set_irq(qdev_get_gpio_in_named(camera, "parent-known", 0),
                     present);
        qemu_set_irq(qdev_get_gpio_in_named(mdss, "parent-known", 0), present);
        qemu_set_irq(qdev_get_gpio_in_named(video, "parent-known", 0), present);
    }
    return mdss;
}

static void tb371fc_connect_display_power(TB371FCMachineState *s,
                                           DeviceState *mdss)
{
    DeviceState *consumers[] = {
        s->dsi_pll, s->dp_pll, s->mdss_ubwc, s->mdss_rsc,
        s->dsi_host[0], s->dsi_host[1], s->dp_host,
#ifdef CONFIG_PIXMAN
        s->dpu_linear,
#endif
    };
    static const char *const fanout_names[] = {
        "mdss-pll-known-fanout", "mdss-pll-power-fanout",
    };
    static const char *const input_names[] = { "power-known", "power-on" };
    static const char *const output_names[] = { "state-known", "power" };
    qemu_irq inputs[2];
    bool state_known = object_property_get_bool(OBJECT(mdss),
                                               "domain0.state-known",
                                               &error_fatal);
    bool state_on = object_property_get_bool(OBJECT(mdss),
                                            "domain0.powered", &error_fatal);

    /*
     * DSI, DP, UBWC, RSC and DPU feedback share the existing MDSS owner. Each
     * supplier output has one stateless fanout; retain both PLL connections.
     */
    for (unsigned signal = 0; signal < ARRAY_SIZE(inputs); signal++) {
        DeviceState *splitter = qdev_new(TYPE_SPLIT_IRQ);

        object_property_add_child(OBJECT(s), fanout_names[signal],
                                  OBJECT(splitter));
        qdev_prop_set_uint16(splitter, "num-lines", ARRAY_SIZE(consumers));
        qdev_realize_and_unref(splitter, NULL, &error_fatal);
        for (unsigned i = 0; i < ARRAY_SIZE(consumers); i++) {
            qdev_connect_gpio_out(splitter, i,
                qdev_get_gpio_in_named(consumers[i], input_names[signal], 0));
        }
        inputs[signal] = qdev_get_gpio_in(splitter, 0);
        qdev_connect_gpio_out_named(mdss, output_names[signal], 0,
                                    inputs[signal]);
    }
    /* Seed from pure supplier observations in mdss_publish() order. */
    if (state_known) {
        qemu_set_irq(inputs[1], state_on);
        qemu_set_irq(inputs[0], 1);
    } else {
        qemu_set_irq(inputs[0], 0);
        qemu_set_irq(inputs[1], 0);
    }
}

static void tb371fc_create_npu_gdsc(TB371FCMachineState *s)
{
    DeviceState *gdsc = qdev_new(TYPE_QCOM_NPU_GDSC);

    s->npu_gdsc = gdsc;
    object_property_add_child(OBJECT(s), "npu-gdsc", OBJECT(gdsc));
    if (s->npu_smp2p_reference) {
        qdev_prop_set_bit(gdsc, "enabled-reference", true);
        qdev_prop_set_bit(gdsc, "no-parent-supply-reference", true);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gdsc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(gdsc), 0,
                   qcom_npu_gdsc_domains[0].address);
    /*
     * Outside the explicit NPU profile the undeclared parent remains unknown.
     * The profile models the driver's no-parent-supply branch, with normal
     * collapse requests and feedback; this is not a measured boot rail state.
     */
}

static void tb371fc_create_cpufreq(TB371FCMachineState *s)
{
    for (unsigned i = 0; i < QCOM_CPUFREQ_HW_DOMAINS; i++) {
        const QcomCpufreqHwDomain *d = &qcom_cpufreq_hw_domains[i];
        DeviceState *dev = qdev_new(TYPE_QCOM_CPUFREQ_HW_EPSS);
        g_autofree char *name = g_strdup_printf("cpufreq%u", i);

        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        qdev_prop_set_uint32(dev, "domain-id", i);
        /*
         * Actual DT: RPMh CXO and GCC GPLL0 (vendor binding ID 209).
         * The explicit XO01 reference LUT uses only XO; alternate remains
         * a real connected input, not a fabricated fixed 600 MHz value.
         */
        qdev_connect_clock_in(dev, "xo", s->xo);
        qdev_connect_clock_in(dev, "alternate",
                              qdev_get_clock_out(DEVICE(&s->gcc), "gpll0"));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, d->base);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                           qdev_get_gpio_in(s->gic, d->spi));
    }
}

static void tb371fc_create_devfreq(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_DEVFREQ_FW);
    unsigned i;

    object_property_add_child(OBJECT(s), "devfreq-l3", OBJECT(dev));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    for (i = 0; i < QCOM_DEVFREQ_FW_WINDOWS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), i,
                       qcom_devfreq_fw_regions[i].physical_base);
    }
}

static void tb371fc_create_sbm(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_NOC_SBM);
    unsigned i;

    object_property_add_child(OBJECT(s), "noc-sbm-config", OBJECT(dev));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    for (i = 0; i < QCOM_NOC_SBM_WINDOWS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), i,
                       qcom_noc_sbm_regions[i].physical_base);
    }
}

static void tb371fc_create_gpucc(TB371FCMachineState *s)
{
    DeviceState *gpucc = qdev_new(TYPE_QCOM_SM8250_GPUCC);
    unsigned i;

    object_property_add_child(OBJECT(s), "gpucc", OBJECT(gpucc));
    qdev_connect_clock_in(gpucc, "xo", s->xo);
    qdev_connect_clock_in(gpucc, "gcc_gpu_gpll0_clk_src",
        qdev_get_clock_out(DEVICE(&s->gcc), "gcc_gpu_gpll0_clk_src"));
    qdev_connect_clock_in(gpucc, "gcc_gpu_gpll0_div_clk_src",
        qdev_get_clock_out(DEVICE(&s->gcc), "gcc_gpu_gpll0_div_clk_src"));
    /*
     * PLL0, QDSS and branch parents not specified by the source remain
     * unwired. An AOP QDSS vote is not a clock frequency. The opt-in
     * enabled-reference property does not seed any PLL or clock vote.
     */
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gpucc), &error_fatal);
    for (i = 0; i < GPUCC_WINDOWS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(gpucc), i,
                        0x03d90000 + qcom_sm8250_gpucc_window_offsets[i]);
    }
}

static void tb371fc_create_npucc(TB371FCMachineState *s)
{
    static const hwaddr bases[] = { 0x09980000, 0x09800000, 0x09810000 };
    DeviceState *npucc = qdev_new(TYPE_QCOM_SM8250_NPUCC);
    unsigned i;

    s->npucc = npucc;
    object_property_add_child(OBJECT(s), "npucc", OBJECT(npucc));
    if (s->npu_smp2p_reference) {
        qdev_prop_set_bit(npucc, "enabled-reference", true);
        qdev_prop_set_bit(npucc, "fabric-reference", true);
    }
    /*
     * Both RPMh XO names use the same physical active carrier in the
     * vendor driver. Separate logical SLEEP votes are not modeled here.
     */
    qdev_connect_clock_in(npucc, "bi_tcxo", s->xo);
    qdev_connect_clock_in(npucc, "bi_tcxo_ao", s->xo);
    qdev_connect_clock_in(npucc, "gcc_npu_gpll0_clk_src",
        qdev_get_clock_out(DEVICE(&s->gcc), "gcc_npu_gpll0_clk_src"));
    qdev_connect_clock_in(npucc, "gcc_npu_gpll0_div_clk_src",
        qdev_get_clock_out(DEVICE(&s->gcc), "gcc_npu_gpll0_div_clk_src"));
    /*
     * Numeric Test, QDSS, NOC, S2P and LLM rates remain unknown until a
     * Clock provider is connected. The opt-in NPU profile supplies separate
     * digital AXI/DMA availability below, not a numeric rate or CCF alias.
     */
    sysbus_realize_and_unref(SYS_BUS_DEVICE(npucc), &error_fatal);
    for (i = 0; i < NPUCC_WINDOWS; i++) {
        const QcomNpuccWindowDef *w = &qcom_sm8250_npucc_windows[i];

        sysbus_mmio_map(SYS_BUS_DEVICE(npucc), i, bases[w->bank] + w->offset);
    }
    /* cc + 0x1004 (the separate NPU GDSC) is intentionally not mapped. */
}

static void tb371fc_create_npu_smp2p(TB371FCMachineState *s)
{
    DeviceState *peer = qdev_new(TYPE_QCOM_NPU_SMP2P);

    /* Always present: profile mismatch is rejected in both migration directions. */
    object_property_add_child(OBJECT(s), "npu-smp2p", OBJECT(peer));
    qdev_prop_set_bit(peer, "enabled-reference", s->npu_smp2p_reference);
    object_property_set_link(OBJECT(peer), "ram", OBJECT(MACHINE(s)->ram),
                             &error_fatal);
    object_property_set_link(OBJECT(peer), "ipcc", OBJECT(s->npu_ipcc),
                             &error_fatal);
    qdev_connect_clock_in(peer, "core",
                           qdev_get_clock_out(s->npucc, "npu_cc_core_clk"));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(peer), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(peer), 0, QCOM_NPU_CORE_VERSION_BASE);
    for (unsigned i = 0; i < 2; i++) {
        static const char *const output[] = { "state-known", "power" };
        static const char *const peer_input[] = { "power-known", "power-on" };
        static const char *const cc_input[] = {
            "fabric-domain-known", "fabric-domain-on",
        };
        DeviceState *splitter = qdev_new(TYPE_SPLIT_IRQ);
        g_autofree char *name = g_strdup_printf("npu-gdsc-%s", output[i]);

        object_property_add_child(OBJECT(s), name, OBJECT(splitter));
        qdev_prop_set_uint16(splitter, "num-lines", 2);
        qdev_realize_and_unref(splitter, NULL, &error_fatal);
        qdev_connect_gpio_out(splitter, 0,
            qdev_get_gpio_in_named(peer, peer_input[i], 0));
        qdev_connect_gpio_out(splitter, 1,
            qdev_get_gpio_in_named(s->npucc, cc_input[i], 0));
        qdev_connect_gpio_out_named(s->npu_gdsc, output[i], 0,
                                  qdev_get_gpio_in(splitter, 0));
    }
    if (s->npu_smp2p_reference) {
        for (unsigned i = 0; i < 2; i++) {
            qemu_set_irq(qdev_get_gpio_in_named(s->npucc,
                         "fabric-source-available", i), 1);
        }
        /* Publish the initial collapsed state after the consumers are wired. */
        qemu_set_irq(qdev_get_gpio_in_named(s->npu_gdsc, "parent-known", 0), 1);
    }
}

static void tb371fc_create_camcc(TB371FCMachineState *s)
{
    DeviceState *camcc = qdev_new(TYPE_QCOM_SM8250_CAMCC);

    object_property_add_child(OBJECT(s), "camcc", OBJECT(camcc));
    /*
     * Fixed clk-rpmh.c names both bi_tcxo carriers as xo.lvl from xo_board.
     * Test, sleep and the unregistered PLL2 aux2 parent remain unknown.
     */
    qdev_connect_clock_in(camcc, "bi_tcxo", s->xo);
    qdev_connect_clock_in(camcc, "bi_tcxo_ao", s->xo);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(camcc), &error_fatal);
    /* Transparent container: only its 74 exact leaves respond to accesses. */
    sysbus_mmio_map(SYS_BUS_DEVICE(camcc), 0, CAMCC_PHYSICAL_BASE);
}

static void tb371fc_create_dsi_pll(TB371FCMachineState *s)
{
    DeviceState *pll = qdev_new(TYPE_QCOM_SM8250_DSI_PLL);

    s->dsi_pll = pll;
    object_property_add_child(OBJECT(s), "dsi-pll", OBJECT(pll));
    if (s->dsi_host_reference) {
        qdev_prop_set_bit(pll, "enabled-reference", true);
        qdev_prop_set_bit(pll, "mainline-phy-reference", true);
    }
    qdev_connect_clock_in(pll, "bi_tcxo", s->xo);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(pll), &error_fatal);
    for (unsigned bank = 0; bank < DSI_PLL_BANKS; bank++) {
        /* Each PHY container has only source-bound sparse PLL/PHY leaves. */
        sysbus_mmio_map(SYS_BUS_DEVICE(pll), bank,
                       DSI_PLL_PHYSICAL_BASE + bank * DSI_PLL_BANK_STRIDE);
    }
}

static void tb371fc_create_dp_host(TB371FCMachineState *s,
                                    DeviceState *mdss, DeviceState *dispcc)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_DP_HOST);
    bool enabled;

    s->dp_host = dev;
    object_property_add_child(OBJECT(s), "dp-host", OBJECT(dev));
    if (s->dp_host_reference) {
        qdev_prop_set_bit(dev, "enabled-reference", true);
    }
    enabled = object_property_get_bool(OBJECT(dev), "enabled-reference",
                                       &error_fatal);
    object_property_set_link(OBJECT(dev), "mdss-provider", OBJECT(mdss),
                             &error_fatal);
    object_property_set_link(OBJECT(dev), "irq-parent", OBJECT(s->mdss_ubwc),
                             &error_fatal);
    qdev_connect_clock_in(dev, "iface",
        qdev_get_clock_out(dispcc, "disp_cc_mdss_ahb_clk"));
    qdev_connect_clock_in(dev, "aux",
        qdev_get_clock_out(dispcc, "disp_cc_mdss_dp_aux_clk"));
    if (enabled) {
        qcom_mdss_gdsc_bind_dp_reference(mdss, &error_fatal);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    if (enabled) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_DP_HOST_AHB_BASE);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, QCOM_DP_HOST_AUX_BASE);
        /* MDSS hardware bit12 is the existing aggregator's fourth input. */
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
            qdev_get_gpio_in_named(s->mdss_ubwc, "child-irq", 3));
        if (object_property_get_bool(OBJECT(s->dp_pll), "enabled-reference",
                                     &error_fatal)) {
            qdev_connect_gpio_out_named(dev, "phy-reset", 0,
                qdev_get_gpio_in_named(s->dp_pll, "host-reset", 0));
        }
    }
    /* Host operation does not depend on DP_PLL lock. No external HPD, AUX
     * peer, link/pixel windows or analog readiness is attached here. */
}

static void tb371fc_create_dp_pll(TB371FCMachineState *s, DeviceState *mdss)
{
    DeviceState *pll = qdev_new(TYPE_QCOM_SM8250_DP_PLL);

    s->dp_pll = pll;
    object_property_add_child(OBJECT(s), "dp-pll", OBJECT(pll));
    object_property_set_link(OBJECT(pll), "mdss-provider", OBJECT(mdss),
                              &error_fatal);
    /* The actual non-V2 PLL DT ref_clk_src is the existing RPMh XO carrier. */
    qdev_connect_clock_in(pll, "ref_clk_src", s->xo);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(pll), &error_fatal);
    for (unsigned region = 0; region < DP_PLL_REGIONS; region++) {
        /* 42 exact leaves; shared SS PHY holes and the MDSS owner stay open. */
        sysbus_mmio_map(SYS_BUS_DEVICE(pll), region,
                       qcom_sm8250_dp_pll_bases[region]);
    }
}

static void tb371fc_create_bwmon(TB371FCMachineState *s)
{
    unsigned i;

    /*
     * Keep the disabled identity in migration even with no mapped aperture.
     * BR01 injection remains QTest-only. The separate control-plane mapping
     * has no CPU/LLCC accounting feed and does not synthesize samples or IRQs.
     */
    for (i = 0; i < QCOM_SM8250_BWMON_COUNT; i++) {
        const QcomSm8250BwmonRegion *region = &qcom_sm8250_bwmon_regions[i];
        g_autofree char *name = g_strdup_printf("bwmon-%s", region->name);
        DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_BWMON);

        s->bwmon[i] = dev;
        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        qdev_prop_set_uint32(dev, "instance-id", i);
        qdev_prop_set_bit(dev, "enabled-reference", s->bwmon_reference);
        qdev_prop_set_bit(dev, "control-plane", s->bwmon_control_plane);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                           qdev_get_gpio_in(s->gic, region->spi));
        if (s->bwmon_reference || s->bwmon_control_plane) {
            sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, region->base);
        }
    }
}

static void tb371fc_create_llcc(TB371FCMachineState *s)
{
    DeviceState *llcc = qdev_new(TYPE_QCOM_SM8250_LLCC);

    s->llcc = llcc;
    object_property_add_child(OBJECT(s), "llcc", OBJECT(llcc));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(llcc), &error_fatal);
    for (unsigned region = 0; region < LLCC_REGIONS; region++) {
        /* Exact bank/broadcast leaves; BWMON has its own opt-in mapping. */
        sysbus_mmio_map(SYS_BUS_DEVICE(llcc), region,
                       qcom_sm8250_llcc_bases[region]);
    }
}

static DeviceState *tb371fc_create_dispcc(TB371FCMachineState *s)
{
    DeviceState *dispcc = qdev_new(TYPE_QCOM_SM8250_DISPCC);
    static const char *const dsi_clocks[] = {
        "dsi0_phy_pll_out_byteclk", "dsi1_phy_pll_out_byteclk",
        "dsi0_phy_pll_out_dsiclk", "dsi1_phy_pll_out_dsiclk",
    };
    static const char *const dp_clocks[] = {
        "dp_link_clk_divsel_ten", "dp_vco_divided_clk_src_mux",
    };

    object_property_add_child(OBJECT(s), "dispcc", OBJECT(dispcc));
    /*
     * Fixed clk-rpmh.c proves bi_tcxo. Enabled DSI and non-V2 DP references
     * supply their same-name physical carriers before DISPCC is realized.
     */
    qdev_connect_clock_in(dispcc, "bi_tcxo", s->xo);
    if (object_property_get_bool(OBJECT(s->dsi_pll), "enabled-reference",
                                 &error_fatal)) {
        for (unsigned i = 0; i < ARRAY_SIZE(dsi_clocks); i++) {
            qdev_connect_clock_in(dispcc, dsi_clocks[i],
                qdev_get_clock_out(s->dsi_pll, dsi_clocks[i]));
        }
    }
    if (object_property_get_bool(OBJECT(s->dp_pll), "enabled-reference",
                                 &error_fatal)) {
        for (unsigned i = 0; i < ARRAY_SIZE(dp_clocks); i++) {
            qdev_connect_clock_in(dispcc, dp_clocks[i],
                qdev_get_clock_out(s->dp_pll, dp_clocks[i]));
        }
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dispcc), &error_fatal);
    /* 39 exact leaves; the existing MDSS GDSCR at +0x3000 remains separate. */
    sysbus_mmio_map(SYS_BUS_DEVICE(dispcc), 0, DISPCC_PHYSICAL_BASE);
    return dispcc;
}

static void tb371fc_create_mdss_ubwc(TB371FCMachineState *s,
                                   DeviceState *mdss, DeviceState *dispcc)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_MDSS_UBWC);

    s->mdss_ubwc = dev;
    object_property_add_child(OBJECT(s), "mdss-ubwc", OBJECT(dev));
    object_property_set_link(OBJECT(dev), "mdss-provider", OBJECT(mdss),
                              &error_fatal);
    qdev_connect_clock_in(dev, "iface",
        qdev_get_clock_out(dispcc, "disp_cc_mdss_ahb_clk"));
    qdev_connect_clock_in(dev, "core",
        qdev_get_clock_out(dispcc, "disp_cc_mdss_mdp_clk"));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    /* Four exact MDSS words; the optional DPU owns separate inner windows. */
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, MDSS_UBWC_PHYSICAL_BASE);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
        qdev_get_gpio_in(s->gic, MDSS_UBWC_PARENT_SPI));
    /* Child 0 is connected only to the programmed DPU video producer below. */
}

static void tb371fc_create_dsi_hosts(TB371FCMachineState *s,
                                    DeviceState *mdss, DeviceState *dispcc)
{
    static const char *const inputs[] = { "iface", "byte", "byte-intf", "pixel", "esc" };
    static const char *const clocks[2][5] = {
        { "disp_cc_mdss_ahb_clk", "disp_cc_mdss_byte0_clk",
          "disp_cc_mdss_byte0_intf_clk", "disp_cc_mdss_pclk0_clk",
          "disp_cc_mdss_esc0_clk" },
        { "disp_cc_mdss_ahb_clk", "disp_cc_mdss_byte1_clk",
          "disp_cc_mdss_byte1_intf_clk", "disp_cc_mdss_pclk1_clk",
          "disp_cc_mdss_esc1_clk" },
    };

    for (unsigned bank = 0; bank < 2; bank++) {
        DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_DSI_HOST);
        g_autofree char *name = g_strdup_printf("dsi-host%u", bank);

        s->dsi_host[bank] = dev;
        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        qdev_prop_set_uint32(dev, "bank", bank);
        if (s->dsi_host_reference) {
            qdev_prop_set_bit(dev, "enabled-reference", true);
        }
        /* Keep the historical global-only reset policy without inventing a
         * fabric Clock. An explicit machine profile always remains strict,
         * including when a conflicting -global requests legacy reset. */
        qdev_prop_set_bit(dev, "legacy-sw-reset-reference",
            !s->dsi_host_reference &&
            object_property_get_bool(OBJECT(dev), "enabled-reference", &error_fatal));
        /* Reference stream within the MDSS SID match group, shared by both
         * command masters. The exact physical per-master SID is unmeasured. */
        object_property_set_link(OBJECT(dev), "dma",
            OBJECT(arm_smmuv2_get_dma_mr(s->apps_smmu, 0x820)), &error_fatal);
        for (unsigned i = 0; i < ARRAY_SIZE(inputs); i++) {
            qdev_connect_clock_in(dev, inputs[i],
                qdev_get_clock_out(dispcc, clocks[bank][i]));
        }
        qdev_connect_clock_in(dev, "bus",
            qdev_get_clock_out(DEVICE(&s->gcc), "gcc_disp_hf_axi_clk"));
        if (object_property_get_bool(OBJECT(dev), "enabled-reference", &error_fatal)) {
            qcom_mdss_gdsc_bind_dsi_reference(mdss, bank, &error_fatal);
        }
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        if (object_property_get_bool(OBJECT(dev), "enabled-reference", &error_fatal)) {
            sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0,
                QCOM_DSI_HOST_BASE + bank * QCOM_DSI_HOST_STRIDE);
            sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                /* UBWC GPIO indices {0,1,2,3} map to MDSS bits {0,4,5,12}. */
                qdev_get_gpio_in_named(s->mdss_ubwc, "child-irq", 1 + bank));
            qdev_connect_gpio_out_named(dev, "phy-reset", 0,
                qdev_get_gpio_in_named(s->dsi_pll, "host-reset", bank));
            qdev_connect_gpio_out_named(s->dsi_pll, "phy-ready", bank,
                qdev_get_gpio_in_named(dev, "phy-ready", 0));
        }
    }
    if (s->nt36532_panel_reference) {
        DeviceState *panel;
        if (!s->dsi_host_reference) {
            error_report("nt36532-panel-reference requires dsi-host-reference=on");
            exit(EXIT_FAILURE);
        }
        panel = qdev_new(TYPE_QCOM_DSI_PANEL_NT36532);
        s->dsi_panel_nt36532 = panel;
        object_property_add_child(OBJECT(s), "dsi-panel-nt36532", OBJECT(panel));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(panel), &error_fatal);
        qcom_sm8250_dsi_host_bind_panel(s->dsi_host[0],
                                        qcom_nt36532_panel_host_ops(), panel);
        qcom_sm8250_dsi_host_bind_panel(s->dsi_host[1],
                                        qcom_nt36532_panel_host_ops(), panel);
        qdev_connect_gpio_out_named(s->tlmm, "gpio-out",
            NT36532_PANEL_RESET_GPIO,
            qdev_get_gpio_in_named(panel, "reset-pin", 0));
        qdev_connect_gpio_out_named(s->tlmm, "gpio-oe",
            NT36532_PANEL_RESET_GPIO,
            qdev_get_gpio_in_named(panel, "reset-pin", 1));
        qdev_connect_gpio_out_named(panel, "te", 0,
            qdev_get_gpio_in_named(s->tlmm, "gpio-in", NT36532_PANEL_TE_GPIO));
    }
}

static void tb371fc_create_mdss_rsc(TB371FCMachineState *s,
                                   DeviceState *mdss, DeviceState *dispcc)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_MDSS_RSC);

    s->mdss_rsc = dev;
    object_property_add_child(OBJECT(s), "mdss-rsc", OBJECT(dev));
    object_property_set_link(OBJECT(dev), "dispcc-provider", OBJECT(dispcc),
                              &error_fatal);
    object_property_set_link(OBJECT(dev), "mdss-provider", OBJECT(mdss),
                              &error_fatal);
    qdev_connect_clock_in(dev, "iface",
        qdev_get_clock_out(dispcc, "disp_cc_mdss_rscc_ahb_clk"));
    qdev_connect_clock_in(dev, "gdsc",
        qdev_get_clock_out(dispcc, "disp_cc_mdss_non_gdsc_ahb_clk"));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    if (object_property_get_bool(OBJECT(dev), "enabled-reference",
                                 &error_fatal)) {
        if (s->sde_rsc_init_reference) {
            error_report("tb371fc: mdss-rsc enabled-reference and "
                         "sde-rsc-init-reference are mutually exclusive");
            exit(1);
        }
        /* DISP_CC_MDSS_RSCC_BCR: DISPCC reset output 1, +0x4000 bit 0. */
        qdev_connect_gpio_out_named(dispcc, "reset", 1,
            qdev_get_gpio_in_named(dev, "reset", 0));
        qemu_set_irq(qdev_get_gpio_in_named(dev, "reset", 0),
            object_property_get_uint(OBJECT(dispcc), "reg.4000",
                                     &error_fatal) & 1);
        /* Default-off must not shadow the older initialization-only owner. */
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, MDSS_RSC_DRV_BASE);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, MDSS_RSC_WRAPPER_BASE);
        qdev_connect_gpio_out_named(dev, "hw-request", 0,
            qdev_get_gpio_in_named(mdss, "hw-request", 0));
        qdev_connect_gpio_out_named(dev, "hw-request-known", 0,
            qdev_get_gpio_in_named(mdss, "hw-request-known", 0));
        /* A declared firmware handoff is a request, never forced feedback. */
        qemu_set_irq(qdev_get_gpio_in_named(mdss, "hw-request", 0),
            object_property_get_bool(OBJECT(dev), "request-on", &error_fatal));
        qemu_set_irq(qdev_get_gpio_in_named(mdss, "hw-request-known", 0),
            object_property_get_bool(OBJECT(dev), "request-known",
                                      &error_fatal));
    }
}

#ifdef CONFIG_PIXMAN
static void tb371fc_create_dpu_linear(TB371FCMachineState *s,
                                      DeviceState *mdss, DeviceState *dispcc)
{
    DeviceState *dev;
    static const char *const inputs[] = { "iface", "core", "pixel0", "pixel1" };
    static const char *const outputs[] = {
        "disp_cc_mdss_ahb_clk", "disp_cc_mdss_mdp_clk",
        "disp_cc_mdss_pclk0_clk", "disp_cc_mdss_pclk1_clk",
    };

    /* Batch the sparse MDP windows, but finish before DMA address-space init. */
    memory_region_transaction_begin();
    dev = qdev_new(QCOM_DPU_LINEAR_TYPE);
    memory_region_transaction_commit();
    s->dpu_linear = dev;
    dev->id = g_strdup("dpu-linear");
    object_property_add_child(OBJECT(s), "dpu-linear", OBJECT(dev));
    if (s->dpu_dsc_reference) {
        qdev_prop_set_bit(dev, "enabled-reference", true);
        qdev_prop_set_bit(dev, "dsc-reference", true);
    }
    object_property_set_link(OBJECT(dev), "dma",
        OBJECT(arm_smmuv2_get_dma_mr(s->apps_smmu, QCOM_DPU_LINEAR_SID)),
        &error_fatal);
    object_property_set_link(OBJECT(dev), "mdss-provider", OBJECT(mdss),
                              &error_fatal);
    object_property_set_link(OBJECT(dev), "irq-parent", OBJECT(s->mdss_ubwc),
                              &error_fatal);
    for (unsigned i = 0; i < ARRAY_SIZE(inputs); i++) {
        qdev_connect_clock_in(dev, inputs[i], qdev_get_clock_out(dispcc, outputs[i]));
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    if (object_property_get_bool(OBJECT(dev), "enabled-reference", &error_fatal)) {
        if (object_property_get_bool(OBJECT(s->mdss_ubwc),
                                     "hw-version-reference", &error_fatal)) {
            error_report("tb371fc: qcom-dpu-linear enabled-reference and "
                         "qcom-sm8250-mdss-ubwc hw-version-reference both map 0x0ae00000");
            exit(1);
        }
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_DPU_LINEAR_BASE);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, QCOM_DPU_LINEAR_BASE + 0x1000);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 2, QCOM_DPU_VBIF_BASE);
        /* Disabled DPU must not publish zero over another child-0 producer.
         * Linux routes enabled DPU child 0 through MDSS, then GIC SPI 83. */
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
            qdev_get_gpio_in_named(s->mdss_ubwc, "child-irq", 0));
    }
}
#endif

static void tb371fc_create_videocc(TB371FCMachineState *s)
{
    DeviceState *videocc = qdev_new(TYPE_QCOM_SM8250_VIDEOCC);

    object_property_add_child(OBJECT(s), "videocc", OBJECT(videocc));
    /* Both source-declared XO names use the established xo.lvl carrier. */
    qdev_connect_clock_in(videocc, "bi_tcxo", s->xo);
    qdev_connect_clock_in(videocc, "bi_tcxo_ao", s->xo);
    /* The sleep and test parents remain unknown until providers exist. */
    sysbus_realize_and_unref(SYS_BUS_DEVICE(videocc), &error_fatal);
    /* 26 exact leaves preserve all four independent VIDEO GDSC owners. */
    sysbus_mmio_map(SYS_BUS_DEVICE(videocc), 0, VIDEOCC_PHYSICAL_BASE);
}

static void tb371fc_create_noc_qos(TB371FCMachineState *s)
{
    /*
     * Original DT SHA256 5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207.
     * Physical AP-owned QoS ports only: display aliases name existing ports.
     * base + base-offset + port * qos-off is the vendor callback's geometry.
     */
    static const struct {
        const char *name;
        hwaddr base;
        uint32_t offset, stride, count;
        uint32_t ports[13];
    } fabrics[] = {
        { "aggre1", 0x016e0000, 0x2000, 0x1000, 9,
          { 0, 1, 2, 3, 4, 5, 6, 7, 8 } },
        { "aggre2", 0x01700000, 0x3000, 0x1000, 10,
          { 0, 1, 2, 3, 4, 7, 8, 9, 11, 12 } },
        { "compute", 0x01700000, 0x33000, 0x800, 2,
          { 6, 7 } },
        { "gem", 0x09100000, 0x21000, 0x1000, 13,
          { 0, 1, 2, 3, 64, 65, 66, 67, 127, 128, 129, 130, 131 } },
        { "mmss", 0x01740000, 0xa000, 0x800, 11,
          { 0, 1, 2, 4, 5, 6, 8, 10, 12, 13, 14 } },
        { "system", 0x01620000, 0x12000, 0x1000, 2,
          { 0, 1 } },
    };
    unsigned f, p, r;

    for (f = 0; f < ARRAY_SIZE(fabrics); f++) {
        for (p = 0; p < fabrics[f].count; p++) {
            uint32_t port = fabrics[f].ports[p];
            hwaddr address = fabrics[f].base + fabrics[f].offset +
                             port * fabrics[f].stride;
            DeviceState *dev = qdev_new(TYPE_QCOM_NOC_QOS);
            g_autofree char *name = g_strdup_printf("noc-qos-%s-%u",
                                                     fabrics[f].name, port);

            QCOM_NOC_QOS(dev)->port_address = address;
            object_property_add_child(OBJECT(s), name, OBJECT(dev));
            sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
            for (r = 0; r < QCOM_NOC_QOS_REGISTERS; r++) {
                sysbus_mmio_map(SYS_BUS_DEVICE(dev), r,
                                address + qcom_noc_qos_offsets[r]);
            }
        }
    }
    /*
     * No fabric container, legacy QoS or SBM windows are mapped. The
     * reference profile neither seeds DT policy nor supplies traffic/ACKs.
     */
}

static unsigned tb371fc_geni_i2c_instance_count(TB371FCMachineState *s)
{
    /* Preserve the original nine disabled devices and their migration order. */
    return s->geni_i2c_enabled ? qcom_geni_i2c_instance_count() :
                                QCOM_GENI_I2C_LEGACY_INSTANCE_COUNT;
}

static bool tb371fc_i2c_instance_enabled(TB371FCMachineState *s,
                                         const QcomGeniI2CInstance *inst)
{
    return s->geni_i2c_enabled || (s->mm8013_reference && inst->id == 3) ||
           (s->ktz8866_reference && (inst->id == 5 || inst->id == 11)) ||
           (s->dio4480_reference && inst->id == 19) ||
           (s->ps5169_reference && inst->id == 9) ||
           (s->tfa9894_reference && inst->id == 15) ||
           (s->nb7vpq904m_reference && inst->id == 15) ||
           (s->rtc6226_reference && inst->id == 15) ||
           (s->kbd_hid_reference && inst->id == 13) ||
           (s->ctn730_reference && inst->id == 1) ||
           (s->smb1396_reference && inst->id == 16);
}

static void tb371fc_prepare_geni_i2c(TB371FCMachineState *s)
{
    /* Retained command-line alias; enabled topology is always GI22. */
    if (s->geni_i2c_native_se4 && !s->geni_i2c_enabled) {
        error_report("geni-i2c-native-se4 requires geni-i2c-enabled=on");
        exit(EXIT_FAILURE);
    }
    if (s->ps5169_stock_seq && !s->ps5169_reference) {
        error_report("ps5169-stock-seq requires ps5169-reference=on");
        exit(EXIT_FAILURE);
    }
    for (unsigned i = 0; i < tb371fc_geni_i2c_instance_count(s); i++) {
        const QcomGeniI2CInstance *inst = qcom_geni_i2c_instance_at(i);
        DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_GENI_I2C);
        g_autofree char *name = g_strdup_printf("geni-i2c-se%u", inst->id);

        s->geni_i2c[i] = dev;
        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        dev->id = g_strdup(name);
        qdev_prop_set_uint32(dev, "instance-id", inst->id);
        /* Mark original instances too: reject both directions of a topology
         * mismatch before an absent SE4 section could be overlooked. */
        qdev_prop_set_bit(dev, "native-se4-topology", s->geni_i2c_native_se4);
        qdev_prop_set_bit(dev, "enabled-reference", tb371fc_i2c_instance_enabled(s, inst));
        bool ktz = s->ktz8866_reference && (inst->id == 5 || inst->id == 11);
        bool dio = s->dio4480_reference && inst->id == 19;
        bool ps = s->ps5169_reference && inst->id == 9;
        bool tfa = s->tfa9894_reference && inst->id == 15;
        bool nb7 = s->nb7vpq904m_reference && inst->id == 15;
        bool rtc = s->rtc6226_reference && inst->id == 15;
        bool kbd = s->kbd_hid_reference && inst->id == 13;
        bool ctn = s->ctn730_reference && inst->id == 1;
        bool smb = s->smb1396_reference && inst->id == 16;
        qdev_prop_set_bit(dev, "data-reference",
                          (s->mm8013_reference && inst->id == 3) ||
                          ktz || dio || ps || tfa || nb7 || rtc || kbd ||
                          ctn || smb);
        qdev_prop_set_bit(dev, "ktz8866-reference", ktz);
        qdev_prop_set_bit(dev, "dio4480-reference", dio);
        qdev_prop_set_bit(dev, "ps5169-reference", ps);
        qdev_prop_set_bit(dev, "ps5169-stock-seq", ps && s->ps5169_stock_seq);
        qdev_prop_set_bit(dev, "tfa9894-reference", tfa);
        qdev_prop_set_bit(dev, "nb7vpq904m-reference", nb7);
        qdev_prop_set_bit(dev, "rtc6226-reference", rtc);
        qdev_prop_set_bit(dev, "kbd-hid-reference", kbd);
        qdev_prop_set_bit(dev, "ctn730-reference", ctn);
        qdev_prop_set_bit(dev, "smb1396-reference", smb);
    }
}

static const VMStateDescription vmstate_tb371fc_geni_spi_config = {
    .name = "tb371fc/geni-spi-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(geni_spi_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_tb371fc_nt36532_config = {
    .name = "tb371fc/nt36532-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(nt36532_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_prepare_geni_spi(TB371FCMachineState *s)
{
    s->nt36532_profile = s->nt36532_reference;
    vmstate_register(NULL, 0, &vmstate_tb371fc_nt36532_config, s);
    if (s->nt36532_reference && !s->geni_spi_reference) {
        error_report("nt36532-reference requires geni-spi-reference=on");
        exit(EXIT_FAILURE);
    }
    s->geni_spi_profile = s->geni_spi_reference;
    vmstate_register(NULL, 0, &vmstate_tb371fc_geni_spi_config, s);
    if (!s->geni_spi_reference) {
        return;
    }
    s->geni_spi = qdev_new(TYPE_QCOM_SM8250_GENI_SPI);
    object_property_add_child(OBJECT(s), "geni-spi-se14", OBJECT(s->geni_spi));
}

static void tb371fc_realize_geni_spi(TB371FCMachineState *s)
{
    static const struct {
        const char *input, *output;
    } clocks[] = {
        { "se-clk", "gcc_qupv3_wrap2_s0_clk" },
        { "m-ahb", "gcc_qupv3_wrap_2_m_ahb_clk" },
        { "s-ahb", "gcc_qupv3_wrap_2_s_ahb_clk" },
    };

    if (!s->geni_spi) {
        return;
    }
    object_property_set_link(OBJECT(s->geni_spi), "dma-memory",
        OBJECT(arm_smmuv2_get_dma_mr(s->apps_smmu, QCOM_GENI_SPI_STREAM_ID)),
        &error_fatal);
    for (unsigned i = 0; i < ARRAY_SIZE(clocks); i++) {
        qdev_connect_clock_in(s->geni_spi, clocks[i].input,
            qdev_get_clock_out(DEVICE(&s->gcc), clocks[i].output));
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->geni_spi), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->geni_spi), 0, QCOM_GENI_SPI_BASE);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->geni_spi), 1,
                    QCOM_GENI_SPI_WRAPPER_VERSION_ADDRESS);
    sysbus_connect_irq(SYS_BUS_DEVICE(s->geni_spi), 0,
                        qdev_get_gpio_in(s->gic, QCOM_GENI_SPI_IRQ));
    if (s->nt36532_reference) {
        DeviceState *touch = qdev_new("nt36532-reference");

        object_property_add_child(OBJECT(s), "nt36532", OBJECT(touch));
        qdev_realize_and_unref(touch, qdev_get_child_bus(s->geni_spi, "spi"),
                               &error_fatal);
        qdev_connect_gpio_out_named(s->geni_spi, "cs", 0,
                                    qdev_get_gpio_in_named(touch, SSI_GPIO_CS, 0));
        qdev_connect_gpio_out_named(touch, "irq", 0,
                                    qdev_get_gpio_in_named(s->tlmm, "gpio-in", 68));
        /* A strap, not a driven line: the one tablet read so far has it high. */
        qemu_set_irq(qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                            TB371FC_PANEL_ID_GPIO), 1);
        qdev_connect_gpio_out_named(s->tlmm, "gpio-out", 56,
                                    qdev_get_gpio_in_named(touch, "reset-pin", 0));
        qdev_connect_gpio_out_named(s->tlmm, "gpio-oe", 56,
                                    qdev_get_gpio_in_named(touch, "reset-pin", 1));
    }
}

/*
 * Each shared wrapper reset has one output owner. With both serial-engine
 * profiles off, keep the original legacy destination and create no fanout.
 * The stateless splitters are the same core device already used above.
 */
static qemu_irq tb371fc_geni_reset_sink(TB371FCMachineState *s,
                                       unsigned wrapper,
                                       DeviceState *legacy)
{
    DeviceState *splitter;
    g_autofree char *name = NULL;
    unsigned count = legacy ? 1 : 0;
    unsigned output = 0;
    bool spi = wrapper == 2 && s->geni_spi;

    if (!s->geni_i2c_enabled && !(s->mm8013_reference && wrapper == 0) &&
        !(s->ctn730_reference && wrapper == 0) &&
        !(s->ktz8866_reference && wrapper <= 1) &&
        !(s->ps5169_reference && wrapper == 1) &&
        !(s->kbd_hid_reference && wrapper == 1) &&
        !(s->dio4480_reference && wrapper == 2) &&
        !(s->tfa9894_reference && wrapper == 2) &&
        !(s->nb7vpq904m_reference && wrapper == 2) &&
        !(s->rtc6226_reference && wrapper == 2) &&
        !(s->smb1396_reference && wrapper == 2) && !spi) {
        return legacy ? qdev_get_gpio_in_named(legacy, "reset", 0) : NULL;
    }
    if (s->geni_i2c_enabled || s->mm8013_reference ||
        s->ktz8866_reference || s->dio4480_reference ||
        s->ps5169_reference || s->tfa9894_reference ||
        s->nb7vpq904m_reference || s->rtc6226_reference ||
        s->kbd_hid_reference || s->ctn730_reference || s->smb1396_reference) {
        for (unsigned i = 0; i < tb371fc_geni_i2c_instance_count(s); i++) {
            const QcomGeniI2CInstance *inst = qcom_geni_i2c_instance_at(i);
            count += inst->wrapper == wrapper && tb371fc_i2c_instance_enabled(s, inst);
        }
    }
    count += spi;
    assert(count > 0);
    splitter = qdev_new(TYPE_SPLIT_IRQ);
    name = g_strdup_printf("geni-i2c-wrap%u-reset-fanout", wrapper);
    object_property_add_child(OBJECT(s), name, OBJECT(splitter));
    qdev_prop_set_uint16(splitter, "num-lines", count);
    qdev_realize_and_unref(splitter, NULL, &error_fatal);
    if (legacy) {
        qdev_connect_gpio_out(splitter, output++,
                              qdev_get_gpio_in_named(legacy, "reset", 0));
    }
    if (s->geni_i2c_enabled || s->mm8013_reference ||
        s->ktz8866_reference || s->dio4480_reference ||
        s->ps5169_reference || s->tfa9894_reference ||
        s->nb7vpq904m_reference || s->rtc6226_reference ||
        s->kbd_hid_reference || s->ctn730_reference || s->smb1396_reference) {
        for (unsigned i = 0; i < tb371fc_geni_i2c_instance_count(s); i++) {
            const QcomGeniI2CInstance *inst = qcom_geni_i2c_instance_at(i);
            if (inst->wrapper == wrapper && tb371fc_i2c_instance_enabled(s, inst)) {
                qdev_connect_gpio_out(splitter, output++,
                    qdev_get_gpio_in_named(s->geni_i2c[i], "reset", 0));
            }
        }
    }
    if (spi) {
        qdev_connect_gpio_out(splitter, output++,
                              qdev_get_gpio_in_named(s->geni_spi, "reset", 0));
    }
    assert(output == count);
    return qdev_get_gpio_in(splitter, 0);
}

static void tb371fc_realize_geni_i2c(TB371FCMachineState *s)
{
    for (unsigned i = 0; i < tb371fc_geni_i2c_instance_count(s); i++) {
        const QcomGeniI2CInstance *inst = qcom_geni_i2c_instance_at(i);
        DeviceState *dev = s->geni_i2c[i];

        qdev_connect_clock_in(dev, "se-clk",
            qdev_get_clock_out(DEVICE(&s->gcc), inst->se_clock));
        qdev_connect_clock_in(dev, "m-ahb",
            qdev_get_clock_out(DEVICE(&s->gcc), inst->m_ahb_clock));
        qdev_connect_clock_in(dev, "s-ahb",
            qdev_get_clock_out(DEVICE(&s->gcc), inst->s_ahb_clock));
        if ((s->mm8013_reference && inst->id == 3) ||
            (s->ktz8866_reference && (inst->id == 5 || inst->id == 11)) ||
            (s->dio4480_reference && inst->id == 19) ||
            (s->ps5169_reference && inst->id == 9) ||
            (s->tfa9894_reference && inst->id == 15) ||
            (s->nb7vpq904m_reference && inst->id == 15) ||
            (s->rtc6226_reference && inst->id == 15) ||
            (s->kbd_hid_reference && inst->id == 13) ||
            (s->ctn730_reference && inst->id == 1) ||
            (s->smb1396_reference && inst->id == 16)) {
            /* SE-DMA uses each QUP wrapper's SID, not the separate GPI SID. */
            uint32_t sid = inst->wrapper == 2 ? 0x63 :
                           inst->wrapper == 1 ? 0x43 : 0x5a3;
            object_property_set_link(OBJECT(dev), "dma-memory",
                OBJECT(arm_smmuv2_get_dma_mr(s->apps_smmu, sid)), &error_fatal);
        }
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        if (s->mm8013_reference && inst->id == 3) {
            I2CSlave *gauge = i2c_slave_new("mm8013-reference", 0x55);
            object_property_add_child(OBJECT(s), "mm8013", OBJECT(gauge));
            i2c_slave_realize_and_unref(gauge,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
        }
        if (s->ps5169_reference && inst->id == 9) {
            I2CSlave *redriver = i2c_slave_new("ps5169-reference", 0x28);
            if (s->ps5169_stock_seq) {
                qdev_prop_set_bit(DEVICE(redriver), "stock-seq-profile", true);
            }
            object_property_add_child(OBJECT(s), "ps5169", OBJECT(redriver));
            i2c_slave_realize_and_unref(redriver,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
        }
        if (s->dio4480_reference && inst->id == 19) {
            I2CSlave *mux = i2c_slave_new("dio4480-reference", 0x42);
            object_property_add_child(OBJECT(s), "dio4480", OBJECT(mux));
            i2c_slave_realize_and_unref(mux,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
        }
        if (s->tfa9894_reference && inst->id == 15) {
            static const unsigned reset_gpios[TFA9894_QUAD_COUNT] = {
                115, 117, 118, 116,
            };
            I2CBus *i2c_bus = I2C_BUS(qdev_get_child_bus(dev, "i2c"));
            for (unsigned idx = 0; idx < TFA9894_QUAD_COUNT; idx++) {
                uint8_t addr = TFA9894_BASE_ADDRESS + idx;
                g_autofree char *name =
                    g_strdup_printf("tfa9894-%02x", addr);
                I2CSlave *amp =
                    i2c_slave_new(TYPE_TFA9894_REFERENCE, addr);
                s->tfa9894[idx] = DEVICE(amp);
                object_property_add_child(OBJECT(s), name, OBJECT(amp));
                i2c_slave_realize_and_unref(amp, i2c_bus, &error_fatal);
                qdev_connect_gpio_out_named(s->tlmm, "gpio-out",
                    reset_gpios[idx],
                    qdev_get_gpio_in_named(s->tfa9894[idx],
                                           "reset-pin", 0));
                qdev_connect_gpio_out_named(s->tlmm, "gpio-oe",
                    reset_gpios[idx],
                    qdev_get_gpio_in_named(s->tfa9894[idx],
                                           "reset-pin", 1));
            }
        }
        if (s->nb7vpq904m_reference && inst->id == 15) {
            I2CSlave *nb7 = i2c_slave_new(TYPE_NB7VPQ904M_REFERENCE,
                                          NB7VPQ904M_I2C_ADDRESS);
            s->nb7vpq904m = DEVICE(nb7);
            object_property_add_child(OBJECT(s), "nb7vpq904m", OBJECT(nb7));
            i2c_slave_realize_and_unref(nb7,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
        }
        if (s->rtc6226_reference && inst->id == 15) {
            I2CSlave *rtc = i2c_slave_new(TYPE_RTC6226_REFERENCE,
                                          RTC6226_I2C_ADDRESS);
            s->rtc6226 = DEVICE(rtc);
            object_property_add_child(OBJECT(s), "rtc6226", OBJECT(rtc));
            i2c_slave_realize_and_unref(rtc,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
            qdev_connect_gpio_out_named(s->rtc6226, "fmint", 0,
                qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                      RTC6226_FMINT_GPIO));
            qemu_set_irq(qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                                RTC6226_FMINT_GPIO), 1);
        }
        if (s->smb1396_reference && inst->id == 16) {
            I2CSlave *smb = i2c_slave_new(TYPE_SMB1396_REFERENCE,
                                          SMB1396_I2C_ADDRESS);
            s->smb1396 = DEVICE(smb);
            object_property_add_child(OBJECT(s), "smb1396", OBJECT(smb));
            i2c_slave_realize_and_unref(smb,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
        }
        if (s->ctn730_reference && inst->id == 1) {
            I2CSlave *ctn = i2c_slave_new(TYPE_CTN730_REFERENCE,
                                          CTN730_I2C_ADDRESS);
            s->ctn730 = DEVICE(ctn);
            object_property_add_child(OBJECT(s), "ctn730", OBJECT(ctn));
            i2c_slave_realize_and_unref(ctn,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
            qdev_connect_gpio_out_named(s->tlmm, "gpio-out",
                CTN730_ENABLE_GPIO,
                qdev_get_gpio_in_named(s->ctn730, "enable-pin", 0));
            qdev_connect_gpio_out_named(s->tlmm, "gpio-oe",
                CTN730_ENABLE_GPIO,
                qdev_get_gpio_in_named(s->ctn730, "enable-pin", 1));
            qdev_connect_gpio_out_named(s->tlmm, "gpio-out",
                CTN730_RESET_GPIO,
                qdev_get_gpio_in_named(s->ctn730, "reset-pin", 0));
            qdev_connect_gpio_out_named(s->tlmm, "gpio-oe",
                CTN730_RESET_GPIO,
                qdev_get_gpio_in_named(s->ctn730, "reset-pin", 1));
            qdev_connect_gpio_out_named(s->ctn730, "irq", 0,
                qdev_get_gpio_in_named(s->tlmm, "gpio-in", CTN730_IRQ_GPIO));
            qemu_set_irq(qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                                CTN730_IRQ_GPIO), 0);
        }
        if (s->kbd_hid_reference && inst->id == 13) {
            I2CSlave *kbd = i2c_slave_new(TYPE_TB371FC_KBD_HID_REFERENCE,
                                          TB371FC_KBD_HID_I2C_ADDRESS);
            s->kbd_hid = DEVICE(kbd);
            object_property_add_child(OBJECT(s), "kbd-hid", OBJECT(kbd));
            i2c_slave_realize_and_unref(kbd,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
            qdev_connect_gpio_out_named(s->tlmm, "gpio-out",
                TB371FC_KBD_HID_RESET_GPIO,
                qdev_get_gpio_in_named(s->kbd_hid, "reset-pin", 0));
            qdev_connect_gpio_out_named(s->tlmm, "gpio-oe",
                TB371FC_KBD_HID_RESET_GPIO,
                qdev_get_gpio_in_named(s->kbd_hid, "reset-pin", 1));
            qdev_connect_gpio_out_named(s->tlmm, "gpio-out",
                TB371FC_KBD_HID_WAKE_GPIO,
                qdev_get_gpio_in_named(s->kbd_hid, "wake-pin", 0));
            qdev_connect_gpio_out_named(s->tlmm, "gpio-oe",
                TB371FC_KBD_HID_WAKE_GPIO,
                qdev_get_gpio_in_named(s->kbd_hid, "wake-pin", 1));
            qdev_connect_gpio_out_named(s->kbd_hid, "irq", 0,
                qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                       TB371FC_KBD_HID_IRQ_GPIO));
            /* Drive initial idle-high active-low IRQ into TLMM after wiring. */
            qemu_set_irq(qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                                TB371FC_KBD_HID_IRQ_GPIO), 1);
        }
        if (s->ktz8866_reference && (inst->id == 5 || inst->id == 11)) {
            unsigned index = inst->id == 11;
            g_autofree char *name = g_strdup_printf("ktz8866-se%u", inst->id);
            I2CSlave *backlight = i2c_slave_new("ktz8866-reference", 0x11);
            s->ktz8866[index] = DEVICE(backlight);
            object_property_add_child(OBJECT(s), name, OBJECT(backlight));
            i2c_slave_realize_and_unref(backlight,
                I2C_BUS(qdev_get_child_bus(dev, "i2c")), &error_fatal);
            /* Explicit virtual VIN handoff, not an emulated analog supply. */
            qemu_set_irq(qdev_get_gpio_in_named(DEVICE(backlight), "vin", 0), 1);
        }
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, inst->base);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                            qdev_get_gpio_in(s->gic, inst->spi));
    }
    if (s->ktz8866_reference) {
        /*
         * Both stock KTZ nodes name active-high TLMM GPIO54 for HWEN.
         * Preserve both digital pad signals; an undriven pin pulls low.
         * No other board device consumes GPIO54. Each splitter feeds both ICs.
         */
        for (unsigned pin_signal = 0; pin_signal < 2; pin_signal++) {
            DeviceState *splitter = qdev_new(TYPE_SPLIT_IRQ);
            const char *signal = pin_signal ? "gpio-oe" : "gpio-out";
            g_autofree char *name = g_strdup_printf("ktz8866-hwen-%s", signal);
            object_property_add_child(OBJECT(s), name, OBJECT(splitter));
            qdev_prop_set_uint16(splitter, "num-lines", 2);
            qdev_realize_and_unref(splitter, NULL, &error_fatal);
            for (unsigned i = 0; i < 2; i++) {
                qdev_connect_gpio_out(splitter, i,
                    qdev_get_gpio_in_named(s->ktz8866[i], "hwen-pin", pin_signal));
            }
            qdev_connect_gpio_out_named(s->tlmm, signal, 54,
                                        qdev_get_gpio_in(splitter, 0));
        }
    }
    if (s->geni_i2c_enabled || s->dio4480_reference ||
        s->tfa9894_reference || s->nb7vpq904m_reference ||
        s->rtc6226_reference || s->smb1396_reference || s->geni_spi) {
        /* Only wrapper 2 here; wrapper 0/1 are wired with HS/console below. */
        qdev_connect_gpio_out_named(DEVICE(&s->gcc), "reset", 26,
                                    tb371fc_geni_reset_sink(s, 2, NULL));
    }
}

static void tb371fc_create_prng(TB371FCMachineState *s)
{
    s->prng = qdev_new(TYPE_QCOM_SM8250_PRNG);
    object_property_add_child(OBJECT(s), "prng", OBJECT(s->prng));
    qdev_prop_set_bit(s->prng, "enabled", s->prng_virtual);
    qdev_connect_clock_in(s->prng, "iface",
        qdev_get_clock_out(DEVICE(&s->gcc), "gcc_prng_ahb_clk"));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->prng), &error_fatal);
    if (s->prng_virtual) {
        /* Original /soc/qrng@793000: only DATA/STATUS, no-qrng-config. */
        sysbus_mmio_map(SYS_BUS_DEVICE(s->prng), 0, TB371FC_PRNG_BASE);
    }
}

static const VMStateDescription vmstate_tb371fc_pcie_config = {
    .name = "tb371fc/pcie-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(pcie_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_prepare_pcie(TB371FCMachineState *s)
{
    if (s->qca6390 && !s->pcie_reference) {
        error_report("qca6390 requires pcie-reference=on");
        exit(EXIT_FAILURE);
    }
    if (s->pcie_reference && s->pcie_empty_reference) {
        error_report("pcie-reference and pcie-empty-reference are mutually exclusive");
        exit(EXIT_FAILURE);
    }
    /* Keep owner RC0 wire IDs: 0=off, 1=RC0; 2 is the two-port empty model. */
    s->pcie_profile = s->pcie_reference ? 1 :
                      s->pcie_empty_reference ? 2 : 0;
    vmstate_register(NULL, 0, &vmstate_tb371fc_pcie_config, s);
    if (s->pcie_reference) {
        s->pcie0 = qdev_new(TYPE_QCOM_SM8250_PCIE);
        qdev_prop_set_bit(s->pcie0, "qca6390", s->qca6390);
        object_property_add_child(OBJECT(s), "pcie0", OBJECT(s->pcie0));
        return;
    }
    if (!s->pcie_empty_reference) {
        return;
    }
    for (unsigned i = 0; i < 2; i++) {
        g_autofree char *name = g_strdup_printf("pcie%u", i);
        DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_PCIE_EMPTY);
        s->pcie[i] = dev;
        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        qdev_prop_set_uint32(dev, "port-index", i);
    }
}

/*
 * QS01/QH01/QN01 have independent migration identities even when disabled.
 * The old qce-bam child/section stays unchanged; active profiles are exclusive.
 */
static void tb371fc_create_qce_sha256(TB371FCMachineState *s)
{
    DeviceState *dev;
    Object *cold = object_resolve_path_component(OBJECT(s), "qce-bam");

    if (s->qce_native_hash_reference &&
        (s->qce_sha256_reference || s->qce_hmac_sha256_reference)) {
        error_report("qce-native-hash-reference and QS01/QH01 are mutually exclusive");
        exit(EXIT_FAILURE);
    }
    if (s->qce_sha256_reference && s->qce_hmac_sha256_reference) {
        error_report("qce-sha256-reference and qce-hmac-sha256-reference "
                     "are mutually exclusive");
        exit(EXIT_FAILURE);
    }
    if (s->qce_sha256_reference || s->qce_hmac_sha256_reference ||
        s->qce_native_hash_reference) {
        if (!s->qce_native_hash_reference && !qtest_enabled()) {
            error_report("%s is QTest-only", s->qce_hmac_sha256_reference ?
                         "qce-hmac-sha256-reference" : "qce-sha256-reference");
            exit(EXIT_FAILURE);
        }
        if (object_property_get_bool(cold, "enabled-reference", &error_fatal)) {
            error_report("%s and cold qce-bam reference are mutually exclusive",
                         s->qce_native_hash_reference ? "qce-native-hash-reference" :
                         (s->qce_hmac_sha256_reference ?
                          "qce-hmac-sha256-reference" : "qce-sha256-reference"));
            exit(EXIT_FAILURE);
        }
    }
    dev = qdev_new(TYPE_QCOM_SM8250_QCE_BAM_SHA256);
    object_property_add_child(OBJECT(s), "qce-bam-sha256", OBJECT(dev));
    qdev_prop_set_bit(dev, "enabled-reference", s->qce_sha256_reference);
    qdev_prop_set_bit(dev, "hmac-reference", s->qce_hmac_sha256_reference);
    qdev_prop_set_bit(dev, "native-hash-reference", s->qce_native_hash_reference);
    qdev_prop_set_uint32(dev, "reference-sid", s->qce_sha256_reference_sid);
    object_property_set_link(OBJECT(dev), "smmu", OBJECT(s->apps_smmu),
                             &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    if (s->qce_sha256_reference || s->qce_hmac_sha256_reference ||
        s->qce_native_hash_reference) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_SM8250_QCE_BAM_BASE);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                           qdev_get_gpio_in(s->gic, 272));
    }
}

static void tb371fc_create_gcc(TB371FCMachineState *s)
{
    DeviceState *gcc;

    /* Immutable board input clocks; no separate migration state is needed. */
    s->xo = clock_new(OBJECT(s), "gcc-xo");
    s->sleep = clock_new(OBJECT(s), "sleep-clock");
    s->fabric = clock_new(OBJECT(s), "bootstrap-fabric");
    clock_set_hz(s->xo, TB371FC_GCC_XO_HZ);
    clock_set_hz(s->sleep, TB371FC_SLEEP_HZ);
    clock_set_hz(s->fabric, s->bootstrap_fabric_hz);
    tb371fc_create_rpmh(s);
    tb371fc_create_sde_rsc(s);

    object_initialize_child(OBJECT(s), "gcc", &s->gcc,
                            TYPE_QCOM_SM8250_GCC);
    gcc = DEVICE(&s->gcc);
    qdev_prop_set_bit(gcc, "boot-configured", s->gcc_boot_configured);
    qdev_prop_set_bit(gcc, "ufs-qref-handoff", s->ufs_qref_handoff);
    qdev_prop_set_uint32(gcc, "pcie-selection-profile", s->pcie_profile);
    qdev_prop_set_bit(gcc, "sdcc2-reference-profile", s->sdcc2_reference);
    if (s->npu_smp2p_reference || s->usb_reference || s->pcie_reference ||
        s->sdcc2_reference || s->dsi_host_reference) {
        qdev_prop_set_bit(gcc, "parentless-gate-reference", true);
    }
    qdev_connect_clock_in(gcc, "xo", s->xo);
    qdev_connect_clock_in(gcc, "sleep", s->sleep);
    qdev_connect_clock_in(gcc, "gcc_qupv3_wrap_1_m_ahb_clk_parent",
                          s->fabric);
    qdev_connect_clock_in(gcc, "gcc_qupv3_wrap_1_s_ahb_clk_parent",
                          s->fabric);
    if (s->uart_hs.hs_enabled || s->geni_i2c_enabled ||
        s->mm8013_reference || s->ktz8866_reference || s->ctn730_reference) {
        qdev_connect_clock_in(gcc, "gcc_qupv3_wrap_0_m_ahb_clk_parent",
                              s->fabric);
        qdev_connect_clock_in(gcc, "gcc_qupv3_wrap_0_s_ahb_clk_parent",
                              s->fabric);
    }
    if (s->geni_i2c_enabled || s->dio4480_reference ||
        s->tfa9894_reference || s->nb7vpq904m_reference ||
        s->rtc6226_reference || s->smb1396_reference || s->geni_spi) {
        qdev_connect_clock_in(gcc, "gcc_qupv3_wrap_2_m_ahb_clk_parent",
                              s->fabric);
        qdev_connect_clock_in(gcc, "gcc_qupv3_wrap_2_s_ahb_clk_parent",
                              s->fabric);
    }
    if (s->ufs) {
        qdev_connect_clock_in(gcc, "gcc_ufs_phy_ahb_clk_parent", s->fabric);
        qdev_connect_clock_in(gcc, "gcc_ufs_1x_clkref_en_parent", s->xo);
        qdev_connect_clock_in(gcc, "gcc_ufs_phy_tx_symbol_0_clk_parent",
                              qdev_get_clock_out(s->ufs, "tx-lane0"));
        qdev_connect_clock_in(gcc, "gcc_ufs_phy_rx_symbol_0_clk_parent",
                              qdev_get_clock_out(s->ufs, "rx-lane0"));
        qdev_connect_clock_in(gcc, "gcc_ufs_phy_rx_symbol_1_clk_parent",
                              qdev_get_clock_out(s->ufs, "rx-lane1"));
    }
    if (s->pcie_empty_reference) {
        static const char *fabric_gates[] = {
            "gcc_pcie_0_cfg_ahb_clk", "gcc_pcie_0_mstr_axi_clk",
            "gcc_pcie_0_slv_axi_clk", "gcc_pcie_0_slv_q2a_axi_clk",
            "gcc_pcie_1_cfg_ahb_clk", "gcc_pcie_1_mstr_axi_clk",
            "gcc_pcie_1_slv_axi_clk", "gcc_pcie_1_slv_q2a_axi_clk",
            "gcc_aggre_noc_pcie_tbu_clk", "gcc_ddrss_pcie_sf_tbu_clk",
        };
        for (unsigned i = 0; i < ARRAY_SIZE(fabric_gates); i++) {
            g_autofree char *name = g_strdup_printf("%s_parent",
                                                   fabric_gates[i]);
            qdev_connect_clock_in(gcc, name, s->fabric);
        }
        for (unsigned i = 0; i < 2; i++) {
            g_autofree char *name =
                g_strdup_printf("gcc_pcie_%u_pipe_clk_parent", i);
            qdev_connect_clock_in(gcc, name,
                qdev_get_clock_out(s->pcie[i], "pipe-source"));
        }
        qdev_connect_clock_in(gcc, "gcc_pcie_wifi_clkref_en_parent", s->xo);
        qdev_connect_clock_in(gcc, "gcc_pcie_wigig_clkref_en_parent", s->xo);
    }
    if (s->pcie0) {
        qdev_connect_clock_in(gcc, "gcc_pcie_0_pipe_clk_parent",
                               qdev_get_clock_out(s->pcie0, "phy-pipe-clk"));
        /* Explicit XO reference carrier behind the guest-controlled gate. */
        qdev_connect_clock_in(gcc, "gcc_pcie_wifi_clkref_en_parent", s->xo);
    }
    if (s->usb_reference) {
        qdev_connect_clock_in(gcc, "gcc_usb3_prim_phy_pipe_clk_parent",
                               qdev_get_clock_out(s->usb[0], "pipe"));
        qdev_connect_clock_in(gcc, "gcc_usb3_sec_phy_pipe_clk_parent",
                               qdev_get_clock_out(s->usb[1], "pipe"));
        qdev_connect_clock_in(gcc, "gcc_usb3_sec_clkref_en_parent", s->xo);
    }
    if (s->dsi_host_reference) {
        /* Explicit configurable reference fabric; not a measured silicon rate.
         * The actual GCC CBCR still gates the connected carrier. */
        qdev_connect_clock_in(gcc, "gcc_disp_hf_axi_clk_parent", s->fabric);
    }
    if (s->prng_virtual) {
        /* Explicit virtual carrier; the silicon parent/rate is not known. */
        qdev_connect_clock_in(gcc, "gcc_prng_ahb_clk_parent", s->fabric);
    }
    if (s->eud_reference) {
        /* Captured vendor CLK42 names this branch, not table slot42.
         * The explicit carrier is not a measured silicon rate. */
        qdev_connect_clock_in(gcc, "gcc_npu_bwmon_cfg_ahb_clk_parent",
                               s->fabric);
    }
    sysbus_realize(SYS_BUS_DEVICE(gcc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(gcc), 0, TB371FC_GCC_BASE);

    /* An attached UART requests its bus clock when HWCG is enabled. */
    qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                       TB371FC_GCC_UART_CLK), 1);
    qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                       TB371FC_GCC_QUP_M_AHB), 1);
    qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                       TB371FC_GCC_QUP_S_AHB), 1);
    if (s->uart_hs.hs_enabled) {
        /* QEMU table indices, not the vendor DT clock IDs 100/132/133. */
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 99), 1);
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 131), 1);
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 132), 1);
    }
    if (s->geni_spi) {
        /* SPI retains its own wrapper 2 AHB requests after the UART moves. */
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 119), 1);
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 135), 1);
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 136), 1);
    }
    if (s->geni_i2c_enabled || s->mm8013_reference ||
        s->ktz8866_reference || s->dio4480_reference ||
        s->ps5169_reference || s->tfa9894_reference ||
        s->nb7vpq904m_reference || s->rtc6226_reference ||
        s->kbd_hid_reference || s->ctn730_reference || s->smb1396_reference) {
        for (unsigned i = 0; i < tb371fc_geni_i2c_instance_count(s); i++) {
            const QcomGeniI2CInstance *inst = qcom_geni_i2c_instance_at(i);

            if (!tb371fc_i2c_instance_enabled(s, inst)) {
                continue;
            }
            /* Current provider indices, not the vendor DT clock IDs. */
            qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                                inst->se_clock_index), 1);
            qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                                inst->m_ahb_clock_index), 1);
            qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                                inst->s_ahb_clock_index), 1);
        }
    }
}


static DeviceState *tb371fc_create_smmu(TB371FCMachineState *s,
                                       const char *name, hwaddr base,
                                       uint32_t size, unsigned cb,
                                       const unsigned *spis, unsigned count)
{
    DeviceState *dev = qdev_new(TYPE_ARM_SMMUV2);

    object_property_add_child(OBJECT(s), name, OBJECT(dev));
    qdev_prop_set_uint32(dev, "mmio-size", size);
    qdev_prop_set_uint32(dev, "num-context-banks", cb);
    if (base == TB371FC_APPS_SMMU_BASE && s->ufs_boot_handoff_reference) {
        qdev_prop_set_uint32(dev, "boot-identity-sid", 0xe0);
    }
    if (base == TB371FC_APPS_SMMU_BASE && s->ufs_smmu_handoff) {
        /*
         * The captured/downstream UFS node has no iommus property. Its SMMU
         * driver preserves TRANS streams discovered from firmware, including
         * a disabled stage-1 context. This is an explicit initial-state
         * reference, not a measured bootloader register capture.
         */
        qdev_prop_set_uint32(dev, "boot-stream-id", 0xe0);
        qdev_prop_set_uint32(dev, "boot-stream-mask", 0x400);
        qdev_prop_set_uint32(dev, "boot-stream-index", 127);
        qdev_prop_set_uint32(dev, "boot-context-bank", 95);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, base);
    assert(count == cb + 2);
    for (unsigned i = 0; i < count; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), i,
                           qdev_get_gpio_in(s->gic, spis[i]));
    }
    return dev;
}

static void tb371fc_create_smmuv500(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SMMUV500);
    bool legacy_tbu = !strcmp(s->tbu_profile, "reference-ecats");

    /* Global properties have been applied by qdev's instance_post_init. */
    if (legacy_tbu && object_property_get_bool(OBJECT(dev),
                                               "enabled-reference",
                                               &error_fatal)) {
        error_report("tbu-profile=reference-ecats and "
                     "qcom-smmuv500.enabled-reference=on are mutually "
                     "exclusive: both own the APPS TCU/TBU MMIO windows");
        exit(EXIT_FAILURE);
    }
    qdev_prop_set_bit(dev, "gpu-topology", false);
    object_property_add_child(OBJECT(s), "apps-smmu-v500", OBJECT(dev));
    object_property_set_link(OBJECT(dev), "smmu", OBJECT(s->apps_smmu),
                             &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    /* Both profile identities migrate, but exactly one provider owns MMIO. */
    if (!legacy_tbu) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_SMMUV500_TCU_BASE);
    }
    if (qtest_enabled()) {
        /* A real external IOMMU cache client, absent from normal TCG. */
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1,
                       QCOM_SMMUV500_QTEST_CACHE_BASE);
    }
}

/* Keep a configuration identity even when the optional GPU device is absent. */
static const VMStateDescription vmstate_tb371fc_gpu_smmuv500_config = {
    .name = "tb371fc-gpu-smmuv500-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(gpu_smmuv500_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_create_gpu_smmuv500(TB371FCMachineState *s)
{
    DeviceState *dev;

    s->gpu_smmuv500_profile = s->gpu_smmuv500_reference;
    vmstate_register(NULL, 0, &vmstate_tb371fc_gpu_smmuv500_config, s);
    if (!s->gpu_smmuv500_reference) {
        return;
    }
    dev = qdev_new(TYPE_QCOM_SMMUV500);
    object_property_add_child(OBJECT(s), "gpu-smmu-v500", OBJECT(dev));
    qdev_prop_set_bit(dev, "gpu-topology", true);
    qdev_prop_set_bit(dev, "enabled-reference", true);
    qdev_prop_set_uint32(dev, "reference-hw-version", 0x02000000);
    object_property_set_link(OBJECT(dev), "smmu", OBJECT(s->kgsl_smmu),
                             &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_SMMUV500_GPU_TCU_BASE);
    if (qtest_enabled()) {
        unsigned i;

        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1,
                       QCOM_SMMUV500_GPU_QTEST_CACHE_BASE);
        for (i = 0; i < 2; i++) {
            g_autofree char *name = g_strdup_printf("qtest-gpu-tbu%u-dma", i);

            memory_region_init_alias(&s->qtest_gpu_dma_alias[i], OBJECT(s),
                name, arm_smmuv2_get_dma_mr(s->kgsl_smmu, 0x42 + i * 0x400),
                0, 16 * MiB);
            memory_region_add_subregion(get_system_memory(),
                0x55000000 + i * 0x01000000, &s->qtest_gpu_dma_alias[i]);
        }
    }
}

static void tb371fc_create_smmus(TB371FCMachineState *s)
{
    s->apps_smmu = tb371fc_create_smmu(s, "apps-smmu",
        TB371FC_APPS_SMMU_BASE, 0x100000, 96,
        tb371fc_apps_smmu_spis, ARRAY_SIZE(tb371fc_apps_smmu_spis));
    s->kgsl_smmu = tb371fc_create_smmu(s, "kgsl-smmu",
        TB371FC_KGSL_SMMU_BASE, 0x10000, 8,
        tb371fc_kgsl_smmu_spis, ARRAY_SIZE(tb371fc_kgsl_smmu_spis));
    if (qtest_enabled()) {
        /* Exercise real translating DMA from QTest, absent from normal TCG. */
        memory_region_init_alias(&s->qtest_dma_alias, OBJECT(s),
            "qtest-smmu-dma", arm_smmuv2_get_dma_mr(s->apps_smmu, 0x42),
            0, 16 * MiB);
        memory_region_add_subregion(get_system_memory(), 0x50000000,
                                     &s->qtest_dma_alias);
    }
    tb371fc_create_smmuv500(s);
    tb371fc_create_gpu_smmuv500(s);

    s->adreno_smmu = qdev_new(TYPE_QCOM_ADRENO_SMMU);
    object_property_add_child(OBJECT(s), "adreno-smmu", OBJECT(s->adreno_smmu));
    object_property_set_link(OBJECT(s->adreno_smmu), "smmu",
                             OBJECT(s->kgsl_smmu), &error_fatal);
    qdev_realize_and_unref(s->adreno_smmu, NULL, &error_fatal);
}

static void tb371fc_create_adreno(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_ADRENO_A650);

    s->adreno = dev;
    object_property_add_child(OBJECT(s), "adreno-a650", OBJECT(dev));
    if (s->adreno_3d_g1) {
        qdev_prop_set_bit(dev, "extended-3d-g1", true);
    }
    if (s->adreno_3d_g2) {
        qdev_prop_set_bit(dev, "extended-3d-g2", true);
    }
    if (s->adreno_3d_g3) {
        qdev_prop_set_bit(dev, "extended-3d-g3", true);
    }
    if (s->adreno_3d_g4) {
        qdev_prop_set_bit(dev, "extended-3d-g4", true);
    }
    if (s->adreno_3d_g5) {
        qdev_prop_set_bit(dev, "extended-3d-g5", true);
    }
    object_property_set_link(OBJECT(dev), "smmu", OBJECT(s->kgsl_smmu),
                             &error_fatal);
    object_property_set_link(OBJECT(dev), "cp-aperture", OBJECT(s->adreno_smmu),
                             &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_ADRENO_A650_BASE);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0, qdev_get_gpio_in(s->gic, 300));
}

static void tb371fc_create_gmu(TB371FCMachineState *s, DeviceState *gx)
{
    DeviceState *dev = qdev_new(TYPE_TB371FC_GMU);

    s->gmu = dev;
    object_property_add_child(OBJECT(s), "gmu", OBJECT(dev));
    tb371fc_gmu_set_rpmh_config_reference(dev, s->gmu_rpmh_config_reference);
    object_property_set_link(OBJECT(dev), "smmu", OBJECT(s->kgsl_smmu),
                             &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    /* Its sparse holes must preserve the existing GPUCC/GDSC registers. */
    sysbus_mmio_map_overlap(SYS_BUS_DEVICE(dev), 0, TB371FC_GMU_HOST_BASE, 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0, qdev_get_gpio_in(s->gic, 304));
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 1, qdev_get_gpio_in(s->gic, 305));
    qdev_connect_gpio_out_named(s->adreno, "busy", 0,
                                qdev_get_gpio_in_named(dev, "gpu-busy", 0));
    qdev_connect_gpio_out_named(gx, "power-on", 0,
                                qdev_get_gpio_in_named(dev, "gx-power-on", 0));
    qdev_connect_gpio_out_named(gx, "state-known", 0,
                                qdev_get_gpio_in_named(dev, "gx-state-known", 0));

    if (s->gmu_rpmh_config_reference) {
        /* One owner also serves the existing M3 RSCC aliases. No sequencer. */
        DeviceState *config = qdev_new(TYPE_QCOM_SM8250_GMU_RPMH_CONFIG);

        object_property_add_child(OBJECT(s), "gmu-rpmh-config", OBJECT(config));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(config), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(config), QCOM_GMU_RPMH_RSCC,
                       QCOM_GMU_RPMH_RSCC_BASE);
        sysbus_mmio_map(SYS_BUS_DEVICE(config), QCOM_GMU_RPMH_PDC,
                       QCOM_GMU_RPMH_PDC_BASE);
    }
}

static void tb371fc_create_tbu(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_TBU);
    bool enabled = !strcmp(s->tbu_profile, "reference-ecats");
    static const hwaddr base[] = { 0x15185000, 0x15189000 };
    static const hwaddr status[] = { 0x15182200, 0x15182208 };
    unsigned i;

    /* Keep a VMState section in both profiles to reject incompatible loads. */
    object_property_add_child(OBJECT(s), "tbu-debug", OBJECT(dev));
    object_property_set_link(OBJECT(dev), "smmu", OBJECT(s->apps_smmu),
                             &error_fatal);
    qdev_prop_set_uint32(dev, "reference-profile", enabled);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    if (!enabled) {
        return;
    }

    /* Live DT addresses; the register protocol and timings are a reference. */
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, 0x15182000);
    for (i = 0; i < QCOM_SM8250_TBU_COUNT; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1 + i * 2, base[i]);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 2 + i * 2, status[i]);
        if (qtest_enabled()) {
            g_autofree char *name = g_strdup_printf("qtest-tbu%u-dma", i);

            /* Upstream UFS SID fixtures, not a measured native DMA trace. */
            memory_region_init_alias(&s->qtest_tbu_dma_alias[i], OBJECT(s),
                name, arm_smmuv2_get_dma_mr(s->apps_smmu, 0xe0 + i * 0x400),
                0, 16 * MiB);
            memory_region_add_subregion(get_system_memory(),
                0x52000000 + i * 0x01000000, &s->qtest_tbu_dma_alias[i]);
        }
    }
}



static void tb371fc_create_coresight_etms(TB371FCMachineState *s)
{
    unsigned i;

    /*
     * Eight original-DT apertures, each associated with the corresponding
     * realized CPU. The virtual ETMv4.2 profile is not the DT's cached AMBA
     * match ID and does not claim measured hardware trace capabilities.
     */
    for (i = 0; i < TB371FC_CPUS; i++) {
        ARMCPU *cpu = s->cpu[i];
        DeviceState *dev = qdev_new(TYPE_ARM_CORESIGHT_ETM);
        g_autofree char *name = g_strdup_printf("etm%u", i);
        uint64_t mpidr = cpu->mp_affinity;

        /* Match target/arm/helper.c:mpidr_read_val(), including M, U and MT. */
        if (arm_feature(&cpu->env, ARM_FEATURE_V7MP)) {
            mpidr |= 1U << 31;
            if (cpu->mp_is_up) {
                mpidr |= 1U << 30;
            }
            if (cpu->mpidr_mt) {
                mpidr |= 1U << 24;
            }
        }
        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        qdev_prop_set_uint64(dev, "mpidr", mpidr);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, 0x07040000 + i * 0x100000);
    }
}

static void tb371fc_create_coresight_tpdms(TB371FCMachineState *s)
{
    static const hwaddr base[] = {
        0x06830000, 0x06840000, 0x06844000, 0x0684c000, 0x06850000,
        0x06870000, 0x06900000, 0x06980000, 0x06981000, 0x069c0000,
        0x069d0000, 0x06ac0000, 0x06b09000, 0x06b0a000, 0x06c08000,
        0x06c28000, 0x06c29000, 0x06c40000, 0x06c41000, 0x06c47000,
        0x06c60000, 0x06e00000, 0x06e10000, 0x06e20000, 0x07860000,
        0x07861000, 0x078a0000, 0x078b0000,
    };
    unsigned i;

    /*
     * Original full-DTB reg cells: 25 enabled and three disabled hardware
     * nodes. The dummy TPDM node has no reg and is not mapped. This virtual
     * management subset advertises no collection datasets; the unchanged
     * DT AMBA match overrides do not determine hardware PIDR0 capabilities.
     */
    for (i = 0; i < ARRAY_SIZE(base); i++) {
        DeviceState *dev = qdev_new(TYPE_QCOM_CORESIGHT_TPDM);
        g_autofree char *name = g_strdup_printf("tpdm%u", i);

        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, base[i]);
    }
}

static void tb371fc_create_coresight_tpdas(TB371FCMachineState *s)
{
    static const hwaddr base[] = {
        0x06004000, 0x069c1000, 0x06ac1000, 0x06b08000, 0x07863000,
    };
    unsigned i;

    /*
     * Original full-DTB AMBA part 0x000bb969 instances. The management model
     * keeps both non-invasive authentication classes disabled; no TPDA
     * aggregation, configuration or successful probe is claimed.
     */
    for (i = 0; i < ARRAY_SIZE(base); i++) {
        DeviceState *dev = qdev_new(TYPE_QCOM_CORESIGHT_TPDA);
        g_autofree char *name = g_strdup_printf("tpda%u", i);

        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, base[i]);
    }
}

static void tb371fc_create_coresight_stm(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_ARM_CORESIGHT_STM);

    /*
     * Original full-DTB part 0x962 control and stimulus apertures.
     * All four debug authentication inputs are fixed low in this reference
     * profile; stimulus writes are accepted and dropped, without ATB output.
     */
    object_property_add_child(OBJECT(s), "stm", OBJECT(dev));
    qdev_prop_set_bit(dev, "legacy-devarch-reference",
                      s->stm_legacy_devarch_reference);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, 0x06002000);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, 0x16280000);
}

static void tb371fc_create_coresight_funnels(TB371FCMachineState *s)
{
    static const hwaddr base[] = {
        0x06005000, 0x06041000, 0x06042000, 0x06045000,
        0x06832000, 0x06846000, 0x06902000, 0x06983000,
        0x069c2000, 0x06ac2000, 0x06b04000, 0x06c0b000,
        0x06c2d000, 0x06c39000, 0x06c44000, 0x06e04000,
        0x06e12000, 0x06e22000, 0x07800000, 0x07810000,
    };
    unsigned i;

    /*
     * Original full-DT resources: one 4-KiB funnel-base each, no duplicate
     * funnel aliases. The fixed eight-input CSTF configuration is an Arm
     * reference, not measured SM8250 geometry; no ATB datapath is connected.
     */
    for (i = 0; i < ARRAY_SIZE(base); i++) {
        DeviceState *dev = qdev_new(TYPE_ARM_CORESIGHT_FUNNEL);
        g_autofree char *name = g_strdup_printf("funnel%u", i);

        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, base[i]);
    }
}

static void tb371fc_create_coresight_replicators(TB371FCMachineState *s)
{
    static const struct {
        const char *name;
        hwaddr base;
    } replicator[] = {
        { "replicator-qdss", 0x06046000 },
        { "replicator-swao", 0x06b06000 },
    };
    size_t i;

    /*
     * Original full-DTB AMBA instances, each with part ID 0x000bb909.
     * Model their independent APB control/claim state; no ATB source is
     * attached and no trace-routing capability is inferred from a probe.
     */
    for (i = 0; i < ARRAY_SIZE(replicator); i++) {
        DeviceState *dev = qdev_new(TYPE_ARM_CORESIGHT_REPLICATOR);

        object_property_add_child(OBJECT(s), replicator[i].name, OBJECT(dev));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, replicator[i].base);
    }
}

static void tb371fc_create_coresight_tmc(TB371FCMachineState *s)
{
    static const struct {
        const char *name;
        hwaddr base;
        uint32_t configuration;
    } tmc[] = {
        { "tmc-etf", 0x06b05000, ARM_TMC_ETF },
        { "tmc-etr", 0x06048000, ARM_TMC_ETR },
    };
    unsigned i;

    /*
     * Original DT addresses and part 0x961. The ETF has a documented reference
     * RAM/control profile. ETR debug authentication is disabled until an AXI
     * trace data path exists. There is no fabricated ATB producer or IRQ.
     */
    for (i = 0; i < ARRAY_SIZE(tmc); i++) {
        DeviceState *dev = qdev_new(TYPE_ARM_CORESIGHT_TMC);

        object_property_add_child(OBJECT(s), tmc[i].name, OBJECT(dev));
        qdev_prop_set_uint32(dev, "configuration", tmc[i].configuration);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, tmc[i].base);
    }
}

static void tb371fc_create_boot_resources(TB371FCMachineState *s)
{
    DeviceState *pshold = qdev_new(TYPE_QCOM_PSHOLD);
    DeviceState *dcc = qdev_new(TYPE_QCOM_DCC);
    DeviceState *ipcc = qdev_new(TYPE_QCOM_IPCC);
    DeviceState *qsee = qdev_new(TYPE_QCOM_QSEE_IRQ);
    DeviceState *spss_mask = qdev_new(TYPE_QCOM_SM8250_SPSS_IRQ_MASK);
    DeviceState *rpm_stats_offset = qdev_new(TYPE_QCOM_SM8250_RPM_STATS_OFFSET);
    DeviceState *ddr_stats_offset = qdev_new(TYPE_QCOM_SM8250_DDR_STATS_OFFSET);
    DeviceState *qce_bam = qdev_new(TYPE_QCOM_SM8250_QCE_BAM);
    DeviceState *mutex = qdev_new(TYPE_QCOM_TCSR_MUTEX);
    DeviceState *smem = qdev_new(TYPE_QCOM_SMEM_HANDOFF);
    DeviceState *msgram = qdev_new(TYPE_QCOM_AOP_MSGRAM);
    DeviceState *refgen = qdev_new(TYPE_QCOM_REFGEN);

    /* Captured IMEM SRAM aperture, initially empty without firmware input. */
    /*
     * Machine-owned RAM is registered globally for migration: MachineState
     * is not a DeviceState and cannot be the auto-registration owner here.
     */
    memory_region_init_ram(&s->imem, NULL, "tb371fc.imem", 0x1000,
                           &error_fatal);
    memory_region_add_subregion(get_system_memory(), 0x146bf000, &s->imem);

    object_property_add_child(OBJECT(s), "pshold", OBJECT(pshold));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(pshold), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(pshold), 0, 0x0c264000);
    {
        Object *spmi = object_resolve_path_component(OBJECT(s), "spmi");
        Object *pmic_io = spmi ?
                          object_resolve_path_component(spmi, "io") : NULL;
        if (pmic_io &&
            object_property_get_bool(pmic_io, "pon-pshold-reference",
                                     &error_abort)) {
            qdev_connect_gpio_out_named(pshold, "ps-hold", 0,
                qdev_get_gpio_in_named(DEVICE(pmic_io), "ps-hold-in", 0));
        }
    }

    /* Captured DCC windows; map2 identity remains a reference profile. */
    object_property_add_child(OBJECT(s), "dcc", OBJECT(dcc));
    object_property_set_link(OBJECT(dcc), "memory",
                             OBJECT(get_system_memory()), &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dcc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dcc), 0, 0x01023000);
    sysbus_mmio_map(SYS_BUS_DEVICE(dcc), 1, 0x0103a000);

    object_property_add_child(OBJECT(s), "ipcc", OBJECT(ipcc));
    s->npu_ipcc = ipcc;
    sysbus_realize_and_unref(SYS_BUS_DEVICE(ipcc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(ipcc), 0, 0x00408000);
    sysbus_connect_irq(SYS_BUS_DEVICE(ipcc), 0,
                      qdev_get_gpio_in(s->gic, 229));

    object_property_add_child(OBJECT(s), "qsee-irq", OBJECT(qsee));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(qsee), &error_fatal);
    for (unsigned i = 0; i < QCOM_QSEE_IRQ_BANKS; i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(qsee), i, 0x01886000 + i * 0x2000);
        sysbus_connect_irq(SYS_BUS_DEVICE(qsee), i,
                           qdev_get_gpio_in(s->gic, 348 + i));
    }

    /*
     * The default profile retains only the original write-control word.
     * SPCOM explicitly adds guest-driven mailbox latches, never an SPU peer.
     */
    object_property_add_child(OBJECT(s), "spss-irq-mask", OBJECT(spss_mask));
    if (s->spcom_reference) {
        qdev_prop_set_bit(spss_mask, "enabled-reference", true);
        qdev_prop_set_bit(spss_mask, "mailbox-reference", true);
    }
    qdev_prop_set_bit(spss_mask, "glink-reference", s->spss_glink_reference);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(spss_mask), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(spss_mask), 0, 0x01881028);
    if (s->spcom_reference) {
        for (unsigned i = 1; i < QCOM_SPSS_RMB_WORDS; i++) {
            sysbus_mmio_map(SYS_BUS_DEVICE(spss_mask), i,
                           qcom_sm8250_spss_rmb_base(i));
        }
        sysbus_connect_irq(SYS_BUS_DEVICE(spss_mask), 0,
                           qdev_get_gpio_in(s->gic, 352));
    }

    if (s->spss_glink_reference) {
        for (unsigned i = 0; i < QCOM_SPSS_GLINK_REGISTERS; i++) {
            sysbus_mmio_map(SYS_BUS_DEVICE(spss_mask),
                           qcom_sm8250_spss_glink_region(spss_mask, i),
                           qcom_sm8250_spss_glink_base(i));
        }
    }

    /* Exact reference offset word; no statistics payload or other AOP words. */
    object_property_add_child(OBJECT(s), "rpm-stats-offset",
                              OBJECT(rpm_stats_offset));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(rpm_stats_offset), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(rpm_stats_offset), 0, 0x0c3f0004);

    /* DDR reference offset word only; no DDR statistics payload. */
    object_property_add_child(OBJECT(s), "ddr-stats-offset",
                              OBJECT(ddr_stats_offset));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(ddr_stats_offset), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(ddr_stats_offset), 0, 0x0c3f001c);

    /* One strict shared QCE/BAM union; reference profile is default off. */
    object_property_add_child(OBJECT(s), "qce-bam", OBJECT(qce_bam));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(qce_bam), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(qce_bam), 0, QCOM_SM8250_QCE_BAM_BASE);
    if (!s->qce_sha256_reference && !s->qce_hmac_sha256_reference &&
        !s->qce_native_hash_reference) {
        sysbus_connect_irq(SYS_BUS_DEVICE(qce_bam), 0,
                           qdev_get_gpio_in(s->gic, 272));
    }

    /* Captured SMEM hardware-lock geometry; initial owners remain unknown. */
    object_property_add_child(OBJECT(s), "tcsr-mutex", OBJECT(mutex));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(mutex), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(mutex), 0, 0x01f40000);

    /*
     * Do not silently change the mutex's unknown handoff. This synthetic SMEM
     * profile requires the caller to opt in to the separate reference lock.
     */
    if (!strcmp(s->smem_profile, "reference-empty") &&
        !object_property_get_bool(OBJECT(mutex), "boot-unlocked-reference",
                                  &error_fatal)) {
        error_report("tb371fc: smem-profile=reference-empty requires "
                     "-global qcom-tcsr-mutex.boot-unlocked-reference=on");
        exit(1);
    }
    object_property_add_child(OBJECT(s), "smem-handoff", OBJECT(smem));
    object_property_set_link(OBJECT(smem), "ram", OBJECT(MACHINE(s)->ram),
                             &error_fatal);
    qdev_prop_set_bit(smem, "reference-empty",
                      !strcmp(s->smem_profile, "reference-empty"));
    qdev_prop_set_bit(smem, "npu-reference", s->npu_smp2p_reference);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(smem), &error_fatal);


    /* Actual shared storage, without an invented AOP descriptor or peer. */
    QCOM_AOP_MSGRAM(msgram)->reference_peer =
        !strcmp(s->aop_profile, "reference-qdss-vote");
    object_property_add_child(OBJECT(s), "aop-msgram", OBJECT(msgram));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(msgram), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(msgram), 0, 0x0c300000);

    if (!strcmp(s->aop_profile, "reference-qdss-vote")) {
        DeviceState *peer = qdev_new(TYPE_QCOM_AOP_QMP);

        object_property_add_child(OBJECT(s), "aop-peer", OBJECT(peer));
        object_property_set_link(OBJECT(peer), "msgram", OBJECT(msgram),
                                 &error_fatal);
        object_property_set_link(OBJECT(peer), "ipcc", OBJECT(ipcc),
                                 &error_fatal);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(peer), &error_fatal);
    }

    /* Kona CTRL5 software request; firmware handoff is unknown by default. */
    object_property_add_child(OBJECT(s), "refgen", OBJECT(refgen));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(refgen), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(refgen), 0,
                    0x088e7000 + QCOM_REFGEN_CTRL5_OFFSET);

    s->tlmm = qdev_new(TYPE_QCOM_TB371FC_TLMM);
    object_property_add_child(OBJECT(s), "tlmm", OBJECT(s->tlmm));
    if (s->enable_ufs) {
        qdev_prop_set_bit(s->tlmm, "boot-ufs-reset-high", true);
    }
    qdev_prop_set_bit(s->tlmm, "reserved-gpio-abort",
                      s->tlmm_reserved_gpio_reference);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->tlmm), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->tlmm), 0, 0x0f000000);
    sysbus_connect_irq(SYS_BUS_DEVICE(s->tlmm), 0,
                        qdev_get_gpio_in(s->gic, 208));
}

static void tb371fc_create_pdc(TB371FCMachineState *s)
{
    static const struct {
        unsigned first, spi, count;
    } ranges[] = {
        { 0, 480, 94 },
        { 94, 609, 31 },
        { 125, 63, 1 },
        { 126, 716, 12 },
    };

    s->pdc = qdev_new(TYPE_QCOM_PDC);
    object_property_add_child(OBJECT(s), "pdc", OBJECT(s->pdc));
    /*
     * The captured vendor driver uses the legacy layout without reading
     * VERSION. Leave silicon identity unobserved by default; mainline
     * experiments may set the device's explicit reference-version property.
     */
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->pdc), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->pdc), 0, 0x0b220000);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->pdc), 1, 0x17c000f0);
    for (unsigned i = 0; i < ARRAY_SIZE(ranges); i++) {
        for (unsigned j = 0; j < ranges[i].count; j++) {
            sysbus_connect_irq(SYS_BUS_DEVICE(s->pdc), ranges[i].first + j,
                               qdev_get_gpio_in(s->gic, ranges[i].spi + j));
        }
    }
}

static void tb371fc_create_aoss_stats(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_AOSS_STATS);

    /* Always present: the device validates its on/off migration identity. */
    object_property_add_child(OBJECT(s), "aoss-stats", OBJECT(dev));
    qdev_prop_set_bit(dev, "enabled-reference", s->aoss_stats_reference);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    /* Only the 0x60-byte profiling window overrides the existing PDC region. */
    sysbus_mmio_map_overlap(SYS_BUS_DEVICE(dev), QCOM_AOSS_STATS_PDC,
                           QCOM_AOSS_STATS_PDC_BASE, 1);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), QCOM_AOSS_STATS_RPM,
                   QCOM_AOSS_STATS_RPM_BASE);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), QCOM_AOSS_STATS_DDR,
                   QCOM_AOSS_STATS_DDR_BASE);
    /* No event producer is connected: hardware counts/VALID stay inactive. */
}

/*
 * Keep the opt-in identity even when no EUD child exists. The secure mode
 * manager is reachable only through the narrow SMCCC provider below.
 */
static const VMStateDescription vmstate_tb371fc_eud_config = {
    .name = "tb371fc/eud-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(eud_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_create_eud(TB371FCMachineState *s)
{
    s->eud_profile = s->eud_reference;
    vmstate_register(NULL, 0, &vmstate_tb371fc_eud_config, s);
    if (!s->eud_reference) {
        return;
    }
    s->eud = qdev_new(TYPE_QCOM_EUD);
    object_property_add_child(OBJECT(s), "eud", OBJECT(s->eud));
    qdev_connect_clock_in(s->eud, "ahb-clk",
        qdev_get_clock_out(DEVICE(&s->gcc), "gcc_npu_bwmon_cfg_ahb_clk"));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->eud), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->eud), 0, QCOM_EUD_BASE);
    /* The HS PHY has a non-secure read-only view of the same mode bit. */
    sysbus_mmio_map(SYS_BUS_DEVICE(s->eud), 1, QCOM_EUD_MODE_BASE);
    /* Kona PDC input 11 routes to GIC SPI 491 through the existing PDC. */
    sysbus_connect_irq(SYS_BUS_DEVICE(s->eud), 0,
                       qdev_get_gpio_in_named(s->pdc, "irq-in", 11));
}

static void tb371fc_create_scm_mem_assign(TB371FCMachineState *s)
{
    if (!s->scm_mem_assign_reference) {
        return;
    }
    s->scm_mem_assign = qdev_new(TYPE_QCOM_SCM_MEM_ASSIGN);
    object_property_add_child(OBJECT(s), "scm-mem-assign",
                              OBJECT(s->scm_mem_assign));
    object_property_set_link(OBJECT(s->scm_mem_assign), "ram",
                             OBJECT(MACHINE(s)->ram), &error_abort);
    qdev_prop_set_uint64(s->scm_mem_assign, "ram-base", TB371FC_RAM_BASE);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->scm_mem_assign), &error_fatal);
}

/*
 * Each provider owns only its declared calls. EUD and memory
 * assignment must precede UFS because UFS answers unsupported INFO queries
 * with the service's normal zero result.
 * No secure address-space passthrough or implicit firmware service is added.
 */
static bool tb371fc_smccc_call(Object *obj, uint64_t args[8], bool aarch64)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    SmcccProviderClass *klass;

    if (s->secure.enabled) {
        return false;
    }
    if (s->adreno_smmu) {
        klass = SMCCC_PROVIDER_GET_CLASS(s->adreno_smmu);
        if (klass->call && klass->call(OBJECT(s->adreno_smmu), args, aarch64)) {
            return true;
        }
    }
    if (s->eud) {
        klass = SMCCC_PROVIDER_GET_CLASS(s->eud);
        if (klass->call && klass->call(OBJECT(s->eud), args, aarch64)) {
            return true;
        }
    }
    if (s->scm_mem_assign) {
        klass = SMCCC_PROVIDER_GET_CLASS(s->scm_mem_assign);
        if (klass->call(OBJECT(s->scm_mem_assign), args, aarch64)) {
            return true;
        }
    }
    if (s->ufs && s->ufs_crypto_reference) {
        klass = SMCCC_PROVIDER_GET_CLASS(s->ufs);
        if (klass->call && klass->call(OBJECT(s->ufs), args, aarch64)) {
            return true;
        }
    }
    return false;
}

static void tb371fc_connect_smccc(TB371FCMachineState *s)
{
    if (s->secure.enabled ||
        (!s->adreno_smmu && !s->eud && !s->scm_mem_assign &&
         !(s->ufs && s->ufs_crypto_reference))) {
        return;
    }
    for (unsigned i = 0; i < TB371FC_CPUS; i++) {
        object_property_add_const_link(OBJECT(s->cpu[i]),
                                       SMCCC_PROVIDER_LINK, OBJECT(s));
    }
}

static void tb371fc_create_qfprom_gpu(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_QFPROM_GPU);

    object_property_add_child(OBJECT(s), "qfprom-gpu", OBJECT(dev));
    qdev_prop_set_bit(dev, "enabled", s->qfprom_gpu_enabled);
    if (s->qfprom_gpu_speed_bin_byte) {
        qdev_prop_set_string(dev, "speed-bin-byte", s->qfprom_gpu_speed_bin_byte);
    }
    if (s->qfprom_gpu_speed_bin_word) {
        qdev_prop_set_string(dev, "speed-bin-word", s->qfprom_gpu_speed_bin_word);
    }
    if (s->qfprom_gpu_isense_slope_word) {
        qdev_prop_set_string(dev, "isense-slope-word",
                             s->qfprom_gpu_isense_slope_word);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_QFPROM_GPU_SPEED_GUARD_BASE);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, QCOM_QFPROM_GPU_SLOPE_GUARD_BASE);
}

static void tb371fc_create_spmi_debug_fuse(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_SM8250_SPMI_DEBUG_FUSE);

    object_property_add_child(OBJECT(s), "spmi-debug-fuse", OBJECT(dev));
    qdev_prop_set_bit(dev, "enabled", s->spmi_debug_fuse_enabled);
    if (s->spmi_debug_fuse_word) {
        qdev_prop_set_string(dev, "fuse-word", s->spmi_debug_fuse_word);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_SPMI_DEBUG_FUSE_GUARD_BASE);
}

static const VMStateDescription vmstate_tb371fc_pmic_io_config = {
    .name = "tb371fc/pmic-io-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(pmic_io_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_create_spmi(TB371FCMachineState *s)
{
    static const hwaddr bases[QCOM_SPMI_PMIC_ARB_NUM_REGIONS] = {
        [QCOM_SPMI_PMIC_ARB_CORE]   = 0x0c440000,
        [QCOM_SPMI_PMIC_ARB_CHNLS]  = 0x0c600000,
        [QCOM_SPMI_PMIC_ARB_OBSRVR] = 0x0e600000,
        [QCOM_SPMI_PMIC_ARB_INTR]   = 0x0e700000,
        [QCOM_SPMI_PMIC_ARB_CNFG]   = 0x0c40a000,
    };
    DeviceState *dev;

    s->pmic_io_profile = (s->pmic_io_reference ? 1u : 0u) |
                         (s->pon_pshold_reference ? 2u : 0u) |
                         (s->volume_up_handoff_reference ? 4u : 0u) |
                         (s->adc5_reference ? 8u : 0u) |
                         (s->spmi_captured_slice_reference ? 16u : 0u);
    vmstate_register(NULL, 0, &vmstate_tb371fc_pmic_io_config, s);
    if (!strcmp(s->spmi_profile, "off")) {
        return;
    }

    /*
     * Only the apertures and PDC input are measured. APID assignment,
     * ownership and arbiter version require the explicit reference profile.
     * Preserve -global overrides when machine PMIC I/O flags remain false.
     */
    dev = qdev_new(TYPE_QCOM_SPMI_PMIC_ARB);
    object_property_add_child(OBJECT(s), "spmi", OBJECT(dev));
    qdev_prop_set_bit(dev, "reference-map", true);
    qdev_prop_set_bit(dev, "usb-reference", s->usb_reference);
    if (s->pmic_io_reference) {
        qdev_prop_set_bit(dev, "io-reference", true);
    }
    if (s->pon_pshold_reference) {
        qdev_prop_set_bit(dev, "pon-pshold-reference", true);
    }
    if (s->volume_up_handoff_reference) {
        qdev_prop_set_bit(dev, "volume-up-handoff-reference", true);
    }
    if (s->adc5_reference) {
        qdev_prop_set_bit(dev, "adc5-reference", true);
    }
    if (s->spmi_captured_slice_reference) {
        qdev_prop_set_bit(dev, "captured-slice-reference", true);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    for (unsigned i = 0; i < ARRAY_SIZE(bases); i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), i, bases[i]);
    }
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                       qdev_get_gpio_in_named(s->pdc, "irq-in", 1));
}

static void tb371fc_create_watchdog(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_KPSS_WATCHDOG);

    s->watchdog = dev;
    object_property_add_child(OBJECT(s), "watchdog", OBJECT(dev));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, TB371FC_WATCHDOG_BASE);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0, qdev_get_gpio_in(s->gic, 0));
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 1, qdev_get_gpio_in(s->gic, 1));
}

static void tb371fc_create_mpm2_sleep_counter(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_QCOM_MPM2_SLEEP_COUNTER);

    object_property_add_child(OBJECT(s), "mpm2-sleep-counter", OBJECT(dev));
    /*
     * Original DT declares 32768 Hz. This is a separate fixed reference
     * domain, not the existing 32000 Hz GCC sleep input. Only offset zero
     * is established by boot_stats.c; the rest of the DT's 4 KiB is absent.
     */
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, 0x0c221000);
}

static void tb371fc_create_tsens(TB371FCMachineState *s)
{
    static const struct {
        hwaddr srot, tm;
        unsigned upper_lower_spi, critical_spi;
    } controllers[] = {
        { 0x0c222000, 0x0c263000, 506, 508 },
        { 0x0c223000, 0x0c265000, 507, 509 },
    };

    for (unsigned i = 0; i < ARRAY_SIZE(controllers); i++) {
        DeviceState *dev = qdev_new(TYPE_QCOM_TSENS24XX);
        g_autofree char *name = g_strdup_printf("tsens%u", i);

        object_property_add_child(OBJECT(s), name, OBJECT(dev));
        qdev_prop_set_uint32(dev, "controller-id", i);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        /*
         * Actual DT lists a four-byte SROT resource, but the pinned driver
         * and observed abort establish a read at +4 after page-rounded
         * ioremap. Preserve this control word's original address and index.
         */
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, controllers[i].srot + 4);
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, controllers[i].tm);
        /* Upstream VERSION word: unavailable without explicit reference data. */
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 2, controllers[i].srot);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
            qdev_get_gpio_in(s->gic, controllers[i].upper_lower_spi));
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 1,
            qdev_get_gpio_in(s->gic, controllers[i].critical_spi));
    }
}

static void tb371fc_create_mmio_timer(TB371FCMachineState *s)
{
    DeviceState *dev = qdev_new(TYPE_ARM_ARCH_TIMER_MMIO);

    s->mmio_timer = dev;
    object_property_add_child(OBJECT(s), "mmio-timer", OBJECT(dev));
    qdev_prop_set_uint32(dev, "num-frames", 7);
    qdev_prop_set_uint64(dev, "frequency", TB371FC_TIMER_HZ);
    qdev_prop_set_bit(dev, "exact-frequency", s->counter_exact);
    qdev_prop_set_uint8(dev, "virtual-frame-mask", 1);
    qdev_prop_set_uint8(dev, "el0-frame-mask", 1);
    /* Direct-kernel boot assumes firmware granted NS access to frame 0. */
    qdev_prop_set_uint8(dev, "reset-ns-access", 1);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, TB371FC_MMIO_TIMER_BASE);
    for (unsigned i = 0; i < 7; i++) {
        hwaddr base = TB371FC_MMIO_TIMER_BASE + 0x1000 + i * 0x2000;
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1 + i * 2, base);
        sysbus_connect_irq(SYS_BUS_DEVICE(dev), i * 2,
                           qdev_get_gpio_in(s->gic, 8 + i));
    }
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 2, TB371FC_MMIO_TIMER_BASE + 0x2000);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 1, qdev_get_gpio_in(s->gic, 6));
}

static void tb371fc_pcie_perst(void *opaque, int n, int level)
{
    TB371FCMachineState *s = opaque;

    if (n == 0) {
        s->pcie_perst_latch = !!level;
    } else {
        s->pcie_perst_oe = !!level;
    }
    /* An undriven reference pad keeps PERST asserted; no pull-up is inferred.
     * Both cached inputs are derived again by TLMM reset/post_load outputs.
     */
    qemu_set_irq(qdev_get_gpio_in_named(s->pcie0, "perst-n", 0),
                 s->pcie_perst_latch && s->pcie_perst_oe);
}

static void tb371fc_realize_pcie_reference(TB371FCMachineState *s)
{
    static const struct {
        const char *input;
        const char *output;
        unsigned gcc_index;
    } clocks[QCOM_PCIE_CLOCKS] = {
        { "cfg-clk", "gcc_pcie_0_cfg_ahb_clk", 51 },
        { "aux-clk", "gcc_pcie_0_aux_clk", 49 },
        { "mstr-clk", "gcc_pcie_0_mstr_axi_clk", 52 },
        { "slv-clk", "gcc_pcie_0_slv_axi_clk", 54 },
        { "slv-q2a-clk", "gcc_pcie_0_slv_q2a_axi_clk", 55 },
        { "ref-clk", "gcc_pcie_wifi_clkref_en", 73 },
        { "refgen-clk", "gcc_pcie0_phy_refgen_clk", 46 },
        { "pipe-clk", "gcc_pcie_0_pipe_clk", 53 },
    };
    static const uint64_t bases[] = {
        QCOM_SM8250_PCIE_PARF_BASE, QCOM_SM8250_PCIE_PHY_BASE,
        QCOM_SM8250_PCIE_DBI_BASE, QCOM_SM8250_PCIE_ELBI_BASE,
        QCOM_SM8250_PCIE_IATU_BASE, QCOM_SM8250_PCIE_CONF_BASE,
    };
    DeviceState *gcc = DEVICE(&s->gcc);
    DeviceState *pcie = s->pcie0;

    if (!pcie) {
        return;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(clocks); i++) {
        qdev_connect_clock_in(pcie, clocks[i].input,
                               qdev_get_clock_out(gcc, clocks[i].output));
        qdev_connect_gpio_out_named(gcc, "branch-open", clocks[i].gcc_index,
                                    qdev_get_gpio_in_named(pcie, "gate", i));
        /* An attached consumer requests the bus when HWCG is selected. */
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                           clocks[i].gcc_index), 1);
    }
    qdev_connect_gpio_out_named(gcc, "power", 0,
                                qdev_get_gpio_in_named(pcie, "power", 0));
    qdev_connect_gpio_out_named(gcc, "reset", 4,
                                qdev_get_gpio_in_named(pcie, "core-reset", 0));
    qdev_connect_gpio_out_named(gcc, "reset", 7,
                                qdev_get_gpio_in_named(pcie, "phy-reset", 0));
    qdev_connect_gpio_out_named(s->tlmm, "gpio-out", 79,
                                qemu_allocate_irq(tb371fc_pcie_perst, s, 0));
    qdev_connect_gpio_out_named(s->tlmm, "gpio-oe", 79,
                                qemu_allocate_irq(tb371fc_pcie_perst, s, 1));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(pcie), &error_fatal);
    for (unsigned i = 0; i < ARRAY_SIZE(bases); i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(pcie), i, bases[i]);
    }
    if (s->qca6390) {
        sysbus_mmio_map(SYS_BUS_DEVICE(pcie), ARRAY_SIZE(bases),
                        QCOM_SM8250_PCIE_ECAM_BASE);
        sysbus_mmio_map(SYS_BUS_DEVICE(pcie), ARRAY_SIZE(bases) + 1,
                        QCOM_SM8250_PCIE_MEM_BASE);
    }
    sysbus_connect_irq(SYS_BUS_DEVICE(pcie), 0,
                        qdev_get_gpio_in(s->gic, 140));
    sysbus_connect_irq(SYS_BUS_DEVICE(pcie), 1,
                        qdev_get_gpio_in(s->gic, 141)); /* "msi" of pcie@1c00000 */
}

static void tb371fc_realize_pcie(TB371FCMachineState *s)
{
    DeviceState *gcc = DEVICE(&s->gcc);
    static const char *inputs[] = { "iface", "aux", "refgen", "pipe" };
    static const char *outputs[2][4] = {
        { "gcc_pcie_0_cfg_ahb_clk", "gcc_pcie_0_aux_clk",
          "gcc_pcie0_phy_refgen_clk", "gcc_pcie_0_pipe_clk" },
        { "gcc_pcie_1_cfg_ahb_clk", "gcc_pcie_1_aux_clk",
          "gcc_pcie1_phy_refgen_clk", "gcc_pcie_1_pipe_clk" },
    };
    static const hwaddr addresses[2][4] = {
        { 0x01c00000, 0x01c06000, 0x60000000, 0x60000f20 },
        { 0x01c08000, 0x01c0e000, 0x40000000, 0x40000f20 },
    };
    static const unsigned resets[2][2] = { { 4, 7 }, { 9, 12 } };
    static const unsigned requests[] = {
        4, 22, 46, 47, 49, 51, 52, 53, 54, 55,
        56, 58, 59, 60, 61, 62, 73, 74,
    };
    if (s->pcie_reference) {
        tb371fc_realize_pcie_reference(s);
        return;
    }
    if (!s->pcie_empty_reference) {
        return;
    }
    for (unsigned i = 0; i < 2; i++) {
        DeviceState *dev = s->pcie[i];
        for (unsigned j = 0; j < ARRAY_SIZE(inputs); j++) {
            qdev_connect_clock_in(dev, inputs[j],
                                  qdev_get_clock_out(gcc, outputs[i][j]));
        }
        qdev_connect_clock_in(dev, "ref", s->xo);
        for (unsigned j = 0; j < 2; j++) {
            qdev_connect_gpio_out_named(gcc, "reset", resets[i][j],
                qdev_get_gpio_in_named(dev, "reset", j));
        }
        qdev_connect_gpio_out_named(gcc, "power", i,
            qdev_get_gpio_in_named(dev, "power", 0));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
        for (unsigned j = 0; j < ARRAY_SIZE(inputs); j++) {
            sysbus_mmio_map(SYS_BUS_DEVICE(dev), j, addresses[i][j]);
        }
    }
    for (unsigned i = 0; i < ARRAY_SIZE(requests); i++) {
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", requests[i]), 1);
    }
}

static void tb371fc_realize_ufs(TB371FCMachineState *s)
{
    DeviceState *gcc = DEVICE(&s->gcc);
    static const struct {
        const char *input, *output;
    } clocks[] = {
        { "core-clk", "gcc_ufs_phy_axi_clk" },
        { "iface-clk", "gcc_ufs_phy_ahb_clk" },
        { "unipro-clk", "gcc_ufs_phy_unipro_core_clk" },
        { "phy-aux-clk", "gcc_ufs_phy_phy_aux_clk" },
        { "aggre-clk", "gcc_aggre_ufs_phy_axi_clk" },
        { "qref-clk", "gcc_ufs_1x_clkref_en" },
        { "tx-sync-clk", "gcc_ufs_phy_tx_symbol_0_clk" },
        { "rx0-sync-clk", "gcc_ufs_phy_rx_symbol_0_clk" },
        { "rx1-sync-clk", "gcc_ufs_phy_rx_symbol_1_clk" },
    };
    const unsigned requests[] = { 6, 148, 161, 162, 166, 168, 169, 170, 171 };
    unsigned i;

    qdev_prop_set_bit(s->ufs, "crypto-reference", s->ufs_crypto_reference);
    qdev_prop_set_bit(s->ufs, "embedded-ref-clock", s->ufs_embedded_ref_clock);
    qdev_prop_set_bit(s->ufs, "scm-raw-key-reference",
                      s->ufs_scm_raw_key_reference);
    qdev_prop_set_string(s->ufs, "serial", "QEMU-TB371FC-TEST");
    /* Mainline DT assigns e0/4e0; the native traffic-class split is unknown. */
    object_property_set_link(OBJECT(s->ufs), "dma-memory",
        OBJECT(arm_smmuv2_get_dma_mr(s->apps_smmu, 0xe0)), &error_fatal);
    for (i = 0; i < ARRAY_SIZE(clocks); i++) {
        qdev_connect_clock_in(s->ufs, clocks[i].input,
                              qdev_get_clock_out(gcc, clocks[i].output));
    }
    qdev_connect_clock_in(s->ufs, "ref-clk", s->xo);
    if (s->ufs_crypto_reference) {
        qdev_connect_clock_in(s->ufs, "ice-core-clk",
            qdev_get_clock_out(gcc, "gcc_ufs_phy_ice_core_clk"));
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", 164), 1);
    }
    qdev_connect_gpio_out_named(gcc, "reset", 33,
                                qdev_get_gpio_in_named(s->ufs, "reset", 0));
    qdev_connect_gpio_out_named(gcc, "retain-regs", 4,
        qdev_get_gpio_in_named(s->ufs, "retain-regs", 0));
    qdev_connect_gpio_out_named(gcc, "power", 4,
                                qdev_get_gpio_in_named(s->ufs, "power", 0));
    for (i = 0; i < ARRAY_SIZE(requests); i++) {
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", requests[i]), 1);
    }
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->ufs), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->ufs), 0, TB371FC_UFS_BASE);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->ufs), 1, TB371FC_UFS_PHY_BASE);
    if (s->ufs_crypto_reference) {
        sysbus_mmio_map(SYS_BUS_DEVICE(s->ufs), 2, TB371FC_UFS_ICE_BASE);
    } else {
        memory_region_init_io(&s->ufs_ice_probe, OBJECT(s), &tb371fc_ice_ops, s,
                              "tb371fc-ufs-ice-unsupported",
                              TB371FC_UFS_ICE_SIZE);
        memory_region_add_subregion(get_system_memory(), TB371FC_UFS_ICE_BASE,
                                   &s->ufs_ice_probe);
    }
    sysbus_connect_irq(SYS_BUS_DEVICE(s->ufs), 0,
                       qdev_get_gpio_in(s->gic, TB371FC_UFS_SPI));
}


static const VMStateDescription vmstate_tb371fc_spss_config = {
    .name = "tb371fc/spss-emulation-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(spss_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_create_spss_utils(TB371FCMachineState *s)
{
    DeviceState *dev;
    static const uint64_t bases[QCOM_SPSS_UTILS_REGISTERS] = {
        QCOM_SPSS_UTILS_MODE_BASE, QCOM_SPSS_UTILS_IAR_ENABLE_BASE,
        QCOM_SPSS_UTILS_IAR_STATE_BASE, QCOM_SPSS_UTILS_EMULATION_BASE,
    };

    s->spss_profile = s->spss_absent_reference;
    vmstate_register(NULL, 0, &vmstate_tb371fc_spss_config, s);
    if (!s->spss_absent_reference) {
        return;
    }
    dev = qdev_new(TYPE_QCOM_SM8250_SPSS_UTILS);
    object_property_add_child(OBJECT(s), "spss-utils", OBJECT(dev));
    qdev_prop_set_bit(dev, "enabled-reference", true);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    for (unsigned i = 0; i < ARRAY_SIZE(bases); i++) {
        sysbus_mmio_map(SYS_BUS_DEVICE(dev), i, bases[i]);
    }
}

static const VMStateDescription vmstate_tb371fc_usb_config = {
    .name = "tb371fc/usb-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(usb_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_prepare_usb(TB371FCMachineState *s)
{
    s->usb_profile = s->usb_reference;
    vmstate_register(NULL, 0, &vmstate_tb371fc_usb_config, s);
    if (!s->usb_reference) {
        return;
    }
    for (unsigned i = 0; i < 2; i++) {
        g_autofree char *name = g_strdup_printf("usb%u", i);
        s->usb[i] = qdev_new(TYPE_QCOM_SM8250_USB);
        object_property_add_child(OBJECT(s), name, OBJECT(s->usb[i]));
        qdev_prop_set_uint32(s->usb[i], "instance", i);
    }
}

static void tb371fc_realize_usb(TB371FCMachineState *s)
{
    static const uint64_t core_base[] = { 0x0a600000, 0x0a800000 };
    static const uint64_t hs_base[] = { 0x088e3000, 0x088e4000 };
    static const uint64_t ss_base[] = { 0x088e8000, 0x088eb000 };
    static const unsigned core_spi[] = { 133, 138 };
    static const unsigned power_spi[] = { 130, 135 };
    static const unsigned pdc_ss[] = { 17, 16 };
    static const unsigned pdc_dp[] = { 14, 12 };
    static const unsigned pdc_dm[] = { 15, 13 };
    static const unsigned reset_ss[] = { 38, 39 };
    static const unsigned reset_com[] = { 36, 41 };
    static const char *master[] = {
        "gcc_usb30_prim_master_clk", "gcc_usb30_sec_master_clk",
    };
    static const char *aux[] = {
        "gcc_usb3_prim_phy_aux_clk", "gcc_usb3_sec_phy_aux_clk",
    };
    static const unsigned requests[] = {
        7, 8, 14, 15, 173, 175, 178, 179, 181, 184,
        185, 187, 188, 190, 191, 193, 194,
    };
    DeviceState *gcc = DEVICE(&s->gcc);

    if (!s->usb_reference) {
        return;
    }
    for (unsigned i = 0; i < 2; i++) {
        DeviceState *usb = s->usb[i];
        object_property_set_link(OBJECT(usb), "dma-memory",
            OBJECT(arm_smmuv2_get_dma_mr(s->apps_smmu, i ? 0x20 : 0)),
            &error_fatal);
        /* The wrapper and secondary PHY share this gated XO reference. */
        qdev_connect_clock_in(usb, "ref-clk",
            qdev_get_clock_out(gcc, "gcc_usb3_sec_clkref_en"));
        qdev_connect_clock_in(usb, "core-clk", qdev_get_clock_out(gcc, master[i]));
        qdev_connect_clock_in(usb, "aux-clk", qdev_get_clock_out(gcc, aux[i]));
        qdev_connect_gpio_out_named(gcc, "power", 5 + i,
            qdev_get_gpio_in_named(usb, "power", 0));
        qdev_connect_gpio_out_named(gcc, "reset", 34 + i,
            qdev_get_gpio_in_named(usb, "reset", 0));
        qdev_connect_gpio_out_named(gcc, "reset", 27 + i,
            qdev_get_gpio_in_named(usb, "reset", 1));
        qdev_connect_gpio_out_named(gcc, "reset", reset_ss[i],
            qdev_get_gpio_in_named(usb, "reset", 2));
        qdev_connect_gpio_out_named(gcc, "reset", reset_com[i],
            qdev_get_gpio_in_named(usb, "reset", 3));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(usb), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(usb), QCOM_USB_CORE, core_base[i]);
        sysbus_mmio_map(SYS_BUS_DEVICE(usb), QCOM_USB_HS_PHY, hs_base[i]);
        sysbus_mmio_map(SYS_BUS_DEVICE(usb), QCOM_USB_SS_PHY, ss_base[i]);
        if (!i && !s->eud_reference) {
            /* Absent-EUD reference view; the real owner maps this when on. */
            sysbus_mmio_map(SYS_BUS_DEVICE(usb), QCOM_USB_EUD,
                            QCOM_EUD_MODE_BASE);
        }
        sysbus_connect_irq(SYS_BUS_DEVICE(usb), 0,
                            qdev_get_gpio_in(s->gic, core_spi[i]));
        sysbus_connect_irq(SYS_BUS_DEVICE(usb), 1,
                            qdev_get_gpio_in(s->gic, power_spi[i]));
        sysbus_connect_irq(SYS_BUS_DEVICE(usb), 2,
                            qdev_get_gpio_in_named(s->pdc, "irq-in", pdc_ss[i]));
        sysbus_connect_irq(SYS_BUS_DEVICE(usb), 3,
                            qdev_get_gpio_in_named(s->pdc, "irq-in", pdc_dp[i]));
        sysbus_connect_irq(SYS_BUS_DEVICE(usb), 4,
                            qdev_get_gpio_in_named(s->pdc, "irq-in", pdc_dm[i]));
    }
    for (unsigned i = 0; i < ARRAY_SIZE(requests); i++) {
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request", requests[i]), 1);
    }
    /* Primary Type-C port: external pin state comes from the same PMIC
     * endpoint used by the guest's SMB5 and PD drivers. No DT rewriting.
     */
    Object *spmi = object_resolve_path_component(OBJECT(s), "spmi");
    DeviceState *pmic = DEVICE(object_resolve_path_component(spmi, "usb"));
    for (unsigned i = 0; i < 2; i++) {
        qdev_connect_gpio_out_named(pmic, "usb-state", i,
            qdev_get_gpio_in_named(s->usb[0], "pins", i));
    }
}

static const VMStateDescription vmstate_tb371fc_sdcc2_config = {
    .name = "tb371fc/sdcc2-reference-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(sdcc2_profile, TB371FCMachineState),
        VMSTATE_END_OF_LIST()
    },
};

static void tb371fc_create_sdcc2(TB371FCMachineState *s)
{
    DeviceState *dev;
    DeviceState *gcc = DEVICE(&s->gcc);
    static const struct {
        const char *input, *output;
        unsigned index;
    } clocks[] = {
        { "iface-clk", "gcc_sdcc2_ahb_clk", TB371FC_GCC_SDCC2_AHB },
        { "core-clk", "gcc_sdcc2_apps_clk", TB371FC_GCC_SDCC2_APPS },
    };

    s->sdcc2_profile = s->sdcc2_reference;
    if (!s->sdcc2_reference) {
        if (s->sdcc2_drive) {
            error_report("sdcc2-drive requires sdcc2-reference=on");
            exit(1);
        }
        return;
    }
    vmstate_register(NULL, 0, &vmstate_tb371fc_sdcc2_config, s);
    dev = qdev_new(TYPE_QCOM_SM8250_SDHCI);
    object_property_add_child(OBJECT(s), "sdcc2", OBJECT(dev));
    for (unsigned i = 0; i < ARRAY_SIZE(clocks); i++) {
        qdev_connect_clock_in(dev, clocks[i].input,
                              qdev_get_clock_out(gcc, clocks[i].output));
        qdev_connect_gpio_out_named(gcc, "branch-open", clocks[i].index,
                                    qdev_get_gpio_in_named(dev, "gate", i));
        qemu_set_irq(qdev_get_gpio_in_named(gcc, "hw-request",
                                           clocks[i].index), 1);
    }
    qdev_connect_gpio_out_named(gcc, "reset", 29,
                                qdev_get_gpio_in_named(dev, "reset", 0));
    qdev_connect_gpio_out_named(dev, "card-present", 0,
                                qdev_get_gpio_in_named(s->tlmm, "gpio-in",
                                                       TB371FC_SDCC2_CD_GPIO));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, QCOM_SM8250_SDCC2_BASE);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, QCOM_SM8250_SDCC2_BASE +
                    QCOM_SM8250_SDCC2_STANDARD_SIZE);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0,
                       qdev_get_gpio_in(s->gic, TB371FC_SDCC2_HC_SPI));
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 1,
                       qdev_get_gpio_in(s->gic, TB371FC_SDCC2_PWR_SPI));

    if (s->sdcc2_drive) {
        DeviceState *card = qdev_new(TYPE_SD_CARD);

        /* The drive property resolves an existing backend, never a path. */
        object_property_set_str(OBJECT(card), "drive", s->sdcc2_drive,
                                &error_fatal);
        qdev_realize_and_unref(card, qdev_get_child_bus(dev, "sd-bus"),
                               &error_fatal);
    }
}

static void tb371fc_secure_reset(void *opaque)
{
    TB371FCMachineState *s = opaque;

    for (unsigned i = 0; i < TB371FC_CPUS; i++) {
        cpu_reset(CPU(s->cpu[i]));
    }
    /*
     * Architectural reset selects EL3. Only CPU0 starts powered on, unless
     * the firmware asked for all of them: the board has no model of the
     * controller with which secure firmware powers up a processor.
     */
    s->cpu[0]->env.xregs[0] = s->secure.x0;
    s->cpu[0]->env.xregs[1] = s->secure.x1;
    for (unsigned i = 0; i < (s->secure.release_all ? TB371FC_CPUS : 1); i++) {
        cpu_set_pc(CPU(s->cpu[i]), s->secure.entry);
    }
}

static void tb371fc_create_firmware_framebuffer(TB371FCMachineState *s)
{
    if (!s->firmware_framebuffer) {
        return;
    }
#ifdef CONFIG_PIXMAN
    DeviceState *dev = qdev_new(TYPE_TB371FC_FIRMWARE_FB);

    dev->id = g_strdup("firmware-framebuffer");
    object_property_add_child(OBJECT(s), "firmware-framebuffer-display",
                              OBJECT(dev));
    object_property_set_link(OBJECT(dev), "ram", OBJECT(MACHINE(s)->ram),
                             &error_fatal);
    qdev_prop_set_uint64(dev, "ram-base", TB371FC_RAM_BASE);
    qdev_prop_set_uint64(dev, "framebuffer-base", s->firmware_framebuffer_base);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
#else
    error_report("firmware-framebuffer needs a build with --enable-pixman");
    exit(EXIT_FAILURE);
#endif
}

static bool tb371fc_get_firmware_framebuffer(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->firmware_framebuffer;
}

static void tb371fc_set_firmware_framebuffer(Object *obj, bool value,
                                             Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "firmware-framebuffer is fixed after machine creation");
        return;
    }
    s->firmware_framebuffer = value;
}

static void tb371fc_get_firmware_framebuffer_base(Object *obj, Visitor *v,
                                                 const char *name, void *opaque,
                                                 Error **errp)
{
    uint64_t base = TB371FC_MACHINE(obj)->firmware_framebuffer_base;

    visit_type_uint64(v, name, &base, errp);
}

static void tb371fc_set_firmware_framebuffer_base(Object *obj, Visitor *v,
                                                 const char *name, void *opaque,
                                                 Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint64_t base;

    if (s->cpu[0]) {
        error_setg(errp, "firmware-framebuffer-base is fixed after machine creation");
        return;
    }
    if (visit_type_uint64(v, name, &base, errp)) {
        s->firmware_framebuffer_base = base;
    }
}

/*
 * With paravirt-pcie=on, the room a paravirtual device may map memory into
 * once the guest runs. This was introduced for the now-retired reims host
 * forwarding path. The properties remain for the PCIe model fixture; they
 * do not enable host devices or represent SM8250 GPU memory. It runs from
 * 4 GiB, the end of the lane's 1 GiB BAR window (RAM is held below it), to
 * the end of the CPUs' physical addresses (PARange), in whole GiB. The
 * machine places nothing there. Without the lane both read 0.
 */
static void tb371fc_pool_room(TB371FCMachineState *s)
{
    hwaddr base = TB371FC_PV_PCIE_MMIO_BIG_BASE + TB371FC_PV_PCIE_MMIO_BIG_SIZE;
    uint64_t end = 1ULL << arm_pamax(ARM_CPU(first_cpu));

    s->pool_room_base = base;
    s->pool_room_size = end > base ? QEMU_ALIGN_DOWN(end - base, GiB) : 0;
}

static void tb371fc_init(MachineState *ms)
{
    TB371FCMachineState *s = TB371FC_MACHINE(ms);
    MemoryRegion *sysmem = get_system_memory();
    DeviceState *gx;
    DeviceState *mdss;
    DeviceState *dispcc;
    SysBusDevice *uart;
    uint64_t load_base;

    if (s->gmu_rpmh_config_reference && strcmp(s->rpmh_profile, "off")) {
        error_report("tb371fc: gmu-rpmh-config-reference requires "
                     "rpmh-profile=off; the RPMh GPU TCS and configuration "
                     "reference share the RSCC window");
        exit(EXIT_FAILURE);
    }
    if (s->bwmon_reference && s->bwmon_control_plane) {
        error_report("bwmon-reference and bwmon-control-plane are mutually exclusive");
        exit(EXIT_FAILURE);
    }
    if (s->bwmon_reference && !qtest_enabled()) {
        error_report("bwmon-reference requires QTest; CPU/LLCC traffic "
                     "accounting is not implemented");
        exit(EXIT_FAILURE);
    }
    if (!tcg_enabled() && !qtest_enabled()) {
        error_report("tb371fc supports TCG execution or qtest device testing");
        exit(1);
    }
    if (ms->smp.cpus != TB371FC_CPUS || ms->smp.max_cpus != TB371FC_CPUS) {
        error_report("tb371fc requires its fixed eight-CPU profile (-smp 8)");
        exit(1);
    }
    if (strcmp(ms->cpu_type, ARM_CPU_TYPE_NAME("kryo585-silver"))) {
        error_report("tb371fc uses fixed Kryo 585 Silver/A77 CPU groups; "
                     "omit -cpu");
        exit(1);
    }
    if (ms->ram_size < 128 * MiB || ms->ram_size > TB371FC_RAM_MAX) {
        error_report("tb371fc RAM must be between 128 MiB and 8 GiB");
        exit(1);
    }
    if (s->paravirt_pcie &&
        TB371FC_RAM_BASE + ms->ram_size > TB371FC_PV_PCIE_MMIO_BIG_BASE) {
        error_report("tb371fc: paravirt-pcie needs RAM of at most 1 GiB: its "
                     "1 GiB BAR window starts at 0xc0000000");
        exit(1);
    }
    if (ms->firmware && !s->secure.enabled) {
        error_report("tb371fc does not emulate PBL/XBL/ABL firmware boot; "
                     "use -kernel with a Linux Image or ELF payload");
        exit(1);
    }

    if (s->ufs_embedded_ref_clock && !s->enable_ufs) {
        error_report("ufs-embedded-ref-clock requires ufs-enabled");
        exit(EXIT_FAILURE);
    }
    if ((s->ufs_crypto_reference && !s->enable_ufs) ||
        (s->ufs_scm_raw_key_reference && !s->ufs_crypto_reference)) {
        error_report("UFS crypto reference requires ufs-enabled; "
                     "SCM raw-key reference additionally requires "
                     "ufs-crypto-reference");
        exit(EXIT_FAILURE);
    }
    if (s->ufs_boot_handoff_reference && s->ufs_smmu_handoff) {
        error_report("select only one UFS SMMU handoff profile");
        exit(EXIT_FAILURE);
    }
    if (s->ufs_boot_handoff_reference && !s->enable_ufs) {
        error_report("ufs-boot-handoff-reference requires ufs-enabled");
        exit(EXIT_FAILURE);
    }
    if (s->spmi_captured_slice_reference &&
        strcmp(s->spmi_profile, "reference")) {
        error_report("spmi-captured-slice-reference requires "
                     "spmi-profile=reference");
        exit(EXIT_FAILURE);
    }
    if (s->spmi_captured_slice_reference &&
        (!s->pmic_io_reference || !s->adc5_reference)) {
        error_report("spmi-captured-slice-reference requires "
                     "pmic-io-reference=on and adc5-reference=on");
        exit(EXIT_FAILURE);
    }
    if (s->usb_reference && strcmp(s->spmi_profile, "reference")) {
        error_report("usb-reference requires spmi-profile=reference");
        exit(1);
    }
    if (s->pmic_io_reference && strcmp(s->spmi_profile, "reference")) {
        error_report("pmic-io-reference requires spmi-profile=reference");
        exit(EXIT_FAILURE);
    }
    if (s->adc5_reference && strcmp(s->spmi_profile, "reference")) {
        error_report("adc5-reference requires spmi-profile=reference");
        exit(EXIT_FAILURE);
    }
    if ((s->pon_pshold_reference || s->volume_up_handoff_reference) &&
        !s->pmic_io_reference) {
        error_report("pon-pshold-reference and volume-up-handoff-reference "
                     "require pmic-io-reference=on");
        exit(EXIT_FAILURE);
    }
    if (s->firmware_framebuffer_base != 0x9c000000ULL &&
        !s->firmware_framebuffer) {
        error_report("tb371fc: firmware-framebuffer-base requires firmware-framebuffer=on");
        exit(EXIT_FAILURE);
    }
    if (s->secure.enabled && s->psci_cpuidle_reference) {
        error_report("secure-el3 excludes the QEMU PSCI cpuidle reference");
        exit(1);
    }
    if (s->boot_el == 1 && (s->secure.enabled || !ms->kernel_filename)) {
        error_report("boot-el=1 needs -kernel and secure-el3=off");
        exit(1);
    }
    if (s->secure.enabled && s->scm_mem_assign_reference) {
        error_report("secure-el3 excludes the SCM memory assignment "
                     "reference: native EL3 firmware owns SCM");
        exit(EXIT_FAILURE);
    }
    if (!tb371fc_secure_prepare(&s->secure, OBJECT(s), sysmem, ms,
                                &error_fatal)) {
        return;
    }
    memory_region_add_subregion(sysmem, TB371FC_RAM_BASE, ms->ram);
    tb371fc_create_firmware_framebuffer(s);
    tb371fc_create_dsu_pmu(s);
    tb371fc_create_cpus(s, sysmem);
    tb371fc_create_gic(s);
    if (s->paravirt_pcie) {
        tb371fc_paravirt_pcie_create(s->gic);
        tb371fc_pool_room(s);
    }
    /* Original DT /soc/dsu_pmu@0: all eight CPUs, level-high SPI 50. */
    sysbus_connect_irq(SYS_BUS_DEVICE(s->dsu_pmu), 0,
                       qdev_get_gpio_in(s->gic, 50));
    tb371fc_create_pdc(s);
    tb371fc_create_aoss_stats(s);
    tb371fc_create_spmi(s);
    tb371fc_create_spmi_debug_fuse(s);
    tb371fc_create_qfprom_gpu(s);
    tb371fc_create_mmio_timer(s);
    tb371fc_create_mpm2_sleep_counter(s);
    tb371fc_create_tsens(s);
    tb371fc_create_watchdog(s);
    tb371fc_create_boot_resources(s);
    tb371fc_create_spss_utils(s);
    tb371fc_create_coresight_tmc(s);
    tb371fc_create_coresight_replicators(s);
    tb371fc_create_coresight_funnels(s);
    tb371fc_create_coresight_stm(s);
    tb371fc_create_coresight_tpdas(s);
    tb371fc_create_coresight_tpdms(s);
    tb371fc_create_coresight_etms(s);
    tb371fc_create_smmus(s);
    tb371fc_create_qce_sha256(s);
    tb371fc_create_adreno(s);
    tb371fc_create_tbu(s);
    tb371fc_prepare_usb(s);
    tb371fc_prepare_pcie(s);
    if (s->enable_ufs) {
        s->ufs = qdev_new(TYPE_QCOM_SM8250_UFS);
        object_property_add_child(OBJECT(s), "ufs", OBJECT(s->ufs));
        s->ufs->id = g_strdup("ufs0");
    }
    /* Apply the HS qdev global before conditional GCC parents are connected. */
    object_initialize_child(OBJECT(s), "uart-hs", &s->uart_hs,
                            TYPE_QCOM_SM8250_GENI_HS);
    tb371fc_prepare_geni_i2c(s);
    tb371fc_prepare_geni_spi(s);
    tb371fc_create_gcc(s);
    tb371fc_create_eud(s);
    tb371fc_create_scm_mem_assign(s);
    tb371fc_create_prng(s);
    tb371fc_create_cpufreq(s);
    tb371fc_create_devfreq(s);
    tb371fc_create_sbm(s);
    tb371fc_create_gpucc(s);
    tb371fc_create_npucc(s);
    tb371fc_create_camcc(s);
    tb371fc_create_videocc(s);
    tb371fc_create_npu_gdsc(s);
    tb371fc_create_npu_smp2p(s);
    /*
     * Publish each sparse device once. Its instance init also adds many
     * subregions to private containers before mapping them on the bus.
     * Keep the device boundaries so later consumers see the full map.
     */
    memory_region_transaction_begin();
    tb371fc_create_noc_qos(s);
    memory_region_transaction_commit();
    tb371fc_create_gpu_cx_gdsc(s);
    gx = tb371fc_create_gpu_gx_gdsc(s);
    mdss = tb371fc_create_mdss_and_video_gdsc(s,
                                            tb371fc_create_camera_gdsc(s));
    /*
     * Register provider VMState before its consumers. MDSS pre_load retracts
     * stale GPIO outputs; it must finish before incoming DSI/DP qualification
     * is restored. DISPCC then restores its saved physical input periods.
     */
    memory_region_transaction_begin();
    tb371fc_create_dsi_pll(s);
    memory_region_transaction_commit();
    memory_region_transaction_begin();
    tb371fc_create_dp_pll(s, mdss);
    memory_region_transaction_commit();
    dispcc = tb371fc_create_dispcc(s);
    tb371fc_create_mdss_ubwc(s, mdss, dispcc);
    tb371fc_create_mdss_rsc(s, mdss, dispcc);
    tb371fc_create_dsi_hosts(s, mdss, dispcc);
    tb371fc_create_dp_host(s, mdss, dispcc);
#ifdef CONFIG_PIXMAN
    tb371fc_create_dpu_linear(s, mdss, dispcc);
#else
    if (s->dpu_dsc_reference) {
        error_report("dpu-dsc-reference requires CONFIG_PIXMAN");
        exit(EXIT_FAILURE);
    }
#endif
    tb371fc_connect_display_power(s, mdss);
    memory_region_transaction_begin();
    tb371fc_create_llcc(s);
    memory_region_transaction_commit();
    tb371fc_create_bwmon(s);
    tb371fc_realize_usb(s);
    tb371fc_realize_pcie(s);
    tb371fc_create_sdcc2(s);
    tb371fc_realize_geni_spi(s);
    if (s->ufs) {
        tb371fc_realize_ufs(s);
        /* Native pinctrl states: output-low asserts the dedicated pad. */
        qdev_connect_gpio_out_named(s->tlmm, "ufs-reset", 0,
            qemu_irq_invert(qdev_get_gpio_in_named(s->ufs, "device-reset", 0)));
    }
    tb371fc_connect_smccc(s);

    object_initialize_child(OBJECT(s), "uart", &s->uart, TYPE_QCOM_GENI_UART);
    qdev_prop_set_chr(DEVICE(&s->uart), "chardev", serial_hd(0));
    qdev_connect_clock_in(DEVICE(&s->uart), "se-clk",
                          qdev_get_clock_out(DEVICE(&s->gcc),
                                              "gcc_qupv3_wrap1_s4_clk"));
    qdev_connect_clock_in(DEVICE(&s->uart), "m-ahb",
                          qdev_get_clock_out(DEVICE(&s->gcc),
                                              "gcc_qupv3_wrap_1_m_ahb_clk"));
    qdev_connect_clock_in(DEVICE(&s->uart), "s-ahb",
                          qdev_get_clock_out(DEVICE(&s->gcc),
                                              "gcc_qupv3_wrap_1_s_ahb_clk"));
    qdev_connect_gpio_out_named(DEVICE(&s->gcc), "reset",
                                TB371FC_GCC_QUP_RESET,
                                tb371fc_geni_reset_sink(s, 1,
                                                       DEVICE(&s->uart)));
    uart = SYS_BUS_DEVICE(&s->uart);
    sysbus_realize(uart, &error_fatal);
    sysbus_mmio_map(uart, 0, TB371FC_UART_BASE);
    sysbus_connect_irq(uart, 0, qdev_get_gpio_in(s->gic, TB371FC_UART_SPI));

    memory_region_init_io(&s->qup_version, OBJECT(s), &tb371fc_qup_ops, s,
                          "tb371fc.synthetic-qup-version", TB371FC_QUP_SIZE);
    memory_region_add_subregion(sysmem, TB371FC_QUP_BASE, &s->qup_version);
    if (s->geni_i2c_enabled && !s->geni_spi_reference) {
        memory_region_init_io(&s->qup_i2c_version, OBJECT(s),
                              &tb371fc_qup_i2c_version_ops, s,
                              "tb371fc.synthetic-qup-i2c-version", 4);
        memory_region_add_subregion(sysmem, TB371FC_QUP_I2C_VERSION,
                                    &s->qup_i2c_version);
    }


    qdev_prop_set_chr(DEVICE(&s->uart_hs), "chardev", serial_hd(1));
    qdev_connect_clock_in(DEVICE(&s->uart_hs), "se-clk",
                          qdev_get_clock_out(DEVICE(&s->gcc),
                                              "gcc_qupv3_wrap0_s6_clk"));
    qdev_connect_clock_in(DEVICE(&s->uart_hs), "m-ahb",
                          qdev_get_clock_out(DEVICE(&s->gcc),
                                              "gcc_qupv3_wrap_0_m_ahb_clk"));
    qdev_connect_clock_in(DEVICE(&s->uart_hs), "s-ahb",
                          qdev_get_clock_out(DEVICE(&s->gcc),
                                              "gcc_qupv3_wrap_0_s_ahb_clk"));
    qdev_connect_gpio_out_named(DEVICE(&s->gcc), "reset", 24,
                                tb371fc_geni_reset_sink(s, 0,
                                                       DEVICE(&s->uart_hs)));
    uart = SYS_BUS_DEVICE(&s->uart_hs);
    sysbus_realize(uart, &error_fatal);
    sysbus_mmio_map(uart, 0, qcom_geni_hs_se_base());
    sysbus_mmio_map(uart, 1, qcom_geni_hs_wrapper_version_address());
    sysbus_connect_irq(uart, 0, qdev_get_gpio_in(s->gic, 607));
    tb371fc_realize_geni_i2c(s);
    if (s->wcd938x_reference) {
        tb371fc_create_wcd938x_reference(s);
    }
    tb371fc_register_wcd938x_config(s);
    vmstate_register(NULL, 0, &vmstate_tb371fc_tpm_config, s);
    if (s->tpm_profile) {
#ifdef CONFIG_TB371FC_LIBTPMS
        tb371fc_tpm_create(OBJECT(s), s->gic);
#else
        error_report("tb371fc: tpm-reference requires a build with TPM and libtpms");
        exit(EXIT_FAILURE);
#endif
    }

    if (s->secure.enabled) {
        if (!tb371fc_secure_load(&s->secure, OBJECT(s), sysmem, ms->firmware,
                                 &error_fatal)) {
            return;
        }
        tb371fc_create_fdt(s);
        qemu_register_reset(tb371fc_secure_reset, s);
        return;
    }

    s->bootinfo.ram_size = ms->ram_size;
    s->bootinfo.board_id = -1;
    /* Native /proc/iomem places Image text at a0080000, offset 80000. */
    load_base = s->kernel_load_base ? s->kernel_load_base :
                (ms->ram_size >= GiB ? UINT64_C(0xa0000000) : TB371FC_RAM_BASE);
    if ((load_base & ((2 * MiB) - 1)) || load_base < TB371FC_RAM_BASE ||
        load_base >= TB371FC_RAM_BASE + ms->ram_size ||
        (load_base >= TB371FC_RAM_HOLE_BASE &&
         load_base < TB371FC_RAM_HOLE_END)) {
        error_report("tb371fc: kernel-load-base must be a 2 MiB-aligned "
                     "address within usable board RAM");
        exit(1);
    }
    s->bootinfo.loader_start = load_base;
    s->bootinfo.ram_size = ms->ram_size - (load_base - TB371FC_RAM_BASE);
    s->bootinfo.psci_conduit = QEMU_PSCI_CONDUIT_SMC;
    s->bootinfo.preserve_psci_node = true;
    s->bootinfo.get_dtb = tb371fc_get_dtb;
    s->bootinfo.modify_dtb_memory = tb371fc_fixup_memory;
    tb371fc_create_fdt(s);
    arm_load_kernel(s->cpu[0], ms, &s->bootinfo);
    /* The embedded M3 must not inherit the A-profile boot/reset hooks. */
    tb371fc_create_gmu(s, gx);
}

static bool tb371fc_get_ufs(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->enable_ufs;
}

static void tb371fc_set_ufs(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "ufs-enabled is fixed after machine creation");
        return;
    }
    s->enable_ufs = value;
}

static bool tb371fc_get_ufs_boot_handoff_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ufs_boot_handoff_reference;
}

static void tb371fc_set_ufs_boot_handoff_reference(Object *obj, bool value,
                                                 Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "ufs-boot-handoff-reference is fixed after "
                   "machine creation");
        return;
    }
    s->ufs_boot_handoff_reference = value;
}


static bool tb371fc_get_ufs_crypto_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ufs_crypto_reference;
}

static void tb371fc_set_ufs_crypto_reference(Object *obj, bool value,
                                            Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "ufs-crypto-reference is fixed after machine creation");
        return;
    }
    s->ufs_crypto_reference = value;
}

static bool tb371fc_get_ufs_scm_raw_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ufs_scm_raw_key_reference;
}

static void tb371fc_set_ufs_scm_raw_reference(Object *obj, bool value,
                                             Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp,
                   "ufs-scm-raw-key-reference is fixed after machine creation");
        return;
    }
    s->ufs_scm_raw_key_reference = value;
}

static bool tb371fc_get_gcc_boot(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->gcc_boot_configured;
}

static void tb371fc_set_gcc_boot(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "gcc-boot-configured is fixed after machine creation");
        return;
    }
    s->gcc_boot_configured = value;
}

static bool tb371fc_get_ufs_smmu_handoff(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ufs_smmu_handoff;
}

static void tb371fc_set_ufs_smmu_handoff(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "ufs-smmu-handoff is fixed after machine creation");
        return;
    }
    s->ufs_smmu_handoff = value;
}

static bool tb371fc_get_ufs_qref_handoff(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ufs_qref_handoff;
}

static void tb371fc_set_ufs_qref_handoff(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "ufs-qref-handoff is fixed after machine creation");
        return;
    }
    s->ufs_qref_handoff = value;
}

static bool tb371fc_get_ufs_embedded_ref_clock(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ufs_embedded_ref_clock;
}

static void tb371fc_set_ufs_embedded_ref_clock(Object *obj, bool value,
                                             Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp,
                   "ufs-embedded-ref-clock is fixed after machine creation");
        return;
    }
    s->ufs_embedded_ref_clock = value;
}

static void tb371fc_get_fabric_hz(Object *obj, Visitor *v, const char *name,
                                 void *opaque, Error **errp)
{
    uint64_t hz = TB371FC_MACHINE(obj)->bootstrap_fabric_hz;
    visit_type_uint64(v, name, &hz, errp);
}

static void tb371fc_set_fabric_hz(Object *obj, Visitor *v, const char *name,
                                 void *opaque, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint64_t hz;

    if (!visit_type_uint64(v, name, &hz, errp)) {
        return;
    }
    if (s->fabric || hz > 1000000000) {
        error_setg(errp, "bootstrap-fabric-hz requires 0..1000000000 "
                   "before machine creation");
        return;
    }
    s->bootstrap_fabric_hz = hz;
}


static bool tb371fc_get_counter_exact(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->counter_exact;
}

static void tb371fc_set_counter_exact(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "counter-exact is fixed after machine creation");
        return;
    }
    s->counter_exact = value;
}

static void tb371fc_get_hyp_timer_ppi(Object *obj, Visitor *v,
                                      const char *name, void *opaque,
                                      Error **errp)
{
    uint64_t ppi = TB371FC_MACHINE(obj)->hyp_timer_ppi;

    visit_type_uint64(v, name, &ppi, errp);
}

static void tb371fc_set_hyp_timer_ppi(Object *obj, Visitor *v,
                                      const char *name, void *opaque,
                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint64_t ppi;

    if (s->xo) {
        error_setg(errp, "hyp-timer-ppi is fixed after machine creation");
        return;
    }
    if (!visit_type_uint64(v, name, &ppi, errp)) {
        return;
    }
    if (ppi != 10 && ppi != TB371FC_PPI_HYP_TIMER) {
        error_setg(errp, "hyp-timer-ppi must be 10 or 12");
        return;
    }
    s->hyp_timer_ppi = ppi;
}

static void tb371fc_get_boot_el(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    uint32_t el = TB371FC_MACHINE(obj)->boot_el;

    visit_type_uint32(v, name, &el, errp);
}

static void tb371fc_set_boot_el(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint32_t el;

    if (s->xo) {
        error_setg(errp, "boot-el is fixed after machine creation");
        return;
    }
    if (!visit_type_uint32(v, name, &el, errp)) {
        return;
    }
    if (el != 1 && el != 2) {
        error_setg(errp, "boot-el must be 1 or 2");
        return;
    }
    s->boot_el = el;
}

static bool tb371fc_get_stm_legacy_devarch_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->stm_legacy_devarch_reference;
}

static void tb371fc_set_stm_legacy_devarch_reference(Object *obj, bool value,
                                                    Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "stm-legacy-devarch-reference is fixed after "
                   "machine creation");
        return;
    }
    s->stm_legacy_devarch_reference = value;
}

static void tb371fc_get_kernel_load_base(Object *obj, Visitor *v,
                                         const char *name, void *opaque,
                                         Error **errp)
{
    uint64_t base = TB371FC_MACHINE(obj)->kernel_load_base;
    visit_type_uint64(v, name, &base, errp);
}

static void tb371fc_set_kernel_load_base(Object *obj, Visitor *v,
                                         const char *name, void *opaque,
                                         Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint64_t base;

    if (s->xo) {
        error_setg(errp, "kernel-load-base is fixed after machine creation");
        return;
    }
    if (visit_type_uint64(v, name, &base, errp)) {
        s->kernel_load_base = base;
    }
}


static char *tb371fc_get_tbu_profile(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->tbu_profile);
}

static void tb371fc_set_tbu_profile(Object *obj, const char *value,
                                    Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "tbu-profile is fixed after machine creation");
        return;
    }
    if (!value || (strcmp(value, "off") && strcmp(value, "reference-ecats"))) {
        error_setg(errp, "tbu-profile must be off or reference-ecats");
        return;
    }
    g_free(s->tbu_profile);
    s->tbu_profile = g_strdup(value);
}

static char *tb371fc_get_aop_profile(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->aop_profile);
}

static void tb371fc_set_aop_profile(Object *obj, const char *value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "aop-profile is fixed after machine creation");
        return;
    }
    if (!value || (strcmp(value, "none") &&
                   strcmp(value, "reference-qdss-vote"))) {
        error_setg(errp, "aop-profile must be none or reference-qdss-vote");
        return;
    }
    g_free(s->aop_profile);
    s->aop_profile = g_strdup(value);
}

static char *tb371fc_get_smem_profile(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->smem_profile);
}

static void tb371fc_set_smem_profile(Object *obj, const char *value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "smem-profile is fixed after machine creation");
        return;
    }
    if (!value || (strcmp(value, "off") && strcmp(value, "reference-empty"))) {
        error_setg(errp, "smem-profile must be off or reference-empty");
        return;
    }
    g_free(s->smem_profile);
    s->smem_profile = g_strdup(value);
}


static bool tb371fc_get_ras_zero_records_compat(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ras_zero_records_compat;
}

static void tb371fc_set_ras_zero_records_compat(Object *obj, bool value,
                                               Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "ras-zero-records-compat is fixed after CPU creation");
        return;
    }
    s->ras_zero_records_compat = value;
}

static bool tb371fc_get_prng_virtual(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->prng_virtual;
}

static void tb371fc_set_prng_virtual(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (value) {
        error_setg(errp, "prng-virtual host-entropy substitution is disabled; "
                   "the physical PRNG behavior is not implemented");
        return;
    }
    if (s->cpu[0]) {
        error_setg(errp, "prng-virtual is fixed after machine creation");
        return;
    }
    s->prng_virtual = value;
}

static bool tb371fc_get_dsu_pmu_cycle_only(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->dsu_pmu_cycle_only;
}

static void tb371fc_set_dsu_pmu_cycle_only(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "dsu-pmu-cycle-only is fixed after CPU creation");
        return;
    }
    s->dsu_pmu_cycle_only = value;
}

static bool tb371fc_get_dsu_pmu_events(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->dsu_pmu_events;
}

static void tb371fc_set_dsu_pmu_events(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->dsu_pmu) {
        error_setg(errp, "dsu-pmu-events is fixed after machine creation");
        return;
    }
    s->dsu_pmu_events = value;
}

static void tb371fc_get_dsu_pmu_frequency(Object *obj, Visitor *v,
                                        const char *name, void *opaque,
                                        Error **errp)
{
    uint64_t hz = TB371FC_MACHINE(obj)->dsu_pmu_frequency_hz;

    visit_type_uint64(v, name, &hz, errp);
}

static void tb371fc_set_dsu_pmu_frequency(Object *obj, Visitor *v,
                                        const char *name, void *opaque,
                                        Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint64_t hz;

    if (!visit_type_uint64(v, name, &hz, errp)) {
        return;
    }
    if (s->dsu_pmu || hz == 0 || hz > UINT64_C(1000000000)) {
        error_setg(errp, "dsu-pmu-frequency-hz requires 1..1000000000 "
                   "before machine creation");
        return;
    }
    s->dsu_pmu_frequency_hz = hz;
    s->dsu_pmu_frequency_set = true;
}

static bool tb371fc_get_sdcc2_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->sdcc2_reference;
}

static void tb371fc_set_sdcc2_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "sdcc2-reference is fixed after creation");
        return;
    }
    s->sdcc2_reference = value;
}

static char *tb371fc_get_sdcc2_drive(Object *obj, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    return g_strdup(s->sdcc2_drive ? s->sdcc2_drive : "");
}

static void tb371fc_set_sdcc2_drive(Object *obj, const char *value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "sdcc2-drive is fixed after creation");
        return;
    }
    g_free(s->sdcc2_drive);
    s->sdcc2_drive = *value ? g_strdup(value) : NULL;
}

static bool tb371fc_get_pcie_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->pcie_reference;
}

static void tb371fc_set_pcie_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "pcie-reference is fixed after creation");
        return;
    }
    s->pcie_reference = value;
}

static bool tb371fc_get_qca6390(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->qca6390;
}

static void tb371fc_set_qca6390(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "qca6390 is fixed after creation");
        return;
    }
    s->qca6390 = value;
}

static bool tb371fc_get_pcie_empty_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->pcie_empty_reference;
}

static void tb371fc_set_pcie_empty_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "pcie-empty-reference is fixed after machine creation");
        return;
    }
    s->pcie_empty_reference = value;
}

static bool tb371fc_get_mm8013_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->mm8013_reference;
}

static void tb371fc_set_mm8013_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "mm8013-reference is fixed after machine creation");
        return;
    }
    s->mm8013_reference = value;
}

static bool tb371fc_get_ps5169_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ps5169_reference;
}

static void tb371fc_set_ps5169_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "ps5169-reference is fixed after machine creation");
        return;
    }
    s->ps5169_reference = value;
}

static bool tb371fc_get_ps5169_stock_seq(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->ps5169_stock_seq;
}

static void tb371fc_set_ps5169_stock_seq(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "ps5169-stock-seq is fixed after machine creation");
        return;
    }
    s->ps5169_stock_seq = value;
}

static bool tb371fc_get_dio4480_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->dio4480_reference;
}

static void tb371fc_set_dio4480_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "dio4480-reference is fixed after machine creation");
        return;
    }
    s->dio4480_reference = value;
}

static bool tb371fc_get_ktz8866_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->ktz8866_reference;
}

static void tb371fc_set_ktz8866_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "ktz8866-reference is fixed after machine creation");
        return;
    }
    s->ktz8866_reference = value;
}

static bool tb371fc_get_tfa9894_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->tfa9894_reference;
}

static void tb371fc_set_tfa9894_reference(Object *obj, bool value,
                                          Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "tfa9894-reference is fixed after machine creation");
        return;
    }
    s->tfa9894_reference = value;
}

static bool tb371fc_get_tpm_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->tpm_profile;
}

static void tb371fc_set_tpm_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "tpm-reference is fixed after machine creation");
        return;
    }
    s->tpm_profile = value;
}

static bool tb371fc_get_wcd938x_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->wcd938x_reference;
}

static void tb371fc_set_wcd938x_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "wcd938x-reference is fixed after machine creation");
        return;
    }
    s->wcd938x_reference = value;
}

static bool tb371fc_get_kbd_hid_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->kbd_hid_reference;
}

static void tb371fc_set_kbd_hid_reference(Object *obj, bool value,
                                          Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "kbd-hid-reference is fixed after machine creation");
        return;
    }
    s->kbd_hid_reference = value;
}

static bool tb371fc_get_nb7vpq904m_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->nb7vpq904m_reference;
}

static void tb371fc_set_nb7vpq904m_reference(Object *obj, bool value,
                                             Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "nb7vpq904m-reference is fixed after machine creation");
        return;
    }
    s->nb7vpq904m_reference = value;
}

static bool tb371fc_get_ctn730_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->ctn730_reference;
}

static void tb371fc_set_ctn730_reference(Object *obj, bool value,
                                         Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "ctn730-reference is fixed after machine creation");
        return;
    }
    s->ctn730_reference = value;
}

static bool tb371fc_get_smb1396_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->smb1396_reference;
}

static void tb371fc_set_smb1396_reference(Object *obj, bool value,
                                          Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "smb1396-reference is fixed after machine creation");
        return;
    }
    s->smb1396_reference = value;
}

static bool tb371fc_get_rtc6226_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->rtc6226_reference;
}

static void tb371fc_set_rtc6226_reference(Object *obj, bool value,
                                          Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "rtc6226-reference is fixed after machine creation");
        return;
    }
    s->rtc6226_reference = value;
}

static bool tb371fc_get_gmu_rpmh_config_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->gmu_rpmh_config_reference;
}

static void tb371fc_set_gmu_rpmh_config_reference(Object *obj, bool value,
                                                Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp,
                   "gmu-rpmh-config-reference is fixed after machine creation");
        return;
    }
    s->gmu_rpmh_config_reference = value;
}

static bool tb371fc_get_dp_host_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->dp_host_reference;
}

static void tb371fc_set_dp_host_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "dp-host-reference is fixed after machine creation");
        return;
    }
    s->dp_host_reference = value;
}

static bool tb371fc_get_paravirt_pcie(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->paravirt_pcie;
}

static void tb371fc_set_paravirt_pcie(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "paravirt-pcie is fixed after machine creation");
        return;
    }
    s->paravirt_pcie = value;
}

static bool tb371fc_get_geni_i2c_enabled(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->geni_i2c_enabled;
}

static void tb371fc_set_geni_i2c_enabled(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "geni-i2c-enabled is fixed after machine creation");
        return;
    }
    s->geni_i2c_enabled = value;
}

static bool tb371fc_get_geni_i2c_native_se4(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->geni_i2c_native_se4;
}

static void tb371fc_set_geni_i2c_native_se4(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "geni-i2c-native-se4 is fixed after machine creation");
        return;
    }
    s->geni_i2c_native_se4 = value;
}

static bool tb371fc_get_spmi_debug_fuse_enabled(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->spmi_debug_fuse_enabled;
}

static void tb371fc_set_spmi_debug_fuse_enabled(Object *obj, bool value,
                                              Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "spmi-debug-fuse-enabled is fixed after machine creation");
        return;
    }
    s->spmi_debug_fuse_enabled = value;
}

static char *tb371fc_get_spmi_debug_fuse_word(Object *obj, Error **errp)
{
    const char *word = TB371FC_MACHINE(obj)->spmi_debug_fuse_word;

    return g_strdup(word ? word : "");
}

static void tb371fc_set_spmi_debug_fuse_word(Object *obj, const char *value,
                                           Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "spmi-debug-fuse-word is fixed after machine creation");
        return;
    }
    g_free(s->spmi_debug_fuse_word);
    s->spmi_debug_fuse_word = g_strdup(value);
}

static bool tb371fc_get_qfprom_gpu_enabled(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->qfprom_gpu_enabled;
}

static void tb371fc_set_qfprom_gpu_enabled(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "qfprom-gpu-enabled is fixed after machine creation");
        return;
    }
    s->qfprom_gpu_enabled = value;
}

static char *tb371fc_get_qfprom_gpu_speed_bin_byte(Object *obj, Error **errp)
{
    const char *value = TB371FC_MACHINE(obj)->qfprom_gpu_speed_bin_byte;

    return g_strdup(value ? value : "");
}

static void tb371fc_set_qfprom_gpu_speed_bin_byte(Object *obj, const char *value,
                                                Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "qfprom-gpu-speed-bin-byte is fixed after machine creation");
        return;
    }
    g_free(s->qfprom_gpu_speed_bin_byte);
    s->qfprom_gpu_speed_bin_byte = g_strdup(value);
}

static char *tb371fc_get_qfprom_gpu_speed_bin_word(Object *obj, Error **errp)
{
    const char *value = TB371FC_MACHINE(obj)->qfprom_gpu_speed_bin_word;

    return g_strdup(value ? value : "");
}

static void tb371fc_set_qfprom_gpu_speed_bin_word(Object *obj, const char *value,
                                                Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "qfprom-gpu-speed-bin-word is fixed after machine creation");
        return;
    }
    g_free(s->qfprom_gpu_speed_bin_word);
    s->qfprom_gpu_speed_bin_word = g_strdup(value);
}

static char *tb371fc_get_qfprom_gpu_isense_slope_word(Object *obj, Error **errp)
{
    const char *value = TB371FC_MACHINE(obj)->qfprom_gpu_isense_slope_word;

    return g_strdup(value ? value : "");
}

static void tb371fc_set_qfprom_gpu_isense_slope_word(Object *obj, const char *value,
                                                   Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp,
                   "qfprom-gpu-isense-slope-word is fixed after machine creation");
        return;
    }
    g_free(s->qfprom_gpu_isense_slope_word);
    s->qfprom_gpu_isense_slope_word = g_strdup(value);
}

static char *tb371fc_get_spmi_profile(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->spmi_profile);
}

static void tb371fc_set_spmi_profile(Object *obj, const char *value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "spmi-profile is fixed after machine creation");
        return;
    }
    if (!value || (strcmp(value, "off") && strcmp(value, "reference"))) {
        error_setg(errp, "spmi-profile must be off or reference");
        return;
    }
    g_free(s->spmi_profile);
    s->spmi_profile = g_strdup(value);
}

static bool tb371fc_get_pmic_io_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->pmic_io_reference;
}

static void tb371fc_set_pmic_io_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "pmic-io-reference is fixed after machine creation");
        return;
    }
    s->pmic_io_reference = value;
}

static bool tb371fc_get_pon_pshold_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->pon_pshold_reference;
}

static void tb371fc_set_pon_pshold_reference(Object *obj, bool value,
                                             Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp,
                   "pon-pshold-reference is fixed after machine creation");
        return;
    }
    s->pon_pshold_reference = value;
}

static bool tb371fc_get_adc5_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->adc5_reference;
}

static void tb371fc_set_adc5_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "adc5-reference is fixed after machine creation");
        return;
    }
    s->adc5_reference = value;
}

static bool tb371fc_get_volume_up_handoff_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->volume_up_handoff_reference;
}

static void tb371fc_set_volume_up_handoff_reference(Object *obj, bool value,
                                                    Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "volume-up-handoff-reference is fixed after "
                   "machine creation");
        return;
    }
    s->volume_up_handoff_reference = value;
}

static bool tb371fc_get_spmi_captured_slice_reference(Object *obj,
                                                      Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->spmi_captured_slice_reference;
}

static void tb371fc_set_spmi_captured_slice_reference(Object *obj, bool value,
                                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "spmi-captured-slice-reference is fixed after "
                   "machine creation");
        return;
    }
    s->spmi_captured_slice_reference = value;
}

static char *tb371fc_get_rpmh_profile(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->rpmh_profile);
}

static void tb371fc_set_rpmh_profile(Object *obj, const char *value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "rpmh-profile is fixed after machine creation");
        return;
    }
    if (!value || (strcmp(value, "off") && strcmp(value, "reference") &&
                   strcmp(value, "file"))) {
        error_setg(errp, "rpmh-profile must be off, reference, or file");
        return;
    }
    g_free(s->rpmh_profile);
    s->rpmh_profile = g_strdup(value);
}

static char *tb371fc_get_rpmh_cmd_db(Object *obj, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    return g_strdup(s->rpmh_cmd_db ? s->rpmh_cmd_db : "");
}

static void tb371fc_set_rpmh_cmd_db(Object *obj, const char *value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "rpmh-cmd-db is fixed after machine creation");
        return;
    }
    g_free(s->rpmh_cmd_db);
    s->rpmh_cmd_db = g_strdup(value);
}

static bool tb371fc_get_rpmh_boot(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->rpmh_boot_configured;
}

static void tb371fc_set_rpmh_boot(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "rpmh-boot-configured is fixed after machine creation");
        return;
    }
    s->rpmh_boot_configured = value;
}

static bool tb371fc_get_sde_rsc_init_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->sde_rsc_init_reference;
}

static void tb371fc_set_sde_rsc_init_reference(Object *obj, bool value,
                                              Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "sde-rsc-init-reference is fixed after machine creation");
        return;
    }
    s->sde_rsc_init_reference = value;
}

static bool tb371fc_get_gpu_smmuv500_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->gpu_smmuv500_reference;
}

static void tb371fc_set_gpu_smmuv500_reference(Object *obj, bool value,
                                               Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "gpu-smmuv500-reference is fixed after creation");
        return;
    }
    s->gpu_smmuv500_reference = value;
}

static bool tb371fc_get_gpu_power_probe(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->gpu_power_probe;
}

static void tb371fc_set_gpu_power_probe(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "tb371fc-gpu-power-probe is fixed after creation");
        return;
    }
    s->gpu_power_probe = value;
}

static bool tb371fc_get_npu_smp2p_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->npu_smp2p_reference;
}

static void tb371fc_set_npu_smp2p_reference(Object *obj, bool value,
                                           Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "npu-smp2p-reference is fixed after creation");
        return;
    }
    s->npu_smp2p_reference = value;
}


static bool tb371fc_get_bwmon_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->bwmon_reference;
}

static void tb371fc_set_bwmon_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "bwmon-reference is fixed after machine creation");
        return;
    }
    s->bwmon_reference = value;
}

static bool tb371fc_get_bwmon_control_plane(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->bwmon_control_plane;
}

static void tb371fc_set_bwmon_control_plane(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "bwmon-control-plane is fixed after machine creation");
        return;
    }
    s->bwmon_control_plane = value;
}

static bool tb371fc_get_qce_sha256_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->qce_sha256_reference;
}

static void tb371fc_set_qce_sha256_reference(Object *obj, bool value,
                                            Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "qce-sha256-reference is fixed after creation");
        return;
    }
    s->qce_sha256_reference = value;
}

static bool tb371fc_get_qce_hmac_sha256_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->qce_hmac_sha256_reference;
}

static void tb371fc_set_qce_hmac_sha256_reference(Object *obj, bool value,
                                                 Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "qce-hmac-sha256-reference is fixed after creation");
        return;
    }
    s->qce_hmac_sha256_reference = value;
}

static bool tb371fc_get_qce_native_hash_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->qce_native_hash_reference;
}

static void tb371fc_set_qce_native_hash_reference(Object *obj, bool value,
                                                 Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "qce-native-hash-reference is fixed after creation");
        return;
    }
    s->qce_native_hash_reference = value;
}

static void tb371fc_get_qce_sha256_sid(Object *obj, Visitor *v,
                                      const char *name, void *opaque,
                                      Error **errp)
{
    uint64_t sid = TB371FC_MACHINE(obj)->qce_sha256_reference_sid;

    visit_type_uint64(v, name, &sid, errp);
}

static void tb371fc_set_qce_sha256_sid(Object *obj, Visitor *v,
                                      const char *name, void *opaque,
                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    uint64_t sid;

    if (s->cpu[0]) {
        error_setg(errp, "qce-sha256-reference-sid is fixed after creation");
        return;
    }
    if (!visit_type_uint64(v, name, &sid, errp)) {
        return;
    }
    if (sid > UINT32_MAX) {
        error_setg(errp, "qce-sha256-reference-sid must fit in uint32");
        return;
    }
    s->qce_sha256_reference_sid = sid;
}

static bool tb371fc_get_usb_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->usb_reference;
}

static void tb371fc_set_usb_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    if (s->xo) {
        error_setg(errp, "usb-reference is fixed after machine creation");
        return;
    }
    s->usb_reference = value;
}

static bool tb371fc_get_psci_cpuidle_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->psci_cpuidle_reference;
}

static void tb371fc_set_psci_cpuidle_reference(Object *obj, bool value,
                                               Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "psci-cpuidle-reference is fixed after creation");
        return;
    }
    s->psci_cpuidle_reference = value;
}

static bool tb371fc_get_geni_spi_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->geni_spi_reference;
}

static void tb371fc_set_geni_spi_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "geni-spi-reference is fixed after creation");
        return;
    }
    s->geni_spi_reference = value;
}

static bool tb371fc_get_nt36532_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->nt36532_reference;
}

static void tb371fc_set_nt36532_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "nt36532-reference is fixed after creation");
        return;
    }
    s->nt36532_reference = value;
}

static char *tb371fc_get_spss_emulation_reference(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->spss_absent_reference ?
                     "absent" : "off");
}

static void tb371fc_set_spss_emulation_reference(Object *obj, const char *value,
                                                Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "spss-emulation-reference is fixed after creation");
        return;
    }
    if (strcmp(value, "off") && strcmp(value, "absent")) {
        error_setg(errp, "spss-emulation-reference must be off or absent");
        return;
    }
    s->spss_absent_reference = !strcmp(value, "absent");
}

static bool tb371fc_get_spcom_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->spcom_reference;
}

static void tb371fc_set_spcom_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "spcom-reference is fixed after creation");
        return;
    }
    s->spcom_reference = value;
}

static bool tb371fc_get_spss_glink_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->spss_glink_reference;
}

static void tb371fc_set_spss_glink_reference(Object *obj, bool value,
                                           Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "spss-glink-reference is fixed after creation");
        return;
    }
    s->spss_glink_reference = value;
}

static bool tb371fc_get_scm_mem_assign_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->scm_mem_assign_reference;
}

static void tb371fc_set_scm_mem_assign_reference(Object *obj, bool value,
                                                 Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp, "scm-mem-assign-reference is fixed after creation");
        return;
    }
    s->scm_mem_assign_reference = value;
}

static bool tb371fc_get_tlmm_reserved_gpio_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->tlmm_reserved_gpio_reference;
}

static void tb371fc_set_tlmm_reserved_gpio_reference(Object *obj, bool value,
                                                     Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->xo) {
        error_setg(errp,
                   "tlmm-reserved-gpio-reference is fixed after creation");
        return;
    }
    s->tlmm_reserved_gpio_reference = value;
}

static bool tb371fc_get_eud_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->eud_reference;
}

static void tb371fc_set_eud_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "eud-reference is fixed after creation");
        return;
    }
    s->eud_reference = value;
}

static bool tb371fc_get_dsi_host_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->dsi_host_reference;
}

static void tb371fc_set_dsi_host_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "dsi-host-reference is fixed after creation");
        return;
    }
    s->dsi_host_reference = value;
}

static bool tb371fc_get_nt36532_panel_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->nt36532_panel_reference;
}

static void tb371fc_set_nt36532_panel_reference(Object *obj, bool value,
                                                Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "nt36532-panel-reference is fixed after creation");
        return;
    }
    s->nt36532_panel_reference = value;
}

static bool tb371fc_get_dpu_dsc_reference(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->dpu_dsc_reference;
}

static void tb371fc_set_dpu_dsc_reference(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "dpu-dsc-reference is fixed after creation");
        return;
    }
    s->dpu_dsc_reference = value;
}

static bool tb371fc_get_adreno_3d_g1(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->adreno_3d_g1;
}

static void tb371fc_set_adreno_3d_g1(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "adreno-3d-g1 is fixed after creation");
        return;
    }
    s->adreno_3d_g1 = value;
}

static bool tb371fc_get_adreno_3d_g2(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->adreno_3d_g2;
}

static void tb371fc_set_adreno_3d_g2(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "adreno-3d-g2 is fixed after creation");
        return;
    }
    s->adreno_3d_g2 = value;
}

static bool tb371fc_get_adreno_3d_g3(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->adreno_3d_g3;
}

static void tb371fc_set_adreno_3d_g3(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "adreno-3d-g3 is fixed after creation");
        return;
    }
    s->adreno_3d_g3 = value;
}

static bool tb371fc_get_adreno_3d_g4(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->adreno_3d_g4;
}

static void tb371fc_set_adreno_3d_g4(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "adreno-3d-g4 is fixed after creation");
        return;
    }
    s->adreno_3d_g4 = value;
}

static bool tb371fc_get_adreno_3d_g5(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_MACHINE(obj)->adreno_3d_g5;
}

static void tb371fc_set_adreno_3d_g5(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "adreno-3d-g5 is fixed after creation");
        return;
    }
    s->adreno_3d_g5 = value;
}

static bool tb371fc_get_aoss_stats_reference(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->aoss_stats_reference;
}

static void tb371fc_set_aoss_stats_reference(Object *obj, bool value,
                                            Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "aoss-stats-reference is fixed after creation");
        return;
    }
    s->aoss_stats_reference = value;
}

static bool tb371fc_get_secure_el3(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->secure.enabled;
}

static void tb371fc_set_secure_el3(Object *obj, bool value, Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "secure-el3 is fixed after creation");
        return;
    }
    s->secure.enabled = value;
}

static bool tb371fc_get_secure_release_all(Object *obj, Error **errp)
{
    return TB371FC_MACHINE(obj)->secure.release_all;
}

static void tb371fc_set_secure_release_all(Object *obj, bool value,
                                           Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "secure-release-all is fixed after creation");
        return;
    }
    s->secure.release_all = value;
}

static char *tb371fc_get_secure_regions(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->secure.regions ?: "");
}

static void tb371fc_set_secure_regions(Object *obj, const char *value,
                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "secure-ram-regions is fixed after creation");
        return;
    }
    g_free(s->secure.regions);
    s->secure.regions = g_strdup(value);
}

static char *tb371fc_get_secure_sha256(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->secure.sha256 ?: "");
}

static void tb371fc_set_secure_sha256(Object *obj, const char *value,
                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "secure-firmware-sha256 is fixed after creation");
        return;
    }
    g_free(s->secure.sha256);
    s->secure.sha256 = g_strdup(value);
}

static char *tb371fc_get_secure_x0(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->secure.reset_x0 ?: "");
}

static void tb371fc_set_secure_x0(Object *obj, const char *value,
                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "secure-reset-x0 is fixed after creation");
        return;
    }
    g_free(s->secure.reset_x0);
    s->secure.reset_x0 = g_strdup(value);
}

static char *tb371fc_get_secure_x1(Object *obj, Error **errp)
{
    return g_strdup(TB371FC_MACHINE(obj)->secure.reset_x1 ?: "");
}

static void tb371fc_set_secure_x1(Object *obj, const char *value,
                                      Error **errp)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    if (s->cpu[0]) {
        error_setg(errp, "secure-reset-x1 is fixed after creation");
        return;
    }
    g_free(s->secure.reset_x1);
    s->secure.reset_x1 = g_strdup(value);
}

static void tb371fc_instance_init(Object *obj)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);

    s->rpmh_profile = g_strdup("off");
    s->firmware_framebuffer_base = 0x9c000000ULL;
    s->spmi_profile = g_strdup("off");
    s->pmic_io_reference = false;
    s->pon_pshold_reference = false;
    s->volume_up_handoff_reference = false;
    s->adc5_reference = false;
    s->spmi_captured_slice_reference = false;
    s->pmic_io_profile = 0;
    s->spmi_debug_fuse_enabled = false;
    s->geni_i2c_enabled = false;
    s->geni_i2c_native_se4 = false;
    s->paravirt_pcie = false;
    s->pool_room_base = 0;
    s->pool_room_size = 0;
    object_property_add_uint64_ptr(obj, "x-pool-room-base", &s->pool_room_base,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "x-pool-room-size", &s->pool_room_size,
                                   OBJ_PROP_FLAG_READ);
    s->ps5169_stock_seq = false;
    s->tfa9894_reference = false;
    s->wcd938x_reference = false;
    s->kbd_hid_reference = false;
    s->nb7vpq904m_reference = false;
    s->ctn730_reference = false;
    s->smb1396_reference = false;
    s->rtc6226_reference = false;
    s->spmi_debug_fuse_word = NULL;
    s->qfprom_gpu_enabled = false;
    s->gmu_rpmh_config_reference = false;
    s->qfprom_gpu_speed_bin_byte = NULL;
    s->qfprom_gpu_speed_bin_word = NULL;
    s->qfprom_gpu_isense_slope_word = NULL;
    s->smem_profile = g_strdup("off");
    s->aop_profile = g_strdup("none");
    s->tbu_profile = g_strdup("off");
    s->rpmh_boot_configured = true;
    s->sde_rsc_init_reference = false;
    s->gpu_smmuv500_reference = false;
    s->psci_cpuidle_reference = false;
    s->eud_reference = false;
    s->scm_mem_assign_reference = false;
    s->tlmm_reserved_gpio_reference = false;
    s->pcie_reference = false;
    s->sdcc2_reference = false;
    s->geni_spi_reference = false;
    s->nt36532_reference = false;
    s->spss_absent_reference = false;
    s->spcom_reference = false;
    s->spss_glink_reference = false;
    s->aoss_stats_reference = false;
    s->counter_exact = true;
    s->hyp_timer_ppi = TB371FC_PPI_HYP_TIMER;
    s->boot_el = 2;
    s->stm_legacy_devarch_reference = false;
    s->ras_zero_records_compat = false;
    s->dsu_pmu_cycle_only = false;
    s->dsu_pmu_events = false;
    s->dsu_pmu_frequency_hz = 100000000;
    s->prng_virtual = false;
    s->gcc_boot_configured = true;
    s->ufs_qref_handoff = false;
    s->pcie_empty_reference = false;
    s->ufs_embedded_ref_clock = false;
    s->ufs_smmu_handoff = false;
    s->enable_ufs = true;
    s->qce_sha256_reference_sid = UINT32_MAX;
    s->bootstrap_fabric_hz = 100000000;
}

static void tb371fc_instance_finalize(Object *obj)
{
    TB371FCMachineState *s = TB371FC_MACHINE(obj);
    g_free(s->rpmh_profile);
    g_free(s->sdcc2_drive);
    g_free(s->rpmh_cmd_db);
    g_free(s->spmi_profile);
    g_free(s->spmi_debug_fuse_word);
    g_free(s->qfprom_gpu_speed_bin_byte);
    g_free(s->qfprom_gpu_speed_bin_word);
    g_free(s->qfprom_gpu_isense_slope_word);
    g_free(s->smem_profile);
    g_free(s->aop_profile);
    g_free(s->tbu_profile);
    tb371fc_secure_finalize(&s->secure);
}

static void tb371fc_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    SmcccProviderClass *smccc = SMCCC_PROVIDER_CLASS(oc);

    smccc->call = tb371fc_smccc_call;

    mc->desc = "Experimental Lenovo TB371FC (SM8250 subset; A55/A77)";
    mc->init = tb371fc_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("kryo585-silver");
    mc->default_cpus = TB371FC_CPUS;
    mc->min_cpus = TB371FC_CPUS;
    mc->max_cpus = TB371FC_CPUS;
    mc->auxiliary_cpu_count = 1;
    mc->default_ram_size = TB371FC_RAM_MAX;
    mc->default_ram_id = "tb371fc.ram";
    /* The embedded Cortex-M3 requires 1 KiB internal TCG pages. */
    mc->minimum_page_bits = 10;
    object_class_property_add_bool(oc, "firmware-framebuffer",
        tb371fc_get_firmware_framebuffer, tb371fc_set_firmware_framebuffer);
    object_class_property_set_description(oc, "firmware-framebuffer",
        "Display existing 2944x1840 a8r8g8b8 firmware framebuffer RAM; "
        "no DPU/DSI, GPU acceleration or DT changes");
    object_class_property_add(oc, "firmware-framebuffer-base", "uint64",
        tb371fc_get_firmware_framebuffer_base,
        tb371fc_set_firmware_framebuffer_base, NULL, NULL);
    object_class_property_set_description(oc, "firmware-framebuffer-base",
        "Page-aligned firmware framebuffer RAM base (default 0x9c000000); "
        "requires firmware-framebuffer=on and enough guest RAM");

    mc->no_cdrom = true;
    mc->no_floppy = true;
    mc->no_parallel = true;
    mc->possible_cpu_arch_ids = tb371fc_possible_cpu_arch_ids;
    mc->cpu_index_to_instance_props = tb371fc_cpu_index_to_props;

    object_class_property_add_bool(oc, "secure-el3",
        tb371fc_get_secure_el3, tb371fc_set_secure_el3);
    object_class_property_set_description(oc, "secure-el3",
        "Explicit EL3 firmware bring-up; native SMC routing, no QEMU PSCI "
        "or SCM provider; requires pinned -bios ELF and explicit RAM/x0/x1");
    object_class_property_add_bool(oc, "secure-release-all",
        tb371fc_get_secure_release_all, tb371fc_set_secure_release_all);
    object_class_property_set_description(oc, "secure-release-all",
        "Start all eight processors at the secure firmware's entry, so that "
        "it can answer PSCI CPU_ON; only CPU0 gets x0/x1. Default off");
    object_class_property_add_str(oc, "secure-ram-regions",
        tb371fc_get_secure_regions, tb371fc_set_secure_regions);
    object_class_property_add_str(oc, "secure-firmware-sha256",
        tb371fc_get_secure_sha256, tb371fc_set_secure_sha256);
    object_class_property_add_str(oc, "secure-reset-x0",
        tb371fc_get_secure_x0, tb371fc_set_secure_x0);
    object_class_property_add_str(oc, "secure-reset-x1",
        tb371fc_get_secure_x1, tb371fc_set_secure_x1);
    object_class_property_set_description(oc, "secure-ram-regions",
        "Colon-separated BASE/SIZE secure-only RAM extents; explicit diagnostic "
        "map, page aligned, at most 16 regions / 64 MiB below 4 GiB");

    object_class_property_add_bool(oc, "geni-spi-reference",
        tb371fc_get_geni_spi_reference, tb371fc_set_geni_spi_reference);
    object_class_property_set_description(oc, "geni-spi-reference",
        "Opt-in wrapper 2 SE0 SPI master through its real clocks and SMMU; "
        "SPI peers are separately opt-in");
    object_class_property_add_bool(oc, "nt36532-reference",
        tb371fc_get_nt36532_reference, tb371fc_set_nt36532_reference);
    object_class_property_set_description(oc, "nt36532-reference",
        "Opt-in host touch reports via NT36532 SPI and TLMM IRQ; "
        "requires geni-spi-reference; no firmware execution");
    object_class_property_add_bool(oc, "dsi-host-reference",
        tb371fc_get_dsi_host_reference, tb371fc_set_dsi_host_reference);
    object_class_property_set_description(oc, "dsi-host-reference",
        "Opt-in dual DSI command hosts and 7nm DPHY lifecycle with explicit "
        "bootstrap fabric/SID reference; no panel, RX endpoint or video input");
    object_class_property_add_bool(oc, "nt36532-panel-reference",
        tb371fc_get_nt36532_panel_reference,
        tb371fc_set_nt36532_panel_reference);
    object_class_property_set_description(oc, "nt36532-panel-reference",
        "Opt-in Dual-DSI Tianma NT36532 DSC 1.1 (736x20, 2944x1840, 144Hz "
        "0xb3=0x00) synthetic-reference panel bound to DSI0/DSI1 and TLMM "
        "GPIO69 reset (default off; requires dsi-host-reference=on)");
    object_class_property_add_bool(oc, "dpu-dsc-reference",
        tb371fc_get_dpu_dsc_reference, tb371fc_set_dpu_dsc_reference);
    object_class_property_set_description(oc, "dpu-dsc-reference",
        "Opt-in SM8250 DPU DSC_0..3 <2 2 2> split-panel video extension "
        "(DPV2, default off; maps DSC windows 0x81000..0x8280f and validates "
        "DSC 1.1 slice/compressed-INTF timings while rendering composite RGBA)");
    object_class_property_add_bool(oc, "adreno-3d-g1",
        tb371fc_get_adreno_3d_g1, tb371fc_set_adreno_3d_g1);
    object_class_property_set_description(oc, "adreno-3d-g1",
        "Opt-in Adreno 650 3D pipeline Slice G1 (default off): IR3 cat4 SFU "
        "(rcp/rsq/log2/exp2/sin/cos/sqrt), GRAS face culling, TRISTRIP/TRIFAN "
        "with primitive restart, u8/u16/u32 indexed draws, and instancing");
    object_class_property_add_bool(oc, "adreno-3d-g2",
        tb371fc_get_adreno_3d_g2, tb371fc_set_adreno_3d_g2);
    object_class_property_set_description(oc, "adreno-3d-g2",
        "Opt-in Adreno 650 3D pipeline Slice G2 (default off; includes G1): "
        "Z16_UNORM/Z24_UNORM_S8_UINT/Z32_FLOAT depth test/write, front/back "
        "packed & separate stencil, alpha blending, and per-MRT write masks");
    object_class_property_add_bool(oc, "adreno-3d-g3",
        tb371fc_get_adreno_3d_g3, tb371fc_set_adreno_3d_g3);
    object_class_property_set_description(oc, "adreno-3d-g3",
        "Opt-in Adreno 650 3D pipeline Slice G3 (default off; includes G1+G2): "
        "IR3 cat5 SAM/SAML/ISAM/GETSIZE + A6xx TEX_CONST/TEX_SAMP 2D nearest/"
        "bilinear texture sampling via GPU-VA SMMU");
    object_class_property_add_bool(oc, "adreno-3d-g4",
        tb371fc_get_adreno_3d_g4, tb371fc_set_adreno_3d_g4);
    object_class_property_set_description(oc, "adreno-3d-g4",
        "Opt-in Adreno 650 3D pipeline Slice G4 (default off; includes G1..G3): "
        "A6xx TILE6_3 4KiB macrotiled render targets/textures and UBWC v3 "
        "flag-buffer fast-clear materialization/sampling");
    object_class_property_add_bool(oc, "adreno-3d-g5",
        tb371fc_get_adreno_3d_g5, tb371fc_set_adreno_3d_g5);
    object_class_property_set_description(oc, "adreno-3d-g5",
        "Opt-in Adreno 650 3D pipeline Slice G5 (default off; includes G1..G4): "
        "IR3 cat0 KILL (discard), SP_FS_OUTPUT_CNTL0 gl_FragDepth export, "
        "2D mipmap SAML/trilinear filtering, and A6xx bindless descriptor sets");
    object_class_property_add_bool(oc, "aoss-stats-reference",
        tb371fc_get_aoss_stats_reference, tb371fc_set_aoss_stats_reference);
    object_class_property_set_description(oc, "aoss-stats-reference",
        "Opt-in PDC/RPM/DDR statistics reference; no counts or valid events "
        "without explicit event producers");
    object_class_property_add_bool(oc, "eud-reference",
        tb371fc_get_eud_reference, tb371fc_set_eud_reference);
    object_class_property_set_description(oc, "eud-reference",
        "Opt-in EUD digital control, PDC IRQ and narrow secure-mode service; "
        "no external USB host, debug transport or analog PHY behavior");
    object_class_property_add_bool(oc, "scm-mem-assign-reference",
        tb371fc_get_scm_mem_assign_reference,
        tb371fc_set_scm_mem_assign_reference);
    object_class_property_set_description(oc, "scm-mem-assign-reference",
        "Opt-in SCM memory assignment: track page owners and abort accesses "
        "to memory the guest gave away; not secure firmware (default off)");
    object_class_property_add_bool(oc, "tlmm-reserved-gpio-reference",
        tb371fc_get_tlmm_reserved_gpio_reference,
        tb371fc_set_tlmm_reserved_gpio_reference);
    object_class_property_set_description(oc, "tlmm-reserved-gpio-reference",
        "Abort non-secure accesses to TLMM GPIO 28-31, which hang the tablet "
        "(default off)");
    object_class_property_add_bool(oc, "psci-cpuidle-reference",
        tb371fc_get_psci_cpuidle_reference, tb371fc_set_psci_cpuidle_reference);
    object_class_property_set_description(oc, "psci-cpuidle-reference",
        "Extended R7 PSCI states with platform-coordinated standby downgrade; "
        "off by default, no context loss or physical power management");
    object_class_property_add_str(oc, "aop-profile",
        tb371fc_get_aop_profile, tb371fc_set_aop_profile);
    object_class_property_set_description(oc, "aop-profile",
        "none (default) or explicit reference QMP peer for QDSS off/dynamic "
        "votes; no AOP firmware or physical clock-frequency model");
    object_class_property_add_str(oc, "tbu-profile",
        tb371fc_get_tbu_profile, tb371fc_set_tbu_profile);
    object_class_property_set_description(oc, "tbu-profile",
        "off (default) or reference-ecats ANOC1/2 HALT and debug translation; "
        "no silicon identity, physical transaction stall or clock-gate model");
    object_class_property_add_str(oc, "smem-profile",
        tb371fc_get_smem_profile, tb371fc_set_smem_profile);
    object_class_property_set_description(oc, "smem-profile",
        "off (default) or empty SMEM v12 reference handoff; requires "
        "explicit unlocked-reference TCSR profile");
    object_class_property_add_str(oc, "spmi-profile",
        tb371fc_get_spmi_profile, tb371fc_set_spmi_profile);
    object_class_property_set_description(oc, "spmi-profile",
        "off (default) or explicit reference APID/ownership/PMIC subset");
    object_class_property_add_bool(oc, "pmic-io-reference",
        tb371fc_get_pmic_io_reference, tb371fc_set_pmic_io_reference);
    object_class_property_set_description(oc, "pmic-io-reference",
        "Opt-in PM8150/PM8150B/PM8150L/PM8009 digital GPIO, PON and "
        "thermal-alarm SPMI endpoints (default off; requires "
        "spmi-profile=reference)");
    object_class_property_add_bool(oc, "pon-pshold-reference",
        tb371fc_get_pon_pshold_reference, tb371fc_set_pon_pshold_reference);
    object_class_property_set_description(oc, "pon-pshold-reference",
        "Opt-in PS_HOLD to primary PM8150 PON S2 reset/shutdown digital "
        "policy (default off; requires pmic-io-reference=on)");
    object_class_property_add_bool(oc, "volume-up-handoff-reference",
        tb371fc_get_volume_up_handoff_reference,
        tb371fc_set_volume_up_handoff_reference);
    object_class_property_set_description(oc, "volume-up-handoff-reference",
        "Opt-in PM8150 GPIO6 active-low pull-up input handoff for observer "
        "SPMI button clients (default off; requires pmic-io-reference=on)");
    object_class_property_add_bool(oc, "adc5-reference",
        tb371fc_get_adc5_reference, tb371fc_set_adc5_reference);
    object_class_property_set_description(oc, "adc5-reference",
        "Opt-in PM8150/PM8150B/PM8150L SPMI ADC5 (0x3100) deterministic "
        "synthetic-reference calibration and sampling endpoints "
        "(default off; requires spmi-profile=reference)");
    object_class_property_add_bool(oc, "spmi-captured-slice-reference",
        tb371fc_get_spmi_captured_slice_reference,
        tb371fc_set_spmi_captured_slice_reference);
    object_class_property_set_description(oc,
        "spmi-captured-slice-reference",
        "Opt-in measured clean-room PMIC slice: PMIC Arb v5.1 VERSION, "
        "measured PON/GPIO6/ADC5 APIDs, identities and live ADC5 codes "
        "(default off; requires spmi-profile=reference, "
        "pmic-io-reference=on and adc5-reference=on)");
    object_class_property_add_bool(oc, "ras-zero-records-compat",
        tb371fc_get_ras_zero_records_compat,
        tb371fc_set_ras_zero_records_compat);
    object_class_property_set_description(oc, "ras-zero-records-compat",
        "Opt in to AArch64 zero-record RAS RES0/RAZ/WI compatibility on "
        "all eight CPUs (default off); no physical error records or IRQs");
    object_class_property_add_bool(oc, "prng-virtual",
        tb371fc_get_prng_virtual, tb371fc_set_prng_virtual);
    object_class_property_set_description(oc, "prng-virtual",
        "Retired host-entropy substitute; enabling is rejected");
    object_class_property_add_bool(oc, "dsu-pmu-cycle-only",
        tb371fc_get_dsu_pmu_cycle_only, tb371fc_set_dsu_pmu_cycle_only);
    object_class_property_set_description(oc, "dsu-pmu-cycle-only",
        "Opt in to a shared virtual 1 GHz DSU cycle counter with no "
        "programmable events (default off); not a physical DSU PMU");
    object_class_property_add_bool(oc, "dsu-pmu-events",
        tb371fc_get_dsu_pmu_events, tb371fc_set_dsu_pmu_events);
    object_class_property_set_description(oc, "dsu-pmu-events",
        "Opt in to six shared virtual CPU_CYCLES event slots and a cycle "
        "counter (default off); excludes dsu-pmu-cycle-only");
    object_class_property_add(oc, "dsu-pmu-frequency-hz", "uint64",
        tb371fc_get_dsu_pmu_frequency, tb371fc_set_dsu_pmu_frequency,
        NULL, NULL);
    object_class_property_set_description(oc, "dsu-pmu-frequency-hz",
        "Virtual CPU_CYCLES reference frequency, 1..1000000000 Hz "
        "(default 100000000); requires dsu-pmu-events=on");
    object_class_property_add_bool(oc, "sdcc2-reference",
        tb371fc_get_sdcc2_reference, tb371fc_set_sdcc2_reference);
    object_class_property_set_description(oc, "sdcc2-reference",
        "Opt-in source-bound SDCC2 host controller (empty by default)");
    object_class_property_add_str(oc, "sdcc2-drive",
        tb371fc_get_sdcc2_drive, tb371fc_set_sdcc2_drive);
    object_class_property_set_description(oc, "sdcc2-drive",
        "Existing SD card block node or drive ID (requires sdcc2-reference)");
    object_class_property_add_str(oc, "spss-emulation-reference",
        tb371fc_get_spss_emulation_reference,
        tb371fc_set_spss_emulation_reference);
    object_class_property_set_description(oc, "spss-emulation-reference",
        "off (default) or explicit absent-SPU reference; four read-only "
        "source-bound words, no physical fuse identity or secure processor");
    object_class_property_add_bool(oc, "spcom-reference",
        tb371fc_get_spcom_reference, tb371fc_set_spcom_reference);
    object_class_property_set_description(oc, "spcom-reference",
        "Opt-in source-bound SPSS RMB mailbox latches; guest SET-driven IRQ, "
        "no secure firmware or remote RPMSG peer");
    object_class_property_add_bool(oc, "spss-glink-reference",
        tb371fc_get_spss_glink_reference, tb371fc_set_spss_glink_reference);
    object_class_property_set_description(oc, "spss-glink-reference",
        "Opt-in source-bound SPSS GLINK descriptor/doorbell stores; "
        "guest-owned shared RAM, no remote peer or inbound notification");
    object_class_property_add_bool(oc, "pcie-reference",
        tb371fc_get_pcie_reference, tb371fc_set_pcie_reference);
    object_class_property_set_description(oc, "pcie-reference",
        "Opt-in source-bound RC0 control and PHY initialization; "
        "no endpoint by default");
    object_class_property_add_bool(oc, "qca6390",
        tb371fc_get_qca6390, tb371fc_set_qca6390);
    object_class_property_set_description(oc, "qca6390",
        "Attach the QCA6390 enumeration model to pcie-reference (default off)");
    object_class_property_add_bool(oc, "pcie-empty-reference",
        tb371fc_get_pcie_empty_reference, tb371fc_set_pcie_empty_reference);
    object_class_property_set_description(oc, "pcie-empty-reference",
        "Explicit captured PCIe 0/1 control and PHY reference with empty "
        "ports (default off); no endpoint, link-up, DMA or physical PHY claim");
    object_class_property_add_bool(oc, "mm8013-reference",
        tb371fc_get_mm8013_reference, tb371fc_set_mm8013_reference);
    object_class_property_set_description(oc, "mm8013-reference",
        "Explicit SE3 I2C word endpoint, unknown battery ID and optional raw samples (default off)");
    object_class_property_add_bool(oc, "ps5169-reference",
        tb371fc_get_ps5169_reference, tb371fc_set_ps5169_reference);
    object_class_property_set_description(oc, "ps5169-reference",
        "SE9 PS5169 digital endpoint (default off); explicit handoff-file "
        "and firmware-powered globals required for acknowledgments");
    object_class_property_add_bool(oc, "ps5169-stock-seq",
        tb371fc_get_ps5169_stock_seq, tb371fc_set_ps5169_stock_seq);
    object_class_property_set_description(oc, "ps5169-stock-seq",
        "Opt-in Round 8 stock-seq register profile GI2E/PS02 on SE9 PS5169 "
        "(default off; requires ps5169-reference=on; enables 0x04, 0x55..0x5b, "
        "0x5f..0x61, 0x65..0x67, 0x75, and 0x9d soft-reset while keeping "
        "default GI26/PS01 migration ABI unchanged)");
    object_class_property_add_bool(oc, "dio4480-reference",
        tb371fc_get_dio4480_reference, tb371fc_set_dio4480_reference);
    object_class_property_set_description(oc, "dio4480-reference",
        "SE19 DIO4480 USB2/SBU digital endpoint, ID 0xf1 (default off); "
        "requires dio4480-reference.firmware-powered=on for acknowledgments");
    object_class_property_add_bool(oc, "ktz8866-reference",
        tb371fc_get_ktz8866_reference, tb371fc_set_ktz8866_reference);
    object_class_property_set_description(oc, "ktz8866-reference",
        "SE5/SE11 KTZ8866 digital brightness endpoints with reference VIN "
        "and actual shared GPIO54 HWEN (default off; no analog outputs)");
    object_class_property_add_bool(oc, "tfa9894-reference",
        tb371fc_get_tfa9894_reference, tb371fc_set_tfa9894_reference);
    object_class_property_set_description(oc, "tfa9894-reference",
        "SE15 quad NXP TFA9894 synthetic-reference I2C endpoints at "
        "0x34..0x37 with TLMM reset GPIOs 115/117/118/116 (default off; "
        "no analog audio or CoolFlux DSP firmware execution)");
    object_class_property_add_bool(oc, "tpm-reference",
        tb371fc_get_tpm_reference, tb371fc_set_tpm_reference);
    object_class_property_set_description(oc, "tpm-reference",
        "In-process TPM 2.0 with volatile backing and TIS firmware handoff "
        "(default off, requires libtpms)");
    object_class_property_add_bool(oc, "wcd938x-reference",
        tb371fc_get_wcd938x_reference, tb371fc_set_wcd938x_reference);
    object_class_property_set_description(oc, "wcd938x-reference",
        "Enumeration-only WCD938x split SoundWire codec placeholder at the "
        "real-device DT paths: rx/tx qcom,swr-mstr (SPI 298/297) with their "
        "qcom,wcd938x-slave children and the qcom,wcd938x-codec node "
        "(default off; no register is mapped or answered, no interrupt is "
        "generated and no audio path exists)");
    object_class_property_add_bool(oc, "kbd-hid-reference",
        tb371fc_get_kbd_hid_reference, tb371fc_set_kbd_hid_reference);
    object_class_property_set_description(oc, "kbd-hid-reference",
        "SE13 Lenovo TB371FC Keyboard Cover synthetic-reference I2C-HID v1.0 "
        "endpoint at 0x60 with TLMM reset GPIO114, wake GPIO108, and active-low "
        "IRQ GPIO110 (default off; no MCU firmware or pogo power simulation)");
    object_class_property_add_bool(oc, "nb7vpq904m-reference",
        tb371fc_get_nb7vpq904m_reference, tb371fc_set_nb7vpq904m_reference);
    object_class_property_set_description(oc, "nb7vpq904m-reference",
        "SE15 ON Semi NB7VPQ904M synthetic-reference Type-C linear redriver "
        "endpoint at 0x1c (default off; coexists cleanly with tfa9894-reference "
        "on SE15; no analog USB/DP or AUX PHY simulation)");
    object_class_property_add_bool(oc, "ctn730-reference",
        tb371fc_get_ctn730_reference, tb371fc_set_ctn730_reference);
    object_class_property_set_description(oc, "ctn730-reference",
        "SE1 NXP CTN730 synthetic-reference WLC-Host stylus charger endpoint "
        "at 0x28 with TLMM enable GPIO160, active-high reset GPIO84, and "
        "active-high level IRQ GPIO111 (default off; no RF field or firmware)");
    object_class_property_add_bool(oc, "smb1396-reference",
        tb371fc_get_smb1396_reference, tb371fc_set_smb1396_reference);
    object_class_property_set_description(oc, "smb1396-reference",
        "SE16 Qualcomm SMB1396 (SMB1398_V3) synthetic-reference 16-bit "
        "I2C-PMIC divide-by-2 charge pump endpoint at 0x34 with periph-map "
        "<0x06 0x26 0x27> (default off; no analog power or thermal physics)");
    object_class_property_add_bool(oc, "rtc6226-reference",
        tb371fc_get_rtc6226_reference, tb371fc_set_rtc6226_reference);
    object_class_property_set_description(oc, "rtc6226-reference",
        "SE15 Richwave RTC6226 synthetic-reference 16-bit big-endian FM radio "
        "tuner endpoint at 0x64 (default off; coexists cleanly with "
        "tfa9894-reference and nb7vpq904m-reference on SE15; no RF or audio)");
    object_class_property_add_bool(oc, "gmu-rpmh-config-reference",
        tb371fc_get_gmu_rpmh_config_reference,
        tb371fc_set_gmu_rpmh_config_reference);
    object_class_property_set_description(oc, "gmu-rpmh-config-reference",
        "Exact A650 RSCC/PDC configuration writes only (default off; "
        "requires rpmh-profile=off; no reads, sequencer execution, "
        "ACK/ready, IRQ/DMA or migration)");
    object_class_property_add_bool(oc, "dp-host-reference",
        tb371fc_get_dp_host_reference, tb371fc_set_dp_host_reference);
    object_class_property_set_description(oc, "dp-host-reference",
        "Finite SM8250 DP host control with MDSS power, AHB/AUX clocks and IRQ "
        "(default off; no HPD peer, AUX transport or link readiness)");
    object_class_property_add_bool(oc, "paravirt-pcie",
        tb371fc_get_paravirt_pcie, tb371fc_set_paravirt_pcie);
    object_class_property_set_description(oc, "paravirt-pcie",
        "QEMU-only paravirtual PCIe lane, not SM8250 hardware (default off): "
        "a GPEX ECAM host at 0x6c000000 and a GICv2m MSI frame at 0x6fff0000 "
        "for software device fixtures only; host forwarding is disabled; "
        "needs RAM of at most 1 GiB");
    object_class_property_add_bool(oc, "geni-i2c-enabled",
        tb371fc_get_geni_i2c_enabled, tb371fc_set_geni_i2c_enabled);
    object_class_property_set_description(oc, "geni-i2c-enabled",
        "Enable the ten declared I2C controller instances with the "
        "virtual empty-bus policy (default off); address NACK, no slaves "
        "or successful payload/DMA traffic");
    object_class_property_add_bool(oc, "geni-i2c-native-se4",
        tb371fc_get_geni_i2c_native_se4, tb371fc_set_geni_i2c_native_se4);
    object_class_property_set_description(oc, "geni-i2c-native-se4",
        "Compatibility alias requiring geni-i2c-enabled=on; enabled I2C "
        "always includes SE4 with the upstream GI22 migration profile");
    object_class_property_add_bool(oc, "spmi-debug-fuse-enabled",
        tb371fc_get_spmi_debug_fuse_enabled, tb371fc_set_spmi_debug_fuse_enabled);
    object_class_property_set_description(oc, "spmi-debug-fuse-enabled",
        "Enable independent read-only debug fuse aperture (default off); "
        "requires explicit spmi-debug-fuse-word");
    object_class_property_add_str(oc, "spmi-debug-fuse-word",
        tb371fc_get_spmi_debug_fuse_word, tb371fc_set_spmi_debug_fuse_word);
    object_class_property_set_description(oc, "spmi-debug-fuse-word",
        "Explicit immutable 32-bit word as 0xhhhhhhhh; no value is bound "
        "by default and no physical fuse capture is implied");
    object_class_property_add_bool(oc, "qfprom-gpu-enabled",
        tb371fc_get_qfprom_gpu_enabled, tb371fc_set_qfprom_gpu_enabled);
    object_class_property_set_description(oc, "qfprom-gpu-enabled",
        "Enable explicit GPU nvmem profile (default off): legacy speed byte and "
        "slope word, or a complete mainline speed word; no physical fuse claim");
    object_class_property_add_str(oc, "qfprom-gpu-speed-bin-byte",
        tb371fc_get_qfprom_gpu_speed_bin_byte,
        tb371fc_set_qfprom_gpu_speed_bin_byte);
    object_class_property_set_description(oc, "qfprom-gpu-speed-bin-byte",
        "Immutable raw byte at 0x78419b as 0xhh; guest extracts bits 5..7; "
        "no value is bound by default");
    object_class_property_add_str(oc, "qfprom-gpu-speed-bin-word",
        tb371fc_get_qfprom_gpu_speed_bin_word,
        tb371fc_set_qfprom_gpu_speed_bin_word);
    object_class_property_set_description(oc, "qfprom-gpu-speed-bin-word",
        "Complete immutable mainline word at 0x784198 as 0xhhhhhhhh; "
        "mutually exclusive with legacy byte/slope values; no default, "
        "physical capture or migration support");
    object_class_property_add_str(oc, "qfprom-gpu-isense-slope-word",
        tb371fc_get_qfprom_gpu_isense_slope_word,
        tb371fc_set_qfprom_gpu_isense_slope_word);
    object_class_property_set_description(oc, "qfprom-gpu-isense-slope-word",
        "Immutable raw word at 0x7845c8 as 0xhhhhhhhh, read bytewise; "
        "no value is bound by default");
    object_class_property_add_str(oc, "rpmh-profile",
        tb371fc_get_rpmh_profile, tb371fc_set_rpmh_profile);
    object_class_property_set_description(oc, "rpmh-profile",
        "off (default), explicit reference command-db, or file");
    object_class_property_add_str(oc, "rpmh-cmd-db",
        tb371fc_get_rpmh_cmd_db, tb371fc_set_rpmh_cmd_db);
    object_class_property_add_bool(oc, "bwmon-reference",
        tb371fc_get_bwmon_reference, tb371fc_set_bwmon_reference);
    object_class_property_set_description(oc, "bwmon-reference",
        "Default-off QTest-only BWMON BR01 raw-counter reference; "
        "no CPU/LLCC traffic accounting or normal Linux probe qualification");
    object_class_property_add_bool(oc, "bwmon-control-plane",
        tb371fc_get_bwmon_control_plane, tb371fc_set_bwmon_control_plane);
    object_class_property_set_description(oc, "bwmon-control-plane",
        "Default-off BWMON register control plane; no traffic samples; "
        "mutually exclusive with the QTest-only BR01 reference");
    object_class_property_add_bool(oc, "qce-sha256-reference",
        tb371fc_get_qce_sha256_reference, tb371fc_set_qce_sha256_reference);
    object_class_property_set_description(oc, "qce-sha256-reference",
        "Default-off QTest-only QS01 single-shot SHA256 through real BAM/SMMU "
        "DMA; explicit reference SID required; no normal QCE probe claim");
    object_class_property_add_bool(oc, "qce-hmac-sha256-reference",
        tb371fc_get_qce_hmac_sha256_reference,
        tb371fc_set_qce_hmac_sha256_reference);
    object_class_property_set_description(oc, "qce-hmac-sha256-reference",
        "Default-off QTest-only QH01 first+last HMAC-SHA256 with a programmed "
        "64-byte key; shares qce-sha256-reference-sid; no native QCE claim");
    object_class_property_add_bool(oc, "qce-native-hash-reference",
        tb371fc_get_qce_native_hash_reference,
        tb371fc_set_qce_native_hash_reference);
    object_class_property_set_description(oc, "qce-native-hash-reference",
        "Default-off QN01 bounded first+last SHA256/HMAC-SHA256 reference; "
        "normal TCG admission with one explicit shared SMMUv2 SID; "
        "no native driver, physical routing or ICC qualification");
    object_class_property_add(oc, "qce-sha256-reference-sid", "uint32",
        tb371fc_get_qce_sha256_sid, tb371fc_set_qce_sha256_sid, NULL, NULL);
    object_class_property_set_description(oc, "qce-sha256-reference-sid",
        "Explicit DT-set shared descriptor/payload SID for QS01/QH01/QN01; "
        "0xffffffff means unknown; no automatic or measured per-pipe routing");
    object_class_property_add_bool(oc, "usb-reference",
        tb371fc_get_usb_reference, tb371fc_set_usb_reference);
    object_class_property_set_description(oc, "usb-reference",
        "Opt-in PMIC RTC/ADC/SMB5/PD and both USB digital controllers/PHYs; "
        "requires spmi-profile=reference; no analog samples or external peer");
    object_class_property_add_bool(oc, "tb371fc-gpu-power-probe",
        tb371fc_get_gpu_power_probe, tb371fc_set_gpu_power_probe);
    object_class_property_set_description(oc, "tb371fc-gpu-power-probe",
        "Opt-in GPU CX GDSC MMIO/transition diagnostics and deterministic "
        "collapsed reference; requires rpmh-profile; no GPU execution");
    object_class_property_add_bool(oc, "gpu-smmuv500-reference",
        tb371fc_get_gpu_smmuv500_reference, tb371fc_set_gpu_smmuv500_reference);
    object_class_property_add_bool(oc, "npu-smp2p-reference",
        tb371fc_get_npu_smp2p_reference, tb371fc_set_npu_smp2p_reference);
    object_class_property_set_description(oc, "npu-smp2p-reference",
        "Explicit NPU probe, fabric and SMEM/SMP2P digital reference; "
        "requires smem-profile=reference-empty; no NPU firmware execution");
    object_class_property_set_description(oc, "gpu-smmuv500-reference",
        "Opt-in KGSL TCU and two-TBU digital reference, with independent "
        "HALT/ECATS and real SMMUv2 walks; no physical GPU execution");
    object_class_property_add_bool(oc, "sde-rsc-init-reference",
        tb371fc_get_sde_rsc_init_reference, tb371fc_set_sde_rsc_init_reference);
    object_class_property_set_description(oc, "sde-rsc-init-reference",
        "Opt-in SDE RSC v3 initialization storage (default off); requires RPMh, "
        "no solver, timer execution, display power collapse or bandwidth ACK");
    object_class_property_add_bool(oc, "rpmh-boot-configured",
        tb371fc_get_rpmh_boot, tb371fc_set_rpmh_boot);
    object_class_property_set_description(oc, "rpmh-boot-configured",
        "Firmware handoff DRV2 XO vote (default on); off for cold RSC tests");
    object_class_property_add_bool(oc, "counter-exact",
        tb371fc_get_counter_exact, tb371fc_set_counter_exact);
    object_class_property_set_description(oc, "counter-exact",
        "Exact 19.2 MHz rational counters (default on); off retains legacy "
        "integer-nanosecond timing for component compatibility tests");
    object_class_property_add(oc, "boot-el", "uint32",
        tb371fc_get_boot_el, tb371fc_set_boot_el, NULL, NULL);
    object_class_property_set_description(oc, "boot-el",
        "Exception level at kernel entry: 2 (default), or 1 as on the tablet");
    object_class_property_add(oc, "hyp-timer-ppi", "uint64",
        tb371fc_get_hyp_timer_ppi, tb371fc_set_hyp_timer_ppi, NULL, NULL);
    object_class_property_set_description(oc, "hyp-timer-ppi",
        "EL2 physical timer PPI: 12 (stock DT default), or explicit 10 "
        "for Linux DT compatibility; no physical routing measurement");
    object_class_property_add_bool(oc, "stm-legacy-devarch-reference",
        tb371fc_get_stm_legacy_devarch_reference,
        tb371fc_set_stm_legacy_devarch_reference);
    object_class_property_set_description(oc, "stm-legacy-devarch-reference",
        "Opt in to a virtual zero read at the legacy STM's reserved 0xfbc "
        "location (default off); not a silicon identity or trace capability");
    object_class_property_add(oc, "kernel-load-base", "uint64",
        tb371fc_get_kernel_load_base, tb371fc_set_kernel_load_base, NULL, NULL);
    object_class_property_set_description(oc, "kernel-load-base",
        "Linux boot allocation base; 0 selects measured a0000000 for >=1 GiB "
        "RAM, or 80000000 for small component fixtures");
    object_class_property_add_bool(oc, "ufs-boot-handoff-reference",
        tb371fc_get_ufs_boot_handoff_reference,
        tb371fc_set_ufs_boot_handoff_reference);
    object_class_property_set_description(oc, "ufs-boot-handoff-reference",
        "Opt-in direct-kernel SMMU identity handoff for UFS SID e0; "
        "guest-controlled architectural state, not sampled firmware "
        "(default off)");
    object_class_property_add_bool(oc, "ufs-crypto-reference",
        tb371fc_get_ufs_crypto_reference, tb371fc_set_ufs_crypto_reference);
    object_class_property_set_description(oc, "ufs-crypto-reference",
        "Opt-in real AES-XTS engine and ICE digital reference; no OEM "
        "wrapped-key decoding or secure-world isolation (default off)");
    object_class_property_add_bool(oc, "ufs-scm-raw-key-reference",
        tb371fc_get_ufs_scm_raw_reference, tb371fc_set_ufs_scm_raw_reference);
    object_class_property_set_description(oc, "ufs-scm-raw-key-reference",
        "Opt-in QTI SCM raw-only key service for controlled inputs; "
        "the wire ABI cannot identify OEM wrapped keys (default off)");
    object_class_property_add_bool(oc, "ufs-enabled",
                                    tb371fc_get_ufs, tb371fc_set_ufs);
    object_class_property_set_description(oc, "ufs-enabled",
        "Create the SM8250 UFS controller/PHY (default on); off is an "
        "isolated component test profile, not the complete board");
    object_class_property_add_bool(oc, "ufs-smmu-handoff",
        tb371fc_get_ufs_smmu_handoff, tb371fc_set_ufs_smmu_handoff);
    object_class_property_set_description(oc, "ufs-smmu-handoff",
        "Opt-in firmware reference: UFS e0/4e0 stream in SMR127 and disabled "
        "stage-1 CB95; later SMMU writes remain authoritative (default off)");
    object_class_property_add_bool(oc, "ufs-qref-handoff",
        tb371fc_get_ufs_qref_handoff, tb371fc_set_ufs_qref_handoff);
    object_class_property_set_description(oc, "ufs-qref-handoff",
        "Explicit inferred firmware handoff: initially enable UFS qref gate; "
        "later gate writes and source qualification remain effective");
    object_class_property_add_bool(oc, "ufs-embedded-ref-clock",
        tb371fc_get_ufs_embedded_ref_clock, tb371fc_set_ufs_embedded_ref_clock);
    object_class_property_set_description(oc, "ufs-embedded-ref-clock",
        "Explicit embedded PHY topology identity; actual XO, PHY AUX and "
        "PCS supplier qualification remains authoritative (default off)");
    object_class_property_add_bool(oc, "gcc-boot-configured",
                                    tb371fc_get_gcc_boot,
                                    tb371fc_set_gcc_boot);
    object_class_property_set_description(oc, "gcc-boot-configured",
        "Initialize GCC for direct Linux entry (default on); off for cold "
        "register tests, not a firmware boot implementation");
    object_class_property_add(oc, "bootstrap-fabric-hz", "uint64",
                               tb371fc_get_fabric_hz, tb371fc_set_fabric_hz,
                               NULL, NULL);
    object_class_property_set_description(oc, "bootstrap-fabric-hz",
        "Explicit temporary AHB parent frequency (default 100 MHz), "
        "not a measured SM8250 fabric rate");
}

static const TypeInfo tb371fc_machine_type = {
    .name = TYPE_TB371FC_MACHINE,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(TB371FCMachineState),
    .instance_init = tb371fc_instance_init,
    .instance_finalize = tb371fc_instance_finalize,
    .class_init = tb371fc_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { TYPE_TARGET_AARCH64_MACHINE },
        { TYPE_SMCCC_PROVIDER },
        { }
    },
};

static void tb371fc_register_types(void)
{
    type_register_static(&tb371fc_machine_type);
}

type_init(tb371fc_register_types)
