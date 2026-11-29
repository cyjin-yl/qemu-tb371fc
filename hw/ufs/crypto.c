/*
 * QEMU UFS inline crypto
 *
 * Copyright (c) 2026 Christian Hergert
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "crypto/cipher.h"
#include "scsi/constants.h"
#include "trace.h"
#include "ufs.h"
#include "crypto.h"

static void ufs_crypto_zeroize(void *data, size_t len)
{
    /* Volatile stores prevent the compiler from eliding key zeroization. */
    volatile uint8_t *p = data;

    while (len--) {
        *p++ = 0;
    }
}

static enum UtpOcsCodes
ufs_crypto_request_error(UfsRequest *req, enum UtpOcsCodes ocs,
                         const char *reason)
{
    req->crypto.failed = true;
    req->crypto.failure_ocs = ocs;
    trace_ufs_err_crypto_request(ocs, req->crypto.cci, reason);
    return ocs;
}

static bool
ufs_crypto_request_capability_supported(UfsHc *u,
                                        const UfsCryptoConfig *config)
{
    uint32_t capability;
    uint8_t sdus;

    if (config->capability_index >= u->crypto.num_capabilities) {
        return false;
    }

    capability = u->crypto.capability[config->capability_index];
    if ((capability & 0xff) != UFS_CRYPTO_ALGORITHM_AES_XTS ||
        ((capability >> 16) & 0xff) != UFS_CRYPTO_KEY_SIZE_256) {
        return false;
    }

    switch (config->data_unit_size) {
    case 512:
        sdus = UFS_CRYPTO_SDUS_512;
        break;
    case 4096:
        sdus = UFS_CRYPTO_SDUS_4096;
        break;
    default:
        return false;
    }

    return ((capability >> 8) & 0xff) & sdus;
}

static bool ufs_crypto_scsi_command_supported(uint8_t opcode,
                                              enum SCSIXferMode mode)
{
    switch (opcode) {
    case READ_6:
    case READ_10:
    case READ_12:
    case READ_16:
        return mode == SCSI_XFER_FROM_DEV;
    case WRITE_6:
    case WRITE_10:
    case WRITE_12:
    case WRITE_16:
        return mode == SCSI_XFER_TO_DEV;
    default:
        return false;
    }
}

static void ufs_crypto_decode_cfg_addr(UfsHc *u, uint64_t addr,
                                       unsigned *slot, unsigned *dword)
{
    uint64_t offset = addr - u->crypto.config_base;

    *slot = offset / UFS_CRYPTO_CONFIG_ENTRY_SIZE;
    *dword = offset % UFS_CRYPTO_CONFIG_ENTRY_SIZE / sizeof(uint32_t);

    assert(*slot < u->crypto.num_slots);
    assert(*dword < UFS_CRYPTO_CONFIG_DWORD_COUNT);
}

static uint8_t *ufs_crypto_staging_dword(UfsCryptoConfig *config,
                                         unsigned dword)
{
    return (uint8_t *)&config->staging + dword * sizeof(uint32_t);
}

static void ufs_crypto_deactivate_slot(UfsCryptoConfig *config)
{
    config->active = false;
    ufs_crypto_zeroize(config->key, sizeof(config->key));
    /*
     * Key dwords are architecturally write-only, so no staging copy is
     * needed.
     */
    ufs_crypto_zeroize(config->staging.crypto_key,
                       sizeof(config->staging.crypto_key));
    config->data_unit_size = 0;
    config->capability_index = 0;
    config->generation++;
}

static void ufs_crypto_reset_slot(UfsCryptoConfig *config)
{
    uint64_t generation = config->generation + 1;

    ufs_crypto_zeroize(config, sizeof(*config));
    config->generation = generation;
}

