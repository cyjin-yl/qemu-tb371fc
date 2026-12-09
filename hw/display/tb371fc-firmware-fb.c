/*
 * TB371FC inherited firmware framebuffer display.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Observe the existing mainline-port /chosen/framebuffer@9c000000 RAM.
 * This has no guest registers, framebuffer allocation, DT mutation or
 * synthetic logo. It makes guest-produced a8r8g8b8 pixels visible through
 * QEMU's normal console and QMP screendump. DPU/DSI and Adreno execution
 * remain separate devices and are not implemented by this display.
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/display/tb371fc-firmware-fb.h"
#include "qom/object.h"
#include "ui/console.h"
#include "framebuffer.h"

OBJECT_DECLARE_SIMPLE_TYPE(TB371FCFirmwareFBState, TB371FC_FIRMWARE_FB)

struct TB371FCFirmwareFBState {
    SysBusDevice parent_obj;
    MemoryRegion *ram;
    uint64_t ram_base;
    uint64_t framebuffer_base;
    MemoryRegionSection section;
    QemuConsole *con;
    bool invalidate;
};

static void tb371fc_firmware_fb_draw(void *opaque, uint8_t *dest,
                                    const uint8_t *src, int width,
                                    int deststep)
{
    for (int x = 0; x < width; x++) {
        /* The DT declares little-endian a8r8g8b8; console RGB is native. */
        stl_he_p(dest, ldl_le_p(src) & 0x00ffffff);
        src += 4;
        dest += deststep;
    }
}

static void tb371fc_firmware_fb_invalidate(void *opaque)
{
    TB371FCFirmwareFBState *s = opaque;

    s->invalidate = true;
}

static bool tb371fc_firmware_fb_update(void *opaque)
{
    TB371FCFirmwareFBState *s = opaque;
    DisplaySurface *surface = qemu_console_surface(s->con);
    int first = 0, last = 0;

    framebuffer_update_display(surface, &s->section,
        TB371FC_FIRMWARE_FB_WIDTH, TB371FC_FIRMWARE_FB_HEIGHT,
        TB371FC_FIRMWARE_FB_STRIDE, surface_stride(surface), 4,
        s->invalidate, tb371fc_firmware_fb_draw, NULL, &first, &last);
    s->invalidate = false;
    if (first >= 0) {
        qemu_console_update(s->con, 0, first,
                            TB371FC_FIRMWARE_FB_WIDTH, last - first + 1);
    }
    return true;
}

static const GraphicHwOps tb371fc_firmware_fb_ops = {
    .invalidate = tb371fc_firmware_fb_invalidate,
    .gfx_update = tb371fc_firmware_fb_update,
};

static void tb371fc_firmware_fb_realize(DeviceState *dev, Error **errp)
{
    TB371FCFirmwareFBState *s = TB371FC_FIRMWARE_FB(dev);
    uint64_t offset;

    if (!s->ram || !memory_region_is_ram(s->ram) ||
        s->framebuffer_base < s->ram_base ||
        s->framebuffer_base & 0xfff) {
        error_setg(errp, "firmware framebuffer requires a page-aligned base inside the board RAM region");
        return;
    }
    offset = s->framebuffer_base - s->ram_base;
    if (offset > memory_region_size(s->ram) ||
        TB371FC_FIRMWARE_FB_REGION > memory_region_size(s->ram) - offset) {
        error_setg(errp, "firmware framebuffer region 0x%" HWADDR_PRIx64 "..0x%" HWADDR_PRIx64
                   " must be inside RAM (TB371FC requires at least -m 512M)",
                   (hwaddr)s->framebuffer_base,
                   (hwaddr)(s->framebuffer_base + TB371FC_FIRMWARE_FB_REGION));
        return;
    }

    framebuffer_update_memory_section(&s->section, s->ram, offset,
        TB371FC_FIRMWARE_FB_HEIGHT, TB371FC_FIRMWARE_FB_STRIDE);
    if (!s->section.mr) {
        error_setg(errp, "firmware framebuffer RAM is not contiguous");
        return;
    }
    s->con = qemu_graphic_console_create(dev, 0, &tb371fc_firmware_fb_ops, s);
    qemu_console_resize(s->con, TB371FC_FIRMWARE_FB_WIDTH,
                         TB371FC_FIRMWARE_FB_HEIGHT);
    s->invalidate = true;
}

static void tb371fc_firmware_fb_unrealize(DeviceState *dev)
{
    TB371FCFirmwareFBState *s = TB371FC_FIRMWARE_FB(dev);

    if (s->con) {
        qemu_graphic_console_close(s->con);
        s->con = NULL;
    }
    if (s->section.mr) {
        memory_region_set_log(s->section.mr, false, DIRTY_MEMORY_VGA);
        memory_region_unref(s->section.mr);
        s->section.mr = NULL;
    }
}

static const Property tb371fc_firmware_fb_properties[] = {
    DEFINE_PROP_LINK("ram", TB371FCFirmwareFBState, ram,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_UINT64("ram-base", TB371FCFirmwareFBState, ram_base, 0),
    DEFINE_PROP_UINT64("framebuffer-base", TB371FCFirmwareFBState,
                       framebuffer_base, TB371FC_FIRMWARE_FB_BASE),
};

static void tb371fc_firmware_fb_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "TB371FC existing firmware framebuffer display";
    dc->realize = tb371fc_firmware_fb_realize;
    dc->unrealize = tb371fc_firmware_fb_unrealize;
    dc->user_creatable = false;
    set_bit(DEVICE_CATEGORY_DISPLAY, dc->categories);
    device_class_set_props(dc, tb371fc_firmware_fb_properties);
    /*
     * No guest-visible state: guest RAM already migrates normally. The
     * surface is a disposable view and the destination starts invalidated.
     * A machine reset must not clear or rewrite the inherited framebuffer.
     */
}

static const TypeInfo tb371fc_firmware_fb_info = {
    .name = TYPE_TB371FC_FIRMWARE_FB,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(TB371FCFirmwareFBState),
    .class_init = tb371fc_firmware_fb_class_init,
};

static void tb371fc_firmware_fb_register_types(void)
{
    type_register_static(&tb371fc_firmware_fb_info);
}

type_init(tb371fc_firmware_fb_register_types)
