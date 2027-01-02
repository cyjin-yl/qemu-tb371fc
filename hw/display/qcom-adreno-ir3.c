/* SPDX-License-Identifier: MIT */
/*
 * Adreno A6xx IR3 instruction execution, deliberately bounded to the forms
 * implemented below. Encoding sources: Mesa 25.1.9 freedreno/isa/ir3-cat*.xml
 * and ir3/instr-a3xx.h. Numeric/control details also follow ir3_compiler_nir.c,
 * ir3_legalize.c, ir3_a6xx.c and ir3_ra.h. Unsupported instructions are never NOPs.
 */
#include "hw/display/qcom-adreno-ir3.h"

#include <fenv.h>
#include <float.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24,
               "IR3 scalar core requires IEEE binary32 host arithmetic");

enum { F16, F32, U16, U32, S16, S32, U8, U8_32 };
enum { ROUND_ZERO, ROUND_EVEN, ROUND_POS, ROUND_NEG };
enum { MOD_FLOAT, MOD_SIGNED, MOD_BITS };

/* For functions that are cheap when the compiler knows the operation. */
#if defined(__GNUC__)
#define ALWAYS_SPECIALIZED inline __attribute__((always_inline))
#else
#define ALWAYS_SPECIALIZED inline
#endif

static uint32_t field(uint64_t word, unsigned low, unsigned count)
{
    return (word >> low) & (UINT64_MAX >> (64 - count));
}

static int64_t signed_value(uint32_t value, unsigned bits)
{
    uint64_t mask = (UINT64_C(1) << bits) - 1;
    uint64_t v = value & mask;

    return (v & (UINT64_C(1) << (bits - 1))) ?
           (int64_t)v - (INT64_C(1) << bits) : (int64_t)v;
}

static uint32_t width_mask(bool half)
{
    return half ? UINT16_MAX : UINT32_MAX;
}

static bool type_half(unsigned type)
{
    return !(type & 1);
}

static uint32_t float_bits(float value)
{
    uint32_t bits;
    memcpy(&bits, &value, sizeof(bits));
    return bits;
}