static const char *ufs_crypto_validate_config(UfsHc *u,
                                              const UfsCryptoConfig *config,
                                              uint32_t *data_unit_size)
{
    const UfsCryptoConfigEntry *entry = &config->staging;
    uint32_t capability;
    uint8_t sdus_mask;

    if (entry->crypto_capability_index >= u->crypto.num_capabilities) {
        return "capability index out of range";
    }

    capability = u->crypto.capability[entry->crypto_capability_index];
    if ((capability & 0xff) != UFS_CRYPTO_ALGORITHM_AES_XTS ||
        ((capability >> 16) & 0xff) != UFS_CRYPTO_KEY_SIZE_256) {
        return "unsupported algorithm or key size";
    }

    sdus_mask = (capability >> 8) & 0xff;
    switch (entry->data_unit_size) {
    case UFS_CRYPTO_SDUS_512:
        *data_unit_size = 512;
        break;
    case UFS_CRYPTO_SDUS_4096:
        *data_unit_size = 4096;
        break;
    default:
        return "unsupported data unit size";
    }

    if (!(sdus_mask & entry->data_unit_size)) {
        return "data unit size not advertised";
    }
    if (entry->reserved_1) {
        return "reserved DW16 bits are nonzero";
    }
    if (entry->config_enable != UFS_CRYPTO_CONFIGURATION_ENABLE) {
        return "invalid configuration enable value";
    }
    if (entry->reserved_multi_host || entry->reserved_2) {
        return "reserved DW17 bits are nonzero";
    }
    if (entry->vendor_specific[0] || entry->vendor_specific[1]) {
        return "vendor-specific fields are unsupported";
    }

    return NULL;
}

static void ufs_crypto_commit_slot(UfsHc *u, unsigned slot_index)
{
    UfsCryptoConfig *config = &u->crypto.slots[slot_index];
    const char *reason;
    uint32_t data_unit_size = 0;

    reason = ufs_crypto_validate_config(u, config, &data_unit_size);
    if (reason) {
        ufs_crypto_deactivate_slot(config);
        config->staging.config_enable &=
            ~UFS_CRYPTO_CONFIGURATION_ENABLE;
        trace_ufs_err_crypto_invalid_config(slot_index, reason);
        return;
    }

    /* MMIO and request submission are BQL-serialized; active is set last. */
    config->active = false;
    ufs_crypto_zeroize(config->key, sizeof(config->key));
    memcpy(config->key, config->staging.crypto_key, sizeof(config->key));
    ufs_crypto_zeroize(config->staging.crypto_key,
                       sizeof(config->staging.crypto_key));
    config->data_unit_size = data_unit_size;
    config->capability_index = config->staging.crypto_capability_index;
    config->generation++;
    config->active = true;

    trace_ufs_crypto_slot_activate(slot_index, config->capability_index,
                                   config->data_unit_size,
                                   config->generation);
}

bool ufs_crypto_program_raw_slot(UfsHc *u, unsigned slot,
                                 const uint8_t *key, size_t key_len,
                                 uint32_t data_unit_size, Error **errp)
{
    UfsCryptoConfig candidate = { 0 };
    UfsCryptoConfig *config;
    const char *reason;
    uint32_t validated_size;
    uint64_t generation;

    if (!u->crypto.supported || !u->crypto.slots ||
        slot >= u->crypto.num_slots) {
        error_setg(errp, "UFS crypto slot is unavailable");
        return false;
    }
    if (!key || key_len != UFS_CRYPTO_KEY_SIZE) {
        error_setg(errp, "UFS AES-256-XTS requires a 64-byte raw key");
        return false;
    }
    switch (data_unit_size) {
    case 512:
        candidate.staging.data_unit_size = UFS_CRYPTO_SDUS_512;
        break;
    case 4096:
        candidate.staging.data_unit_size = UFS_CRYPTO_SDUS_4096;
        break;
    default:
        error_setg(errp, "UFS crypto data unit size must be 512 or 4096 bytes");
        return false;
    }
    candidate.staging.config_enable = UFS_CRYPTO_CONFIGURATION_ENABLE;
    reason = ufs_crypto_validate_config(u, &candidate, &validated_size);
    if (reason) {
        error_setg(errp, "UFS raw key configuration rejected: %s", reason);
        return false;
    }

    /* Validate before replacing an old key; also allow key to alias it. */
    memcpy(candidate.staging.crypto_key, key, key_len);
    config = &u->crypto.slots[slot];
    generation = config->generation;
    ufs_crypto_zeroize(config, sizeof(*config));
    config->generation = generation;
    memcpy(&config->staging, &candidate.staging, sizeof(config->staging));
    ufs_crypto_zeroize(&candidate, sizeof(candidate));
    ufs_crypto_commit_slot(u, slot);
    return true;
}

