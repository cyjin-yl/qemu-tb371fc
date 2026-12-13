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
#include <string.h>

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24,
               "IR3 scalar core requires IEEE binary32 host arithmetic");

enum { F16, F32, U16, U32, S16, S32, U8, U8_32 };
enum { ROUND_ZERO, ROUND_EVEN, ROUND_POS, ROUND_NEG };
enum { MOD_FLOAT, MOD_SIGNED, MOD_BITS };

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

static bool supported_float(uint32_t bits, bool half)
{
    unsigned fraction_bits = half ? 10 : 23;
    unsigned exponent_mask = half ? 31 : 255;
    unsigned exponent = (bits >> fraction_bits) & exponent_mask;
    unsigned fraction = bits & ((1U << fraction_bits) - 1);

    return exponent != exponent_mask && (exponent || !fraction);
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

static bool float_widen(uint32_t bits, bool half, uint32_t *result)
{
    if (!supported_float(bits, half)) {
        return false;
    }
    if (!half) {
        *result = bits;
    } else if (!(bits & 0x7fff)) {
        *result = (bits & 0x8000) << 16;
    } else {
        *result = ((bits & 0x8000) << 16) |
                  ((((bits >> 10) & 31) + 112) << 23) |
                  ((bits & 0x3ff) << 13);
    }
    return true;
}

static bool float_narrow(uint32_t bits, unsigned round, uint32_t *result)
{
    bool sign = bits >> 31;
    int exponent = (int)((bits >> 23) & 255) - 112;
    uint32_t fraction = (bits & 0x7fffff) >> 13;

    if (!supported_float(bits, false)) {
        return false;
    }
    if (!(bits & 0x7fffffff)) {
        *result = (uint32_t)sign << 15;
        return true;
    }
    /* Denormal/overflow behavior needs the real SP float-control mode. */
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
    if (exponent >= 31) {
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

bool adreno_ir3_reg_read(const AdrenoIR3State *s, unsigned reg,
                         bool half, uint32_t *value)
{
    if (reg < ADRENO_IR3_GPRS) {
        if (!gpr_available(s, reg, half)) {
            return false;
        }
        if (!half) {
            *value = s->r[reg];
        } else if (s->merged_regs) {
            *value = (s->r[reg / 2] >> (16 * (reg & 1))) & 0xffff;
        } else {
            *value = s->h[reg];
        }
        return true;
    }
    if (!half && reg >= ADRENO_IR3_SHARED_BASE &&
        reg < ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS &&
        s->shared_registers &&
        reg - ADRENO_IR3_SHARED_BASE < s->shared_register_dwords) {
        *value = s->shared_registers[reg - ADRENO_IR3_SHARED_BASE];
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

bool adreno_ir3_reg_write(AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t value)
{
    if (reg < ADRENO_IR3_GPRS) {
        if (!gpr_available(s, reg, half)) {
            return false;
        }
        if (!half) {
            s->r[reg] = value;
        } else if (s->merged_regs) {
            unsigned shift = 16 * (reg & 1);
            s->r[reg / 2] = (s->r[reg / 2] & ~(0xffffU << shift)) |
                            ((value & 0xffff) << shift);
        } else {
            s->h[reg] = value;
        }
        return true;
    }
    if (reg >= 248 && reg < 252 && value <= 1) {
        s->predicate[reg - 248] = value;
        return true;
    }
    if (half && (reg == 244 || reg == 245)) {
        s->address[reg - 244] = value;
        return true;
    }
    return false;
}

static AdrenoIR3Status read_source(const AdrenoIR3State *s, int64_t index,
                                   bool constant, bool half, uint32_t *value)
{
    if (index < 0) {
        return constant ? ADRENO_IR3_BAD_CONSTANT : ADRENO_IR3_BAD_REGISTER;
    }
    if (constant) {
        if (half) {
            /* Do not assume the layout of packed half constants. */
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!s->constants || index >= 2048 ||
            (uint64_t)index >= s->constant_dwords ||
            (s->constant_valid && !s->constant_valid[index])) {
            return ADRENO_IR3_BAD_CONSTANT;
        }
        *value = s->constants[index];
        return ADRENO_IR3_RUNNING;
    }
    if (index > 255 || !adreno_ir3_reg_read(s, index, half, value)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status convert(uint32_t value, unsigned from, unsigned to,
                               unsigned round, uint32_t *result)
{
    unsigned from_bits = type_half(from) ? 16 : 32;
    unsigned to_bits = type_half(to) ? 16 : 32;
    uint32_t raw = value & width_mask(type_half(from));

    /* Mesa's signed 8-bit conversions use TYPE_U8 as the source encoding. */
    if (from == U8 && (to == S16 || to == S32)) {
        *result = (uint32_t)signed_value(value, 8) & width_mask(type_half(to));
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
        return float_narrow(bits, round, result) ? ADRENO_IR3_RUNNING :
               ADRENO_IR3_NUMERIC_RANGE;
    }

    uint32_t bits;
    if (!float_widen(raw, from == F16, &bits)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    if (to == F32) {
        *result = bits;
        return ADRENO_IR3_RUNNING;
    }
    if (to == F16) {
        return float_narrow(bits, round, result) ? ADRENO_IR3_RUNNING :
               ADRENO_IR3_NUMERIC_RANGE;
    }

    double v = bits_float(bits);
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

static uint32_t modifier(uint32_t value, unsigned flags,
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

static AdrenoIR3Status multisrc(const AdrenoIR3State *s, uint16_t encoded,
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
        status = read_source(s, (encoded & 255) + increment, false, half, value);
        break;
    case 1:
        status = read_source(s, signed_value(s->address[0], 16) +
                             signed_value(encoded, 10) + increment,
                             encoded & 0x400, half, value);
        break;
    case 2:
    case 6:
        status = read_source(s, (encoded & 0x7ff) + increment, true, half, value);
        break;
    case 4:
        *value = signed_value(encoded, 11);
        status = ADRENO_IR3_RUNNING;
        break;
    case 5: {
        unsigned index = encoded & 0x3ff;
        static const uint32_t exact[] = { 0, 0x3f000000, 0x3f800000, 0x40000000 };
        if (kind != MOD_FLOAT || !!(encoded & 0x400) != half ||
            (index > 3 && index != 11)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        *value = index == 11 ? 0x40800000 : exact[index];
        if (half && !float_narrow(*value, ROUND_EVEN, value)) {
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

static AdrenoIR3Status cat1(AdrenoIR3State *s, uint64_t word)
{
    unsigned from = field(word, 50, 3), to = field(word, 46, 3);
    unsigned form = field(word, 53, 2), repeat = field(word, 40, 2);
    unsigned round = field(word, 55, 2);
    uint32_t source = word;
    bool signed_byte = from == U8 && (to == S16 || to == S32);

    if (field(word, 57, 2) || field(word, 42, 1) ||
        (!signed_byte && (from > S32 || to > S32)) || form == 3) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (signed_byte) {
        if (form == 2) {
            /* Fixed Mesa's canonical u8 literal; no mova (r) hazard form. */
            if (source > UINT8_MAX || repeat || field(word, 43, 1) ||
                field(word, 49, 1) || round) {
                return ADRENO_IR3_UNSUPPORTED;
            }
        } else if (form || (source & 0x800) || field(word, 49, 1)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!form && (source & ~0x4ffU)) {
            return ADRENO_IR3_BAD_ENCODING;
        }
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t value, result;
        int64_t index;
        AdrenoIR3Status status = ADRENO_IR3_RUNNING;
        unsigned increment = field(word, 43, 1) ? i : 0;
        if (signed_byte &&
            ((!form && !gpr_available(s, (source & 255) + increment, true)) ||
             !gpr_available(s, field(word, 32, 8) + i, type_half(to)))) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (form == 2) {
            value = source;
        } else if (form == 1) {
            if (source & ~0x7ffU) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            status = read_source(s, source + increment, true,
                                 type_half(from), &value);
        } else if (source & 0x800) {
            if (source & ~0xfffU) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            index = signed_value(s->address[0], 16) +
                    signed_value(source, 10) + increment;
            status = read_source(s, index, source & 0x400,
                                 type_half(from), &value);
        } else {
            if (source & ~0x4ffU) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            status = read_source(s, (source & 255) + increment, false,
                                 type_half(from), &value);
        }
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = convert(value, from, to, round, &result);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        index = field(word, 32, 8) + i;
        if (field(word, 49, 1)) {
            index += signed_value(s->address[0], 16);
        }
        if (index < 0 || index > 255 ||
            !adreno_ir3_reg_write(s, index, type_half(to), result)) {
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

    if (!field(word, 52, 1) || field(word, 46, 1) ||
        field(word, 48, 3) || (input & ~0x3ffU) != 0x2000U ||
        coord > 254 || (repeat && field(word, 51, 1))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!s->varyings || !s->varying_count || s->varying_inputs_released) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!adreno_ir3_reg_read(s, coord, false, &ibits) ||
        !adreno_ir3_reg_read(s, coord + 1, false, &jbits)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    if (!supported_float(ibits, false) || !supported_float(jbits, false)) {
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
        if (!supported_float(v[0], false) || !supported_float(v[1], false) ||
            !supported_float(v[2], false)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        /*
         * Bounded affine interpolation of already corrected barycentrics.
         * This numerical model is checked against the captured finite-F32
         * corpus; it is not a claim about the silicon's internal accumulator.
         * SAT is ineffective on A6xx BARY.F (Mesa instr-a3xx.h).
         */
        double a = bits_float(v[0]), b = bits_float(v[1]), c = bits_float(v[2]);
        double interpolated = a + iweight * (b - a) + jweight * (c - a);
        if (!isfinite(interpolated) ||
            interpolated < -FLT_MAX || interpolated > FLT_MAX) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        uint32_t result = float_bits((float)interpolated);
        if (!supported_float(result, false)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (!adreno_ir3_reg_write(s, field(word, 32, 8) + i, false, result)) {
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

/*
 * Fixed Mesa's signed findMSB lowering uses ordinary full32 CLZ.S.
 * Reject other source forms and the whole architectural repeat range before
 * a shared destination can request scalar issue. Allocation faults still use
 * the normal temporary-state commit path.
 */
static AdrenoIR3Status clz_s_scope(uint64_t word)
{
    unsigned source = field(word, 0, 16);
    unsigned repeat = field(word, 40, 2);
    unsigned src = (source & 255) + (field(word, 43, 1) ? repeat : 0);
    unsigned dst = field(word, 32, 8) + repeat;

    if (!field(word, 52, 1) || field(word, 46, 1) || field(word, 42, 1) ||
        (source & 0xf800)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (source & 0x300) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    /* Bit 10 is LAST, not part of the ordinary GPR index. */
    if (src >= ADRENO_IR3_GPRS || dst >= ADRENO_IR3_GPRS) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    return ADRENO_IR3_RUNNING;
}

static bool cat2_unary(unsigned op)
{
    return op == 4 || op == 6 || (op >= 9 && op <= 13) ||
           op == 26 || op == 30 || (op >= 51 && op <= 53) || op == 61;
}

static bool cat2_supported(unsigned op)
{
    return op <= 6 || (op >= 9 && op <= 13) ||
           (op >= 16 && op <= 26) || (op >= 28 && op <= 31) ||
           (op >= 48 && op <= 56) || op == 61;
}

static AdrenoIR3Status float_result(float result, bool half, uint32_t *bits)
{
    *bits = float_bits(result);
    if (!supported_float(*bits, false)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    if (half && !float_narrow(*bits, ROUND_EVEN, bits)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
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
        return bary_f(s, word);
    }
    if (op == 52) {
        AdrenoIR3Status status = clz_s_scope(word);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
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
        if (is_float) {
            uint32_t fa, fb;
            if (!float_widen(a, half, &fa) || !float_widen(b, half, &fb)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            float x = bits_float(fa), y = bits_float(fb), z;
            switch (op) {
            case 0: z = x + y; break;
            case 1: z = fminf(x, y); break;
            case 2: z = fmaxf(x, y); break;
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
                    z = fminf(1, fmaxf(0, z));
                }
                /*
                 * Cat2 conversion follows arithmetic at source precision.
                 * In particular half -> full must round the FP16 operation
                 * before widening, as required by Mesa ir3_cf.c and
                 * ir3_output_conv_{src,dst}_type().
                 */
                status = float_result(z, half || dst_half, &result);
                if (status != ADRENO_IR3_RUNNING) {
                    return status;
                }
                if (half && !dst_half && !float_widen(result, true, &result)) {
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
            case 50: result = (uint64_t)(a & UINT16_MAX) * (b & UINT16_MAX); break;
            case 51:
                for (unsigned j = 0; j < bits; j++) {
                    result |= ((a >> j) & 1) << (bits - j - 1);
                }
                break;
            case 52:
                /* Signed findMSB searches for the first bit unlike the sign.
                 * Zero and -1 keep the all-ones sentinel through Mesa's
                 * CMPS.S.ge / SUB.U(31, count) / SEL.B32 lowering. */
                a = sa < 0 ? ~a : a;
                /* fall through */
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
        unsigned dst = field(word, 32, 8) + i;
        if (scalar_destination) {
            /* Only release_scalar() supplies this staged, validated bank. */
            scalar_destination[dst - ADRENO_IR3_SHARED_BASE] = result;
        } else if (!adreno_ir3_reg_write(s, dst, dst_half, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static bool shared_destination(uint64_t word)
{
    unsigned dst = field(word, 32, 8);
    return word >> 61 == 2 && dst >= ADRENO_IR3_SHARED_BASE &&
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
        return true;
    default: /* No per-lane GPR, address, predicate or relative source. */
        return false;
    }
}

AdrenoIR3Status adreno_ir3_release_scalar(AdrenoIR3State *fibers, size_t count,
    uint32_t *shared_registers, size_t shared_dwords)
{
    if (!fibers || !count || count > 64 || !shared_registers ||
        shared_dwords > ADRENO_IR3_SHARED_DWORDS) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    const AdrenoIR3State *first = &fibers[0];
    uint64_t word = first->scalar_instruction;
    unsigned op = field(word, 53, 6), repeat = field(word, 40, 2);
    unsigned dst = field(word, 32, 8);
    if (!shared_destination(word) || !field(word, 52, 1) ||
        field(word, 46, 1) || op < 16 || op == 57 ||
        dst - ADRENO_IR3_SHARED_BASE + repeat >= shared_dwords) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        if (!scalar_source(word, field(word, 43, 1) ? i : 0) ||
            (!cat2_unary(op) &&
             !scalar_source(word >> 16, field(word, 51, 1) ? i : 0))) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }
    for (size_t i = 0; i < count; i++) {
        const AdrenoIR3State *s = &fibers[i];
        if (!s->enable_scalar_alu || s->status != ADRENO_IR3_WAIT_SCALAR ||
            s->workgroup != fibers || s->workgroup_fibers != count ||
            s->pc != first->pc || s->scalar_instruction != word ||
            s->shared_registers != shared_registers ||
            s->shared_register_dwords != shared_dwords ||
            s->constants != first->constants ||
            s->constant_dwords != first->constant_dwords ||
            s->constant_valid != first->constant_valid ||
            s->barrier_generation != first->barrier_generation ||
            s->pc == UINT64_MAX || s->executed == UINT64_MAX) {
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
    for (size_t i = 0; i < count; i++) {
        fibers[i].pc++;
        fibers[i].executed++;
        fibers[i].status = ADRENO_IR3_RUNNING;
        fibers[i].scalar_instruction = 0;
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat3_source(const AdrenoIR3State *s, unsigned encoded,
                                   bool half, unsigned increment,
                                   uint32_t *value)
{
    switch ((encoded >> 11) & 3) {
    case 0:
        if (encoded & 0x300) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        return read_source(s, (encoded & 255) + increment, false, half, value);
    case 1:
        return read_source(s, signed_value(s->address[0], 16) +
                           signed_value(encoded, 10) + increment,
                           encoded & 0x400, half, value);
    case 2:
        return read_source(s, (encoded & 0x7ff) + increment, true, half, value);
    default:
        return ADRENO_IR3_BAD_ENCODING;
    }
}

/*
 * A6xx alternate cat3 bitwise triops.  Bit42 is FULL here, not normal cat3 SAT.
 * Keep this first subset in ordinary full32 GPRs; all three operands are real.
 */
static AdrenoIR3Status cat3_bitwise(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 55, 4), repeat = field(word, 40, 2);
    unsigned src1 = field(word, 0, 13), src2 = field(word, 47, 8);
    unsigned src3 = field(word, 16, 13), dst = field(word, 32, 8);
    unsigned r1 = field(word, 43, 1), r2 = field(word, 15, 1);
    unsigned r3 = field(word, 29, 1);

    if (op < 8 || op > 12 || !field(word, 42, 1) || field(word, 46, 1) ||
        field(word, 14, 1) || field(word, 30, 1) || field(word, 31, 1) ||
        (src1 & 0x1800) || (src3 & 0x1800)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if ((src1 | src3) & 0x300) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    /* LAST is a lifetime hint; exclude every special/shared register span. */
    src1 &= 255;
    src3 &= 255;
    if (src1 + r1 * repeat >= ADRENO_IR3_GPRS ||
        src2 + r2 * repeat >= ADRENO_IR3_GPRS ||
        src3 + r3 * repeat >= ADRENO_IR3_GPRS ||
        dst + repeat >= ADRENO_IR3_GPRS) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t a, b, c, result;
        AdrenoIR3Status status = read_source(s, src1 + r1 * i, false, false, &a);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = read_source(s, src2 + r2 * i, false, false, &b);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = read_source(s, src3 + r3 * i, false, false, &c);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        switch (op) {
        case 8: result = (b >> (a & 31)) & c; break; /* SHRM */
        case 9: result = (b << (a & 31)) & c; break; /* SHLM */
        case 10: result = (b >> (a & 31)) | c; break; /* SHRG */
        case 11: result = (b << (a & 31)) | c; break; /* SHLG */
        case 12: result = (b & a) | c; break; /* ANDG: no shift masking */
        default: return ADRENO_IR3_UNSUPPORTED;
        }
        if (!adreno_ir3_reg_write(s, dst + i, false, result)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

/*
 * Normal SEL.B16 derives half source precision from opcode 8. DST_CONV=0
 * keeps a half destination. Select raw bits using the complete half condition.
 */
static AdrenoIR3Status cat3_sel_b16(AdrenoIR3State *s, uint64_t word)
{
    unsigned repeat = field(word, 40, 2);
    unsigned src1 = field(word, 0, 13), src2 = field(word, 47, 8);
    unsigned src3 = field(word, 16, 13), dst = field(word, 32, 8);
    unsigned r1 = field(word, 43, 1), r2 = field(word, 15, 1);
    unsigned r3 = field(word, 29, 1);

    if (field(word, 42, 1) || field(word, 46, 1) ||
        field(word, 14, 1) || field(word, 30, 2) ||
        (src1 & 0x1800) || (src3 & 0x1800)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if ((src1 | src3) & 0x300) {
        return ADRENO_IR3_BAD_ENCODING;
    }
    /* LAST is a hint; every repeated operand stays in ordinary half GPRs. */
    src1 &= 255;
    src3 &= 255;
    if (src1 + r1 * repeat >= ADRENO_IR3_GPRS ||
        src2 + r2 * repeat >= ADRENO_IR3_GPRS ||
        src3 + r3 * repeat >= ADRENO_IR3_GPRS ||
        dst + repeat >= ADRENO_IR3_GPRS) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t a, b, c;
        AdrenoIR3Status status = read_source(s, src1 + r1 * i, false, true, &a);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = read_source(s, src2 + r2 * i, false, true, &b);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = read_source(s, src3 + r3 * i, false, true, &c);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        /* Check both arms before writing; repeats read prior staged results. */
        if (!adreno_ir3_reg_write(s, dst + i, true, b ? a : c)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat3(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 55, 4), repeat = field(word, 40, 2);
    bool dst_half = field(word, 46, 1);
    bool sat = field(word, 42, 1);
    unsigned kind = op == 7 ? MOD_FLOAT : op == 9 ? MOD_BITS : MOD_SIGNED;

    /* The bit13 alternate encoding denotes different instructions. */
    if (field(word, 13, 1)) {
        return cat3_bitwise(s, word);
    }
    if (op == 8) {
        return cat3_sel_b16(s, word);
    }
    if (op == 3) {
        unsigned src1 = field(word, 0, 13), src3 = field(word, 16, 13);
        unsigned ends[] = {
            (src1 & 255) + field(word, 43, 1) * repeat,
            field(word, 47, 8) + field(word, 15, 1) * repeat,
            (src3 & 255) + field(word, 29, 1) * repeat,
            field(word, 32, 8) + repeat,
        };
        /* MADSH.M16 derives full precision from opcode 3; bit42 is SAT. */
        if (sat || dst_half || field(word, 14, 1) || field(word, 30, 2) ||
            (src1 & 0x1800) || (src3 & 0x1800)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if ((src1 | src3) & 0x300) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        for (unsigned j = 0; j < 4; j++) {
            if (ends[j] >= ADRENO_IR3_GPRS) {
                return ADRENO_IR3_UNSUPPORTED;
            }
        }
    }
    if ((op != 3 && op != 4 && op != 5 && op != 7 && op != 9) ||
        (sat && op != 7)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i <= repeat; i++) {
        uint32_t a, b, c, result;
        AdrenoIR3Status status = cat3_source(s, field(word, 0, 13), false,
                                             field(word, 43, 1) ? i : 0, &a);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = read_source(s, field(word, 47, 8) +
                             (field(word, 15, 1) ? i : 0), false, false, &b);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = cat3_source(s, field(word, 16, 13), false,
                            field(word, 29, 1) ? i : 0, &c);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        a = modifier(a, field(word, 14, 1), false, kind);
        b = modifier(b, field(word, 30, 1), false, kind);
        c = modifier(c, field(word, 31, 1), false, kind);
        if (op == 7) {
            if (!supported_float(a, false) || !supported_float(b, false) ||
                !supported_float(c, false)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            /* Mesa documents a6xx+ MAD as unfused. Force the first rounding. */
            volatile float product = bits_float(a) * bits_float(b);
            if (!supported_float(float_bits(product), false)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            float sum = product + bits_float(c);
            if (sat) {
                sum = fminf(1, fmaxf(0, sum));
            }
            status = float_result(sum, dst_half, &result);
            if (status != ADRENO_IR3_RUNNING) {
                return status;
            }
        } else if (op == 3) {
            /* Low half of src1 times high half of src2, shifted, plus src3. */
            result = (uint64_t)(a & UINT16_MAX) * (b >> 16) *
                     UINT64_C(65536) + c;
        } else if (op == 4) {
            result = (uint64_t)(a & 0xffffff) * (b & 0xffffff) + c;
        } else if (op == 5) {
            result = signed_value(a, 24) * signed_value(b, 24) +
                     signed_value(c, 32);
        } else {
            result = b ? a : c;
        }
        if (!adreno_ir3_reg_write(s, field(word, 32, 8) + i,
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

    if (field(word, 48, 1)) {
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
            return ADRENO_IR3_END;
        }
        s->pc++;
        return ADRENO_IR3_RUNNING;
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
           adreno_ir3_reg_read(s, reg, half, value);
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
            uint32_t value;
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
            adreno_ir3_reg_write(s, data_reg + i, type_half(type), value);
        }
        s->global_load_instructions++;
        s->global_bytes_read += bytes;
    }
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat6_ibo_store(AdrenoIR3State *s, uint64_t word)
{
    unsigned base_slot = field(word, 1, 3);
    unsigned count = field(word, 12, 2) + 1;
    unsigned coordinate_reg = field(word, 24, 8);
    unsigned data_reg = field(word, 32, 8);
    unsigned descriptor = field(word, 41, 8);
    unsigned type = field(word, 49, 3);
    unsigned component_bytes = type == U16 ? 2 : 4;
    uint32_t coordinate;
    uint8_t data[16];

    /*
     * Mesa ir3-cat6.xml: the A6xx IBO opcode is bits 14..19, not the
     * old LDG/STG bits 54..58. A650 has no SSBO immediate-offset form.
     * Scope: STIB.B.untyped.1d.{u16,u32}.{1..4}.imm, bases 0..4.
     * TYPE selects the payload bank/width; the coordinate remains full32.
     */
    if (field(word, 0, 1) || field(word, 4, 4) || !field(word, 8, 1) ||
        field(word, 9, 3) || field(word, 14, 6) != 0x1d ||
        field(word, 20, 4) != 6 || field(word, 40, 1) ||
        (type != U32 && type != U16) || field(word, 52, 2) != 2 ||
        field(word, 54, 5) || base_slot >= 5) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!memory_source(s, coordinate_reg, false, &coordinate)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    for (unsigned i = 0; i < count; i++) {
        uint32_t value;
        if (!memory_source(s, data_reg + i, type == U16, &value)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        for (unsigned j = 0; j < component_bytes; j++) {
            data[i * component_bytes + j] = value >> (j * 8);
        }
    }
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    if (!s->ibo_ops || !s->ibo_ops->resolve_store) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    /* ir3_a6xx.c store_ssbo offsets are shifted by log2(bit_size / 8). */
    size_t bytes = count * component_bytes;
    AdrenoIR3Status status = s->ibo_ops->resolve_store(s->ibo_opaque,
        base_slot, descriptor, (uint64_t)coordinate * component_bytes, bytes,
        &s->global_fault_address, &s->global_fault_write);
    if (status != ADRENO_IR3_RUNNING) {
        if (status == ADRENO_IR3_END || status == ADRENO_IR3_WAIT_BARRIER ||
            status == ADRENO_IR3_WAIT_SCALAR) {
            /* A descriptor callback cannot end or suspend a guest shader. */
            return ADRENO_IR3_BACKEND_FAULT;
        }
        return status;
    }
    uint64_t va = s->global_fault_address;
    s->global_fault_write = true;
    if (bytes - 1 > UINT64_MAX - va) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!s->global_ops || !s->global_ops->write) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    size_t completed = 0;
    bool ok = s->global_ops->write(s->global_opaque, va, data, bytes, &completed);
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
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    return ADRENO_IR3_RUNNING;
}


static AdrenoIR3Status cat6_ibo_load(AdrenoIR3State *s, uint64_t word)
{
    unsigned base_slot = field(word, 1, 3);
    unsigned count = field(word, 12, 2) + 1;
    unsigned coordinate_reg = field(word, 24, 8);
    unsigned data_reg = field(word, 32, 8);
    unsigned descriptor = field(word, 41, 8);
    unsigned type = field(word, 49, 3);
    unsigned component_bytes = type == U16 ? 2 : 4;
    uint32_t coordinate;
    uint8_t data[16];
    size_t bytes = count * component_bytes;

    /*
     * Mesa 25.1.9 ir3-cat6.xml: LDIB.B untyped 1D U16/U32, immediate
     * descriptor index, no immediate coordinate offset. Bit 0 is x,
     * unlike STIB. The coordinate is full32; TYPE selects the destination
     * bank and component width. All operands remain ordinary GPRs.
     */
    if (field(word, 4, 4) || !field(word, 8, 1) || field(word, 9, 3) ||
        field(word, 14, 6) != 6 || field(word, 20, 4) != 6 ||
        field(word, 40, 1) || (type != U32 && type != U16) ||
        field(word, 52, 2) != 2 || field(word, 54, 5) || base_slot >= 5) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!gpr_available(s, coordinate_reg, false) ||
        !adreno_ir3_reg_read(s, coordinate_reg, false, &coordinate)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    for (unsigned i = 0; i < count; i++) {
        if (!gpr_available(s, data_reg + i, type == U16)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    /* Capture the original coordinate before a possibly aliased load. */
    s->global_fault_address = 0;
    s->global_fault_bytes_completed = 0;
    s->global_fault_write = false;
    if (!s->ibo_ops || !s->ibo_ops->resolve_load ||
        !s->global_ops || !s->global_ops->read) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    AdrenoIR3Status status = s->ibo_ops->resolve_load(s->ibo_opaque,
        base_slot, descriptor, (uint64_t)coordinate * component_bytes, bytes,
        &s->global_fault_address);
    if (status != ADRENO_IR3_RUNNING) {
        return status == ADRENO_IR3_END || status == ADRENO_IR3_WAIT_BARRIER ||
               status == ADRENO_IR3_WAIT_SCALAR ?
               ADRENO_IR3_BACKEND_FAULT : status;
    }
    uint64_t va = s->global_fault_address;
    if (bytes - 1 > UINT64_MAX - va) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!s->global_ops->read(s->global_opaque, va, data, bytes)) {
        /* The bool read callback cannot report an exact DMA read prefix. */
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    /* Every destination was checked before either descriptor or payload DMA. */
    for (unsigned i = 0; i < count; i++) {
        uint32_t value = 0;
        for (unsigned j = 0; j < component_bytes; j++) {
            value |= (uint32_t)data[i * component_bytes + j] << (j * 8);
        }
        adreno_ir3_reg_write(s, data_reg + i, type == U16, value);
    }
    s->global_load_instructions++;
    s->global_bytes_read += bytes;
    s->global_fault_address = 0;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat6_local_load(AdrenoIR3State *s, uint64_t word)
{
    unsigned type = field(word, 49, 3), count = field(word, 24, 8);
    unsigned source = field(word, 14, 8), destination = field(word, 32, 8);
    int64_t offset = signed_value(field(word, 1, 13), 13);
    uint32_t address, values[4];

    /*
     * Mesa 25.1.9 ir3-cat6.xml: LDL's address, signed byte offset and
     * destination have different fields from STL. This subset transfers
     * 1..4 raw 32-bit components, not half/byte or other cat6 extensions.
     */
    if ((type != F32 && type != U32 && type != S32) ||
        !field(word, 0, 1) || !field(word, 23, 1) ||
        field(word, 52, 2) || !count || count > 4) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    /* Capture the original address before a destination can alias it. */
    if (!memory_source(s, source, false, &address)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    for (unsigned i = 0; i < count; i++) {
        if (!gpr_available(s, destination + i, false)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    int64_t start = (int64_t)address + offset;
    size_t bytes = count * 4;
    if (start < 0 || (start & 3)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (s->local_access_limit) {
        /* Same reference addressing contract as STL; no vector wrap. */
        if ((uint64_t)start >= s->local_access_limit) {
            start = 0;
        } else if (bytes > s->local_access_limit - (uint32_t)start) {
            return ADRENO_IR3_BAD_MEMORY;
        }
    }
    if (!s->local_memory || (uint64_t)start > s->local_bytes ||
        bytes > s->local_bytes - (size_t)start) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    for (unsigned i = 0; i < count; i++) {
        values[i] = 0;
        for (unsigned j = 0; j < 4; j++) {
            values[i] |= (uint32_t)s->local_memory[start + i * 4 + j] << (j * 8);
        }
    }
    /* All targets and bytes were checked; no local or global DMA side effect. */
    for (unsigned i = 0; i < count; i++) {
        adreno_ir3_reg_write(s, destination + i, false, values[i]);
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat6_local_atomic_add(AdrenoIR3State *s, uint64_t word)
{
    unsigned address_reg = field(word, 14, 8);
    unsigned addend_reg = field(word, 24, 8), destination = field(word, 32, 8);

    /*
     * Mesa 25.1.9 ir3-cat6.xml: local, untyped 1D ATOMIC.ADD.U32.1.
     * Bit 40 is an XML don't-care. Immediate and non-local forms are not
     * this subset, and all three operands must be ordinary full GPRs.
     */
    if (!field(word, 0, 1) || field(word, 1, 13) || field(word, 22, 2) ||
        field(word, 41, 8) || field(word, 49, 3) != U32 || field(word, 52, 2)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!gpr_available(s, address_reg, false) ||
        !gpr_available(s, addend_reg, false) ||
        !gpr_available(s, destination, false)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    uint32_t address = s->r[address_reg], addend = s->r[addend_reg];
    if ((address & 3) ||
        (s->local_access_limit &&
         (address >= s->local_access_limit ||
          4 > s->local_access_limit - address)) ||
        !s->local_memory || (uint64_t)address > s->local_bytes ||
        4 > s->local_bytes - (size_t)address) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    /*
     * No STL/LDL out-of-limit redirection. Capture both original operands
     * before an aliasing destination can change either. No fallible work
     * remains after this preflight in the existing synchronous scheduler.
     */
    uint32_t old = 0;
    for (unsigned i = 0; i < 4; i++) {
        old |= (uint32_t)s->local_memory[address + i] << (i * 8);
    }
    uint32_t value = old + addend; /* Unsigned 32-bit modular addition. */
    for (unsigned i = 0; i < 4; i++) {
        s->local_memory[address + i] = value >> (i * 8);
    }
    s->r[destination] = old;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cat6(AdrenoIR3State *s, uint64_t word)
{
    unsigned op = field(word, 54, 5), type = field(word, 49, 3);
    unsigned count = field(word, 24, 8), source = field(word, 1, 8);
    uint32_t address, values[4];
    int64_t offset = signed_value((field(word, 9, 5) << 8) |
                                  field(word, 32, 8), 13);

    if (field(word, 53, 1) && field(word, 14, 6) == 0x1d) {
        return cat6_ibo_store(s, word);
    }
    if (field(word, 53, 1) && field(word, 14, 6) == 6) {
        return cat6_ibo_load(s, word);
    }
    if (op == 0 || op == 3) {
        return cat6_global(s, word);
    }
    if (op == 1) {
        return cat6_local_load(s, word);
    }
    if (op == 16) {
        return cat6_local_atomic_add(s, word);
    }
    /* STL.{f32,u32,s32}; vector data remains raw bits for all three types. */
    if (op != 4 || (type != F32 && type != U32 && type != S32) ||
        !field(word, 23, 1) || !field(word, 40, 1) ||
        field(word, 14, 9) || field(word, 52, 2) ||
        !count || count > 4) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (!adreno_ir3_reg_read(s, field(word, 41, 8), false, &address)) {
        return ADRENO_IR3_BAD_REGISTER;
    }
    for (unsigned i = 0; i < count; i++) {
        if (source + i >= ADRENO_IR3_GPRS ||
            !adreno_ir3_reg_read(s, source + i, false, &values[i])) {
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
        uint32_t raw, wide, out_bits;
        AdrenoIR3Status status = multisrc(s, src, half, src_r ? i : 0,
                                          MOD_FLOAT, &raw);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        if (!float_widen(raw, half, &wide)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        double v = bits_float(wide);
        double res;
        switch (op) {
        case 0: /* rcp */
            if (v == 0.0) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            res = 1.0 / v;
            break;
        case 1: /* rsq */
        case 9: /* hrsq */
            if (v <= 0.0) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            res = 1.0 / sqrt(v);
            break;
        case 2: /* log2 */
        case 10: /* hlog2 */
            if (v <= 0.0) {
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
            if (v < 0.0) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            res = sqrt(v);
            break;
        default:
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (sat) {
            if (res < 0.0) {
                res = 0.0;
            } else if (res > 1.0) {
                res = 1.0;
            }
        }
        if (!isfinite(res) || res < -FLT_MAX || res > FLT_MAX) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        status = float_result((float)res, half || dst_half, &out_bits);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        if (half && !dst_half && !float_widen(out_bits, true, &out_bits)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (dst + i >= ADRENO_IR3_GPRS ||
            !adreno_ir3_reg_write(s, dst + i, dst_half, out_bits)) {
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
        /* Reject 3D(48), A(49), SV(50), O(52), P(53). */
        if (field(word, 48, 3) || field(word, 52, 2)) {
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
        } else if (desc_mode == 5 || desc_mode == 2) {
            /* CAT5_BINDLESS_UNIFORM / NONUNIFORM: full GPR holds (tex<<16)|samp */
            uint32_t pair;
            if (!adreno_ir3_reg_read(s, src3, false, &pair)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            samp = pair & 0xffffu;
            tex = (pair >> 16) & 0xffffu;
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
        op != ADRENO_IR3_TEX_SAML && op != ADRENO_IR3_TEX_GETSIZE) {
        return ADRENO_IR3_UNSUPPORTED;
    }

    uint32_t c0 = 0, c1 = 0, c2 = 0;
    if (op == ADRENO_IR3_TEX_GETSIZE) {
        if (!adreno_ir3_reg_read(s, src1, src_half, &c0)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (src_half) {
            c0 &= 0xffffu;
        }
    } else if (op == ADRENO_IR3_TEX_ISAM) {
        if (src1 + 1 >= ADRENO_IR3_GPRS ||
            !adreno_ir3_reg_read(s, src1, src_half, &c0) ||
            !adreno_ir3_reg_read(s, src1 + 1, src_half, &c1)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (src_half) {
            c0 = (uint32_t)signed_value(c0, 16);
            c1 = (uint32_t)signed_value(c1, 16);
        }
    } else {
        /* sam / saml: normalized float (u, v) in src1, src1+1; optional lod in src2 */
        uint32_t r0, r1;
        if (src1 + 1 >= ADRENO_IR3_GPRS ||
            !adreno_ir3_reg_read(s, src1, src_half, &r0) ||
            !adreno_ir3_reg_read(s, src1 + 1, src_half, &r1)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        if (!float_widen(r0, src_half, &c0) || !float_widen(r1, src_half, &c1)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (op == ADRENO_IR3_TEX_SAML) {
            uint32_t r2;
            if (!adreno_ir3_reg_read(s, src2, src_half, &r2)) {
                return ADRENO_IR3_BAD_REGISTER;
            }
            if (!float_widen(r2, src_half, &c2)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
        }
    }

    uint32_t rgba[4] = { 0, 0, 0, 0 };
    AdrenoIR3Status status = s2en_bindless ?
        s->tex_ops->sample_bindless(s->tex_opaque, (AdrenoIR3TexOp)op,
                                    base_slot, tex, samp, type,
                                    c0, c1, c2, rgba) :
        s->tex_ops->sample(s->tex_opaque, (AdrenoIR3TexOp)op,
                           tex, samp, type, c0, c1, c2, rgba);
    if (status != ADRENO_IR3_RUNNING) {
        return status;
    }

    /* IR3 cat5 packs enabled wrmask components sequentially starting at dst. */
    unsigned slot = 0;
    bool dst_half = type_half(type);
    for (unsigned ch = 0; ch < 4; ch++) {
        if (!(wrmask & (1u << ch))) {
            continue;
        }
        uint32_t val = rgba[ch];
        if (type == F16) {
            if (!float_narrow(val, ROUND_EVEN, &val)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
        } else if (type == U16 || type == S16) {
            val &= 0xffffu;
        }
        if (dst + slot >= ADRENO_IR3_GPRS ||
            !adreno_ir3_reg_write(s, dst + slot, dst_half, val)) {
            return ADRENO_IR3_BAD_REGISTER;
        }
        slot++;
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
    if ((word & ~optional) != UINT64_C(0xe040000000000000)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    s->barrier_pc = s->pc;
    return ADRENO_IR3_WAIT_BARRIER;
}

AdrenoIR3Status adreno_ir3_step(AdrenoIR3State *s, uint64_t instruction,
                               size_t instruction_count)
{
    AdrenoIR3State next = *s;
    AdrenoIR3Status status;
    unsigned category = instruction >> 61;

    if (s->status != ADRENO_IR3_RUNNING) {
        return s->status;
    }
    if (s->pc >= instruction_count) {
        status = ADRENO_IR3_BAD_BRANCH;
    } else if (fegetround() != FE_TONEAREST) {
        status = ADRENO_IR3_NUMERIC_RANGE;
    } else {
        switch (category) {
        case 0: status = cat0(&next, instruction, instruction_count); break;
        case 1: status = cat1(&next, instruction); break;
        case 2:
            if (field(instruction, 53, 6) == 52) {
                status = clz_s_scope(instruction);
                if (status != ADRENO_IR3_RUNNING) {
                    break;
                }
            }
            if (shared_destination(instruction)) {
                if (!s->enable_scalar_alu) {
                    status = ADRENO_IR3_UNSUPPORTED;
                } else {
                    /* No lane advances or writes a shared bank on arrival. */
                    s->scalar_instruction = instruction;
                    s->status = ADRENO_IR3_WAIT_SCALAR;
                    return s->status;
                }
            } else {
                status = cat2(&next, instruction, NULL);
            }
            break;
        case 3: status = cat3(&next, instruction); break;
        case 4: status = cat4(&next, instruction); break;
        case 5: status = cat5(&next, instruction); break;
        case 6: status = cat6(&next, instruction); break;
        case 7: status = cat7(&next, instruction); break;
        default: status = ADRENO_IR3_UNSUPPORTED; break;
        }
    }
    if (status != ADRENO_IR3_RUNNING && status != ADRENO_IR3_END &&
        status != ADRENO_IR3_WAIT_BARRIER) {
        /* DMA writes are external side effects, even when the instruction fails. */
        s->global_bytes_written = next.global_bytes_written;
        s->global_fault_address = next.global_fault_address;
        s->global_fault_bytes_completed = next.global_fault_bytes_completed;
        s->global_fault_write = next.global_fault_write;
        s->status = status;
        s->fault_instruction = instruction;
        return status;
    }
    if (category != 0 ||
        ((field(instruction, 55, 4) | (field(instruction, 49, 1) << 4)) == 0)) {
        next.pc++;
    }
    next.executed++;
    next.status = status;
    *s = next;
    return status;
}

AdrenoIR3Status adreno_ir3_run(AdrenoIR3State *s, const uint8_t *code_le,
                              size_t code_bytes, uint64_t instruction_budget)
{
    size_t count = code_bytes / 8;
    if (!code_le || !code_bytes || (code_bytes & 7)) {
        s->status = ADRENO_IR3_BAD_ENCODING;
        return s->status;
    }
    for (uint64_t i = 0; i < instruction_budget; i++) {
        uint64_t word = 0;
        if (s->status != ADRENO_IR3_RUNNING) {
            return s->status;
        }
        if (s->pc >= count) {
            s->status = ADRENO_IR3_BAD_BRANCH;
            return s->status;
        }
        for (unsigned j = 0; j < 8; j++) {
            word |= (uint64_t)code_le[s->pc * 8 + j] << (8 * j);
        }
        if (adreno_ir3_step(s, word, count) != ADRENO_IR3_RUNNING) {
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
        "wait-scalar",
    };
    return (unsigned)status < sizeof(names) / sizeof(names[0]) ?
           names[status] : "invalid-status";
}
