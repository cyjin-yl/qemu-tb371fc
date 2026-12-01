/*
 * SM8250 UFS ICE digital reference and optional QTI raw-key SCM service.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Driver contract: tem423/android_kernel_lenovo_tb371fc
 * 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1, crypto-qti-{common,tz}.c.
 * The virtual 3.2 identity and self-test timing are not silicon samples.
 * No OEM wrapped-key format, TEE root key, RPMB or secure isolation is modeled.
 */

#define QCOM_UFS_ICE_VERSION       0x03020000
#define QCOM_UFS_ICE_ADV_MASK      0x0d807100
#define QCOM_UFS_ICE_IRQ_MASK      0x44
#define QCOM_UFS_ICE_BIST_BUSY     0xf0000000
#define QCOM_UFS_ICE_BIST_NS       50000
#define QCOM_UFS_CRYPTO_BASE       0x1000
#define QCOM_UFS_CRYPTO_SLOTS      16

/*
 * crypto_qti_debug()/ice_dump_test_bus() in the pinned vendor common driver
 * select fifteen top-level buses and sixteen stream-1 sub-buses. No internal
 * test-bus producer is connected to this digital reference. Keep the selector
 * real and readable without inventing silicon instrumentation or key data.
 */
static bool qcom_ufs_ice_test_bus_valid(uint32_t value)
{
    if (value == 0) {
        return true;
    }
    if (!(value & 1) || (value & ~UINT32_C(0xf00f0001))) {
        return false;
    }
    return (value >> 28) == 0xd || !(value & UINT32_C(0x000f0000));
}

/* Exact diagnostic words consumed by crypto_qti_debug(), not a RAZ window.
 * Parameters, stream counters and syndromes have no modeled silicon producer.
 * They are explicitly inactive reference observations, not physical samples or
 * evidence that a failed UFS/crypto request succeeded. Existing functional
 * VERSION/FUSE/IRQ/BIST/ADVANCED_CONTROL registers are handled separately.
 */
static bool qcom_ufs_ice_inactive_debug_word(hwaddr offset)
{
    switch (offset) {
    case 0x0:       /* CONTROL: no global bypass path in the virtual engine. */
    case 0x4:       /* RESET: no independently asserted ICE reset control. */
    case 0x14: case 0x18: case 0x1c: case 0x20: case 0x24:
    case 0x30:      /* INVALID_CCFG_ERR_STTS */
    case 0x48:      /* NON_SEC_IRQ_CLR readback, no pending hardware source */
    case 0x50: case 0x54: case 0x58: case 0x5c:
    case 0x74:      /* BYPASS_STATUS: no pass-through of rejected crypto I/O */
    case 0x1004:    /* ENDIAN_SWAP: byte order is implemented by the engine. */
        return true;
    default:
        return !(offset & 3) &&
            ((offset >= 0x1100 && offset <= 0x1134) ||
             (offset >= 0x1200 && offset <= 0x1234));
    }
}

static void qcom_ufs_ice_wipe(void *data, size_t length)
{
    volatile uint8_t *p = data;

    while (length--) {
        *p++ = 0;
    }
}

static bool qcom_ufs_ice_can_run(QcomSm8250UfsState *s)
{
    return s->ufs.params.crypto && qcom_ufs_host_running(s) &&
           clock_get_hz(s->ice_clk) &&
           (s->ice_adv_ctrl & QCOM_UFS_ICE_ADV_MASK) == QCOM_UFS_ICE_ADV_MASK;
}

static bool qcom_ufs_ice_operational(QcomSm8250UfsState *s)
{
    return qcom_ufs_ice_can_run(s) && s->ice_bist == 0;
}

/*
 * Actual AES-XTS known-answer and decrypt test. The public test vector is
 * inherited from Christian Hergert's QEMU UFS crypto unit tests at
 * 3c43452d1475250a6b9b4c2c6520cdfdf8bc4835 (GPL-2.0-or-later).
 * This exercises the virtual engine; it is not a physical ICE BIST trace.
 */
static bool qcom_ufs_ice_self_test(void)
{
    static const char expected[] =
        "7c48dafd2cd2ac4ede0ba59a33b3a1a173a9bb7ac21ac44e90c452c998193a48";
    uint8_t key[64], plain[512], encrypted[512], recovered[512];
    uint8_t iv[16] = { 0 };
    QCryptoCipher *cipher = NULL;
    Error *err = NULL;
    g_autofree char *digest = NULL;
    bool passed = false;
    unsigned i;

    for (i = 0; i < sizeof(key); i++) {
        key[i] = i * 3 + 1;
    }
    for (i = 0; i < sizeof(plain); i++) {
        plain[i] = i * 29 + 7;
    }
    cipher = qcrypto_cipher_new(QCRYPTO_CIPHER_ALGO_AES_256,
                                QCRYPTO_CIPHER_MODE_XTS,
                                key, sizeof(key), &err);
    if (!cipher ||
        qcrypto_cipher_setiv(cipher, iv, sizeof(iv), &err) < 0 ||
        qcrypto_cipher_encrypt(cipher, plain, encrypted,
                                sizeof(plain), &err) < 0) {
        goto out;
    }
    digest = g_compute_checksum_for_data(G_CHECKSUM_SHA256, encrypted,
                                         sizeof(encrypted));
    if (strcmp(digest, expected) ||
        qcrypto_cipher_setiv(cipher, iv, sizeof(iv), &err) < 0 ||
        qcrypto_cipher_decrypt(cipher, encrypted, recovered,
                                sizeof(recovered), &err) < 0) {
        goto out;
    }
    passed = !memcmp(plain, recovered, sizeof(plain));
out:
    if (cipher) {
        qcrypto_cipher_free(cipher);
    }
    error_free(err);
    qcom_ufs_ice_wipe(key, sizeof(key));
    qcom_ufs_ice_wipe(plain, sizeof(plain));
    qcom_ufs_ice_wipe(encrypted, sizeof(encrypted));
    qcom_ufs_ice_wipe(recovered, sizeof(recovered));
    return passed;
}