bool ufs_crypto_evict_slot(UfsHc *u, unsigned slot, Error **errp)
{
    if (!u->crypto.supported || !u->crypto.slots ||
        slot >= u->crypto.num_slots) {
        error_setg(errp, "UFS crypto slot is unavailable");
        return false;
    }

    /* Clear staged metadata too, so an explicit eviction is migratable. */
    ufs_crypto_reset_slot(&u->crypto.slots[slot]);
    trace_ufs_crypto_slot_evict(slot, u->crypto.slots[slot].generation);
    return true;
}

bool ufs_crypto_has_slot_state(const UfsHc *u)
{
    if (!u->crypto.slots) {
        return false;
    }
    for (unsigned slot = 0; slot < u->crypto.num_slots; slot++) {
        const UfsCryptoConfig *config = &u->crypto.slots[slot];
        const uint8_t *staging = (const uint8_t *)&config->staging;

        if (config->active || config->data_unit_size ||
            config->capability_index) {
            return true;
        }
        for (size_t i = 0; i < sizeof(config->key); i++) {
            if (config->key[i]) {
                return true;
            }
        }
        for (size_t i = 0; i < sizeof(config->staging); i++) {
            if (staging[i]) {
                return true;
            }
        }
    }
    return false;
}

uint64_t ufs_crypto_reg_end(const UfsHc *u)
{
    return (uint64_t)u->crypto.config_base +
           u->crypto.num_slots * sizeof(UfsCryptoConfigEntry);
}

bool ufs_is_crypto_cfg_reg(UfsHc *u, uint64_t addr, unsigned size)
{
    uint64_t offset;
    uint64_t length;

    if (!u->crypto.supported || !u->crypto.slots || size != sizeof(uint32_t) ||
        addr % sizeof(uint32_t) || addr < u->crypto.config_base) {
        return false;
    }

    offset = addr - u->crypto.config_base;
    length = (uint64_t)u->crypto.num_slots * UFS_CRYPTO_CONFIG_ENTRY_SIZE;

    return length >= size && offset <= length - size;
}

uint32_t ufs_crypto_cfg_read(UfsHc *u, uint64_t addr)
{
    UfsCryptoConfig *config;
    unsigned slot;
    unsigned dword;

    assert(ufs_is_crypto_cfg_reg(u, addr, sizeof(uint32_t)));

    ufs_crypto_decode_cfg_addr(u, addr, &slot, &dword);
    config = &u->crypto.slots[slot];

    if (dword != UFS_CRYPTO_CONFIG_DWORD_INDEX) {
        return 0;
    }

    return config->staging.data_unit_size |
           config->staging.crypto_capability_index << 8 |
           (uint32_t)(config->staging.config_enable &
                      UFS_CRYPTO_CONFIGURATION_ENABLE) << 24;
}

void ufs_crypto_cfg_write(UfsHc *u, uint64_t addr, uint32_t data)
{
    UfsCryptoConfig *config;
    unsigned slot;
    unsigned dword;

    assert(ufs_is_crypto_cfg_reg(u, addr, sizeof(uint32_t)));

    ufs_crypto_decode_cfg_addr(u, addr, &slot, &dword);
    config = &u->crypto.slots[slot];
    trace_ufs_crypto_cfg_write(slot, dword);

    if (dword > UFS_CRYPTO_VENDOR_DWORD_INDEX) {
        return;
    }

    if (dword != UFS_CRYPTO_CONFIG_DWORD_INDEX && config->active) {
        ufs_crypto_deactivate_slot(config);
        config->staging.config_enable &=
            ~UFS_CRYPTO_CONFIGURATION_ENABLE;
        trace_ufs_crypto_slot_evict(slot, config->generation);
    }

    stl_le_p(ufs_crypto_staging_dword(config, dword), data);

    if (dword != UFS_CRYPTO_CONFIG_DWORD_INDEX) {
        return;
    }

    if (!(config->staging.config_enable &
          UFS_CRYPTO_CONFIGURATION_ENABLE)) {
        ufs_crypto_deactivate_slot(config);
        trace_ufs_crypto_slot_evict(slot, config->generation);
        return;
    }

    ufs_crypto_commit_slot(u, slot);
}

