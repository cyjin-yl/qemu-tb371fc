/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Defensive accessors for the GENI controller state that reference endpoints
 * cross-check in post_load().  See geni-reference-bus.h.
 */
#include "qemu/osdep.h"
#include "hw/i2c/geni-reference-bus.h"
#include "hw/i2c/i2c.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "qapi/error.h"

static bool geni_ref_get_bool(Object *obj, const char *name, bool *out)
{
    Error *err = NULL;
    bool value;

    if (!object_property_find(obj, name)) {
        return false;
    }
    value = object_property_get_bool(obj, name, &err);
    if (err) {
        error_free(err);
        return false;
    }
    *out = value;
    return true;
}

static bool geni_ref_get_uint(Object *obj, const char *name, uint64_t *out)
{
    Error *err = NULL;
    uint64_t value;

    if (!object_property_find(obj, name)) {
        return false;
    }
    value = object_property_get_uint(obj, name, &err);
    if (err) {
        error_free(err);
        return false;
    }
    *out = value;
    return true;
}

bool geni_reference_bus_state(DeviceState *slave, GeniReferenceBusState *out)
{
    BusState *bus = qdev_get_parent_bus(slave);
    Object *controller;

    if (!bus || !bus->parent) {
        return false;
    }
    controller = OBJECT(bus->parent);
    if (!object_dynamic_cast(controller, TYPE_QCOM_SM8250_GENI_I2C)) {
        return false;
    }
    return geni_ref_get_bool(controller, "bus-held", &out->bus_held) &&
           geni_ref_get_bool(controller, "read-phase", &out->read_phase) &&
           geni_ref_get_uint(controller, "rx-progress", &out->rx_progress) &&
           geni_ref_get_uint(controller, "tx-progress", &out->tx_progress);
}