static void qcom_ufs_update_ice(QcomSm8250UfsState *s)
{
    bool can_run;

    if (!s->initialized) {
        return;
    }
    can_run = qcom_ufs_ice_can_run(s);
    if (!can_run) {
        timer_del(s->ice_timer);
        if ((s->ice_adv_ctrl & QCOM_UFS_ICE_ADV_MASK) !=
            QCOM_UFS_ICE_ADV_MASK) {
            s->ice_bist = QCOM_UFS_ICE_BIST_BUSY;
        }
    } else if (s->ice_bist == QCOM_UFS_ICE_BIST_BUSY &&
               !timer_pending(s->ice_timer)) {
        timer_mod(s->ice_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  QCOM_UFS_ICE_BIST_NS);
    }
    /*
     * HCE records the guest request. Readiness also depends on the actual
     * engine, clock and completed software self-test. Clock gating preserves
     * keys but prevents new encrypted requests from being admitted.
     */
    s->ufs.crypto.general_enable = can_run && s->ice_bist == 0 &&
        FIELD_EX32(s->ufs.reg.hce, HCE, HCE) &&
        FIELD_EX32(s->ufs.reg.hce, HCE, CGE);
}

static void qcom_ufs_ice_bist_complete(void *opaque)
{
    QcomSm8250UfsState *s = opaque;

    if (qcom_ufs_ice_can_run(s)) {
        s->ice_bist = qcom_ufs_ice_self_test() ? 0 : 1;
    }
    qcom_ufs_update_ice(s);
}

