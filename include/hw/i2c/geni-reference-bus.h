/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Controller-side state that a GENI reference endpoint cross-checks against
 * its own while validating an incoming migration stream.
 *
 * post_load() sees whatever topology the stream is being loaded into, and a
 * stream built on the GENI controller may be loaded where this endpoint sits
 * on a plain I2C bus, or before the controller has been deserialised.  The
 * properties must therefore be probed defensively: an absent or mistyped
 * property is a stream this endpoint cannot vouch for, which is a rejected
 * migration, not an abort() in the monitor.
 */
#ifndef HW_I2C_GENI_REFERENCE_BUS_H
#define HW_I2C_GENI_REFERENCE_BUS_H

#include "hw/core/qdev.h"

typedef struct GeniReferenceBusState {
    bool bus_held;
    bool read_phase;
    uint64_t rx_progress;
    uint64_t tx_progress;
} GeniReferenceBusState;

/*
 * Fills @out when @slave hangs off a GENI I2C controller that exposes the
 * reference properties.  Returns false when it does not; callers report that
 * as an invalid stream (-EINVAL).
 */
bool geni_reference_bus_state(DeviceState *slave, GeniReferenceBusState *out);

#endif