bool ufs_crypto_realize(UfsHc *u, Error **errp)
{
    if (!u->params.crypto) {
        return true;
    }

    if (!qcrypto_cipher_supports(QCRYPTO_CIPHER_ALGO_AES_256,
                                 QCRYPTO_CIPHER_MODE_XTS)) {
        error_setg(errp,
                   "UFS inline crypto requires AES-256-XTS cipher support");
        return false;
    }

    u->crypto.supported = true;
    u->crypto.config_base = UFS_CRYPTO_CONFIG_BASE;
    u->crypto.num_slots = UFS_CRYPTO_NUM_SLOTS;
    u->crypto.num_capabilities = UFS_CRYPTO_NUM_CAPABILITIES;
    u->crypto.slots = g_new0(UfsCryptoConfig, u->crypto.num_slots);

    return true;
}

void ufs_crypto_init_capabilities(UfsHc *u)
{
    UfsCryptoCapabilities ccap = { 0 };
    UfsCryptoCapability capability = {
        .algorithm_id = UFS_CRYPTO_ALGORITHM_AES_XTS,
        .sdus_mask = UFS_CRYPTO_SDUS_512 | UFS_CRYPTO_SDUS_4096,
        .key_size = UFS_CRYPTO_KEY_SIZE_256,
    };

    QEMU_BUILD_BUG_ON(UFS_CRYPTO_CONFIG_BASE % 0x100);
    QEMU_BUILD_BUG_ON(UFS_CRYPTO_CONFIG_BASE < sizeof(UfsReg));
    QEMU_BUILD_BUG_ON(UFS_CRYPTO_CONFIG_BASE <
                      UFS_MCQ_QCFGPTR * 0x200 +
                          UFS_MAX_MCQ_QNUM * sizeof(UfsMcqReg));
    QEMU_BUILD_BUG_ON(UFS_CRYPTO_CONFIG_BASE <
                      UFS_MCQ_OPR_START +
                          UFS_MAX_MCQ_QNUM * sizeof(UfsMcqOpReg));

    if (!u->crypto.supported) {
        return;
    }

    /* Board-selected geometry must fit the allocation made at realize. */
    assert(u->crypto.slots);
    assert(u->crypto.num_slots &&
           u->crypto.num_slots <= UFS_CRYPTO_NUM_SLOTS);
    assert(u->crypto.num_capabilities == UFS_CRYPTO_NUM_CAPABILITIES);
    assert(u->crypto.config_base >= sizeof(UfsReg));
    assert(!(u->crypto.config_base % 0x100));
    assert(u->crypto.config_base / 0x100 <= UINT8_MAX);
    if (u->params.mcq) {
        assert(u->crypto.config_base >= UFS_MCQ_OPR_START +
               UFS_MAX_MCQ_QNUM * sizeof(UfsMcqOpReg));
    }
    ccap.num_crypto_capabilities = u->crypto.num_capabilities;
    ccap.config_count = u->crypto.num_slots - 1;
    ccap.config_array_ptr = u->crypto.config_base / 0x100;
    u->reg.ccap = ldl_le_p(&ccap);
    u->crypto.capability[0] = ldl_le_p(&capability);
    u->reg.crypto_cap[0] = u->crypto.capability[0];
}

bool ufs_crypto_general_enabled(UfsHc *u)
{
    return u->crypto.supported && u->crypto.general_enable;
}