static float bits_float(uint32_t bits)
{
    float value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

/* With FTZ a denormal is a zero, as an operand and as a result. */
static uint32_t flush_float(const AdrenoIR3State *s, uint32_t bits, bool half)
{
    uint32_t exponent = half ? 0x7c00 : 0x7f800000;

    return s->float_ftz && !(bits & exponent) ?
           bits & (half ? 0x8000 : 0x80000000U) : bits;
}

static bool supported_float(const AdrenoIR3State *s, uint32_t bits, bool half)
{
    unsigned fraction_bits = half ? 10 : 23;
    unsigned exponent_mask = half ? 31 : 255;
    unsigned exponent = (bits >> fraction_bits) & exponent_mask;
    unsigned fraction = bits & ((1U << fraction_bits) - 1);

    /* FTZ comes with infinities and NaNs; without it they are not modelled. */
    return s->float_ftz ||
           (exponent != exponent_mask && (exponent || !fraction));
}

static bool round_increment(bool sign, unsigned round, uint32_t quotient,
                            uint32_t remainder, unsigned shift)
{
    if (!remainder) {
        return false;
    }
    switch (round) {
    case ROUND_EVEN:
        return remainder > (1U << (shift - 1)) ||
               (remainder == (1U << (shift - 1)) && (quotient & 1));
    case ROUND_POS:
        return !sign;
    case ROUND_NEG:
        return sign;
    default:
        return false;
    }
}

static uint32_t integer_float(uint32_t magnitude, bool sign, unsigned round)
{
    unsigned top = 0;
    uint32_t fraction;

    if (!magnitude) {
        return 0;
    }
    for (uint32_t n = magnitude; n >>= 1;) {
        top++;
    }
    if (top <= 23) {
        fraction = magnitude << (23 - top);
    } else {
        unsigned shift = top - 23;
        fraction = magnitude >> shift;
        if (round_increment(sign, round, fraction,
                            magnitude & ((1U << shift) - 1), shift)) {
            fraction++;
            if (fraction == 0x1000000) {
                fraction >>= 1;
                top++;
            }
        }
    }
    return ((uint32_t)sign << 31) | ((top + 127) << 23) |
           (fraction & 0x7fffff);
}

static bool float_widen(const AdrenoIR3State *s, uint32_t bits, bool half,
                        uint32_t *result)
{
    if (!supported_float(s, bits, half)) {
        return false;
    }
    bits = flush_float(s, bits, half);
    if (!half) {
        *result = bits;
    } else if (!(bits & 0x7fff)) {
        *result = (bits & 0x8000) << 16;
    } else if ((bits & 0x7c00) == 0x7c00) {
        *result = (bits & 0x8000) << 16 | 0x7f800000 | (bits & 0x3ff) << 13;
    } else {
        *result = ((bits & 0x8000) << 16) |
                  ((((bits >> 10) & 31) + 112) << 23) |
                  ((bits & 0x3ff) << 13);
    }
    return true;
}

static bool float_narrow(const AdrenoIR3State *s, uint32_t bits, unsigned round,
                         uint32_t *result)
{
    bool sign = bits >> 31;
    int exponent = (int)((bits >> 23) & 255) - 112;
    uint32_t fraction = (bits & 0x7fffff) >> 13;

    if (!supported_float(s, bits, false)) {
        return false;
    }
    if (s->float_ftz && (bits & 0x7fffffff) > 0x7f800000) {
        *result = 0x7e00;
        return true;
    }
    /*
     * Flushed before the rounding: not measured on silicon for a value that
     * would round up to the smallest normal number.
     */
    if (!(bits & 0x7fffffff) || (s->float_ftz && exponent <= 0)) {
        *result = (uint32_t)sign << 15;
        return true;
    }
    if (s->float_ftz && round == ROUND_EVEN && exponent >= 31) {
        *result = (uint32_t)sign << 15 | 0x7c00;
        return true;
    }
    if (exponent <= 0 || exponent >= 31) {
        return false;
    }
    if (round_increment(sign, round, fraction, bits & 0x1fff, 13)) {
        fraction++;
        if (fraction == 0x400) {
            fraction = 0;
            exponent++;
        }
    }
    if (exponent >= 31 && (!s->float_ftz || round != ROUND_EVEN)) {
        return false;
    }
    *result = ((uint32_t)sign << 15) | ((uint32_t)exponent << 10) | fraction;
    return true;
}

void adreno_ir3_init(AdrenoIR3State *s, const uint32_t *constants,
                     size_t constant_dwords, bool merged_regs)
{
    memset(s, 0, sizeof(*s));
    s->constants = constants;
    s->constant_dwords = constant_dwords;
    s->merged_regs = merged_regs;
    s->full_reg_count = ADRENO_IR3_GPRS;
    s->half_reg_count = ADRENO_IR3_GPRS;
    s->workgroup = s;
    s->workgroup_fibers = 1;
}

void adreno_ir3_set_shared_constants(AdrenoIR3State *s, size_t base,
                                     size_t dwords)
{
    if (!s) {
        return;
    }
    if (base > 2048 || dwords > 2048 - base) {
        s->shared_const_base = 0;
        s->shared_const_dwords = 0;
        return;
    }
    s->shared_const_base = base;
    s->shared_const_dwords = dwords;
}

void adreno_ir3_set_cat4_sfu(AdrenoIR3State *s, bool enabled)
{
    if (s) {
        s->enable_cat4_sfu = enabled;
    }
}

void adreno_ir3_set_cat0_kill(AdrenoIR3State *s, bool enabled)
{
    if (s) {
        s->enable_cat0_kill = enabled;
    }
}

void adreno_ir3_set_cat5_bindless(AdrenoIR3State *s, bool enabled)
{
    if (s) {
        s->enable_cat5_bindless = enabled;
    }
}

void adreno_ir3_set_scalar_alu(AdrenoIR3State *s, bool enabled)
{
    if (s) {
        s->enable_scalar_alu = enabled;
    }
}

bool adreno_ir3_configure_registers(AdrenoIR3State *s, unsigned full_vec4,
                                   unsigned half_vec4)
{
    if (!s || s->status != ADRENO_IR3_RUNNING || s->pc || s->executed ||
        full_vec4 > ADRENO_IR3_GPRS / 4 ||
        (!s->merged_regs && half_vec4 > ADRENO_IR3_GPRS / 4)) {
        return false;
    }
    /* Mesa ir3.c collect_reg_info(): max >> 2, or half+merged max >> 3. */
    unsigned full = full_vec4 * 4;
    unsigned half = s->merged_regs ? full * 2 : half_vec4 * 4;
    s->full_reg_count = full;
    s->half_reg_count = half < ADRENO_IR3_GPRS ? half : ADRENO_IR3_GPRS;
    return true;
}

static bool gpr_available(const AdrenoIR3State *s, unsigned reg, bool half)
{
    return reg < ADRENO_IR3_GPRS &&
           reg < (half ? s->half_reg_count : s->full_reg_count);
}

bool adreno_ir3_bind_workgroup(AdrenoIR3State *fibers, size_t count,
                               uint8_t *local_memory, size_t local_bytes)
{
    if (!fibers || !count || count > 1024 || (!local_memory && local_bytes)) {
        return false;
    }
    for (size_t i = 0; i < count; i++) {
        if (fibers[i].status != ADRENO_IR3_RUNNING || fibers[i].executed ||
            fibers[i].pc) {
            return false;
        }
    }
    for (size_t i = 0; i < count; i++) {
        fibers[i].workgroup = fibers;
        fibers[i].workgroup_fibers = count;
        fibers[i].local_memory = local_memory;
        fibers[i].local_bytes = local_bytes;
    }
    return true;
}

bool adreno_ir3_release_barrier(AdrenoIR3State *fiber)
{
    if (!fiber || fiber->status != ADRENO_IR3_WAIT_BARRIER ||
        !fiber->workgroup || !fiber->workgroup_fibers ||
        fiber->workgroup_fibers > 1024 ||
        fiber->barrier_generation == UINT64_MAX) {
        return false;
    }
    AdrenoIR3State *group = fiber->workgroup;
    size_t count = fiber->workgroup_fibers;
    for (size_t i = 0; i < count; i++) {
        const AdrenoIR3State *s = &group[i];
        if (s->workgroup != group || s->workgroup_fibers != count ||
            s->status != ADRENO_IR3_WAIT_BARRIER ||
            s->barrier_pc != fiber->barrier_pc ||
            s->barrier_generation != fiber->barrier_generation ||
            s->local_memory != fiber->local_memory ||
            s->local_bytes != fiber->local_bytes ||
            s->local_access_limit != fiber->local_access_limit) {
            return false;
        }
    }
    for (size_t i = 0; i < count; i++) {
        group[i].barrier_generation++;
        group[i].status = ADRENO_IR3_RUNNING;
    }
    return true;
}

bool adreno_ir3_configure_shared(AdrenoIR3State *fiber, uint32_t sp_cs_ctrl_reg1)
{
    if (!fiber || !fiber->workgroup || !fiber->workgroup_fibers ||
        fiber->workgroup_fibers > 1024 || (sp_cs_ctrl_reg1 & ~31U)) {
        return false;
    }
    uint32_t size = sp_cs_ctrl_reg1 ? (sp_cs_ctrl_reg1 + 1) * 1024 : 32768;
    AdrenoIR3State *group = fiber->workgroup;
    for (size_t i = 0; i < fiber->workgroup_fibers; i++) {
        const AdrenoIR3State *s = &group[i];
        if (s->workgroup != group ||
            s->workgroup_fibers != fiber->workgroup_fibers ||
            s->status != ADRENO_IR3_RUNNING || s->executed || s->pc ||
            !s->local_memory || s->local_bytes < size ||
            s->local_memory != fiber->local_memory) {
            return false;
        }
    }
    for (size_t i = 0; i < fiber->workgroup_fibers; i++) {
        group[i].local_access_limit = size;
    }
    return true;
}

/*
 * One fiber of a preamble, or a wave that uses the registers as Mesa and the
 * other compilers do: for values that are equal in all fibers. Then a copy for
 * each fiber gives the same results. GETONE, which can make a difference, is
 * refused outside a preamble.
 */
static bool owns_shared(const AdrenoIR3State *s)
{
    return s->preamble.mode == ADRENO_IR3_PREAMBLE_RUN || s->uniform_shared;
}

/* A register of the fiber: the word of r, or of preamble.shared. */
static inline uint32_t *register_word(AdrenoIR3State *s, unsigned word, bool shared)
{
    if (s->wide) {
        return s->wide + (size_t)(word + (shared ? ADRENO_IR3_GPRS : 0)) *
                         ADRENO_IR3_WIDE;
    }
    return shared ? &s->preamble.shared[word] : &s->r[word];
}

static inline uint32_t register_value(const AdrenoIR3State *s, unsigned word,
                                      bool shared)
{
    return *register_word((AdrenoIR3State *)s, word, shared);
}

static inline bool ir3_reg_read_fast(const AdrenoIR3State *s, unsigned reg,
                         bool half, uint32_t *value)
{
    if (reg < ADRENO_IR3_GPRS) {
        if (!gpr_available(s, reg, half)) {
            return false;
        }
        if (!half) {
            *value = register_value(s, reg, false);
        } else if (s->merged_regs) {
            *value = (register_value(s, reg / 2, false) >> (16 * (reg & 1))) & 0xffff;
        } else {
            *value = s->h[reg];
        }
        return true;
    }
    if (reg >= ADRENO_IR3_SHARED_BASE &&
        reg < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS) {
        /* hr48.x is the lower half of r48.x, hr48.y the upper (ir3_ra.h). */
        unsigned index = reg - ADRENO_IR3_SHARED_BASE;
        unsigned word = half ? index / 2 : index;
        uint32_t bits;

        if (owns_shared(s)) {
            bits = register_value(s, word, true);
        } else if (!s->shared_registers || word >= s->shared_register_dwords) {
            return false;
        } else {
            bits = s->shared_registers[word];
        }
        *value = half ? bits >> (16 * (index & 1)) & 0xffff : bits;
        return true;
    }
    if (reg >= 248 && reg < 252) {
        *value = s->predicate[reg - 248];
        return true;
    }
    if (half && (reg == 244 || reg == 245)) {
        *value = s->address[reg - 244];
        return true;
    }
    return false;
}

/*
 * An instruction that fails leaves the state as it was. Every register that is
 * written is noted here with its old value; adreno_ir3_step() saves the rest.
 */
struct AdrenoIR3Undo {
    unsigned count;
    struct {
        void *field;
        uint32_t value, bytes;
    } entry[64];
};

/* For arrays in the inner loop, which QEMU's build would fill with zeros. */
#if defined(__has_attribute)
#if __has_attribute(uninitialized)
#define IR3_UNINITIALIZED __attribute__((uninitialized))
#endif
#endif
#ifndef IR3_UNINITIALIZED
#define IR3_UNINITIALIZED
#endif

static bool undo_note(AdrenoIR3State *s, void *field, unsigned bytes)
{
    AdrenoIR3Undo *undo = s->undo;

    if (!undo) {
        return true;
    }
    if (undo->count == sizeof(undo->entry) / sizeof(undo->entry[0])) {
        return false;
    }
    undo->entry[undo->count].field = field;
    undo->entry[undo->count].bytes = bytes;
    memcpy(&undo->entry[undo->count++].value, field, bytes);
    return true;
}

static void undo_registers(const AdrenoIR3Undo *undo)
{
    for (unsigned i = undo->count; i--;) {
        memcpy(undo->entry[i].field, &undo->entry[i].value, undo->entry[i].bytes);
    }
}

static inline void write_component(uint32_t *word, unsigned index, bool half,
                                   uint32_t value)
{
    unsigned shift = 16 * (index & 1);
    *word = half ? (*word & ~(0xffffU << shift)) |
                   (value & 0xffff) << shift : value;
}

static inline bool ir3_reg_write_fast(AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t value)
{
    if (reg < ADRENO_IR3_GPRS) {
        if (!gpr_available(s, reg, half)) {
            return false;
        }
        if (half && !s->merged_regs) {
            if (!undo_note(s, &s->h[reg], 2)) {
                return false;
            }
            s->h[reg] = value;
            return true;
        }
        uint32_t *word = register_word(s, half ? reg / 2 : reg, false);
        if (!undo_note(s, word, 4)) {
            return false;
        }
        write_component(word, reg, half, value);
        return true;
    }
    if (reg >= ADRENO_IR3_SHARED_BASE &&
        reg < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS && owns_shared(s)) {
        unsigned index = reg - ADRENO_IR3_SHARED_BASE;
        uint32_t *word = register_word(s, half ? index / 2 : index, true);

        if (!undo_note(s, word, 4)) {
            return false;
        }
        write_component(word, index, half, value);
        return true;
    }
    if (reg >= 248 && reg < 252 && value <= 1 &&
        undo_note(s, &s->predicate[reg - 248], 1)) {
        s->predicate[reg - 248] = value;
        return true;
    }
    if (half && (reg == 244 || reg == 245) &&
        undo_note(s, &s->address[reg - 244], 2)) {
        s->address[reg - 244] = value;
        return true;
    }
    return false;
}

bool adreno_ir3_reg_read(const AdrenoIR3State *s, unsigned reg,
                         bool half, uint32_t *value)
{
    return ir3_reg_read_fast(s, reg, half, value);
}

bool adreno_ir3_reg_write(AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t value)
{
    return ir3_reg_write_fast(s, reg, half, value);
}

static inline AdrenoIR3Status read_source(const AdrenoIR3State *s, int64_t index,
                                   bool constant, bool half, bool is_float,
                                   uint32_t *value)
{
    if (index < 0) {
        return constant ? ADRENO_IR3_BAD_CONSTANT : ADRENO_IR3_BAD_REGISTER;
    }
    if (constant) {
        unsigned shift = 0;
        if (half && s->half_constants == ADRENO_IR3_HALF_CONST_UNKNOWN) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (half && s->half_constants == ADRENO_IR3_HALF_CONST_PACKED) {
            shift = index & 1 ? 16 : 0;
            index /= 2;
        }
        bool in_shared = (uint64_t)index >= s->shared_const_base &&
                         (uint64_t)index - s->shared_const_base <
                             s->shared_const_dwords;
        if (!s->constants || index >= 2048 ||
            ((uint64_t)index >= s->constant_dwords && !in_shared) ||
            (s->constant_valid && !s->constant_valid[index])) {
            return ADRENO_IR3_BAD_CONSTANT;
        }
        *value = s->constants[index] >> shift;
        if (half && s->half_constants == ADRENO_IR3_HALF_CONST_DEMOTED &&
            is_float) {
            return float_narrow(s, *value, ROUND_EVEN, value) ?
                   ADRENO_IR3_RUNNING : ADRENO_IR3_NUMERIC_RANGE;
        }
        *value &= width_mask(half);
        return ADRENO_IR3_RUNNING;
    }
    if (index > 255 || !ir3_reg_read_fast(s, index, half, value)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status convert(const AdrenoIR3State *s, uint32_t value,
                               unsigned from, unsigned to,
                               unsigned round, uint32_t *result)
{
    unsigned from_bits = type_half(from) ? 16 : 32;
    unsigned to_bits = type_half(to) ? 16 : 32;
    uint32_t raw = value & width_mask(type_half(from));

    if (to == U8) {
        *result = raw & 0xff;
        return ADRENO_IR3_RUNNING;
    }
    if (from == U8 && (to == S16 || to == S32)) {
        *result = (uint32_t)signed_value(raw, 8) & width_mask(type_half(to));
        return ADRENO_IR3_RUNNING;
    }
    if (from > S32 || to > S32) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (from == to) {
        *result = raw;
        return ADRENO_IR3_RUNNING;
    }
    if (from >= U16 && to >= U16) {
        *result = (from >= S16 ? (uint32_t)signed_value(raw, from_bits) : raw) &
                  width_mask(type_half(to));
        return ADRENO_IR3_RUNNING;
    }
    if (from >= U16) {
        int64_t v = from >= S16 ? signed_value(raw, from_bits) : raw;
        uint32_t bits = integer_float(v < 0 ? (uint32_t)-v : (uint32_t)v,
                                      v < 0, round);
        if (to == F32) {
            *result = bits;
            return ADRENO_IR3_RUNNING;
        }
        return float_narrow(s, bits, round, result) ? ADRENO_IR3_RUNNING :
               ADRENO_IR3_NUMERIC_RANGE;
    }

    uint32_t bits;
    if (!float_widen(s, raw, from == F16, &bits)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    if (to == F32) {
        *result = bits;
        return ADRENO_IR3_RUNNING;
    }
    if (to == F16) {
        return float_narrow(s, bits, round, result) ? ADRENO_IR3_RUNNING :
               ADRENO_IR3_NUMERIC_RANGE;
    }

    double v = bits_float(bits);
    if (!isfinite(v)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    double rounded = round == ROUND_EVEN ? nearbyint(v) :
                     round == ROUND_POS ? ceil(v) :
                     round == ROUND_NEG ? floor(v) : trunc(v);
    double low = to >= S16 ? -(double)(INT64_C(1) << (to_bits - 1)) : 0;
    double high = to >= S16 ? (double)((INT64_C(1) << (to_bits - 1)) - 1) :
                             (double)((UINT64_C(1) << to_bits) - 1);
    if (rounded < low || rounded > high) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    *result = (uint32_t)(int64_t)rounded & width_mask(type_half(to));
    return ADRENO_IR3_RUNNING;
}

static inline uint32_t modifier(uint32_t value, unsigned flags,
                         bool half, unsigned kind)
{
    unsigned bits = half ? 16 : 32;
    uint32_t mask = width_mask(half);
    value &= mask;
    if (kind == MOD_FLOAT) {
        uint32_t sign = 1U << (bits - 1);
        if (flags & 2) {
            value &= ~sign;
        }
        if (flags & 1) {
            value ^= sign;
        }
    } else if (kind == MOD_BITS) {
        if (flags & 1) {
            value ^= mask;
        }
    } else {
        if ((flags & 2) && signed_value(value, bits) < 0) {
            value = -value;
        }
        if (flags & 1) {
            value = -value;
        }
    }
    return value & mask;
}

/* 0, 1/2, 1, 2, e, pi, 1/pi, 1/log2(e), log2(e), 1/log2(10), log2(10), 4:
 * the nearest binary32 (ir3-common.xml, #flut) */
static const uint32_t flut[] = {
    0, 0x3f000000, 0x3f800000, 0x40000000, 0x402df854, 0x40490fdb,
    0x3ea2f983, 0x3f317218, 0x3fb8aa3b, 0x3e9a209b, 0x40549a78, 0x40800000,
};

static inline AdrenoIR3Status multisrc(const AdrenoIR3State *s, uint16_t encoded,
                                bool half, unsigned increment, unsigned kind,
                                uint32_t *value)
{
    unsigned mode = (encoded >> 11) & 7;
    unsigned mods = encoded >> 14;
    AdrenoIR3Status status;

    if (kind == MOD_BITS && (mods & 2)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    switch (mode) {
    case 0:
        if (encoded & 0x300) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        status = read_source(s, (encoded & 255) + increment, false, half, kind == MOD_FLOAT, value);
        break;
    case 1:
        status = read_source(s, signed_value(s->address[0], 16) +
                             signed_value(encoded, 10) + increment,
                             encoded & 0x400, half, kind == MOD_FLOAT, value);
        break;
    case 2:
    case 6:
        status = read_source(s, (encoded & 0x7ff) + increment, true, half, kind == MOD_FLOAT, value);
        break;
    case 4:
        *value = signed_value(encoded, 11);
        status = ADRENO_IR3_RUNNING;
        break;
    case 5: {
        unsigned index = encoded & 0x3ff;
        if (kind != MOD_FLOAT || !!(encoded & 0x400) != half ||
            index >= sizeof(flut) / sizeof(flut[0])) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        *value = flut[index];
        if (half && !float_narrow(s, *value, ROUND_EVEN, value)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        status = ADRENO_IR3_RUNNING;
        break;
    }
    default:
        return ADRENO_IR3_BAD_ENCODING;
    }
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }
    *value = modifier(*value, mods, half, kind);
    return ADRENO_IR3_RUNNING;
}

/* A number wins over a NaN, and the second of two equal operands, -0 and 0. */
static inline float minimum(float a, float b)
{
    return a < b || isnan(b) ? a : b;
}

static inline float maximum(float a, float b)
{
    return a > b || isnan(b) ? a : b;
}

static bool compare(double a, double b, unsigned condition)
{
    switch (condition) {
    case 0: return a < b;
    case 1: return a <= b;
    case 2: return a > b;
    case 3: return a >= b;
    case 4: return a == b;
    case 5: return a != b;
    default: return false;
    }
}

/*
 * Mesa ir3-cat1.xml: SWZ, GAT and SCT move two or four registers in parallel.
 * The low word holds four register numbers: for SWZ two sources and the second
 * destination, for GAT the sources, for SCT one source and the destinations.
 */
static AdrenoIR3Status cat1_multi(AdrenoIR3State *s, uint64_t word)
{
    enum { SWZ, GAT, SCT };
    unsigned from = field(word, 50, 3), to = field(word, 46, 3);
    unsigned op = field(word, 40, 2), count = op == SWZ ? 2 : 4;
    uint32_t value[4];

    if (op > SCT || field(word, 42, 2) || field(word, 49, 1) ||
        field(word, 53, 2) || (op == SWZ && field(word, 24, 8)) ||
        from > S32 || to > S32) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i < count; i++) {
        unsigned src = op == SCT ? field(word, 0, 8) + i : field(word, i * 8, 8);
        AdrenoIR3Status status = read_source(s, src, false, type_half(from),
                                             from <= F32, &value[i]);
        if (status == ADRENO_IR3_RUNNING) {
            status = convert(s, value[i], from, to, field(word, 55, 2), &value[i]);
        }
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
    }
    for (unsigned i = 0; i < count; i++) {
        unsigned dst = op == GAT || !i ? field(word, 32, 8) + i :
                       op == SWZ ? field(word, 16, 8) : field(word, i * 8, 8);
        if (dst > 255 || !ir3_reg_write_fast(s, dst, type_half(to), value[i])) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat1(AdrenoIR3State *s, uint64_t word)
{
    unsigned from = field(word, 50, 3), to = field(word, 46, 3);
    unsigned form = field(word, 53, 2), repeat = field(word, 40, 2);
    unsigned round = field(word, 55, 2);
    unsigned dst = field(word, 32, 8), inc = field(word, 43, 1);
    uint32_t source = word;

    if (field(word, 57, 2) == 2) {
        return cat1_multi(s, word);
    }
    /* The 8-bit types: only what Mesa's create_cov() trusts COV with. */
    if (field(word, 57, 2) || field(word, 42, 1) || form == 3 || to > U8 ||
        (from > S32 && !(from == U8 && (to == S16 || to == S32))) ||
        (to == U8 && from != U32 && from != U16 && from != S16)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    /*
     * A full-width same-type MOV copies raw bits. For direct moves, check
     * both contiguous ranges up front. A validated move cannot fault and
     * needs no undo entries. Repeats must still see previous writes.
     */
    if (from == to && !type_half(from) && !field(word, 49, 1) &&
        gpr_available(s, dst + repeat, false)) {
        if (form == 2) {
            for (unsigned i = 0; i <= repeat; i++) {
                *register_word(s, dst + i, false) = source;
            }
            return ADRENO_IR3_RUNNING;
        }
        if (!form && source < ADRENO_IR3_GPRS &&
            gpr_available(s, source + inc * repeat, false)) {
            for (unsigned i = 0; i <= repeat; i++) {
                *register_word(s, dst + i, false) =
                    register_value(s, source + inc * i, false);
            }
            return ADRENO_IR3_RUNNING;
        }
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t value, result;
        int64_t index;
        AdrenoIR3Status status = ADRENO_IR3_RUNNING;
        unsigned increment = inc * i;
        if (form == 2) {
            value = source;
        } else if (form == 1) {
            if (source & ~0x7ffU) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            status = read_source(s, source + increment, true,
                                 type_half(from), from <= F32, &value);
        } else if (source & 0x800) {
            if (source & ~0xfffU) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            index = signed_value(s->address[0], 16) +
                    signed_value(source, 10) + increment;
            status = read_source(s, index, source & 0x400,
                                 type_half(from), from <= F32, &value);
        } else {
            if (source & ~0x4ffU) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            status = read_source(s, (source & 255) + increment, false,
                                 type_half(from), from <= F32, &value);
        }
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = convert(s, value, from, to, round, &result);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        index = dst + i;
        if (field(word, 49, 1)) {
            index += signed_value(s->address[0], 16);
        }
        if (index < 0 || index > 255 ||
            !ir3_reg_write_fast(s, index, type_half(to), result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

bool adreno_ir3_bind_varyings(AdrenoIR3State *s,
                              const AdrenoIR3Varying *varyings,
                              const uint8_t *valid, size_t count)
{
    /* The supported immediate form is a non-negative signed 11-bit index. */
    if (!s || !varyings || !count || count > 1024 || s->executed ||
        s->status != ADRENO_IR3_RUNNING) {
        return false;
    }
    s->varyings = varyings;
    s->varying_valid = valid;
    s->varying_count = count;
    s->varying_inputs_released = false;
    s->varying_components_read = 0;
    return true;
}

/*
 * Mesa ir3-cat2.xml: opcode 57, bit 50 = 0 is BARY.F; bit 47 is EI.
 * SRC1 is the input slot, with its own repeat increment. SRC2 is an I/J
 * register pair. Snapshot the pair before any destination can overwrite it,
 * including the captured last instruction "bary.f (ei)r0.x,7,r0.x".
 */
static AdrenoIR3Status bary_f(AdrenoIR3State *s, uint64_t word)
{
    unsigned repeat = field(word, 40, 2);
    unsigned input = field(word, 0, 16);
    unsigned coord = field(word, 16, 16);
    uint32_t ibits, jbits;
    bool half = field(word, 46, 1); /* DST_CONV of a full operation */

    if (!field(word, 52, 1) ||
        field(word, 48, 3) || (input & ~0x3ffU) != 0x2000U ||
        coord > 254 || (repeat && field(word, 51, 1))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!s->varyings || !s->varying_count || s->varying_inputs_released) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!ir3_reg_read_fast(s, coord, false, &ibits) ||
        !ir3_reg_read_fast(s, coord + 1, false, &jbits)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    if (!supported_float(s, ibits, false) || !supported_float(s, jbits, false)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    double iweight = bits_float(ibits), jweight = bits_float(jbits);
    for (unsigned i = 0; i <= repeat; i++) {
        unsigned slot = (input & 0x3ffU) + (field(word, 43, 1) ? i : 0);
        if (slot >= s->varying_count ||
            (s->varying_valid && !s->varying_valid[slot])) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        const uint32_t *v = s->varyings[slot].vertex;
        if (!supported_float(s, v[0], false) || !supported_float(s, v[1], false) ||
            !supported_float(s, v[2], false)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        /*
         * Bounded affine interpolation of already corrected barycentrics.
         * This numerical model is checked against the captured finite-F32
         * corpus; it is not a claim about the silicon's internal accumulator.
         * SAT is ineffective on A6xx BARY.F (Mesa instr-a3xx.h).
         */
        double a = bits_float(flush_float(s, v[0], false));
        double b = bits_float(flush_float(s, v[1], false));
        double c = bits_float(flush_float(s, v[2], false));
        double interpolated = a + iweight * (b - a) + jweight * (c - a);
        if (!isfinite(interpolated) ||
            interpolated < -FLT_MAX || interpolated > FLT_MAX) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        uint32_t result = flush_float(s, float_bits((float)interpolated), false);
        if (!supported_float(s, result, false)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (half && !float_narrow(s, result, ROUND_EVEN, &result)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        /* r63.x: only for (ei), the value is not wanted (ir3_legalize.c) */
        if (field(word, 32, 8) != 252 &&
            !ir3_reg_write_fast(s, field(word, 32, 8) + i, half, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        s->varying_components_read++;
    }
    /* step() commits the entire repeated operation, including EI, atomically. */
    if (field(word, 47, 1)) {
        s->varying_inputs_released = true;
    }
    return ADRENO_IR3_RUNNING;
}

/* FLAT.B: the value of the provoking vertex, whatever its type. */
static AdrenoIR3Status flat_b(AdrenoIR3State *s, uint64_t word)
{
    unsigned repeat = field(word, 40, 2), input = field(word, 0, 16);
    bool half = field(word, 46, 1); /* DST_CONV of a full operation */

    if (!field(word, 52, 1) || (input & ~0x3ffU) != 0x2000U) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!s->varyings || !s->varying_count || s->varying_inputs_released) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        unsigned slot = (input & 0x3ffU) + (field(word, 43, 1) ? i : 0);
        if (slot >= s->varying_count ||
            (s->varying_valid && !s->varying_valid[slot])) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        const uint32_t *v = s->varyings[slot].vertex;
        uint32_t result = v[0];
        if (v[1] != v[0] || v[2] != v[0]) {
            return ADRENO_IR3_UNSUPPORTED; /* The slot is not a flat one. */
        }
        if (half && !float_narrow(s, result, ROUND_EVEN, &result)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        /* r63.x: only for (ei), the value is not wanted (ir3_legalize.c) */
        if (field(word, 32, 8) != 252 &&
            !ir3_reg_write_fast(s, field(word, 32, 8) + i, half, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        s->varying_components_read++;
    }
    if (field(word, 47, 1)) {
        s->varying_inputs_released = true;
    }
    return ADRENO_IR3_RUNNING;
}

static bool cat2_unary(unsigned op)
{
    return op == 4 || op == 6 || (op >= 9 && op <= 13) ||
           op == 26 || op == 30 || op == 51 || op == 53 || op == 61;
}

static bool cat2_supported(unsigned op)
{
    return op <= 6 || (op >= 9 && op <= 13) ||
           (op >= 16 && op <= 26) || (op >= 28 && op <= 31) ||
           (op >= 48 && op <= 51) || (op >= 53 && op <= 56) || op == 61;
}

static AdrenoIR3Status float_result(const AdrenoIR3State *s, float result,
                                    bool half, uint32_t *bits)
{
    *bits = flush_float(s, isnan(result) ? 0x7fc00000 : float_bits(result),
                        false);
    if (!supported_float(s, *bits, false)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    if (half && !float_narrow(s, *bits, ROUND_EVEN, bits)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    return ADRENO_IR3_RUNNING;
}

/* One operation on operands that were read and modified. OP is supported. */
static ALWAYS_SPECIALIZED AdrenoIR3Status cat2_alu(const AdrenoIR3State *s,
    unsigned op, unsigned condition, bool sat, bool half, bool dst_half,
    uint32_t a, uint32_t b, uint32_t *value)
{
    uint32_t result = 0;

    if (op <= 13) {
        uint32_t fa, fb;
        if (!float_widen(s, a, half, &fa) || !float_widen(s, b, half, &fb)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        float x = bits_float(fa), y = bits_float(fb), z;
        switch (op) {
        case 0: z = x + y; break;
        case 1: z = minimum(x, y); break;
        case 2: z = maximum(x, y); break;
        case 3: z = x * y; break;
        case 4: z = x > 0 ? 1 : x < 0 ? -1 : x; break;
        case 5: z = 0; result = compare(x, y, condition); break;
        case 6: z = x; break;
        case 9: z = floorf(x); break;
        case 10: z = ceilf(x); break;
        case 11: z = nearbyintf(x); break;
        case 12: z = roundf(x); break;
        case 13: z = truncf(x); break;
        default: return ADRENO_IR3_UNSUPPORTED;
        }
        if (op != 5) {
            if (sat) {
                z = minimum(1, maximum(0, z));
            }
            /*
             * Cat2 conversion follows arithmetic at source precision.
             * In particular half -> full must round the FP16 operation
             * before widening, as required by Mesa ir3_cf.c and
             * ir3_output_conv_{src,dst}_type().
             */
            AdrenoIR3Status status = float_result(s, z, half || dst_half, &result);
            if (status != ADRENO_IR3_RUNNING) {
                return status;
            }
            if (half && !dst_half && !float_widen(s, result, true, &result)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
        } else if (sat) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    } else {
        unsigned bits = half ? 16 : 32;
        int64_t sa = signed_value(a, bits), sb = signed_value(b, bits);
        int64_t signed_result = 0;
        uint64_t unsigned_result = 0;
        switch (op) {
        case 16: unsigned_result = (uint64_t)a + b; result = unsigned_result; break;
        case 17: signed_result = sa + sb; result = signed_result; break;
        case 18: unsigned_result = a >= b ? a - b : 0; result = a - b; break;
        case 19: signed_result = sa - sb; result = signed_result; break;
        case 20: result = compare(a, b, condition); break;
        case 21: result = compare(sa, sb, condition); break;
        case 22: result = a < b ? a : b; break;
        case 23: result = sa < sb ? a : b; break;
        case 24: result = a > b ? a : b; break;
        case 25: result = sa > sb ? a : b; break;
        case 26: result = a; break;
        case 28: result = a & b; break;
        case 29: result = a | b; break;
        case 30: result = ~a; break;
        case 31: result = a ^ b; break;
        case 48: result = (uint64_t)(a & 0xffffff) * (b & 0xffffff); break;
        case 49:
            /* Half operands are zero-extended into the 24-bit inputs.
             * Both MUL24 variants produce a 32-bit product, even when
             * the sources are half. See ir3_cf.c's MUL24 exception. */
            result = signed_value(a, 24) * signed_value(b, 24);
            break;
        case 50: result = (uint64_t)a * b; break;
        case 51:
            for (unsigned j = 0; j < bits; j++) {
                result |= ((a >> j) & 1) << (bits - j - 1);
            }
            break;
        case 53:
            /* ir3's ufind_msb lowering uses the zero result as -1. */
            result = width_mask(half);
            for (unsigned j = 0; j < bits; j++) {
                if (a & (1U << (bits - j - 1))) {
                    result = j;
                    break;
                }
            }
            break;
        case 54: result = a << (b & (bits - 1)); break;
        case 55: result = a >> (b & (bits - 1)); break;
        case 56: {
            unsigned shift = b & (bits - 1);
            result = a >> shift;
            if (shift && sa < 0) {
                result |= width_mask(half) << (bits - shift);
            }
            break;
        }
        case 61:
            for (unsigned j = 0; j < bits; j++) {
                result += (a >> j) & 1;
            }
            break;
        default: return ADRENO_IR3_UNSUPPORTED;
        }
        if (sat) {
            if (op == 17 || op == 19) {
                int64_t low = -(INT64_C(1) << (bits - 1));
                int64_t high = (INT64_C(1) << (bits - 1)) - 1;
                result = signed_result < low ? low :
                         signed_result > high ? high : signed_result;
            } else {
                uint64_t high = (UINT64_C(1) << bits) - 1;
                result = unsigned_result > high ? high : unsigned_result;
            }
        }
        if (half && !dst_half) {
            /* Saturation precedes conversion too. All ordinary half
             * results are 16-bit; only MUL24 keeps its full product.
             * ASHR.B zero-extends the 16-bit bit pattern, unlike ADD.S. */
            if (op == 17 || op == 19 || op == 23 || op == 25 || op == 26) {
                result = signed_value(result, 16);
            } else if (op != 48 && op != 49) {
                result &= UINT16_MAX;
            }
        }
        result &= width_mask(dst_half);
    }
    *value = result;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat2(AdrenoIR3State *s, uint64_t word,
                            uint32_t *scalar_destination)
{
    unsigned op = field(word, 53, 6), repeat = field(word, 40, 2);
    bool half = !field(word, 52, 1), dst_half = half ^ field(word, 46, 1);
    bool sat = field(word, 42, 1);
    unsigned condition = field(word, 48, 3);
    bool is_float = op <= 13;
    unsigned kind = is_float ? MOD_FLOAT :
                    (op >= 28 && op <= 31) || (op >= 51) ? MOD_BITS : MOD_SIGNED;

    if (op == 57) {
        return field(word, 48, 3) == 4 ? flat_b(s, word) : bary_f(s, word);
    }
    if (!cat2_supported(op) || field(word, 47, 1) ||
        ((op == 5 || op == 20 || op == 21) && condition > 5)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (sat && !is_float && !(op >= 16 && op <= 19)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t a, b = 0, result = 0;
        AdrenoIR3Status status = multisrc(s, word, half,
                                          field(word, 43, 1) ? i : 0,
                                          kind, &a);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        if (!cat2_unary(op)) {
            status = multisrc(s, word >> 16, half,
                              field(word, 51, 1) ? i : 0, kind, &b);
            if (status != ADRENO_IR3_RUNNING) {
                return status;
            }
        }
        status = cat2_alu(s, op, condition, sat, half, dst_half, a, b, &result);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        unsigned dst = field(word, 32, 8) + i;
        if (scalar_destination) {
            /* Only release_scalar() supplies this staged, validated bank. */
            unsigned index = dst - ADRENO_IR3_SHARED_BASE;
            write_component(&scalar_destination[dst_half ? index / 2 : index],
                            index, dst_half, result);
        } else if (!ir3_reg_write_fast(s, dst, dst_half, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static bool shared_destination(uint64_t word)
{
    unsigned dst = field(word, 32, 8);
    return (word >> 61 == 1 || word >> 61 == 2) && dst >= ADRENO_IR3_SHARED_BASE &&
           dst < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS;
}

static bool scalar_source(uint16_t encoded, unsigned increment)
{
    switch ((encoded >> 11) & 7) {
    case 0: {
        unsigned reg = encoded & 0x7ff;
        return reg >= ADRENO_IR3_SHARED_BASE &&
               reg + increment < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS;
    }
    case 2:
    case 6: /* Constant validity and range are checked by multisrc(). */
    case 4: /* Signed immediate. */
    case 5: /* Float constant of the table; multisrc() wants a float opcode. */
        return true;
    default: /* No per-lane GPR, address, predicate or relative source. */
        return false;
    }
}

static bool memory_source(const AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t *value);

/* END is terminal. In group mode a retired fiber still belongs to this
 * binding, but can neither observe a later issue nor supply its operands. */
static const AdrenoIR3State *scalar_leader(const AdrenoIR3State *fibers,
    size_t count, const uint32_t *shared_registers, size_t shared_dwords)
{
    const AdrenoIR3State *first = NULL;

    for (size_t i = 0; i < count; i++) {
        const AdrenoIR3State *s = &fibers[i];
        if (!s->enable_scalar_alu || s->group_scalar != fibers->group_scalar ||
            s->workgroup != fibers || s->workgroup_fibers != count ||
            s->shared_registers != shared_registers ||
            s->shared_register_dwords != shared_dwords ||
            s->barrier_generation != fibers->barrier_generation) {
            return NULL;
        }
        if (s->group_scalar && s->status == ADRENO_IR3_END) {
            continue;
        }
        if (!first) {
            first = s;
        }
        if (s->status != ADRENO_IR3_WAIT_SCALAR || s->pc != first->pc ||
            s->scalar_instruction != first->scalar_instruction ||
            s->half_constants != first->half_constants ||
            s->constants != first->constants ||
            s->constant_dwords != first->constant_dwords ||
            s->shared_const_base != first->shared_const_base ||
            s->shared_const_dwords != first->shared_const_dwords ||
            s->constant_valid != first->constant_valid ||
            s->pc == UINT64_MAX || s->executed == UINT64_MAX) {
            return NULL;
        }
    }
    return first;
}

/* SHFL.XOR.{u16,u32} with an immediate; the other modes are not modelled. */
static bool wave_shuffle(uint64_t word)
{
    unsigned type = field(word, 49, 3);
    return word >> 61 == 6 && field(word, 54, 5) == 0x1b &&
           field(word, 52, 2) == 2 && field(word, 45, 3) == 1 &&
           !field(word, 0, 1) && !field(word, 9, 14) && field(word, 23, 1) &&
           (type == U16 || type == U32);
}

static AdrenoIR3Status release_shuffle(AdrenoIR3State *fibers, size_t count,
                                       uint64_t word)
{
    bool half = field(word, 49, 3) == U16;
    unsigned source = field(word, 1, 8), dst = field(word, 32, 8);
    unsigned mask = field(word, 24, 8);
    uint32_t staged[64];

    for (size_t i = 0; i < count; i++) {
        /* What an inactive fiber delivers is not known. */
        if ((i ^ mask) >= count) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!memory_source(&fibers[i ^ mask], source, half, &staged[i]) ||
            !gpr_available(&fibers[i], dst, half)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    for (size_t i = 0; i < count; i++) {
        ir3_reg_write_fast(&fibers[i], dst, half, staged[i]);
    }
    return ADRENO_IR3_RUNNING;
}

/* A vector-to-shared MOV may issue only when every bound lane supplies the
 * same input. Check the source before narrowing, including each repeat. */
static AdrenoIR3Status uniform_mov_source(const AdrenoIR3State *fibers,
                                          size_t count, uint64_t word)
{
    uint32_t src = word;
    unsigned repeat = field(word, 43, 1) ? field(word, 40, 2) : 0;
    bool half = type_half(field(word, 50, 3));

    /* scalar_leader has established a single bank. Bound the entire read
     * before cat1 switches to the full-sized staging array. */
    if (src >= ADRENO_IR3_SHARED_BASE) {
        unsigned index = src - ADRENO_IR3_SHARED_BASE;
        if (index >= ADRENO_IR3_SHARED_DWORDS - repeat) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        unsigned last = index + repeat;
        return (half ? last / 2 : last) < fibers->shared_register_dwords ?
            ADRENO_IR3_RUNNING : ADRENO_IR3_UNSUPPORTED;
    }
    if (src >= ADRENO_IR3_GPRS - repeat) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned j = 0; j <= repeat; j++) {
        uint32_t reference;
        if (!ir3_reg_read_fast(fibers, src + j, half, &reference)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        for (size_t i = 1; i < count; i++) {
            uint32_t value;
            if (fibers[i].status == ADRENO_IR3_END) {
                continue;
            }
            if (!ir3_reg_read_fast(&fibers[i], src + j, half, &value)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            if (value != reference) {
                return ADRENO_IR3_UNSUPPORTED;
            }
        }
    }
    return ADRENO_IR3_RUNNING;
}

static void wave_advance(AdrenoIR3State *fibers, size_t count)
{
    for (size_t i = 0; i < count; i++) {
        if (fibers[i].status == ADRENO_IR3_END) {
            continue;
        }
        fibers[i].pc++;
        fibers[i].executed++;
        fibers[i].status = ADRENO_IR3_RUNNING;
        fibers[i].scalar_instruction = 0;
    }
}

AdrenoIR3Status adreno_ir3_release_scalar(AdrenoIR3State *fibers, size_t count,
    uint32_t *shared_registers, size_t shared_dwords)
{
    if (!fibers || !count || count > 1024 || !shared_registers ||
        (count > 64 && !fibers[0].group_scalar) ||
        shared_dwords > ADRENO_IR3_SHARED_DWORDS) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    const AdrenoIR3State *first = scalar_leader(fibers, count, shared_registers,
                                                shared_dwords);
    if (!first) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    uint64_t word = first->scalar_instruction;
    unsigned op = field(word, 53, 6), repeat = field(word, 40, 2);
    unsigned dst = field(word, 32, 8);
    if (wave_shuffle(word)) {
        if (first->group_scalar) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        AdrenoIR3Status status = release_shuffle(fibers, count, word);
        if (status == ADRENO_IR3_RUNNING) {
            wave_advance(fibers, count);
        }
        return status;
    }
    bool mov = word >> 61 == 1;
    /* Of the destination: bit 46 of cat2 converts from the sources' size. */
    bool half = mov ? type_half(field(word, 46, 3)) :
                      !field(word, 52, 1) ^ field(word, 46, 1);
    unsigned last = dst - ADRENO_IR3_SHARED_BASE + repeat;
    if (!shared_destination(word) || last >= ADRENO_IR3_SHARED_DWORDS ||
        (half ? last / 2 : last) >= shared_dwords) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (mov) {
        unsigned to = field(word, 46, 3), from = field(word, 50, 3);
        unsigned form = field(word, 53, 2);
        if (field(word, 57, 2) || field(word, 49, 1) || form == 3 ||
            (to != U16 && to != U32) || (from != U16 && from != U32)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!form) {
            AdrenoIR3Status source = uniform_mov_source(first,
                count - (first - fibers), word);
            if (source != ADRENO_IR3_RUNNING) {
                return source;
            }
        }
        /* Reuse CAT1's constant checks and packed half writes. Publish only
         * after every component of a repeated move has succeeded. */
        AdrenoIR3State next = *first;
        next.uniform_shared = true;
        next.undo = NULL;
        size_t bytes = shared_dwords * sizeof(*shared_registers);
        memcpy(next.preamble.shared, shared_registers, bytes);
        AdrenoIR3Status status = cat1(&next, word);
        if (status == ADRENO_IR3_RUNNING) {
            memcpy(shared_registers, next.preamble.shared, bytes);
            wave_advance(fibers, count);
        }
        return status;
    }
    if (op == 57) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        if (!scalar_source(word, field(word, 43, 1) ? i : 0) ||
            (!cat2_unary(op) &&
             !scalar_source(word >> 16, field(word, 51, 1) ? i : 0))) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }
    if (fegetround() != FE_TONEAREST) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    /*
     * A650 has the scalar ALU (Mesa freedreno_devices.py a6xx_gen3).
     * ir3.c:is_scalar_alu/ir3_validate.c require uniform scalar sources.
     * One wave owns one bank. Stage the complete issue so a failed repeat
     * cannot leak a prefix, or advance some lanes but leave others behind.
     */
    uint32_t staged[ADRENO_IR3_SHARED_DWORDS];
    memcpy(staged, shared_registers, shared_dwords * sizeof(*staged));
    AdrenoIR3State next = *first;
    next.shared_registers = staged;
    AdrenoIR3Status status = cat2(&next, word, staged);
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }
    memcpy(shared_registers, staged, shared_dwords * sizeof(*staged));
    wave_advance(fibers, count);
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat3_source(const AdrenoIR3State *s, unsigned encoded,
                                   bool half, unsigned increment,
                                   bool is_float, uint32_t *value)
{
    switch ((encoded >> 11) & 3) {
    case 0:
        if (encoded & 0x300) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        return read_source(s, (encoded & 255) + increment, false, half, is_float, value);
    case 1:
        return read_source(s, signed_value(s->address[0], 16) +
                           signed_value(encoded, 10) + increment,
                           encoded & 0x400, half, is_float, value);
    case 2:
        return read_source(s, (encoded & 0x7ff) + increment, true, half, is_float, value);
    default:
        return ADRENO_IR3_BAD_ENCODING;
    }
}

/*
 * Bit 13: shrm, shlm, shrg, shlg and andg. Source 2 is shifted by, or masked
 * with, source 1; then source 3 is a mask or is merged in. Sources 1 and 3 may
 * be 12-bit immediates where the other forms have constants.
 */
static AdrenoIR3Status cat3_merge(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 55, 4), repeat = field(word, 40, 2);
    bool half = !field(word, 42, 1), dst_half = half ^ field(word, 46, 1);

    if (op < 8 || op > 12 || field(word, 14, 1) || field(word, 30, 2)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t v[3], result;
        for (unsigned n = 0; n < 3; n++) {
            static const uint8_t low[] = { 0, 47, 16 }, repeated[] = { 43, 15, 29 };
            unsigned encoded = field(word, low[n], n == 1 ? 8 : 13);
            AdrenoIR3Status status = ADRENO_IR3_RUNNING;

            if (encoded & 0x1000) {
                v[n] = encoded & 0xfff;
            } else {
                status = cat3_source(s, encoded & ~(encoded & 0x800 ? 0 : 0x400),
                                     half, field(word, repeated[n], 1) ? i : 0,
                                     false, &v[n]);
            }
            if (status != ADRENO_IR3_RUNNING) {
                return status;
            }
        }
        unsigned shift = v[0] & (half ? 15 : 31);
        result = op == 12 ? v[1] & v[0] : op & 1 ? v[1] << shift : v[1] >> shift;
        result = (op < 10 ? result & v[2] : result | v[2]) & width_mask(half);
        if (!ir3_reg_write_fast(s, field(word, 32, 8) + i, dst_half, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static ALWAYS_SPECIALIZED AdrenoIR3Status cat3_alu(const AdrenoIR3State *s,
    unsigned op, bool sat, bool dst_half,
    uint32_t a, uint32_t b, uint32_t c, uint32_t *value)
{
    AdrenoIR3Status status;
    uint32_t result;

    if (op == 6) {
        /* Unfused like the full form; the product rounds to 16 bits. */
        uint32_t wide[3], product;
        if (!float_widen(s, a, true, &wide[0]) ||
            !float_widen(s, b, true, &wide[1]) ||
            !float_widen(s, c, true, &wide[2]) ||
            !float_narrow(s, float_bits(bits_float(wide[0]) *
                                     bits_float(wide[1])),
                          ROUND_EVEN, &product) ||
            !float_widen(s, product, true, &product)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        float sum = bits_float(product) + bits_float(wide[2]);
        if (sat) {
            sum = minimum(1, maximum(0, sum));
        }
        status = float_result(s, sum, dst_half, &result);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
    } else if (op == 7) {
        if (!supported_float(s, a, false) || !supported_float(s, b, false) ||
            !supported_float(s, c, false)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        /* Mesa documents a6xx+ MAD as unfused. Force the first rounding. */
        a = flush_float(s, a, false);
        b = flush_float(s, b, false);
        c = flush_float(s, c, false);
        volatile float product = bits_float(a) * bits_float(b);
        if (!supported_float(s, float_bits(product), false)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        float sum = bits_float(flush_float(s, float_bits(product), false)) +
                    bits_float(c);
        if (sat) {
            sum = minimum(1, maximum(0, sum));
        }
        status = float_result(s, sum, dst_half, &result);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
    } else if (op == 3) { /* madsh.m16: one step of a 32-bit product */
        result = ((a & 0xffff) * (b >> 16) << 16) + c;
    } else if (op == 4) {
        result = (uint64_t)(a & 0xffffff) * (b & 0xffffff) + c;
    } else if (op == 5) {
        result = signed_value(a, 24) * signed_value(b, 24) +
                 signed_value(c, 32);
    } else {
        result = b ? a : c;
    }
    *value = result;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat3(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 55, 4), repeat = field(word, 40, 2);
    bool sat = field(word, 42, 1);
    bool half = op == 6 || op == 8; /* mad.f16 and sel.b16 */
    bool is_float = op == 6 || op == 7;
    bool dst_half = half ^ field(word, 46, 1);
    unsigned kind = is_float ? MOD_FLOAT :
                    op == 8 || op == 9 ? MOD_BITS : MOD_SIGNED;

    if (field(word, 13, 1)) {
        return cat3_merge(s, word);
    }
    if (op < 3 || op > 9 ||
        (sat && !is_float)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t a, b, c, result;
        AdrenoIR3Status status = cat3_source(s, field(word, 0, 13), half,
                                             field(word, 43, 1) ? i : 0,
                                             is_float, &a);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = read_source(s, field(word, 47, 8) +
                             (field(word, 15, 1) ? i : 0), false, half,
                             is_float, &b);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = cat3_source(s, field(word, 16, 13), half,
                            field(word, 29, 1) ? i : 0, is_float, &c);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        a = modifier(a, field(word, 14, 1), half, kind);
        b = modifier(b, field(word, 30, 1), half, kind);
        c = modifier(c, field(word, 31, 1), half, kind);
        status = cat3_alu(s, op, sat, dst_half, a, b, c, &result);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        if (!ir3_reg_write_fast(s, field(word, 32, 8) + i,
                                  dst_half, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat0(AdrenoIR3State *s, uint64_t word, size_t count)
{
    unsigned op = field(word, 55, 4) | (field(word, 49, 1) << 4);
    bool branch = false;

    /* (eq) on a nop lets helper invocations go. There are none here. */
    if (field(word, 48, 1) && op != 0) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    switch (op) {
    case 0:
    case 6:
        if (field(word, 37, 3) || field(word, 45, 3) || field(word, 52, 3)) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        return op == 6 ? ADRENO_IR3_END : ADRENO_IR3_RUNNING;
    case 1: {
        unsigned type = field(word, 37, 3);
        bool a = s->predicate[field(word, 53, 2)] ^ field(word, 52, 1);
        bool b = s->predicate[field(word, 46, 2)] ^ field(word, 45, 1);
        if (field(word, 40, 3) || type > 2) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        branch = type == 0 ? a : type == 1 ? a || b : a && b;
        break;
    }
    case 2:
        if (field(word, 40, 3)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        branch = true;
        break;
    case 5: /* kill (ir3-cat0.xml: opc=5, opc_hi=0, COMP1=54:53, INV1=52) */
        if (field(word, 32, 5) || field(word, 37, 3) || field(word, 45, 3)) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        if (!s->enable_cat0_kill) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (s->predicate[field(word, 53, 2)] ^ field(word, 52, 1)) {
            s->killed = true;
            if (!s->helper) {
                return ADRENO_IR3_END;
            }
        }
        s->pc++;
        return ADRENO_IR3_RUNNING;
    case 29: /* predt */
    case 30: /* predf */
    case 31: /* prede */
        if (field(word, 0, 48) || field(word, 52, 3)) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        s->predication = op == 31 ? 0 : op - 28;
        s->predication_mask = op == 31 ? s->predication_mask : s->predicate[0];
        break;
    case 21: /* getone: one fiber goes on, the others jump. */
    case 23: /* shps: the preamble starts, or was done before. */
    case 24: /* shpe */
        if (field(word, 32, 11) || field(word, 45, 3) || field(word, 52, 3)) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        if (s->preamble.mode == ADRENO_IR3_PREAMBLE_RUN) {
            if (op == 24) {
                return ADRENO_IR3_END;
            }
        } else if (s->preamble.mode == ADRENO_IR3_PREAMBLE_SKIP && op == 23) {
            branch = true;
        } else {
            return ADRENO_IR3_UNSUPPORTED;
        }
        break;
    default:
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (branch) {
        int64_t delta = signed_value(word, 32);
        if (s->pc > INT64_MAX ||
            (delta < 0 && s->pc < (uint64_t)-delta) ||
            (delta > 0 && s->pc > UINT64_MAX - (uint64_t)delta)) {
            return ADRENO_IR3_BAD_BRANCH;
        }
        uint64_t target = s->pc + delta;
        if (target >= count) {
            return ADRENO_IR3_BAD_BRANCH;
        }
        s->pc = target;
    } else {
        s->pc++;
    }
    return ADRENO_IR3_RUNNING;
}

static bool memory_source(const AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t *value)
{
    /* a0/p0 are not ordinary memory operands. Shared inputs are read-only. */
    return (reg < ADRENO_IR3_GPRS ||
            (!half && reg >= ADRENO_IR3_SHARED_BASE &&
             reg < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS)) &&
           ir3_reg_read_fast(s, reg, half, value);
}

static AdrenoIR3Status cat6_global(AdrenoIR3State *s, uint64_t word)
{
    bool store = field(word, 54, 5) == 3;
    bool addrcalc = field(word, store ? 52 : 22, 1);
    unsigned type = field(word, 49, 3), count = field(word, 24, 3);
    unsigned base_reg = field(word, store ? 41 : 14, 8);
    unsigned data_reg = field(word, store ? 1 : 32, 8);
    unsigned type_shift = type >= U8 ? 0 : type_half(type) ? 1 : 2;
    size_t component_bytes = (size_t)1 << type_shift;
    size_t bytes = count * component_bytes;
    uint32_t low, high;
    uint8_t data[16];

    /*
     * A6xx forms only. In particular bit 52 on LDG selects LDG.K, and
     * bit 53 separates other cat6 formats including bindless atomics.
     * The 3-bit SIZE encoding permits more values than the implemented
     * 1..4-component transfers; do not call other values invalid hardware.
     */
    if (!field(word, 23, 1) || field(word, 30, 2) || field(word, 53, 1) ||
        (store ? !field(word, 40, 1) :
                 (!field(word, 0, 1) || field(word, 52, 1))) ||
        !count || count > 4) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (addrcalc && field(word, 11, 1)) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    /* U8 load extension into half/full GPRs needs an established contract. */
    if (!store && type >= U8) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!memory_source(s, base_reg, false, &low) ||
        !memory_source(s, base_reg + 1, false, &high)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    uint64_t base = low | ((uint64_t)high << 32), va = base;
    s->global_fault_address = base;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = store;
    if (addrcalc) {
        uint32_t index;
        unsigned index_reg = field(word, store ? 32 : 1, 8);
        if (!memory_source(s, index_reg, false, &index)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        /* Mesa ir3-cat6.xml explicitly specifies zero extension before shift. */
        uint64_t offset = (((uint64_t)index << field(word, 12, 2)) +
                           field(word, 9, 2)) << type_shift;
        if (offset > UINT64_MAX - base) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        va += offset;
    } else {
        uint32_t encoded = store ? (field(word, 9, 5) << 8) |
                                    field(word, 32, 8) : field(word, 1, 13);
        int64_t offset = signed_value(encoded, 13); /* Byte offset. */
        if ((offset < 0 && base < (uint64_t)-offset) ||
            (offset >= 0 && (uint64_t)offset > UINT64_MAX - base)) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        va = offset < 0 ? base - (uint64_t)-offset : base + (uint64_t)offset;
    }
    s->global_fault_address = va;
    if (bytes - 1 > UINT64_MAX - va) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    for (unsigned i = 0; i < count; i++) {
        if (store) {
            uint32_t value = 0;
            if (!memory_source(s, data_reg + i, type_half(type), &value)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            for (size_t j = 0; j < component_bytes; j++) {
                data[i * component_bytes + j] = value >> (j * 8);
            }
        } else if (!gpr_available(s, data_reg + i, type_half(type))) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    /*
     * Unaligned bases are supported by the real A6xx addressing form.
     * Translation, page boundaries and permissions belong to the DMA owner;
     * no local buffer or read-modify-write substitutes for a guest access.
     */
    if (!s->global_ops) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (store) {
        size_t completed = 0;
        if (!s->global_ops->write) {
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        bool ok = s->global_ops->write(s->global_opaque, va, data, bytes, &completed);
        if (completed > bytes) {
            /* An impossible callback result must never produce completion. */
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        s->global_bytes_written += completed;
        if (!ok || completed != bytes) {
            s->global_fault_bytes_completed = completed;
            /* A full write may still fail permission/reporting validation. */
            s->global_fault_address = completed < bytes ? va + completed : va;
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        s->global_store_instructions++;
    } else {
        if (!s->global_ops->read ||
            !s->global_ops->read(s->global_opaque, va, data, bytes)) {
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        /* All destinations were validated before the DMA; no partial GPR load. */
        for (unsigned i = 0; i < count; i++) {
            uint32_t value = 0;
            for (size_t j = 0; j < component_bytes; j++) {
                value |= (uint32_t)data[i * component_bytes + j] << (j * 8);
            }
            ir3_reg_write_fast(s, data_reg + i, type_half(type), value);
        }
        s->global_load_instructions++;
        s->global_bytes_read += bytes;
    }
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat6_ibo(AdrenoIR3State *s, uint64_t word)
{
    unsigned ibo_op = field(word, 14, 6);
    bool store = ibo_op == 0x1d;
    bool resinfo = ibo_op == 0x0f;
    unsigned base_slot = field(word, 1, 3);
    unsigned dims = field(word, 9, 2) + 1;
    bool typed = field(word, 11, 1) != 0;
    unsigned count = field(word, 12, 2) + 1;
    unsigned coordinate_reg = field(word, 24, 8);
    unsigned data_reg = field(word, 32, 8);
    unsigned descriptor = field(word, 41, 8);
    unsigned type = field(word, 49, 3);
    bool half = type == U16;
    size_t component_bytes = half ? 2 : 4, bytes = count * component_bytes;
    uint32_t coordinate;
    uint8_t data[16];

    /*
     * Mesa ir3-cat6.xml: A6xx bindless RESINFO.B (opc=0x0f) returns image
     * dimensions (width, height, depth) into 3 consecutive full GPRs.
     */
    if (resinfo) {
        if (field(word, 0, 1) || field(word, 4, 4) || !field(word, 8, 1) ||
            typed || field(word, 20, 4) != 6 || field(word, 40, 1) ||
            type != U32 || field(word, 52, 2) != 2 || field(word, 54, 5) ||
            base_slot >= 5 || dims > 3) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        for (unsigned i = 0; i < 3; i++) {
            if (!gpr_available(s, data_reg + i, false)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
        }
        if (!s->ibo_ops || !s->ibo_ops->image_access) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        uint32_t coord[3] = { 0, 0, 0 }, out[4] = { 0, 0, 0, 0 };
        size_t completed = 0, transferred = 0;
        bool fwrite = false;
        s->global_fault_address = 0;
        s->global_fault_bytes_completed = 0;
        s->global_fault_write = false;
        AdrenoIR3Status st = s->ibo_ops->image_access(s->ibo_opaque,
            ADRENO_IR3_IMAGE_SIZE, base_slot, descriptor, dims, type, 3,
            coord, out, &s->global_fault_address, &completed, &fwrite,
            &transferred);
        if (st != ADRENO_IR3_RUNNING) {
            if (st == ADRENO_IR3_END || st == ADRENO_IR3_WAIT_BARRIER ||
                st == ADRENO_IR3_WAIT_SCALAR) {
                return ADRENO_IR3_BACKEND_FAULT;
            }
            s->global_fault_bytes_completed = completed;
            s->global_fault_write = fwrite;
            return st;
        }
        for (unsigned i = 0; i < 3; i++) {
            ir3_reg_write_fast(s, data_reg + i, false, out[i]);
        }
        s->global_load_instructions++;
        s->global_bytes_read += transferred;
        s->global_fault_address = 0;
        return ADRENO_IR3_RUNNING;
    }

    /*
     * Mesa ir3-cat6.xml: A6xx bindless typed 2D image load/store:
     * {LDIB,STIB}.B.typed.2d.{f16,f32,u16,u32,s16,s32}.{1..4}.imm.baseB.
     */
    if (typed && (store || ibo_op == 0x06)) {
        bool thalf = (type == F16 || type == U16 || type == S16);
        if ((store && field(word, 0, 1)) || field(word, 4, 4) ||
            !field(word, 8, 1) || dims != 2 || field(word, 20, 4) != 6 ||
            field(word, 40, 1) || type > S32 || field(word, 52, 2) != 2 ||
            field(word, 54, 5) || base_slot >= 5) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        uint32_t coord[3] = { 0, 0, 0 }, vals[4] = { 0, 0, 0, 0 };
        for (unsigned d = 0; d < dims; d++) {
            if (!memory_source(s, coordinate_reg + d, false, &coord[d])) {
                return ADRENO_IR3_BAD_REGISTER;
            }
        }
        for (unsigned i = 0; i < count; i++) {
            if (store ? !memory_source(s, data_reg + i, thalf, &vals[i]) :
                        !gpr_available(s, data_reg + i, thalf)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
        }
        if (!s->ibo_ops || !s->ibo_ops->image_access) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        size_t completed = 0, transferred = 0;
        bool fwrite = false;
        s->global_fault_address = 0;
        s->global_fault_bytes_completed = 0;
        s->global_fault_write = false;
        AdrenoIR3Status st = s->ibo_ops->image_access(s->ibo_opaque,
            store ? ADRENO_IR3_IMAGE_STORE : ADRENO_IR3_IMAGE_LOAD,
            base_slot, descriptor, dims, type, count, coord, vals,
            &s->global_fault_address, &completed, &fwrite, &transferred);
        if (st != ADRENO_IR3_RUNNING) {
            if (st == ADRENO_IR3_END || st == ADRENO_IR3_WAIT_BARRIER ||
                st == ADRENO_IR3_WAIT_SCALAR) {
                return ADRENO_IR3_BACKEND_FAULT;
            }
            if (store) {
                s->global_bytes_written += completed;
            }
            s->global_fault_bytes_completed = completed;
            s->global_fault_write = fwrite;
            return st;
        }
        if (store) {
            s->global_store_instructions++;
            s->global_bytes_written += transferred;
        } else {
            for (unsigned i = 0; i < count; i++) {
                ir3_reg_write_fast(s, data_reg + i, thalf, vals[i]);
            }
            s->global_load_instructions++;
            s->global_bytes_read += transferred;
        }
        s->global_fault_address = 0;
        s->global_fault_bytes_completed = 0;
        s->global_fault_write = false;
        return ADRENO_IR3_RUNNING;
    }

    /*
     * Mesa ir3-cat6.xml: the A6xx IBO opcode is bits 14..19, not the
     * old LDG/STG bits 54..58. A650 has no SSBO immediate-offset form.
     * Scope: {LDIB,STIB}.B.untyped.1d.{u16,u32}.{1..4}.imm, bindless bases
     * 0..4.
     */
    if (field(word, 0, 1) || field(word, 4, 4) || !field(word, 8, 1) ||
        field(word, 9, 3) || (!store && ibo_op != 0x06) ||
        field(word, 20, 4) != 6 || field(word, 40, 1) ||
        (type != U32 && type != U16) || field(word, 52, 2) != 2 ||
        field(word, 54, 5) || base_slot >= 5) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!memory_source(s, coordinate_reg, false, &coordinate)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    for (unsigned i = 0; i < count; i++) {
        uint32_t value = 0;
        if (store ? !memory_source(s, data_reg + i, half, &value) :
                    !gpr_available(s, data_reg + i, half)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        for (unsigned j = 0; store && j < component_bytes; j++) {
            data[i * component_bytes + j] = value >> (j * 8);
        }
    }
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    if (!s->ibo_ops || !s->ibo_ops->resolve) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    /* ir3_a6xx.c: SSBO offsets are shifted by log2(bit_size / 8). */
    bool data_access = false;
    AdrenoIR3Status status = s->ibo_ops->resolve(s->ibo_opaque,
        base_slot, descriptor, (uint64_t)coordinate * component_bytes,
        component_bytes, bytes, &s->global_fault_address, &data_access);
    s->global_fault_write = store && data_access;
    if (status != ADRENO_IR3_RUNNING) {
        if (status == ADRENO_IR3_END || status == ADRENO_IR3_WAIT_BARRIER ||
            status == ADRENO_IR3_WAIT_SCALAR) {
            /* A descriptor callback cannot end or suspend a guest shader. */
            return ADRENO_IR3_BACKEND_FAULT;
        }
        return status;
    }
    uint64_t va = s->global_fault_address;
    s->global_fault_write = store;
    if (bytes - 1 > UINT64_MAX - va) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!s->global_ops) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (store) {
        size_t completed = 0;
        if (!s->global_ops->write) {
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        bool ok = s->global_ops->write(s->global_opaque, va, data, bytes,
                                       &completed);
        if (completed > bytes) {
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        s->global_bytes_written += completed;
        if (!ok || completed != bytes) {
            s->global_fault_bytes_completed = completed;
            s->global_fault_address = completed < bytes ? va + completed : va;
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        s->global_store_instructions++;
    } else {
        if (!s->global_ops->read ||
            !s->global_ops->read(s->global_opaque, va, data, bytes)) {
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        for (unsigned i = 0; i < count; i++) {
            uint32_t value = 0;
            for (unsigned j = 0; j < component_bytes; j++) {
                value |= (uint32_t)data[i * component_bytes + j] << (j * 8);
            }
            ir3_reg_write_fast(s, data_reg + i, half, value);
        }
        s->global_load_instructions++;
        s->global_bytes_read += bytes;
    }
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    return ADRENO_IR3_RUNNING;
}

static uint32_t le32(const void *data)
{
    const uint8_t *b = data;

    return b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 |
           (uint32_t)b[3] << 24;
}

/* ldc.offsetD.N.imm.baseB DST, SRC1, UBO: up to a vec4 of a bindless UBO. */
static AdrenoIR3Status cat6_ldc(AdrenoIR3State *s, uint64_t word)
{
    unsigned count = field(word, 12, 2) + 1, dst = field(word, 32, 8);
    uint32_t vec4 = field(word, 24, 8), values[4];
    uint64_t offset, va, bytes;

    if (field(word, 49, 3) != U32 || field(word, 40, 1) ||
        field(word, 4, 2) || !field(word, 22, 1)) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    if (!s->preamble.resolve_ubo || !s->global_ops || !field(word, 8, 1) ||
        field(word, 6, 2) || field(word, 21, 1)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!field(word, 23, 1) && !ir3_reg_read_fast(s, vec4, false, &vec4)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    offset = (uint64_t)vec4 * 16 + field(word, 9, 2) * 4;
    AdrenoIR3Status status = s->preamble.resolve_ubo(s->preamble.opaque,
        field(word, 1, 3), field(word, 41, 8), &va, &bytes);
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }
    size_t want_bytes = (size_t)count * 4;
    size_t read_bytes = offset < bytes ?
        (want_bytes < bytes - offset ? want_bytes : bytes - offset) : 0;
    if (read_bytes && (offset > UINT64_MAX - va ||
                       read_bytes - 1 > UINT64_MAX - (va + offset))) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    memset(values, 0, want_bytes);
    if (read_bytes) {
        if (!s->global_ops->read(s->global_opaque, va + offset, values, read_bytes)) {
            s->global_fault_address = va + offset;
            s->global_fault_write = false;
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        s->global_bytes_read += read_bytes;
    }
    s->global_load_instructions++;
    for (unsigned i = 0; i < count; i++) {
        if (!ir3_reg_write_fast(s, dst + i, false, le32(&values[i]))) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

/* stc.TYPE c[DST], SRC, SIZE: full registers to the constant file. */
static AdrenoIR3Status cat6_stc(AdrenoIR3State *s, uint64_t word)
{
    const AdrenoIR3Preamble *p = &s->preamble;
    unsigned type = field(word, 49, 3), count = field(word, 24, 3);
    unsigned source = field(word, 1, 8), dst = field(word, 32, 8);

    if (field(word, 14, 9) || !field(word, 23, 1)) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    if (p->mode != ADRENO_IR3_PREAMBLE_RUN || !count ||
        (type != F32 && type != U32 && type != S32)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    dst += field(word, 40, 1) ? s->address[1] : 0;
    if (dst > p->constant_dwords || count > p->constant_dwords - dst) {
        return ADRENO_IR3_BAD_CONSTANT;
    }
    for (unsigned i = 0; i < count; i++) {
        if (!ir3_reg_read_fast(s, source + i, false, &p->constants[dst + i])) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        p->constant_valid[dst + i] = 1;
    }
    return ADRENO_IR3_RUNNING;
}

/* ldc.N.k.imm.baseB c[a1.x], OFFSET, UBO: N vec4 to the constant file. */
static AdrenoIR3Status cat6_ldc_k(AdrenoIR3State *s, uint64_t word)
{
    const AdrenoIR3Preamble *p = &s->preamble;
    unsigned dwords = (field(word, 32, 8) + 1) * 4;
    uint64_t offset = (uint64_t)field(word, 24, 8) * 16, va, bytes;
    unsigned first = s->address[1];
    uint32_t values[1024];

    if (field(word, 49, 2) != 3 || field(word, 40, 1) ||
        field(word, 4, 2) || !field(word, 22, 1)) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    if (p->mode != ADRENO_IR3_PREAMBLE_RUN || !p->resolve_ubo ||
        !s->global_ops || !field(word, 8, 1) || field(word, 6, 2) ||
        !field(word, 23, 1) || field(word, 21, 1)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (first % 16 || first > p->constant_dwords ||
        dwords > p->constant_dwords - first) {
        return ADRENO_IR3_BAD_CONSTANT;
    }
    AdrenoIR3Status status = p->resolve_ubo(p->opaque, field(word, 1, 3),
                                            field(word, 41, 8), &va, &bytes);
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }
    /*
     * Mesa ir3_nir_analyze_ubo_ranges.c rounds preamble UBO copies up to
     * 4-vec4 (64-byte) blocks even for smaller UBOs (e.g. 16 bytes); Adreno
     * A6xx bounds-checks ldc.k against the descriptor size and zero-fills
     * past the end without reading beyond va + bytes.
     */
    size_t want_bytes = (size_t)dwords * 4;
    size_t read_bytes = offset < bytes ?
        (want_bytes < bytes - offset ? want_bytes : bytes - offset) : 0;
    if (read_bytes && (offset > UINT64_MAX - va ||
                       read_bytes - 1 > UINT64_MAX - (va + offset))) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    memset(values, 0, want_bytes);
    if (read_bytes) {
        if (!s->global_ops->read(s->global_opaque, va + offset, values, read_bytes)) {
            s->global_fault_address = va + offset;
            s->global_fault_write = false;
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        s->global_bytes_read += read_bytes;
    }
    s->global_load_instructions++;
    for (unsigned i = 0; i < dwords; i++) {
        p->constants[first + i] = le32(&values[i]);
        p->constant_valid[first + i] = 1;
    }
    return ADRENO_IR3_RUNNING;
}

/* ldl.{f32,u32,s32} DST, l[SRC + OFF], SIZE */
static AdrenoIR3Status cat6_ldl(AdrenoIR3State *s, uint64_t word)
{
    unsigned type = field(word, 49, 3), count = field(word, 24, 8);
    unsigned dst = field(word, 32, 8);
    uint32_t address;

    if ((type != F32 && type != U32 && type != S32) || !field(word, 0, 1) ||
        !field(word, 23, 1) || field(word, 40, 9) || field(word, 52, 2) ||
        !count || count > 4) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!ir3_reg_read_fast(s, field(word, 14, 8), false, &address)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    int64_t start = (int64_t)address + signed_value(field(word, 1, 13), 13);
    if (start < 0 || (start & 3)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    /* The limit is the one of STL, see cat6(). */
    if (s->local_access_limit && (uint64_t)start >= s->local_access_limit) {
        start = 0;
    } else if (s->local_access_limit &&
               count * 4 > s->local_access_limit - (uint32_t)start) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!s->local_memory || (uint64_t)start > s->local_bytes ||
        count * 4 > s->local_bytes - (size_t)start) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    for (unsigned i = 0; i < count; i++) {
        if (dst + i >= ADRENO_IR3_GPRS ||
            !ir3_reg_write_fast(s, dst + i, false,
                                  le32(s->local_memory + start + i * 4))) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat6(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 54, 5), type = field(word, 49, 3);
    unsigned count = field(word, 24, 8), source = field(word, 1, 8);
    uint32_t address, values[4];
    int64_t offset = signed_value((field(word, 9, 5) << 8) |
                                  field(word, 32, 8), 13);

    if (field(word, 53, 1) &&
        (field(word, 14, 6) == 0x1d || field(word, 14, 6) == 0x06 ||
         field(word, 14, 6) == 0x0f)) {
        return cat6_ibo(s, word);
    }
    if (field(word, 52, 7) == 3 && field(word, 14, 6) == 0x1e) {
        return cat6_ldc_k(s, word);
    }
    if (field(word, 52, 7) == 2 && field(word, 14, 6) == 0x1e) {
        return cat6_ldc(s, word);
    }
    if (op == 28) {
        return cat6_stc(s, word);
    }
    if (op == 0 || op == 3) {
        return cat6_global(s, word);
    }
    if (op == 1) {
        return cat6_ldl(s, word);
    }
    /* STL.{f32,u32,s32}; vector data remains raw bits for all three types. */
    if (op != 4 || (type != F32 && type != U32 && type != S32) ||
        !field(word, 23, 1) || !field(word, 40, 1) ||
        field(word, 14, 9) || field(word, 52, 2) ||
        !count || count > 4) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!ir3_reg_read_fast(s, field(word, 41, 8), false, &address)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    for (unsigned i = 0; i < count; i++) {
        if (source + i >= ADRENO_IR3_GPRS ||
            !ir3_reg_read_fast(s, source + i, false, &values[i])) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    int64_t start = (int64_t)address + offset;
    size_t bytes = count * 4;
    bool redirected = false;
    if (start < 0 || (start & 3)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (s->local_access_limit) {
        /*
         * Mesa a6xx.xml SP_CS_CTRL_REG1 documents the observed STL/LDL
         * limit behavior: an out-of-range start is redirected to zero.
         * A vector straddling the boundary has no established contract
         * here and still faults; do not invent a per-component wrap.
         */
        if ((uint64_t)start >= s->local_access_limit) {
            start = 0;
            redirected = true;
        } else if (bytes > s->local_access_limit - (uint32_t)start) {
            return ADRENO_IR3_BAD_MEMORY;
        }
    }
    if (!s->local_memory || (uint64_t)start > s->local_bytes ||
        bytes > s->local_bytes - (size_t)start) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    /* No failing operation follows this point, so faults never partly store. */
    for (unsigned i = 0; i < count; i++) {
        for (unsigned j = 0; j < 4; j++) {
            s->local_memory[start + i * 4 + j] = values[i] >> (j * 8);
        }
    }
    s->local_store_instructions++;
    s->local_bytes_written += bytes;
    s->local_redirected_stores += redirected;
    return ADRENO_IR3_RUNNING;
}

/* A general or a shared register, not a0 or p0. */
static bool vector_register(unsigned reg)
{
    return reg < ADRENO_IR3_GPRS ||
           (reg >= ADRENO_IR3_SHARED_BASE &&
            reg < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS);
}

/* One operation on a modified operand. */
static ALWAYS_SPECIALIZED AdrenoIR3Status cat4_alu(const AdrenoIR3State *s,
    unsigned op, bool sat, bool half, bool dst_half, uint32_t raw, uint32_t *value)
{
    uint32_t wide;

    if (!float_widen(s, raw, half, &wide)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    double v = bits_float(wide);
    double res;
    switch (op) {
    case 0: /* rcp */
        if (v == 0.0 && !s->float_ftz) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        res = 1.0 / v;
        break;
    case 1: /* rsq */
    case 9: /* hrsq */
        if (v <= 0.0 && !s->float_ftz) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        res = 1.0 / sqrt(v);
        break;
    case 2: /* log2 */
    case 10: /* hlog2 */
        if (v <= 0.0 && !s->float_ftz) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        res = log2(v);
        break;
    case 3: /* exp2 */
    case 11: /* hexp2 */
        res = exp2(v);
        break;
    case 4: /* sin (radians) */
        res = sin(v);
        break;
    case 5: /* cos (radians) */
        res = cos(v);
        break;
    case 6: /* sqrt */
        if (v < 0.0 && !s->float_ftz) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        res = sqrt(v);
        break;
    default:
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (sat) {
        if (!(res >= 0.0)) { /* and a NaN */
            res = 0.0;
        } else if (res > 1.0) {
            res = 1.0;
        }
    }
    if (!s->float_ftz &&
        (!isfinite(res) || res < -FLT_MAX || res > FLT_MAX)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    AdrenoIR3Status status = float_result(s, (float)res, half || dst_half, value);
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }
    if (half && !dst_half && !float_widen(s, *value, true, value)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    return ADRENO_IR3_RUNNING;
}

/*
 * Mesa 25.1.9 freedreno/isa/ir3-cat4.xml: SFU unary ops (rcp/rsq/log2/exp2/
 * sin/cos/sqrt and half hrsq/hlog2/hexp2). Opt-in via enable_cat4_sfu so the
 * default strict core preserves existing negative assertions.
 */
static AdrenoIR3Status cat4(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 53, 6);
    unsigned repeat = field(word, 40, 2);
    bool half = !field(word, 52, 1);
    bool dst_half = half ^ field(word, 46, 1);
    bool sat = field(word, 42, 1);
    bool src_r = field(word, 43, 1);
    unsigned dst = field(word, 32, 8);
    uint16_t src = field(word, 0, 16);

    if (!s->enable_cat4_sfu) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (field(word, 47, 5) || field(word, 16, 16)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (op == 9 || op == 10 || op == 11) {
        if (!half) {
            return ADRENO_IR3_BAD_ENCODING;
        }
    } else if (op > 6) {
        return ADRENO_IR3_UNSUPPORTED;
    }

    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t raw, out_bits;
        AdrenoIR3Status status = multisrc(s, src, half, src_r ? i : 0,
                                          MOD_FLOAT, &raw);
        if (status == ADRENO_IR3_RUNNING) {
            status = cat4_alu(s, op, sat, half, dst_half, raw, &out_bits);
        }
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        if (!vector_register(dst + i) ||
            !ir3_reg_write_fast(s, dst + i, dst_half, out_bits)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

/*
 * Mesa 25.1.9 freedreno/isa/ir3-cat5.xml: direct 2D texture instructions
 * (isam=0, sam=3, saml=5, getsize=10). Opt-in via caller-supplied tex_ops so
 * default strict execution continues rejecting cat5 as ADRENO_IR3_UNSUPPORTED.
 */
static AdrenoIR3Status cat5(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 54, 5);
    unsigned type = field(word, 44, 3);
    unsigned wrmask = field(word, 40, 4);
    unsigned dst = field(word, 32, 8);
    unsigned tex = field(word, 25, 7);
    unsigned samp = field(word, 21, 4);
    unsigned src2 = field(word, 9, 8);
    unsigned src1 = field(word, 1, 8);
    bool full = field(word, 0, 1);
    bool src_half = !full;
    bool s2en_bindless = field(word, 51, 1);
    unsigned base_slot = 0;
    bool offsets = field(word, 52, 1);
    int32_t offset[2] = { 0, 0 };
    bool is_3d = field(word, 48, 1);

    if (op == 24 || op == 25) { /* dsxpp.1 and dsypp.1 */
        if (!s->enable_quad || type != F32 || wrmask != 1 || src_half ||
            field(word, 9, 23) || field(word, 47, 6)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        /* The .p half of the pair finds the whole result in place. */
        return field(word, 53, 1) ? ADRENO_IR3_RUNNING : ADRENO_IR3_WAIT_QUAD;
    }
    if (!s->tex_ops) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (type > S32 || !wrmask) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (s2en_bindless) {
        if (!s->enable_cat5_bindless || !s->tex_ops->sample_bindless) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        /* Reject A(49), SV(50), P(53); 3D(48) only for sam; O(52) for sam/samb/saml. */
        if (field(word, 49, 2) || field(word, 53, 1) || (offsets && is_3d) ||
            (is_3d && op != ADRENO_IR3_TEX_SAM) ||
            (offsets && op != ADRENO_IR3_TEX_SAM &&
             op != ADRENO_IR3_TEX_SAMB && op != ADRENO_IR3_TEX_SAML)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        unsigned desc_mode = field(word, 29, 3);
        unsigned src3 = field(word, 21, 8);
        base_slot = (field(word, 19, 2) << 1) | field(word, 47, 1);
        if (base_slot >= 5) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (desc_mode == 6) { /* CAT5_BINDLESS_IMM */
            samp = src3 & 0xfu;
            tex = (src3 >> 4) & 0xfu;
        } else if (desc_mode == 5 || desc_mode == 2 ||
                   ((desc_mode == 1 || desc_mode == 3) &&
                    (field(s->address[1], 0, 3) == base_slot ||
                     op == ADRENO_IR3_TEX_ISAM || op == ADRENO_IR3_TEX_ISAML ||
                     op == ADRENO_IR3_TEX_GETSIZE || op == ADRENO_IR3_TEX_GETINFO))) {
            /* CAT5_BINDLESS_{,A1_}{UNIFORM,NONUNIFORM}: full GPR holds (tex<<16)|samp */
            uint32_t pair;
            if (!ir3_reg_read_fast(s, src3, false, &pair)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            samp = pair & 0xffffu;
            tex = (pair >> 16) & 0xffffu;
        } else if (desc_mode == 7 &&
                   (field(s->address[1], 0, 3) == base_slot ||
                    op == ADRENO_IR3_TEX_ISAM || op == ADRENO_IR3_TEX_ISAML ||
                    op == ADRENO_IR3_TEX_GETSIZE || op == ADRENO_IR3_TEX_GETINFO)) {
            /*
             * CAT5_BINDLESS_A1_IMM: base of the sampler and the texture are in
             * a1.x. isam, isaml, getsize and getinfo use no sampler. One callback takes one
             * base, so a sampler from another set is refused.
             */
            samp = src3;
            tex = s->address[1] >> 3 & 0xff;
        } else {
            return ADRENO_IR3_UNSUPPORTED;
        }
    } else {
        if (!s->tex_ops->sample) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        /* Reject 3D, array, offset, and reserved control bits. */
        if (field(word, 47, 7)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }
    if (op != ADRENO_IR3_TEX_ISAM && op != ADRENO_IR3_TEX_SAM &&
        op != ADRENO_IR3_TEX_SAMB && op != ADRENO_IR3_TEX_SAML &&
        op != ADRENO_IR3_TEX_GETSIZE && op != ADRENO_IR3_TEX_ISAML &&
        op != ADRENO_IR3_TEX_GETINFO) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    /* .w, the samples, and what .x and .y are: not established. */
    if (op == ADRENO_IR3_TEX_GETINFO && (wrmask != 4 || type != U32)) {
        return ADRENO_IR3_UNSUPPORTED;
    }

    uint32_t c0 = 0, c1 = 0, c2 = 0;
    if (op == ADRENO_IR3_TEX_GETINFO) {
        /* No source. */
    } else if (op == ADRENO_IR3_TEX_GETSIZE) {
        if (!ir3_reg_read_fast(s, src1, src_half, &c0)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (src_half) {
            c0 &= 0xffffu;
        }
    } else if (op == ADRENO_IR3_TEX_ISAM || op == ADRENO_IR3_TEX_ISAML) {
        if (!vector_register(src1 + 1) ||
            !ir3_reg_read_fast(s, src1, src_half, &c0) ||
            !ir3_reg_read_fast(s, src1 + 1, src_half, &c1)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (src_half) {
            c0 = (uint32_t)signed_value(c0, 16);
            c1 = (uint32_t)signed_value(c1, 16);
        }
        if (op == ADRENO_IR3_TEX_ISAML &&
            !ir3_reg_read_fast(s, src2, src_half, &c2)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    } else {
        /* normalized float (u, v) in src1, src1+1; samb bias or saml lod in src2 */
        uint32_t r0, r1;
        if (!vector_register(src1 + 1) ||
            !ir3_reg_read_fast(s, src1, src_half, &r0) ||
            !ir3_reg_read_fast(s, src1 + 1, src_half, &r1)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (!float_widen(s, r0, src_half, &c0) || !float_widen(s, r1, src_half, &c1)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (op == ADRENO_IR3_TEX_SAML || op == ADRENO_IR3_TEX_SAMB || is_3d) {
            uint32_t r2;
            /* Mesa ir3_compiler_nir.c: when .o is set, src2 packs (off.x, off.y, lod/bias). */
            unsigned lod_reg = is_3d ? src1 + 2 : (offsets ? src2 + 2 : src2);
            if (!vector_register(lod_reg) ||
                !ir3_reg_read_fast(s, lod_reg, src_half, &r2)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            if (!float_widen(s, r2, src_half, &c2)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
        }
    }

    if (offsets) {
        /* Two integers, one register each (ir3_compiler_nir.c, has_off). */
        if (!vector_register(src2 + 1)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        for (unsigned i = 0; i < 2; i++) {
            uint32_t value = 0;
            if (!ir3_reg_read_fast(s, src2 + i, src_half, &value)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            offset[i] = signed_value(value, src_half ? 16 : 32);
            if (offset[i] < -8 || offset[i] > 7) {
                return ADRENO_IR3_UNSUPPORTED;
            }
        }
    }

    if (is_3d) {
        op = ADRENO_IR3_TEX_SAM_3D;
    }
    uint32_t rgba[4] = { 0, 0, 0, 0 };
    AdrenoIR3Status status = s2en_bindless ?
        s->tex_ops->sample_bindless(s->tex_opaque, (AdrenoIR3TexOp)op,
                                    base_slot, tex, samp, type,
                                    c0, c1, c2, offset, s->gradient, rgba) :
        s->tex_ops->sample(s->tex_opaque, (AdrenoIR3TexOp)op,
                           tex, samp, type, c0, c1, c2, offset, s->gradient,
                           rgba);
    if (status == ADRENO_IR3_WAIT_QUAD && (!s->enable_quad || s->gradient)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }

    /* Component n goes to dst + n; a component that is off leaves its register
     * alone. Mesa ir3_legalize.c and ir3_dce.c count on that. */
    bool dst_half = type_half(type);
    for (unsigned ch = 0; ch < 4; ch++) {
        if (!(wrmask & (1u << ch))) {
            continue;
        }
        uint32_t val = rgba[ch];
        if (type == F16) {
            if (!float_narrow(s, val, ROUND_EVEN, &val)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
        } else if (type == U16 || type == S16) {
            val &= 0xffffu;
        }
        if (!vector_register(dst + ch) ||
            !ir3_reg_write_fast(s, dst + ch, dst_half, val)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    s->tex_instructions++;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat7(AdrenoIR3State *s, uint64_t word)
{
    const uint64_t optional = (UINT64_C(1) << 44) | (UINT64_C(1) << 49) |
                              (UINT64_C(1) << 59) | (UINT64_C(1) << 60);

    /*
     * BAR.G. Mesa 25.1.9 uses bit 49 = 1. The earlier native encoder at
     * chromiumos/mesa a11d1bd247df18057ecb9945e01bf39ff85d8d9d leaves its
     * cat7 pad3[4] zero; this is also the actual A650 ZAP encoding. Accept
     * those two forms only, with the documented SS/JP/SY modifiers.
     */
    /* FENCE with any of G, L, R and W: every access here is done at once. */
    if ((word & ~(optional | UINT64_C(0xf) << 51)) ==
        UINT64_C(0xe080000000000000)) {
        return ADRENO_IR3_RUNNING;
    }
    if ((word & ~optional) != UINT64_C(0xe040000000000000)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    s->barrier_pc = s->pc;
    return ADRENO_IR3_WAIT_BARRIER;
}

AdrenoIR3Status adreno_ir3_release_quad(AdrenoIR3State *const lane[4])
{
    const AdrenoIR3State *first = NULL;
    uint32_t bits[4], result[4];

    for (unsigned i = 0; !first && i < 4; i++) {
        first = lane[i];
    }
    if (!first) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    uint64_t word = first->scalar_instruction, pc = first->pc;
    unsigned axis = field(word, 54, 1) ? 2 : 1;

    for (unsigned i = 0; i < 4; i++) {
        if (!lane[i]) {
            continue;
        }
        if (lane[i]->status != ADRENO_IR3_WAIT_QUAD ||
            lane[i]->pc != pc || lane[i]->scalar_instruction != word) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!ir3_reg_read_fast(lane[i], field(word, 1, 8), false, &bits[i])) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        bits[i] = flush_float(lane[i], bits[i], false);
    }
    for (unsigned i = 0; i < 4; i++) {
        if (!lane[i]) {
            continue;
        }
        AdrenoIR3Status status = float_result(lane[i],
            lane[i ^ axis] ? bits_float(bits[i | axis]) -
                             bits_float(bits[i & ~axis]) : 0, false,
            &result[i]);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        if (field(word, 32, 8) >= ADRENO_IR3_GPRS) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    for (unsigned i = 0; i < 4; i++) {
        if (!lane[i]) {
            continue;
        }
        if (!ir3_reg_write_fast(lane[i], field(word, 32, 8), false, result[i])) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        lane[i]->pc++;
        lane[i]->executed++;
        lane[i]->status = ADRENO_IR3_RUNNING;
    }
    return ADRENO_IR3_RUNNING;
}

bool adreno_ir3_waits_for_texture(const AdrenoIR3State *s)
{
    unsigned op = field(s->scalar_instruction, 54, 5);

    return s->status == ADRENO_IR3_WAIT_QUAD &&
           (op == ADRENO_IR3_TEX_SAM || op == ADRENO_IR3_TEX_SAMB);
}

AdrenoIR3Status adreno_ir3_release_texture(AdrenoIR3State *const lane[4])
{
    const AdrenoIR3State *first = NULL;
    float at[4][2], gradient[4] = { 0 };

    for (unsigned i = 0; i < 4; i++) {
        AdrenoIR3State *s = lane[i];
        if (!s) {
            continue;
        }
        first = first ? first : s;
        if (!adreno_ir3_waits_for_texture(s) || s->pc != first->pc ||
            s->scalar_instruction != first->scalar_instruction) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        uint64_t word = s->scalar_instruction;
        for (unsigned c = 0; c < 2; c++) {
            uint32_t bits;
            if (!ir3_reg_read_fast(s, field(word, 1, 8) + c,
                                     !field(word, 0, 1), &bits)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            if (!float_widen(s, bits, !field(word, 0, 1), &bits)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            at[i][c] = bits_float(bits);
        }
    }
    if (!first) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    /* One gradient for the quad: from its first row and first column. */
    for (unsigned c = 0; c < 2; c++) {
        if (lane[0] && lane[1]) {
            gradient[c] = at[1][c] - at[0][c];
        } else if (lane[2] && lane[3]) {
            gradient[c] = at[3][c] - at[2][c];
        }
        if (lane[0] && lane[2]) {
            gradient[2 + c] = at[2][c] - at[0][c];
        } else if (lane[1] && lane[3]) {
            gradient[2 + c] = at[3][c] - at[1][c];
        }
    }
    for (unsigned i = 0; i < 4; i++) {
        AdrenoIR3State *s = lane[i];
        if (!s) {
            continue;
        }
        s->gradient = gradient;
        AdrenoIR3Status status = cat5(s, s->scalar_instruction);
        s->gradient = NULL;
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        s->pc++;
        s->executed++;
        s->status = ADRENO_IR3_RUNNING;
    }
    return ADRENO_IR3_RUNNING;
}

/*
 * Where predication turns a fiber off, its instructions have no effect
 * (ir3-cat0.xml, predt). Jumps, ends and waits are not part of such a region.
 */
static bool predicated_off(const AdrenoIR3State *s)
{
    return s->predication && s->predication_mask != (s->predication == 1);
}

/* What instructions change besides registers, status and their count. */
typedef struct SavedState {
    uint64_t pc, varying_components_read, barrier_pc, tex_instructions;
    uint64_t local_store_instructions, local_bytes_written;
    uint64_t local_redirected_stores;
    uint64_t global_load_instructions, global_store_instructions;
    uint64_t global_bytes_read;
    bool varying_inputs_released, killed, predication_mask;
    uint8_t predication;
} SavedState;

#define IR3_SAVED_STATE(X)                                                  \
    X(pc) X(varying_components_read) X(barrier_pc) X(tex_instructions)      \
    X(varying_inputs_released) X(killed) X(predication_mask) X(predication)
#define IR3_SAVED_MEMORY_STATE(X)                                           \
    X(local_store_instructions) X(local_bytes_written)                      \
    X(local_redirected_stores) X(global_load_instructions)                  \
    X(global_store_instructions) X(global_bytes_read)

static void take_back(AdrenoIR3State *s, const SavedState *saved,
                      const AdrenoIR3Undo *undo, bool memory)
{
    undo_registers(undo);
#define RESTORE(name) s->name = saved->name;
    IR3_SAVED_STATE(RESTORE)
    if (memory) {
        IR3_SAVED_MEMORY_STATE(RESTORE)
    }
#undef RESTORE
    s->undo = NULL;
}

static inline uint64_t read_le64(const uint8_t *p)
{
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    uint64_t v;
    memcpy(&v, p, sizeof(v));
    return v;
#else
    uint64_t word = 0;
    for (unsigned j = 0; j < 8; j++) {
        word |= (uint64_t)p[j] << (8 * j);
    }
    return word;
#endif
}

bool adreno_ir3_has_preamble(const uint8_t *code_le, size_t code_bytes)
{
    for (size_t i = 0; i < code_bytes / 8; i++) {
        uint64_t word = read_le64(code_le + 8 * i);
        uint32_t hi = word >> 32;
        unsigned type = field(word, 50, 3);

        if ((hi & ~UINT32_C(0x18001000)) == 0x03820000) { /* SHPS, any SY/JP/SS */
            return true;
        }
        /*
         * Direct full-width immediate MOVs can initialize private GPRs
         * before SHPS. They need no lane inputs and are safe to replay.
         * Stop at any other instruction, including branches and stores.
         */
        if (word >> 61 != 1 || field(word, 57, 2) || field(word, 53, 2) != 2 ||
            field(word, 49, 1) || field(word, 42, 1) || type_half(type) ||
            type > S32 || type != field(word, 46, 3) ||
            field(word, 32, 8) + field(word, 40, 2) >= ADRENO_IR3_GPRS) {
            return false;
        }
    }
    return false;
}

/*
 * Fast-path eligibility: single-iteration cat2/cat3/cat4 instructions (repeat==0,
 * not cat2 bary.f/flat.b opcode 57, not shared scalar ALU) validate all inputs
 * before writing a single destination register at the end and never mutate
 * SavedState fields or return WAIT_QUAD. They therefore need no SavedState copy
 * or undo log.
 */
static inline bool single_alu_no_undo(const AdrenoIR3State *s,
                                      uint64_t instruction, unsigned category)
{
    if (category == 2) {
        return field(instruction, 40, 2) == 0 &&
               field(instruction, 53, 6) != 57 &&
               (!shared_destination(instruction) || owns_shared(s));
    }
    if (category == 3) {
        return field(instruction, 40, 2) == 0;
    }
    if (category == 4) {
        return field(instruction, 40, 2) == 0;
    }
    return false;
}

static inline AdrenoIR3Status adreno_ir3_step_checked(AdrenoIR3State *s,
                                                      uint64_t instruction,
                                                      size_t instruction_count)
{
    AdrenoIR3Status status;
    unsigned category = instruction >> 61;

    if (!s->predication && s->pc < instruction_count &&
        single_alu_no_undo(s, instruction, category)) {
        s->undo = NULL;
        switch (category) {
        case 2: status = cat2(s, instruction, NULL); break;
        case 3: status = cat3(s, instruction); break;
        default: status = cat4(s, instruction); break;
        }
        if (status != ADRENO_IR3_RUNNING) {
            s->status = status;
            s->fault_instruction = instruction;
            return status;
        }
        s->pc++;
        s->executed++;
        return ADRENO_IR3_RUNNING;
    }

    IR3_UNINITIALIZED SavedState saved;
    IR3_UNINITIALIZED AdrenoIR3Undo undo;
#define SAVE(name) saved.name = s->name;
    IR3_SAVED_STATE(SAVE)
    if (category == 6) {
        IR3_SAVED_MEMORY_STATE(SAVE)
    }
#undef SAVE
    undo.count = 0;
    s->undo = &undo;
    if (s->pc >= instruction_count) {
        status = ADRENO_IR3_BAD_BRANCH;
    } else if (predicated_off(s) && category) {
        status = category == 7 ||
                 (shared_destination(instruction) && !owns_shared(s)) ?
            ADRENO_IR3_UNSUPPORTED : ADRENO_IR3_RUNNING;
    } else if (s->predication && !category &&
               (field(instruction, 49, 1) ? field(instruction, 55, 4) < 13 :
                field(instruction, 55, 4))) {
        status = ADRENO_IR3_UNSUPPORTED;
    } else {
        switch (category) {
        case 0: status = cat0(s, instruction, instruction_count); break;
        case 1:
        case 2:
            if (shared_destination(instruction) &&
                !owns_shared(s)) {
                if (!s->enable_scalar_alu) {
                    status = ADRENO_IR3_UNSUPPORTED;
                } else {
                    /* No lane advances or writes a shared bank on arrival. */
                    s->undo = NULL;
                    s->scalar_instruction = instruction;
                    s->status = ADRENO_IR3_WAIT_SCALAR;
                    return s->status;
                }
            } else {
                status = category == 1 ? cat1(s, instruction) : cat2(s, instruction, NULL);
            }
            break;
        case 3: status = cat3(s, instruction); break;
        case 4: status = cat4(s, instruction); break;
        case 5:
            status = cat5(s, instruction);
            if (status == ADRENO_IR3_WAIT_QUAD) {
                take_back(s, &saved, &undo, false);
                s->scalar_instruction = instruction;
                s->status = status;
                return status;
            }
            break;
        case 6:
            if (wave_shuffle(instruction) && s->enable_scalar_alu) {
                s->undo = NULL;
                s->scalar_instruction = instruction;
                s->status = ADRENO_IR3_WAIT_SCALAR;
                return s->status;
            }
            status = cat6(s, instruction);
            break;
        case 7: status = cat7(s, instruction); break;
        default: status = ADRENO_IR3_UNSUPPORTED; break;
        }
    }
    if (status != ADRENO_IR3_RUNNING && status != ADRENO_IR3_END &&
        status != ADRENO_IR3_WAIT_BARRIER) {
        /* DMA writes are external side effects, even when the instruction fails. */
        take_back(s, &saved, &undo, category == 6);
        s->status = status;
        s->fault_instruction = instruction;
        return status;
    }
    if (category != 0 ||
        ((field(instruction, 55, 4) | (field(instruction, 49, 1) << 4)) == 0)) {
        s->pc++;
    }
    s->undo = NULL;
    s->executed++;
    s->status = status;
    return status;
}

AdrenoIR3Status adreno_ir3_step(AdrenoIR3State *s, uint64_t instruction,
                               size_t instruction_count)
{
    if (s->status != ADRENO_IR3_RUNNING) {
        return s->status;
    }
    if (s->pc < instruction_count && fegetround() != FE_TONEAREST) {
        s->status = ADRENO_IR3_NUMERIC_RANGE;
        s->fault_instruction = instruction;
        return s->status;
    }
    return adreno_ir3_step_checked(s, instruction, instruction_count);
}

/*
 * A decoded program. A fragment shader of thousands of instructions runs once
 * for each pixel, and taking the same instructions apart again takes longer
 * than what they do. So the common ones are decoded once for a draw, for
 * states with the same constants and register limits, into the function for
 * the operation and its operands. Such a function either does the whole instruction, with
 * the code that adreno_ir3_step() uses, or changes nothing and returns false.
 * Then, and for all others, adreno_ir3_step() does it and reports a fault.
 */
enum { BANK_REGISTERS, BANK_POOL, BANK_SHARED };

typedef struct FastSource {
    uint32_t index; /* in half registers for a half source */
    uint32_t keep, flip; /* absolute value, negation, complement */
    uint8_t bank; /* BANK_*: a value of the program is already modified */
    uint8_t step; /* for each repeat */
    uint8_t integer_mods; /* signed absolute value and negation */
} FastSource;

typedef struct FastOp {
    uint16_t function; /* 0: not decoded */
    uint8_t dst;
    uint8_t repeat : 2, sat : 1, condition : 3;
    uint8_t special : 1; /* the destination is a0 or p0 */
    uint8_t shared : 1; /* the destination is r48 or above */
    uint8_t from : 3, to : 3, round : 2; /* cat1 */
    bool skip; /* nothing but the next instruction where predication is off */
    uint32_t target; /* of a branch */
    FastSource source[3];
} FastOp;

struct AdrenoIR3Program {
    const uint8_t *code;
    size_t count;
    unsigned full_reg_count, half_reg_count;
    const uint32_t *constants;
    AdrenoIR3HalfConstants half_constants;
    bool owns_shared, enable_cat4_sfu;
    uint32_t *pool; /* constants and immediates */
    size_t pooled;
    FastOp op[];
};

static ALWAYS_SPECIALIZED uint32_t fast_read(const AdrenoIR3State *s,
    const FastOp *op, unsigned n, unsigned repeat, bool half, unsigned kind)
{
    const FastSource *source = &op->source[n];
    const uint32_t *const bank[] = { s->r, s->program->pool, s->preamble.shared };
    unsigned index = source->index + source->step * repeat;
    uint32_t v = half ? bank[source->bank][index / 2] >> (16 * (index & 1)) :
                        bank[source->bank][index];

    v = (v & source->keep) ^ source->flip;
    return kind == MOD_SIGNED && source->integer_mods ?
           modifier(v, source->integer_mods, half, kind) : v & width_mask(half);
}

static ALWAYS_SPECIALIZED bool fast_write(AdrenoIR3State *s, const FastOp *op,
                                          unsigned repeat, bool half, uint32_t value)
{
    if (op->special) {
        return ir3_reg_write_fast(s, op->dst, half, value);
    }
    unsigned reg = op->dst + repeat;
    uint32_t *bank = op->shared ? s->preamble.shared : s->r;
    if (half) {
        write_component(&bank[reg / 2], reg, true, value);
    } else {
        bank[reg] = value;
    }
    return true;
}

static ALWAYS_SPECIALIZED bool fast_cat2(AdrenoIR3State *s, const FastOp *op,
                                         unsigned opcode, bool half, bool dst_half)
{
    unsigned kind = opcode <= 13 ? MOD_FLOAT :
                    (opcode >= 28 && opcode <= 31) || opcode >= 51 ?
                    MOD_BITS : MOD_SIGNED;

    for (unsigned i = 0; i <= op->repeat; i++) {
        uint32_t a = fast_read(s, op, 0, i, half, kind), result;
        uint32_t b = cat2_unary(opcode) ? 0 : fast_read(s, op, 1, i, half, kind);
        if (cat2_alu(s, opcode, op->condition, op->sat, half, dst_half, a, b,
                     &result) != ADRENO_IR3_RUNNING ||
            !fast_write(s, op, i, dst_half, result)) {
            return false;
        }
    }
    return true;
}

static ALWAYS_SPECIALIZED bool fast_cat3(AdrenoIR3State *s, const FastOp *op,
                                         unsigned opcode, bool dst_half)
{
    bool half = opcode == 6 || opcode == 8;
    unsigned kind = opcode == 6 || opcode == 7 ? MOD_FLOAT :
                    opcode == 8 || opcode == 9 ? MOD_BITS : MOD_SIGNED;

    for (unsigned i = 0; i <= op->repeat; i++) {
        uint32_t a = fast_read(s, op, 0, i, half, kind), result;
        uint32_t b = fast_read(s, op, 1, i, half, kind);
        uint32_t c = fast_read(s, op, 2, i, half, kind);
        if (cat3_alu(s, opcode, op->sat, dst_half, a, b, c, &result) !=
            ADRENO_IR3_RUNNING ||
            !fast_write(s, op, i, dst_half, result)) {
            return false;
        }
    }
    return true;
}

static ALWAYS_SPECIALIZED bool fast_cat1(AdrenoIR3State *s, const FastOp *op,
                                         bool from_half, bool to_half, bool copy)
{
    for (unsigned i = 0; i <= op->repeat; i++) {
        uint32_t value = fast_read(s, op, 0, i, from_half, MOD_BITS);
        if ((!copy && convert(s, value, op->from, op->to, op->round, &value) !=
                      ADRENO_IR3_RUNNING) ||
            !fast_write(s, op, i, to_half, value)) {
            return false;
        }
    }
    return true;
}

static ALWAYS_SPECIALIZED bool fast_cat4(AdrenoIR3State *s, const FastOp *op,
                                         unsigned opcode, bool half, bool dst_half)
{
    for (unsigned i = 0; i <= op->repeat; i++) {
        uint32_t a = fast_read(s, op, 0, i, half, MOD_FLOAT), result;
        if (cat4_alu(s, opcode, op->sat, half, dst_half, a, &result) !=
            ADRENO_IR3_RUNNING ||
            !fast_write(s, op, i, dst_half, result)) {
            return false;
        }
    }
    return true;
}

typedef bool (*FastFunction)(AdrenoIR3State *s, const FastOp *op);

static bool fast_nop(AdrenoIR3State *s, const FastOp *op)
{
    (void)s;
    (void)op;
    return true;
}

/* The program counter goes on by one after each function. */
static bool fast_jump(AdrenoIR3State *s, const FastOp *op)
{
    s->pc = (uint64_t)op->target - 1;
    return true;
}

static bool fast_branch(AdrenoIR3State *s, const FastOp *op)
{
    if (s->predicate[op->source[0].index] ^ op->source[0].flip) {
        s->pc = (uint64_t)op->target - 1;
    }
    return true;
}

#define FAST_CAT2(X) \
    X(0) X(1) X(2) X(3) X(4) X(5) X(6) X(9) X(10) X(11) X(12) X(13) \
    X(16) X(17) X(18) X(19) X(20) X(21) X(22) X(23) X(24) X(25) X(26) \
    X(28) X(29) X(30) X(31) X(48) X(49) X(50) X(51) X(53) X(54) X(55) X(56) X(61)
#define FAST_CAT3(X) X(3) X(4) X(5) X(6) X(7) X(8) X(9)

#define DEFINE_CAT2(o) \
    static bool fast_2_##o##_ff(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat2(s, op, o, false, false); } \
    static bool fast_2_##o##_fh(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat2(s, op, o, false, true); } \
    static bool fast_2_##o##_hf(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat2(s, op, o, true, false); } \
    static bool fast_2_##o##_hh(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat2(s, op, o, true, true); }
#define FAST_CAT4(X) X(0) X(1) X(2) X(3) X(4) X(5) X(6) X(9) X(10) X(11)
#define DEFINE_CAT4(o) \
    static bool fast_4_##o##_ff(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat4(s, op, o, false, false); } \
    static bool fast_4_##o##_fh(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat4(s, op, o, false, true); } \
    static bool fast_4_##o##_hf(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat4(s, op, o, true, false); } \
    static bool fast_4_##o##_hh(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat4(s, op, o, true, true); }
#define DEFINE_CAT3(o) \
    static bool fast_3_##o##_f(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat3(s, op, o, false); } \
    static bool fast_3_##o##_h(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat3(s, op, o, true); }
#define DEFINE_CAT1(name, from, to, copy) \
    static bool fast_1_##name(AdrenoIR3State *s, const FastOp *op) \
    { return fast_cat1(s, op, from, to, copy); }
FAST_CAT2(DEFINE_CAT2)
FAST_CAT3(DEFINE_CAT3)
FAST_CAT4(DEFINE_CAT4)
DEFINE_CAT1(copy_f, false, false, true)
DEFINE_CAT1(copy_h, true, true, true)
DEFINE_CAT1(ff, false, false, false)
DEFINE_CAT1(fh, false, true, false)
DEFINE_CAT1(hf, true, false, false)
DEFINE_CAT1(hh, true, true, false)

enum {
    FAST_NONE, FAST_NOP, FAST_JUMP, FAST_BRANCH, FAST_COPY, /* 2: full, half */
    FAST_CONVERT = FAST_COPY + 2, /* 4: from half * 2 + to half */
    FAST_3 = 16, /* 2 for each operation */
    FAST_2 = 64, /* 4 for each operation */
    FAST_4 = FAST_2 + 64 * 4, /* as FAST_2 */
};

#define ENTRY_CAT2(o) \
    [FAST_2 + (o) * 4] = fast_2_##o##_ff, [FAST_2 + (o) * 4 + 1] = fast_2_##o##_fh, \
    [FAST_2 + (o) * 4 + 2] = fast_2_##o##_hf, [FAST_2 + (o) * 4 + 3] = fast_2_##o##_hh,
#define ENTRY_CAT4(o) \
    [FAST_4 + (o) * 4] = fast_4_##o##_ff, [FAST_4 + (o) * 4 + 1] = fast_4_##o##_fh, \
    [FAST_4 + (o) * 4 + 2] = fast_4_##o##_hf, [FAST_4 + (o) * 4 + 3] = fast_4_##o##_hh,
#define ENTRY_CAT3(o) \
    [FAST_3 + (o) * 2] = fast_3_##o##_f, [FAST_3 + (o) * 2 + 1] = fast_3_##o##_h,
static const FastFunction fast_functions[] = {
    [FAST_NOP] = fast_nop, [FAST_JUMP] = fast_jump, [FAST_BRANCH] = fast_branch,
    [FAST_COPY] = fast_1_copy_f, [FAST_COPY + 1] = fast_1_copy_h,
    [FAST_CONVERT] = fast_1_ff, [FAST_CONVERT + 1] = fast_1_fh,
    [FAST_CONVERT + 2] = fast_1_hf, [FAST_CONVERT + 3] = fast_1_hh,
    FAST_CAT3(ENTRY_CAT3)
    FAST_CAT2(ENTRY_CAT2)
    FAST_CAT4(ENTRY_CAT4)
};

static uint32_t *decode_value(AdrenoIR3Program *program, FastSource *source,
                              bool half)
{
    source->bank = BANK_POOL;
    source->keep = UINT32_MAX;
    source->index = half ? program->pooled * 2 : program->pooled;
    return &program->pool[program->pooled++];
}

/* A shared register that is the fiber's own, as ir3_reg_read_fast() has it. */
static bool shared_register(const AdrenoIR3State *s, unsigned index)
{
    return owns_shared(s) && index >= ADRENO_IR3_SHARED_BASE &&
           index < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS;
}

/*
 * A direct register or constant, with its modifiers. The constants do not
 * change during a draw, and one that cannot be read is left to
 * adreno_ir3_step().
 */
static bool decode_register(const AdrenoIR3State *s, AdrenoIR3Program *program,
                            FastOp *op, unsigned n, unsigned index, bool constant,
                            bool half, bool step, unsigned mods, unsigned kind)
{
    FastSource *source = &op->source[n];
    uint32_t sign = half ? 0x8000 : 0x80000000;

    if (constant) {
        for (unsigned i = 0; i <= (step ? op->repeat : 0); i++) {
            FastSource next = { 0 };
            uint32_t value;
            if (read_source(s, index + i, true, half, kind == MOD_FLOAT, &value) !=
                ADRENO_IR3_RUNNING) {
                return false;
            }
            *decode_value(program, i ? &next : source, half) =
                modifier(value, mods, half, kind);
        }
        source->step = step ? half ? 2 : 1 : 0;
        return true;
    }
    source->index = index;
    source->step = step;
    source->keep = kind == MOD_FLOAT && (mods & 2) ? ~sign : UINT32_MAX;
    source->flip = !(mods & 1) ? 0 : kind == MOD_FLOAT ? sign :
                   kind == MOD_BITS ? UINT32_MAX : 0;
    source->integer_mods = kind == MOD_SIGNED ? mods : 0;
    if (shared_register(s, index) &&
        shared_register(s, index + (step ? op->repeat : 0))) {
        source->bank = BANK_SHARED;
        source->index = index - ADRENO_IR3_SHARED_BASE;
        return true;
    }
    return gpr_available(s, index + (step ? op->repeat : 0), half);
}

static bool decode_multisrc(const AdrenoIR3State *s, AdrenoIR3Program *program,
                            FastOp *op, unsigned n, uint16_t encoded, bool half,
                            bool step, unsigned kind)
{
    unsigned mode = (encoded >> 11) & 7, mods = encoded >> 14;
    uint32_t value;

    if (kind == MOD_BITS && (mods & 2)) {
        return false;
    }
    switch (mode) {
    case 0:
        return !(encoded & 0x300) &&
               decode_register(s, program, op, n, encoded & 255, false, half,
                               step, mods, kind);
    case 2:
    case 6:
        return decode_register(s, program, op, n, encoded & 0x7ff, true, half,
                               step, mods, kind);
    case 4:
    case 5: /* the same for each repeat */
        if (multisrc(s, encoded, half, 0, kind, &value) != ADRENO_IR3_RUNNING) {
            return false;
        }
        *decode_value(program, &op->source[n], half) = value;
        return true;
    default:
        return false;
    }
}

static bool decode_destination(const AdrenoIR3State *s, FastOp *op, uint64_t word,
                               bool half)
{
    op->dst = field(word, 32, 8);
    op->special = op->dst == 244 || op->dst == 245 || (op->dst >= 248 && op->dst < 252);
    if (shared_register(s, op->dst) && shared_register(s, op->dst + op->repeat)) {
        op->shared = true;
        op->dst -= ADRENO_IR3_SHARED_BASE;
        return true;
    }
    return op->special ? !op->repeat : gpr_available(s, op->dst + op->repeat, half);
}

static unsigned decode_cat1(const AdrenoIR3State *s, AdrenoIR3Program *program,
                            FastOp *op, uint64_t word)
{
    unsigned from = field(word, 50, 3), to = field(word, 46, 3);
    unsigned form = field(word, 53, 2);
    uint32_t source = word;

    if (field(word, 57, 2) || field(word, 42, 1) || field(word, 49, 1) ||
        form == 3 || from > S32 || to > S32) {
        return FAST_NONE;
    }
    op->from = from;
    op->to = to;
    op->round = field(word, 55, 2);
    if (form == 2) {
        *decode_value(program, &op->source[0], type_half(from)) = source;
    } else if (source > (form ? 0x7ffU : 255U) ||
               !decode_register(s, program, op, 0, source, form, type_half(from),
                                field(word, 43, 1), 0,
                                from <= F32 ? MOD_FLOAT : MOD_BITS)) {
        return FAST_NONE;
    }
    if (!decode_destination(s, op, word, type_half(to))) {
        return FAST_NONE;
    }
    if (from == to) {
        return FAST_COPY + type_half(from);
    }
    /* These can fail on a value. */
    if (op->repeat && from <= F32 && (to > F32 || op->round != ROUND_EVEN)) {
        return FAST_NONE;
    }
    if (op->repeat && to == F16 && op->round != ROUND_EVEN) {
        return FAST_NONE;
    }
    return FAST_CONVERT + type_half(from) * 2 + type_half(to);
}

static unsigned decode_cat2(const AdrenoIR3State *s, AdrenoIR3Program *program,
                            FastOp *op, uint64_t word)
{
    unsigned opcode = field(word, 53, 6);
    bool half = !field(word, 52, 1), dst_half = half ^ field(word, 46, 1);
    unsigned kind = opcode <= 13 ? MOD_FLOAT :
                    (opcode >= 28 && opcode <= 31) || opcode >= 51 ?
                    MOD_BITS : MOD_SIGNED;

    op->sat = field(word, 42, 1);
    op->condition = field(word, 48, 3);
    if (!cat2_supported(opcode) || field(word, 47, 1) ||
        ((opcode == 5 || opcode == 20 || opcode == 21) && op->condition > 5) ||
        (op->sat && (opcode == 5 || opcode > 19 ||
                     (opcode > 13 && opcode < 16))) ||
        !decode_multisrc(s, program, op, 0, word, half, field(word, 43, 1), kind) ||
        (!cat2_unary(opcode) &&
         !decode_multisrc(s, program, op, 1, word >> 16, half,
                          field(word, 51, 1), kind)) ||
        !decode_destination(s, op, word, dst_half)) {
        return FAST_NONE;
    }
    return FAST_2 + opcode * 4 + half * 2 + dst_half;
}

static unsigned decode_cat3(const AdrenoIR3State *s, AdrenoIR3Program *program,
                            FastOp *op, uint64_t word)
{
    unsigned opcode = field(word, 55, 4);
    unsigned a = field(word, 0, 13), c = field(word, 16, 13);
    bool half = opcode == 6 || opcode == 8;
    bool dst_half = half ^ field(word, 46, 1);
    unsigned kind = opcode == 6 || opcode == 7 ? MOD_FLOAT :
                    opcode == 8 || opcode == 9 ? MOD_BITS : MOD_SIGNED;

    op->sat = field(word, 42, 1);
    if (field(word, 13, 1) || opcode < 3 || opcode > 9 ||
        (op->sat && opcode != 6 && opcode != 7) ||
        (a >> 11 == 0 ? a & 0x300 : a >> 11 != 2) ||
        (c >> 11 == 0 ? c & 0x300 : c >> 11 != 2) ||
        !decode_register(s, program, op, 0, a & (a >> 11 ? 0x7ff : 255), a >> 11,
                         half, field(word, 43, 1), field(word, 14, 1), kind) ||
        !decode_register(s, program, op, 1, field(word, 47, 8), false,
                         half, field(word, 15, 1), field(word, 30, 1), kind) ||
        !decode_register(s, program, op, 2, c & (c >> 11 ? 0x7ff : 255), c >> 11,
                         half, field(word, 29, 1), field(word, 31, 1), kind) ||
        !decode_destination(s, op, word, dst_half)) {
        return FAST_NONE;
    }
    return FAST_3 + opcode * 2 + dst_half;
}

static unsigned decode_cat4(const AdrenoIR3State *s, AdrenoIR3Program *program,
                            FastOp *op, uint64_t word)
{
    unsigned opcode = field(word, 53, 6);
    bool half = !field(word, 52, 1), dst_half = half ^ field(word, 46, 1);

    op->sat = field(word, 42, 1);
    if (!s->enable_cat4_sfu || field(word, 47, 5) || field(word, 16, 16) ||
        !(opcode <= 6 || (half && opcode >= 9 && opcode <= 11)) ||
        !decode_multisrc(s, program, op, 0, word, half, field(word, 43, 1),
                         MOD_FLOAT) ||
        !decode_destination(s, op, word, dst_half) || op->special) {
        return FAST_NONE;
    }
    return FAST_4 + opcode * 4 + half * 2 + dst_half;
}

static unsigned decode_cat0(FastOp *op, uint64_t word, size_t pc, size_t count)
{
    unsigned opcode = field(word, 55, 4) | (field(word, 49, 1) << 4);

    if (!opcode) {
        return field(word, 37, 3) || field(word, 45, 3) || field(word, 52, 3) ?
               FAST_NONE : FAST_NOP;
    }
    int64_t target = (int64_t)pc + signed_value(word, 32);
    if (field(word, 48, 1) || field(word, 40, 3) || target < 0 ||
        target >= (int64_t)count || (opcode == 1 && field(word, 37, 3))) {
        return FAST_NONE;
    }
    op->target = target;
    op->source[0].index = field(word, 53, 2);
    op->source[0].flip = field(word, 52, 1);
    return opcode == 1 ? FAST_BRANCH : opcode == 2 ? FAST_JUMP : FAST_NONE;
}

AdrenoIR3Program *adreno_ir3_decode(const AdrenoIR3State *s,
                                    const uint8_t *code_le, size_t code_bytes)
{
    size_t count = code_bytes / 8;
    AdrenoIR3Program *program;

    if (!s->float_ftz || !s->merged_regs || !s->constants || !count ||
        count > UINT32_MAX / 2 || (code_bytes & 7)) {
        return NULL;
    }
    program = calloc(1, sizeof(*program) + count * sizeof(program->op[0]));
    if (!program) {
        return NULL;
    }
    /* Three sources of up to four parts: more than any instruction needs. */
    program->pool = calloc(count, 12 * sizeof(uint32_t));
    if (!program->pool) {
        free(program);
        return NULL;
    }
    program->code = code_le;
    program->count = count;
    program->constants = s->constants;
    program->half_constants = s->half_constants;
    program->owns_shared = owns_shared(s);
    program->enable_cat4_sfu = s->enable_cat4_sfu;
    program->full_reg_count = s->full_reg_count;
    program->half_reg_count = s->half_reg_count;
    for (size_t i = 0; i < count; i++) {
        uint64_t word = read_le64(code_le + i * 8);
        FastOp op = { .repeat = field(word, 40, 2) };
        unsigned function = FAST_NONE;

        switch (word >> 61) {
        case 0: function = decode_cat0(&op, word, i, count); break;
        case 1: function = decode_cat1(s, program, &op, word); break;
        case 2: function = decode_cat2(s, program, &op, word); break;
        case 3: function = decode_cat3(s, program, &op, word); break;
        case 4: function = decode_cat4(s, program, &op, word); break;
        }
        op.function = function;
        op.skip = word >> 61 && word >> 61 != 7 &&
                  (!shared_destination(word) || owns_shared(s));
        program->op[i] = op;
    }
    return program;
}

void adreno_ir3_program_free(AdrenoIR3Program *program)
{
    if (program) {
        free(program->pool);
    }
    free(program);
}

/* The fiber's program, if it was decoded for this code and such a fiber. */
static const AdrenoIR3Program *program_of(const AdrenoIR3State *s,
                                          const uint8_t *code_le, size_t count)
{
    const AdrenoIR3Program *program = s->program;

    return program && program->code == code_le && program->count == count &&
           s->float_ftz && s->merged_regs &&
           program->constants == s->constants &&
           program->half_constants == s->half_constants &&
           program->owns_shared == owns_shared(s) &&
           program->enable_cat4_sfu == s->enable_cat4_sfu &&
           program->full_reg_count == s->full_reg_count &&
           program->half_reg_count == s->half_reg_count ? program : NULL;
}

AdrenoIR3Status adreno_ir3_run(AdrenoIR3State *s, const uint8_t *code_le,
                              size_t code_bytes, uint64_t instruction_budget)
{
    size_t count = code_bytes / 8;
    if (!code_le || !code_bytes || (code_bytes & 7)) {
        s->status = ADRENO_IR3_BAD_ENCODING;
        return s->status;
    }
    if (s->status != ADRENO_IR3_RUNNING) {
        return s->status;
    }
    if (instruction_budget && s->pc < count && fegetround() != FE_TONEAREST) {
        s->status = ADRENO_IR3_NUMERIC_RANGE;
        s->fault_instruction = read_le64(code_le + s->pc * 8);
        return s->status;
    }
    const AdrenoIR3Program *program = program_of(s, code_le, count);
    s->undo = NULL;
    if (s->wide) {
        program = NULL; /* Its functions are for registers in r. */
    }
    for (uint64_t i = 0; i < instruction_budget; i++) {
        if (program) {
            /* Only an instruction that is not decoded changes the predication. */
            bool predication = s->predication, off = predicated_off(s);
            while (i < instruction_budget && s->pc < count) {
                const FastOp *op = &program->op[s->pc];
                if (off ? !op->skip :
                    !op->function ||
                    (predication && (op->function == FAST_JUMP ||
                                     op->function == FAST_BRANCH)) ||
                    !fast_functions[op->function](s, op)) {
                    break;
                }
                s->pc++;
                s->executed++;
                i++;
            }
            if (i == instruction_budget) {
                break;
            }
        }
        if (s->pc >= count) {
            s->status = ADRENO_IR3_BAD_BRANCH;
            return s->status;
        }
        uint64_t word = read_le64(code_le + s->pc * 8);
        if (adreno_ir3_step_checked(s, word, count) != ADRENO_IR3_RUNNING) {
            return s->status;
        }
    }
    s->status = ADRENO_IR3_BUDGET;
    return s->status;
}

const char *adreno_ir3_status_name(AdrenoIR3Status status)
{
    static const char *const names[] = {
        "running", "end", "unsupported", "bad-encoding", "bad-register",
        "bad-constant", "bad-branch", "numeric-range", "instruction-budget",
        "bad-memory", "wait-barrier", "global-memory-fault", "backend-fault",
        "wait-scalar", "wait-quad",
    };
    return (unsigned)status < sizeof(names) / sizeof(names[0]) ?
           names[status] : "invalid-status";
}

AdrenoIR3Status adreno_ir3_buffer_descriptor(const uint8_t raw[64],
    uint64_t byte_offset, size_t component_bytes, size_t bytes,
    uint64_t *address, bool *data_access)
{
    uint32_t d[16];

    for (unsigned i = 0; i < 16; i++) {
        d[i] = le32(raw + i * 4);
    }
    /*
     * Mesa a6xx_descriptors.xml + fdl6_buffer_view_init(): linear BUFFER,
     * XYZW or FDL's XYZ1 swizzle, STRUCTSIZETEXELS=1, base rounded down to
     * 64 bytes. fdl6_format_swiz() forces missing R16/R32 alpha to ONE;
     * fdl6_texswiz() therefore encodes 0xa880 for an identity API view.
     * R16_UINT is also the A650 Turnip SSBO store descriptor (storage_16bit),
     * while Gallium uses R32_UINT. Both describe byte ranges; untyped U32
     * STIB's coordinate still uses four-byte units (ir3_a6xx.c), not the
     * descriptor format's element size. STARTOFFSET and NUM_ELEMENTS use
     * descriptor texels. A7 emulation metadata and other forms are rejected.
     */
    unsigned format = (d[0] >> 22) & 255;
    unsigned element_bytes = format == 0x18 ? 2 : format == 0x4b ? 4 : 0;
    uint32_t attributes = d[0] & ~(UINT32_C(255) << 22);
    if (!element_bytes || (attributes != 0x6880 && attributes != 0xa880) ||
        (d[1] & 0xc0000000U) ||
        (d[2] & ~UINT32_C(0x003f0000)) != 0x80000010U ||
        d[3] || (d[4] & 63) || (d[5] & ~UINT32_C(0x1ffff))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    /*
     * Words 7 to 12 are the flag buffer of an image. Without FLAG in word 3
     * no buffer access uses them (only RESBASE returns words 7 and 8), and
     * drivers keep the size and address of the buffer there.
     */
    if (d[6] || d[13] || d[14] || d[15] || component_bytes > 2 * element_bytes ||
        (component_bytes == 2 && element_bytes != 2)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    uint64_t start = ((d[2] >> 16) & 63) * element_bytes;
    uint64_t size = (uint64_t)d[1] * element_bytes;
    /*
     * Word 7 keeps the buffer's real allocation size even without FLAG. A
     * NUM_ELEMENTS view can be smaller than the allocation (the A650 desktop
     * draw stores past the 129632-element R16 view into a 16 MiB allocation),
     * and such accesses are legal, so bound by the larger of the two.
     */
    if ((uint64_t)d[7] > size) {
        size = (uint64_t)d[7];
    }
    uint64_t base = ((uint64_t)d[5] << 32) | d[4];
    if (start >= 64) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    *address = base + start;
    *data_access = true;
    if (byte_offset > UINT64_MAX - *address) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    *address += byte_offset;
    if (!bytes || byte_offset > size || bytes > size - byte_offset ||
        bytes - 1 > UINT64_MAX - *address) {
        /* Out-of-range IBO completion/discard behavior is outside this subset. */
        return ADRENO_IR3_BAD_MEMORY;
    }
    return ADRENO_IR3_RUNNING;
}

#if defined(__GNUC__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#define IR3_WIDE_VECTORS 1
#endif

#ifdef IR3_WIDE_VECTORS
#define IR3_VECTOR __attribute__((vector_size(4 * ADRENO_IR3_WIDE)))
typedef uint32_t WideU IR3_VECTOR;
typedef int32_t WideI IR3_VECTOR;
typedef float WideF IR3_VECTOR;

typedef struct WideRun {
    AdrenoIR3Wide *w;
    WideU mask;      /* of the active lanes */
    uint32_t active;
    bool full;       /* All lanes are active, or the others do not matter. */
} WideRun;

typedef bool (*WideFunction)(WideRun *x, const FastOp *op);

/*
 * No such vector goes from one function to another that is not part of it. The
 * compiler warns at the end of the file, so this stands until there.
 */
#pragma GCC diagnostic ignored "-Wpsabi"

#if defined(__x86_64__) && !defined(__clang__)
#pragma GCC push_options
#pragma GCC target("avx2")
#define WIDE(name) wide_avx2_##name
#include "qcom-adreno-ir3-wide.c.inc"
#pragma GCC pop_options
#pragma GCC push_options
#pragma GCC target("avx512f,avx512bw,avx512dq,avx512vl,prefer-vector-width=512")
#define WIDE(name) wide_avx512_##name
#include "qcom-adreno-ir3-wide.c.inc"
#pragma GCC pop_options
#else
#define WIDE(name) wide_##name
#include "qcom-adreno-ir3-wide.c.inc"
#endif

/* NULL: the host's vectors are so short that this would gain nothing. */
static const WideFunction *wide_table(void)
{
#if defined(__x86_64__) && !defined(__clang__)
    if (__builtin_cpu_supports("avx512f") && __builtin_cpu_supports("avx512bw") &&
        __builtin_cpu_supports("avx512dq") && __builtin_cpu_supports("avx512vl")) {
        return wide_avx512_functions;
    }
    if (__builtin_cpu_supports("avx2")) {
        return wide_avx2_functions;
    }
    return NULL;
#else
    return wide_functions;
#endif
}

static void wide_activate(WideRun *x, uint32_t active, uint32_t all)
{
    x->active = active;
    x->full = active == all;
    for (unsigned l = 0; l < ADRENO_IR3_WIDE; l++) {
        x->mask[l] = active >> l & 1 ? UINT32_MAX : 0;
    }
}

/* Of GROUP, the lanes that predication has not turned off. */
static uint32_t wide_on(const AdrenoIR3Wide *w, uint32_t group, bool *predication)
{
    uint32_t on = group;

    *predication = false;
    for (uint32_t m = group; m; m &= m - 1) {
        unsigned l = __builtin_ctz(m);
        *predication |= w->lane[l].predication;
        on &= ~((uint32_t)predicated_off(&w->lane[l]) << l);
    }
    return on;
}

/*
 * Lanes that are at different places take turns: those go on that are
 * furthest behind, until they have caught up with others. A program that
 * forks comes together again at the earliest place after it.
 */
bool adreno_ir3_run_wide(AdrenoIR3Wide *w, unsigned count, bool quads,
                         uint32_t wanted, const uint8_t *code_le,
                         size_t code_bytes, uint64_t budget)
{
    size_t length = code_bytes / 8;
    uint32_t all, running, killed = 0;
    uint64_t steps = 0, executed[ADRENO_IR3_WIDE];
    WideRun x = { .w = w };

    if (!count || count > ADRENO_IR3_WIDE || (code_bytes & 7) ||
        (quads && count % 4) || fegetround() != FE_TONEAREST) {
        return false;
    }
    const AdrenoIR3Program *program = program_of(&w->lane[0], code_le, length);
    if (!program) {
        return false;
    }
    const WideFunction *table = wide_table();
    if (!table) {
        return false;
    }
    running = all = (UINT32_C(1) << count) - 1;
    wanted &= all;
    for (unsigned l = 0; l < count; l++) {
        AdrenoIR3State *s = &w->lane[l];
        if (s->status != ADRENO_IR3_RUNNING || s->program != program ||
            program_of(s, code_le, length) != program) {
            return false;
        }
        for (unsigned i = 0; i < s->full_reg_count; i++) {
            w->r[i][l] = s->r[i];
        }
        for (unsigned i = 0; i < ADRENO_IR3_SHARED_DWORDS; i++) {
            w->r[ADRENO_IR3_GPRS + i][l] = s->preamble.shared[i];
        }
        s->wide = &w->r[0][l];
        s->helper = true;
    }
    while (running) {
        uint64_t pc = UINT64_MAX, next = UINT64_MAX;
        uint32_t group = 0, done = 0;
        bool predication;

        for (uint32_t m = running; m; m &= m - 1) {
            uint64_t at = w->lane[__builtin_ctz(m)].pc;
            if (at < pc) {
                next = pc;
                pc = at;
                group = 0;
            } else if (at > pc && at < next) {
                next = at;
            }
            group |= at == pc ? m & -m : 0;
        }
        uint32_t on = wide_on(w, group, &predication);
        wide_activate(&x, on, all);
        for (;;) {
            if (pc >= length || steps++ > budget) {
                return false;
            }
            const FastOp *op = &program->op[pc];
            if (op->function == FAST_JUMP || op->function == FAST_BRANCH) {
                uint32_t taken = op->function == FAST_JUMP ? group : 0;
                if (predication) {
                    return false;
                }
                for (uint32_t m = taken ? 0 : group; m; m &= m - 1) {
                    unsigned l = __builtin_ctz(m);
                    taken |= (uint32_t)(w->lane[l].predicate[op->source[0].index] ^
                                        op->source[0].flip) << l;
                }
                done++;
                if (taken && taken != group) {
                    for (uint32_t m = group; m; m &= m - 1) {
                        unsigned l = __builtin_ctz(m);
                        w->lane[l].pc = taken >> l & 1 ? op->target : pc + 1;
                        w->lane[l].executed += done;
                    }
                    break;
                }
                pc = taken ? op->target : pc + 1;
            } else if ((!on && op->skip) || op->function == FAST_NOP ||
                       (op->function && table[op->function](&x, op))) {
                done++;
                pc++;
            } else {
                uint64_t word = read_le64(code_le + pc * 8);
                uint32_t waits = 0;
                bool together = true;

                for (uint32_t m = group; m; m &= m - 1) {
                    unsigned l = __builtin_ctz(m);
                    AdrenoIR3State *s = &w->lane[l];
                    s->pc = pc;
                    s->executed += done;
                    bool was_killed = s->killed;
                    uint64_t before = s->executed;
                    AdrenoIR3Status status = adreno_ir3_step_checked(s, word, length);
                    if (status == ADRENO_IR3_WAIT_QUAD) {
                        waits |= UINT32_C(1) << l;
                    } else if (status == ADRENO_IR3_END) {
                        running &= ~(UINT32_C(1) << l);
                    } else if (status != ADRENO_IR3_RUNNING) {
                        return false;
                    }
                    if (s->killed && !was_killed) {
                        killed |= UINT32_C(1) << l;
                        executed[l] = before + 1;
                    }
                }
                done = 0;
                if (waits && !quads) {
                    return false;
                }
                for (unsigned q = 0; waits >> q; q += 4) {
                    AdrenoIR3State *lane[4];
                    if (!(waits >> q & 15)) {
                        continue;
                    }
                    if ((waits >> q & 15) != 15) {
                        return false;
                    }
                    for (unsigned i = 0; i < 4; i++) {
                        lane[i] = &w->lane[q + i];
                    }
                    if ((adreno_ir3_waits_for_texture(lane[0]) ?
                         adreno_ir3_release_texture(lane) :
                         adreno_ir3_release_quad(lane)) != ADRENO_IR3_RUNNING) {
                        return false;
                    }
                }
                if (wanted && !(wanted & ~killed)) {
                    running = 0;
                }
                group &= running;
                if (!group) {
                    break;
                }
                pc = w->lane[__builtin_ctz(group)].pc;
                for (uint32_t m = group; m; m &= m - 1) {
                    together &= w->lane[__builtin_ctz(m)].pc == pc;
                }
                if (!together) {
                    break;
                }
                if (word >> 61 == 0) {
                    on = wide_on(w, group, &predication);
                    wide_activate(&x, on, all);
                }
            }
            if (pc >= next) {
                for (uint32_t m = group; m; m &= m - 1) {
                    unsigned l = __builtin_ctz(m);
                    w->lane[l].pc = pc;
                    w->lane[l].executed += done;
                }
                break;
            }
        }
    }
    for (uint32_t m = killed; m; m &= m - 1) {
        unsigned l = __builtin_ctz(m);
        w->lane[l].executed = executed[l];
        w->lane[l].status = ADRENO_IR3_END;
    }
    return true;
}
#else
bool adreno_ir3_run_wide(AdrenoIR3Wide *w, unsigned count, bool quads,
                         uint32_t wanted, const uint8_t *code_le,
                         size_t code_bytes, uint64_t budget)
{
    return false;
}
#endif
