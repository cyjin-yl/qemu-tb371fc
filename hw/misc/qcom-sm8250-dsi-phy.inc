/* SPDX-License-Identifier: GPL-2.0-only */
/* Opt-in Linux 7nm v4.1 DPHY digital lifecycle. See dsi-phy-mainline.md. */

static bool dsi_powered(QcomSm8250DsiPllState *s);
static void dsi_cancel(QcomSm8250DsiPllState *s, unsigned bank);
static void dsi_publish(QcomSm8250DsiPllState *s, bool propagate);
static void dsi_schedule(QcomSm8250DsiPllState *s);
static void dsi_bias_update(QcomSm8250DsiPllState *s, unsigned bank);

static bool dsi_mainline_complete(QcomSm8250DsiPllState *s, unsigned bank)
{
    unsigned i, base = bank * DSI_PLL_WORDS_PER_BANK;

    for (i = 0; i < ARRAY_SIZE(dsi_mainline_required); i++) {
        if (!s->written[base + dsi_register(dsi_mainline_required[i])]) {
            return false;
        }
    }
    if (dsi_value(dsi_bank(s, bank), PLL_SSC_CTRL)) {
        for (i = PLL_SSC_STEP_LOW; i <= PLL_SSC_ADJ_HIGH; i += 4) {
            if (!s->written[base + dsi_register(i)]) {
                return false;
            }
        }
    }
    return true;
}

static bool dsi_mainline_recipe(const uint32_t *regs)
{
    unsigned i;

    for (i = 0; i < DSI_PLL_WORDS_PER_BANK; i++) {
        const DsiPllRegister *r = &dsi_pll_registers[i];

        /* Fields omitted by the mainline write sequence cannot accept
         * arbitrary programming. Permit this model's zero reset value or the
         * already source-qualified vendor initialization value. The latter
         * preserves an explicit U1 handoff before mainline changes its subset.
         */
        if ((regs[i] & ~r->write_mask) ||
            (r->rule == DSI_RULE_FIXED && regs[i] &&
             regs[i] != r->recipe_value)) {
            return false;
        }
    }
    for (i = 0; i < ARRAY_SIZE(dsi_mainline_required); i++) {
        int id = dsi_register(dsi_mainline_required[i]);
        const DsiPllRegister *r = &dsi_pll_registers[id];

        if (regs[id] & ~r->write_mask ||
            (r->rule == DSI_RULE_FIXED && regs[id] != r->recipe_value)) {
            return false;
        }
    }
    /* This extension qualifies the mainline v4.1 DPHY path only. */
    return !dsi_value(regs, PHY_GLBL) &&
           dsi_value(regs, PLL_CMODE1) == 0x10 &&
           dsi_rate_recipe(regs) && dsi_ssc_recipe(regs);
}

static bool dsi_selected_recipe(QcomSm8250DsiPllState *s,
                                 const uint32_t *regs)
{
    return s->mainline_phy_reference ? dsi_mainline_recipe(regs) :
                                      dsi_recipe(regs);
}

static int dsi_phy_register(unsigned offset)
{
    unsigned i;

    for (i = 0; i < ARRAY_SIZE(dsi_phy_registers); i++) {
        if (dsi_phy_registers[i].offset == offset) {
            return i;
        }
    }
    return -1;
}

static bool dsi_phy_word(QcomSm8250DsiPllState *s, unsigned bank,
                         unsigned offset, unsigned expected)
{
    int id = dsi_phy_register(offset);
    unsigned n;

    assert(id >= 0);
    n = bank * DSI_PHY_WORDS_PER_BANK + id;
    return s->phy_written[n] && s->phy_regs[n] == expected;
}

static bool dsi_phy_supplied(QcomSm8250DsiPllState *s, unsigned bank)
{
    return s->mainline_phy_reference && dsi_powered(s) &&
           !s->phy_reset[bank] &&
           clock_get(s->input[0]) == CLOCK_PERIOD_FROM_HZ(DSI_XO_HZ);
}