enum UtpOcsCodes ufs_crypto_parse_utrd(UfsRequest *req)
{
    UfsHc *u = req->hc;
    UfsCryptoConfig *config;

    req->crypto.enabled = ufs_utrd_get_crypto_enable(&req->utrd);
    if (!req->crypto.enabled) {
        return UFS_OCS_SUCCESS;
    }

    req->crypto.cci = ufs_utrd_get_cci(&req->utrd);
    req->crypto.command_type = ufs_utrd_get_command_type(&req->utrd);
    req->crypto.data_direction = ufs_utrd_get_data_direction(&req->utrd);
    req->crypto.initial_dun = ufs_utrd_get_dun(&req->utrd);
    req->crypto.next_dun = req->crypto.initial_dun;

    if (!u->crypto.supported || !FIELD_EX32(u->reg.cap, CAP, CS)) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "controller crypto unsupported");
    }
    if (!ufs_crypto_general_enabled(u)) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "controller crypto disabled");
    }
    if (req->crypto.command_type != UFS_UTP_CMD_TYPE_UFS_STORAGE) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "invalid command type");
    }
    if (req->crypto.cci >= u->crypto.num_slots) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "configuration index out of range");
    }

    config = &u->crypto.slots[req->crypto.cci];
    if (!config->active) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "configuration slot inactive");
    }
    if (!ufs_crypto_request_capability_supported(u, config)) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "unsupported slot configuration");
    }

    return UFS_OCS_SUCCESS;
}

enum UtpOcsCodes ufs_crypto_validate_upiu(UfsRequest *req)
{
    uint8_t lun;

    if (!req->crypto.enabled) {
        return UFS_OCS_SUCCESS;
    }

    if (req->req_upiu.header.trans_type != UFS_UPIU_TRANSACTION_COMMAND) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "invalid UPIU transaction type");
    }

    lun = req->req_upiu.header.lun;
    if (is_wlun(lun) || req->req_upiu.sc.cdb[0] == REPORT_LUNS) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "emulated command path unsupported");
    }
    if (lun >= UFS_MAX_LUS || !req->hc->lus[lun]) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "logical unit unavailable");
    }

    return UFS_OCS_SUCCESS;
}