static MemTxResult qcom_ufs_ice_read(void *opaque, hwaddr offset,
                                   uint64_t *value, unsigned size,
                                   MemTxAttrs attrs)
{
    QcomSm8250UfsState *s = opaque;

    *value = 0;
    if (!s->ufs.params.crypto || !qcom_ufs_host_accessible(s)) {
        return MEMTX_ERROR;
    }
    switch (offset) {
    case 0x8:
        *value = QCOM_UFS_ICE_VERSION;
        break;
    case 0x10:
        /* No fuse disables the explicitly selected virtual engine. */
        break;
    case 0x40:
        /* No external non-secure ICE error source is currently modeled. */
        break;
    case 0x44:
        *value = s->ice_irq_mask;
        break;
    case 0x70:
        *value = s->ice_bist;
        break;
    case 0x1000:
        *value = s->ice_adv_ctrl;
        break;
    case 0x1010:
        *value = s->ice_test_bus_ctrl;
        break;
    case 0x1014:
        /* Selected internal test-bus inputs have no attached producer. */
        break;
    default:
        if (qcom_ufs_ice_inactive_debug_word(offset)) {
            qemu_log_mask(LOG_UNIMP,
                          "sm8250-ufs-ice: inactive reference debug word 0x%"
                          HWADDR_PRIx "\n", offset);
            break;
        }
        qemu_log_mask(LOG_UNIMP, "sm8250-ufs-ice: unsupported read 0x%"
                      HWADDR_PRIx "\n", offset);
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static MemTxResult qcom_ufs_ice_write(void *opaque, hwaddr offset,
                                    uint64_t value, unsigned size,
                                    MemTxAttrs attrs)
{
    QcomSm8250UfsState *s = opaque;

    if (!s->ufs.params.crypto || !qcom_ufs_host_accessible(s)) {
        return MEMTX_ERROR;
    }
    switch (offset) {
    case 0x44:
        if (value & ~QCOM_UFS_ICE_IRQ_MASK) {
            return MEMTX_ERROR;
        }
        s->ice_irq_mask = value;
        break;
    case 0x1000:
        if (value & ~QCOM_UFS_ICE_ADV_MASK) {
            return MEMTX_ERROR;
        }
        s->ice_adv_ctrl = value;
        qcom_ufs_update_ice(s);
        break;
    case 0x1010:
        if (value > UINT32_MAX || !qcom_ufs_ice_test_bus_valid(value)) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "sm8250-ufs-ice: unsupported test bus control 0x%"
                          PRIx64 "\n", value);
            return MEMTX_ERROR;
        }
        s->ice_test_bus_ctrl = value;
        break;
    default:
        qemu_log_mask(LOG_UNIMP, "sm8250-ufs-ice: unsupported write 0x%"
                      HWADDR_PRIx "\n", offset);
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps qcom_ufs_ice_ops = {
    .read_with_attrs = qcom_ufs_ice_read,
    .write_with_attrs = qcom_ufs_ice_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4, .valid.max_access_size = 4,
    .valid.unaligned = false,
};

/* SCM uses physical RAM addresses, not the UFS IOMMU address space. */
static bool qcom_ufs_scm_read_ram(uint64_t address, void *data, size_t length)
{
    MemoryRegionSection section;
    bool valid;

    if (!length || address > UINT64_MAX - length) {
        return false;
    }
    section = memory_region_find(get_system_memory(), address, length);
    if (!section.mr) {
        return false;
    }
    valid = memory_region_is_ram(section.mr) &&
            int128_ge(section.size, int128_make64(length));
    memory_region_unref(section.mr);
    return valid &&
        address_space_read(&address_space_memory, address,
                           MEMTXATTRS_UNSPECIFIED, data, length) == MEMTX_OK;
}

static bool qcom_ufs_scm_available(QcomSm8250UfsState *s, uint32_t function)
{
    switch (function) {
    case 0xc2000601:
    case 0x82000601:
    case 0x42000601:
    case 0x02000601:
        return true;
    case 0x42001005:
    case 0x02001005:
    case 0x42001006:
    case 0x02001006:
        return s->scm_raw_key_reference;
    default:
        return false;
    }
}

static bool qcom_ufs_scm_call(Object *provider, uint64_t regs[8],
                              bool aarch64)
{
    QcomSm8250UfsState *s = QCOM_SM8250_UFS(provider);
    uint64_t args[6] = { regs[2], regs[3], regs[4], regs[5], 0, 0 };
    uint8_t key[64] = { 0 }, extra[24] = { 0 };
    uint64_t info = regs[1];
    uint32_t function = regs[0];
    uint32_t unit_size;
    int64_t result = -1; /* QTI SCM unsupported */
    uint64_t ret1 = 0;
    bool wide = function & UINT32_C(0x40000000);
    Error *err = NULL;
    unsigned i;

    if (!s->ufs.params.crypto || regs[0] != function ||
        (wide && !aarch64)) {
        return false;
    }
    switch (function) {
    case 0xc2000601: /* Initial SCM64 discovery is atomic. */
    case 0x82000601:
    case 0x42000601:
    case 0x02000601:
        if (info != 1 || args[0] > UINT32_MAX) {
            result = -2;
        } else {
            result = 0;
            ret1 = qcom_ufs_scm_available(s, args[0]);
        }
        goto out;
    case 0x42001005:
    case 0x02001005:
    case 0x42001006:
    case 0x02001006:
        break;
    default:
        return false;
    }
    if (!s->scm_raw_key_reference) {
        goto out;
    }
    if (!wide) {
        for (i = 0; i < 4; i++) {
            if (args[i] > UINT32_MAX) {
                result = -2;
                goto out;
            }
        }
    }
    if ((function & 0xff) == 6) {
        if (info != 2 || args[0] >= s->ufs.crypto.num_slots ||
            args[1] != 10) {
            result = -2;
            goto out;
        }
        result = ufs_crypto_evict_slot(&s->ufs, args[0], &err) ? 0 : -2;
        goto out;
    }
    if (info != 0x86 || args[0] >= s->ufs.crypto.num_slots ||
        args[2] != sizeof(key) ||
        !qcom_ufs_scm_read_ram(regs[5], extra, wide ? 24 : 12)) {
        result = -2;
        goto out;
    }
    for (i = 0; i < 3; i++) {
        args[3 + i] = wide ? ldq_le_p(extra + i * 8) :
                            ldl_le_p(extra + i * 4);
    }
    if (args[3] != 3 || (args[4] != 1 && args[4] != 8) ||
        args[5] != 10) {
        result = -2;
        goto out;
    }
    if (!qcom_ufs_ice_operational(s)) {
        result = -12; /* QTI SCM busy; no key has been read or changed. */
        goto out;
    }
    if (!qcom_ufs_scm_read_ram(args[1], key, sizeof(key))) {
        result = -2;
        goto out;
    }
    /*
     * Explicit raw-only service contract: the pinned guest converts each
     * u32 to big endian before SCM. The wire ABI has no wrapped/raw flag.
     * This mode must not be used to interpret unknown OEM key envelopes.
     */
    for (i = 0; i < sizeof(key); i += 4) {
        uint32_t word = ldl_be_p(key + i);
        stl_le_p(key + i, word);
    }
    unit_size = args[4] == 1 ? 512 : 4096;
    result = ufs_crypto_program_raw_slot(&s->ufs, args[0], key, sizeof(key),
                                         unit_size, &err) ? 0 : -2;
out:
    error_free(err);
    qcom_ufs_ice_wipe(key, sizeof(key));
    qcom_ufs_ice_wipe(extra, sizeof(extra));
    regs[0] = result;
    regs[1] = ret1;
    regs[2] = 0;
    regs[3] = 0;
    return true;
}