static bool dsi_phy_ready(QcomSm8250DsiPllState *s, unsigned bank)
{
    const uint32_t *regs = dsi_bank(s, bank);
    unsigned i;
    bool low_rate;
    static const uint8_t tx[] = { 0x40, 0x40, 0x40, 0x46, 0x41 };

    if (!dsi_phy_supplied(s, bank) || !s->refgen_ready[bank] ||
        !s->written[bank * DSI_PLL_WORDS_PER_BANK + dsi_register(PHY_CTRL0)] ||
        !s->written[bank * DSI_PLL_WORDS_PER_BANK + dsi_register(PHY_CTRL2)] ||
        dsi_value(regs, PHY_CTRL0) != 0x7f ||
        dsi_value(regs, PHY_CTRL2) != 0x40 ||
        dsi_value(regs, PHY_GLBL) ||
        !dsi_phy_word(s, bank, 0x034, 0x21) ||
        !dsi_phy_word(s, bank, 0x038, 0x84) ||
        !dsi_phy_word(s, bank, 0x0a0, 0x1f) ||
        !dsi_phy_word(s, bank, 0x110, 0x5c) ||
        !dsi_phy_word(s, bank, 0x0ec, 0x88) ||
        !dsi_phy_word(s, bank, 0x100, 0x55) ||
        !dsi_phy_word(s, bank, 0x104, 0) ||
        !dsi_phy_word(s, bank, 0x10c, 0)) {
        return false;
    }
    if (s->reference_phy_revision == 0x20 &&
        !dsi_phy_word(s, bank, 0x114, 4)) {
        return false;
    }
    low_rate = dsi_phy_word(s, bank, 0x020, 0x53);
    if ((!low_rate && !dsi_phy_word(s, bank, 0x020, 0x52)) ||
        !dsi_phy_word(s, bank, 0x0f4, low_rate ? 0x3d : 0) ||
        !dsi_phy_word(s, bank, 0x0f8, low_rate ? 0x39 : 0x3c)) {
        return false;
    }
    /* Timing registers carry guest-calculated values, not a panel preset. */
    for (i = 0xb4; i <= 0xe8; i += 4) {
        if (!s->phy_written[bank * DSI_PHY_WORDS_PER_BANK +
                            dsi_phy_register(i)]) {
            return false;
        }
    }
    if (!dsi_phy_word(s, bank, 0xb4, 0) ||
        !dsi_phy_word(s, bank, 0xd8, 2) ||
        !dsi_phy_word(s, bank, 0xdc, 4) ||
        !dsi_phy_word(s, bank, 0xe0, 0)) {
        return false;
    }
    for (i = 0; i < 5; i++) {
        unsigned lane = 0x200 + i * 0x80;

        if (!dsi_phy_word(s, bank, lane, 0) ||
            !dsi_phy_word(s, bank, lane + 4, 0) ||
            !dsi_phy_word(s, bank, lane + 8, i == 4 ? 0x8a : 0x0a) ||
            !dsi_phy_word(s, bank, lane + 0x10, 0) ||
            !dsi_phy_word(s, bank, lane + 0x14, i == 0 ? 3 : 0) ||
            !dsi_phy_word(s, bank, lane + 0x18, tx[i])) {
            return false;
        }
    }
    return true;
}

static void dsi_phy_refresh(QcomSm8250DsiPllState *s, unsigned bank)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (!dsi_phy_supplied(s, bank)) {
        s->refgen_ready[bank] = 0;
        s->refgen_deadline[bank] = -1;
    } else if (!s->refgen_ready[bank] && s->refgen_deadline[bank] < 0 &&
               now >= 0 && now <= INT64_MAX - DSI_LOCK_NS) {
        /* Explicit digital reference policy: 64 continuous XO cycles. */
        s->refgen_deadline[bank] = now + DSI_LOCK_NS;
    }
}

/* One provider-owned host reset input serves both reference profiles.  The
 * legacy PLL retains raw words; the mainline PHY resets its digital banks. */
static void dsi_phy_reset(void *opaque, int bank, int level)
{
    QcomSm8250DsiPllState *s = opaque;

    assert(bank >= 0 && bank < DSI_PLL_BANKS);
    if (s->phy_reset[bank] == !!level) {
        return;
    }
    s->phy_reset[bank] = !!level;
    if (!s->ready) {
        return;
    }
    if (level) {
        memset(s->written + bank * DSI_PLL_WORDS_PER_BANK, 0,
               DSI_PLL_WORDS_PER_BANK);
        if (s->mainline_phy_reference) {
            memset(dsi_bank(s, bank), 0,
                   DSI_PLL_WORDS_PER_BANK * sizeof(s->regs[0]));
            memset(s->phy_regs + bank * DSI_PHY_WORDS_PER_BANK, 0,
                   DSI_PHY_WORDS_PER_BANK);
            memset(s->phy_written + bank * DSI_PHY_WORDS_PER_BANK, 0,
                   DSI_PHY_WORDS_PER_BANK);
        }
        dsi_cancel(s, bank);
        s->bias_settled[bank] = 0;
        s->bias_deadline[bank] = -1;
    }
    /* Release can resume bias qualification, not restore a canceled lock. */
    dsi_bias_update(s, bank);
    dsi_phy_refresh(s, bank);
    dsi_publish(s, true);
    dsi_schedule(s);
}