enum UtpOcsCodes
ufs_crypto_prepare_scsi_request(UfsRequest *req, SCSIRequest *scsi_req)
{
    UfsHc *u = req->hc;
    UfsCryptoConfig *config;
    Error *err = NULL;
    enum SCSIXferMode mode;
    uint64_t num_data_units;
    uint32_t expected_len;
    uint8_t expected_direction;
    uint8_t expected_upiu_flags;
    uint8_t upiu_flags;

    if (!req->crypto.enabled) {
        return UFS_OCS_SUCCESS;
    }

    if (!u->crypto.supported || !FIELD_EX32(u->reg.cap, CAP, CS) ||
        !ufs_crypto_general_enabled(u)) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "controller crypto unavailable");
    }
    if (req->crypto.command_type != UFS_UTP_CMD_TYPE_UFS_STORAGE ||
        req->req_upiu.header.trans_type != UFS_UPIU_TRANSACTION_COMMAND) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "invalid command type");
    }
    if (req->crypto.cci >= u->crypto.num_slots) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "configuration index out of range");
    }

    config = &u->crypto.slots[req->crypto.cci];
    if (!config->active) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "configuration slot inactive");
    }
    if (!ufs_crypto_request_capability_supported(u, config)) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "unsupported slot configuration");
    }

    mode = scsi_req->cmd.mode;
    if (!ufs_crypto_scsi_command_supported(req->req_upiu.sc.cdb[0], mode)) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "unsupported SCSI command");
    }

    if (mode == SCSI_XFER_FROM_DEV) {
        expected_direction = UFS_UTP_DEVICE_TO_HOST >>
                             UFS_UTRD_DATA_DIRECTION_SHIFT;
        expected_upiu_flags = UFS_UPIU_CMD_FLAGS_READ;
    } else {
        expected_direction = UFS_UTP_HOST_TO_DEVICE >>
                             UFS_UTRD_DATA_DIRECTION_SHIFT;
        expected_upiu_flags = UFS_UPIU_CMD_FLAGS_WRITE;
    }

    upiu_flags = req->req_upiu.header.flags &
                 (UFS_UPIU_CMD_FLAGS_READ | UFS_UPIU_CMD_FLAGS_WRITE);
    if (req->crypto.data_direction != expected_direction ||
        upiu_flags != expected_upiu_flags) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "data direction mismatch");
    }

    expected_len = be32_to_cpu(req->req_upiu.sc.exp_data_transfer_len);
    if (scsi_req->cmd.xfer != expected_len) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "transfer length mismatch");
    }
    if (req->data_len < scsi_req->cmd.xfer) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "PRDT too short");
    }
    if (!scsi_req->cmd.xfer) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "empty crypto transfer");
    }
    if (scsi_req->cmd.xfer % config->data_unit_size) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "unaligned crypto transfer");
    }

    num_data_units = scsi_req->cmd.xfer / config->data_unit_size;
    if (num_data_units > UINT64_MAX - req->crypto.initial_dun) {
        return ufs_crypto_request_error(req, UFS_OCS_INVALID_CRYPTO_CONFIG,
                                        "data unit number overflow");
    }
    if (u->crypto.active_requests >= UFS_CRYPTO_MAX_ACTIVE_REQUESTS) {
        return ufs_crypto_request_error(req, UFS_OCS_GENERAL_CRYPTO_ERROR,
                                        "active crypto request limit reached");
    }

    req->crypto.capability_index = config->capability_index;
    req->crypto.slot_generation = config->generation;
    req->crypto.data_unit_size = config->data_unit_size;
    req->crypto.transfer_len = scsi_req->cmd.xfer;
    memcpy(req->crypto.key, config->key, sizeof(req->crypto.key));
    req->crypto.cipher = qcrypto_cipher_new(QCRYPTO_CIPHER_ALGO_AES_256,
                                             QCRYPTO_CIPHER_MODE_XTS,
                                             req->crypto.key,
                                             sizeof(req->crypto.key), &err);
    if (!req->crypto.cipher) {
        error_free(err);
        return ufs_crypto_request_error(req, UFS_OCS_GENERAL_CRYPTO_ERROR,
                                        "cipher creation failed");
    }
    req->crypto.accounted = true;
    u->crypto.active_requests++;
    trace_ufs_crypto_request_start(req->crypto.cci,
                                   req->crypto.initial_dun,
                                   req->crypto.transfer_len,
                                   req->crypto.data_unit_size,
                                   mode == SCSI_XFER_TO_DEV ? "write" : "read",
                                   req->slot,
                                   req->sq ? req->sq->sqid : -1);

    return UFS_OCS_SUCCESS;
}

void ufs_crypto_clear_request(UfsRequest *req)
{
    if (req->crypto.accounted) {
        assert(req->hc->crypto.active_requests > 0);
        req->hc->crypto.active_requests--;
    }
    if (req->crypto.bounce) {
        ufs_crypto_zeroize(req->crypto.bounce,
                           req->crypto.bounce_allocated);
        g_free(req->crypto.bounce);
    }
    qcrypto_cipher_free(req->crypto.cipher);
    ufs_crypto_zeroize(&req->crypto, sizeof(req->crypto));
}

void ufs_crypto_reset(UfsHc *u)
{
    u->crypto.general_enable = false;

    for (unsigned slot = 0; slot < u->crypto.num_slots; slot++) {
        ufs_crypto_reset_slot(&u->crypto.slots[slot]);
    }
}

void ufs_crypto_unrealize(UfsHc *u)
{
    assert(u->crypto.active_requests == 0);
    ufs_crypto_reset(u);
    if (u->crypto.slots) {
        ufs_crypto_zeroize(u->crypto.slots,
                           u->crypto.num_slots * sizeof(*u->crypto.slots));
    }
    g_clear_pointer(&u->crypto.slots, g_free);
    ufs_crypto_zeroize(&u->crypto, sizeof(u->crypto));
}
