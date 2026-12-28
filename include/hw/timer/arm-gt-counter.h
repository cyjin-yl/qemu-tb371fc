/*
 * Arm Generic Timer counter and deadline conversion.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_TIMER_ARM_GT_COUNTER_H
#define HW_TIMER_ARM_GT_COUNTER_H

#include "qemu/timer.h"

/*
 * Exact mode requires 0 < frequency <= 1 GHz, checked at realization.
 * The time origin is QEMU_CLOCK_VIRTUAL zero. CNTFRQ is a software
 * annotation and must never be passed here instead of the clock property.
 */
static inline uint64_t arm_gt_ns_to_ticks(uint64_t ns, uint64_t frequency,
                                         bool exact)
{
    if (exact) {
        uint64_t seconds = ns / NANOSECONDS_PER_SECOND;
        uint64_t subsec = ns % NANOSECONDS_PER_SECOND;

        /*
         * Split off whole seconds to keep the division native-width.
         * The fractional product is below 10^18 and the count is <= ns.
         */
        return seconds * frequency +
               subsec * frequency / NANOSECONDS_PER_SECOND;
    }
    return ns / (NANOSECONDS_PER_SECOND > frequency ?
                 NANOSECONDS_PER_SECOND / frequency : 1);
}

/*
 * First virtual nanosecond at which the count reaches ticks. Rounding up
 * is essential: a rounded-down expiry may repeatedly re-arm in the past.
 * A deadline beyond QEMUTimer's signed range is saturated, as in the
 * legacy Arm CPU timer.
 */
static inline int64_t arm_gt_ticks_to_ns(uint64_t ticks, uint64_t frequency,
                                         bool exact)
{
    uint64_t seconds, remainder, ns;

    if (!exact) {
        uint64_t period = NANOSECONDS_PER_SECOND > frequency ?
                          NANOSECONDS_PER_SECOND / frequency : 1;
        return ticks > INT64_MAX / period ? INT64_MAX : ticks * period;
    }
    seconds = ticks / frequency;
    if (seconds > INT64_MAX / NANOSECONDS_PER_SECOND) {
        return INT64_MAX;
    }
    /*
     * The rounded numerator fits in 10^18. The last partial second can
     * exceed INT64_MAX by at most 1 s, so clamp after unsigned addition.
     */
    remainder = ticks % frequency;
    ns = seconds * NANOSECONDS_PER_SECOND +
         DIV_ROUND_UP(remainder * NANOSECONDS_PER_SECOND, frequency);
    return MIN(ns, (uint64_t)INT64_MAX);
}

#endif