static MemTxResult dsi_phy_read(void *opaque, hwaddr address, uint64_t *value,
                                unsigned size, MemTxAttrs attrs)
{
    QcomDsiPllWindow *w = opaque;
    QcomSm8250DsiPllState *s = w->state;
    int id = dsi_phy_register(w->offset);

    *value = 0;
    if (size != 4 || address || !s->mainline_phy_reference || id < 0) {
        return MEMTX_ERROR;
    }
    if (w->offset == 0) {
        *value = s->reference_phy_revision;
    } else if (w->offset == 0x140) {
        *value = dsi_phy_supplied(s, w->bank) && s->refgen_ready[w->bank];
    } else {
        *value = s->phy_regs[w->bank * DSI_PHY_WORDS_PER_BANK + id];
    }
    return MEMTX_OK;
}

static MemTxResult dsi_phy_write(void *opaque, hwaddr address, uint64_t value,
                                 unsigned size, MemTxAttrs attrs)
{
    QcomDsiPllWindow *w = opaque;
    QcomSm8250DsiPllState *s = w->state;
    int id = dsi_phy_register(w->offset);
    unsigned n = w->bank * DSI_PHY_WORDS_PER_BANK + id;

    if (size != 4 || address || !s->mainline_phy_reference || id < 0 ||
        !dsi_phy_registers[id].write_mask ||
        (value & ~(uint64_t)dsi_phy_registers[id].write_mask)) {
        return MEMTX_ERROR;
    }
    if (!s->phy_reset[w->bank]) {
        s->phy_regs[n] = value;
        s->phy_written[n] = dsi_phy_supplied(s, w->bank);
    }
    dsi_publish(s, true);
    return MEMTX_OK;
}

static const MemoryRegionOps dsi_phy_ops = {
    .read_with_attrs = dsi_phy_read,
    .write_with_attrs = dsi_phy_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static const VMStateDescription vmstate_dsi_phy_guard = {
    .name = TYPE_QCOM_SM8250_DSI_PLL "/mainline-phy-unmigratable",
    .version_id = 1,
    .minimum_version_id = 1,
    .unmigratable = true,
    .fields = (const VMStateField[]) { VMSTATE_END_OF_LIST() },
};

static void dsi_phy_release(QcomSm8250DsiPllState *s)
{
    if (s->phy_guard_registered) {
        vmstate_unregister(NULL, &vmstate_dsi_phy_guard, s);
        s->phy_guard_registered = false;
    }
    migrate_del_blocker(&s->phy_migration_blocker);
}

static bool dsi_phy_realize(QcomSm8250DsiPllState *s, Error **errp)
{
    unsigned b, i;

    if (!s->mainline_phy_reference) {
        return true;
    }
    if (!s->enabled_reference) {
        error_setg(errp, "mainline-phy-reference requires enabled-reference");
        return false;
    }
    if (s->reference_phy_revision != 0x10 && s->reference_phy_revision != 0x20) {
        error_setg(errp, "mainline PHY supports explicit revision 0x10 or 0x20");
        return false;
    }
    error_setg(&s->phy_migration_blocker,
               "mainline DSI PHY lifecycle migration and snapshots unsupported");
    if (migrate_add_blocker(&s->phy_migration_blocker, errp) < 0) {
        return false;
    }
    if (vmstate_register(NULL, 0, &vmstate_dsi_phy_guard, s) < 0) {
        error_setg(errp, "cannot register mainline DSI PHY incoming guard");
        dsi_phy_release(s);
        return false;
    }
    s->phy_guard_registered = true;
    assert(ARRAY_SIZE(dsi_phy_registers) == DSI_PHY_WORDS_PER_BANK);
    for (b = 0; b < DSI_PLL_BANKS; b++) {
        for (i = 0; i < DSI_PHY_WORDS_PER_BANK; i++) {
            unsigned n = b * DSI_PHY_WORDS_PER_BANK + i;
            QcomDsiPllWindow *w = &s->phy_windows[n];
            g_autofree char *name = g_strdup_printf("dsi-phy%u.%03x", b,
                                                    dsi_phy_registers[i].offset);

            w->state = s;
            w->bank = b;
            w->offset = dsi_phy_registers[i].offset;
            memory_region_init_io(&s->phy_iomem[n], OBJECT(s), &dsi_phy_ops,
                                  w, name, 4);
            memory_region_add_subregion(&s->container[b], w->offset,
                                         &s->phy_iomem[n]);
        }
    }
    return true;
}
