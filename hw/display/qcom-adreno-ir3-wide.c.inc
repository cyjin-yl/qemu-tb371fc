/* SPDX-License-Identifier: MIT */
/*
 * The operations of a decoded program on sixteen fibers at a time, with the
 * compiler's vectors. qcom-adreno-ir3.c includes this file once for each
 * instruction set of the host. The results are, bit for bit, those of
 * cat1() to cat4() for a state with float_ftz and merged registers.
 */

static ALWAYS_SPECIALIZED WideU WIDE(pick)(WideI mask, WideU yes, WideU no)
{
    return ((WideU)mask & yes) | (~(WideU)mask & no);
}

static ALWAYS_SPECIALIZED WideI WIDE(signed16)(WideU v)
{
    return (WideI)(v << 16) >> 16;
}

static ALWAYS_SPECIALIZED WideU WIDE(read)(const WideRun *x, const FastOp *op,
    unsigned n, unsigned repeat, bool half, unsigned kind)
{
    const FastSource *source = &op->source[n];
    unsigned index = source->index + source->step * repeat;
    unsigned word = half ? index / 2 : index;
    WideU v;

    if (source->bank == BANK_POOL) {
        v = x->w->lane[0].program->pool[word] + (WideU){ 0 };
    } else {
        memcpy(&v, x->w->r[word + (source->bank == BANK_SHARED ?
                                   ADRENO_IR3_GPRS : 0)], sizeof(v));
    }
    if (half) {
        v >>= 16 * (index & 1);
    }
    v = (v & source->keep) ^ source->flip;
    if (half) {
        v &= 0xffff;
    }
    if (kind == MOD_SIGNED && source->integer_mods) {
        if (half) {
            v = (WideU)WIDE(signed16)(v);
        }
        if (source->integer_mods & 2) {
            v = WIDE(pick)((WideI)v < 0, -v, v);
        }
        if (source->integer_mods & 1) {
            v = -v;
        }
        if (half) {
            v &= 0xffff;
        }
    }
    return v;
}

static ALWAYS_SPECIALIZED bool WIDE(write)(WideRun *x, const FastOp *op,
                                           unsigned repeat, bool half, WideU v)
{
    if (op->special) {
        for (uint32_t m = x->active; m; m &= m - 1) {
            if (op->dst >= 248 && v[__builtin_ctz(m)] > 1) {
                return false;
            }
        }
        for (uint32_t m = x->active; m; m &= m - 1) {
            unsigned l = __builtin_ctz(m);
            if (!ir3_reg_write_fast(&x->w->lane[l], op->dst, half, v[l])) {
                return false;
            }
        }
        return true;
    }
    unsigned reg = op->dst + repeat;
    uint32_t *place = x->w->r[(half ? reg / 2 : reg) +
                              (op->shared ? ADRENO_IR3_GPRS : 0)];
    WideU old;
    memcpy(&old, place, sizeof(old));
    if (half) {
        unsigned shift = 16 * (reg & 1);
        v = (old & ~(0xffffU << shift)) | (v & 0xffff) << shift;
    }
    if (!x->full) {
        v = WIDE(pick)((WideI)x->mask, v, old);
    }
    memcpy(place, &v, sizeof(v));
    return true;
}

/* flush_float() for binary32 */
static ALWAYS_SPECIALIZED WideU WIDE(flush)(WideU v)
{
    return v & ((WideU)((v & 0x7f800000) != 0) | 0x80000000);
}

/* float_widen() of a half */
static ALWAYS_SPECIALIZED WideU WIDE(widen)(WideU v)
{
    WideU exponent = v & 0x7c00, magnitude = ((v & 0x7fff) << 13) + (112U << 23);

    magnitude += (WideU)(exponent == 0x7c00) & (112U << 23);
    return (v & 0x8000) << 16 | ((WideU)(exponent != 0) & magnitude);
}

/* float_narrow() with ROUND_EVEN */
static ALWAYS_SPECIALIZED WideU WIDE(narrow)(WideU v)
{
    WideU magnitude = v & 0x7fffffff, sign = v >> 16 & 0x8000;
    WideU quotient = (magnitude >> 13) - (112U << 10), rest = v & 0x1fff;

    quotient += (WideU)((rest + (quotient & 1)) > 0x1000) & 1;
    quotient = WIDE(pick)(magnitude >= 0x47800000, 0x7c00 + (WideU){ 0 }, quotient);
    quotient &= (WideU)(magnitude >= 0x38800000);
    return WIDE(pick)(magnitude > 0x7f800000, 0x7e00 + (WideU){ 0 }, sign | quotient);
}

static ALWAYS_SPECIALIZED WideU WIDE(result)(WideF value, bool half)
{
    WideU v = WIDE(flush)(WIDE(pick)(value != value, 0x7fc00000 + (WideU){ 0 },
                                     (WideU)value));
    return half ? WIDE(narrow)(v) : v;
}

static ALWAYS_SPECIALIZED WideF WIDE(minimum)(WideF a, WideF b)
{
    return (WideF)WIDE(pick)((a < b) | (b != b), (WideU)a, (WideU)b);
}

static ALWAYS_SPECIALIZED WideF WIDE(maximum)(WideF a, WideF b)
{
    return (WideF)WIDE(pick)((a > b) | (b != b), (WideU)a, (WideU)b);
}

static ALWAYS_SPECIALIZED WideF WIDE(saturate)(WideF v)
{
    return WIDE(minimum)(1 + (WideF){ 0 }, WIDE(maximum)((WideF){ 0 }, v));
}

#define WIDE_COMPARE(a, b, condition) \
    ((condition) == 0 ? (a) < (b) : (condition) == 1 ? (a) <= (b) : \
     (condition) == 2 ? (a) > (b) : (condition) == 3 ? (a) >= (b) : \
     (condition) == 4 ? (a) == (b) : (a) != (b))

static ALWAYS_SPECIALIZED bool WIDE(cat2)(WideRun *x, const FastOp *op,
                                          unsigned opcode, bool half, bool dst_half)
{
    unsigned kind = opcode <= 13 ? MOD_FLOAT :
                    (opcode >= 28 && opcode <= 31) || opcode >= 51 ?
                    MOD_BITS : MOD_SIGNED;
    bool alone = (opcode >= 9 && opcode <= 13) || opcode == 51 || opcode == 53 ||
                 opcode == 61 || (opcode > 13 && op->sat);

    for (unsigned i = 0; i <= op->repeat; i++) {
        WideU a = WIDE(read)(x, op, 0, i, half, kind), v = { 0 };
        WideU b = cat2_unary(opcode) ? (WideU){ 0 } :
                  WIDE(read)(x, op, 1, i, half, kind);

        if (alone) {
            for (uint32_t m = x->active; m; m &= m - 1) {
                unsigned l = __builtin_ctz(m);
                uint32_t result;
                if (cat2_alu(&x->w->lane[0], opcode, op->condition, op->sat, half,
                             dst_half, a[l], b[l], &result) != ADRENO_IR3_RUNNING) {
                    return false;
                }
                v[l] = result;
            }
        } else if (opcode <= 13) {
            WideF fa = (WideF)(half ? WIDE(widen)(a) : WIDE(flush)(a));
            WideF fb = (WideF)(half ? WIDE(widen)(b) : WIDE(flush)(b)), z = { 0 };
            switch (opcode) {
            case 0: z = fa + fb; break;
            case 1: z = WIDE(minimum)(fa, fb); break;
            case 2: z = WIDE(maximum)(fa, fb); break;
            case 3: z = fa * fb; break;
            case 4:
                z = (WideF)WIDE(pick)(fa > 0, (WideU)(1 + (WideF){ 0 }),
                    WIDE(pick)(fa < 0, (WideU)(-1 + (WideF){ 0 }), (WideU)fa));
                break;
            case 5:
                v = (WideU)WIDE_COMPARE(fa, fb, op->condition) & 1;
                break;
            case 6: z = fa; break;
            }
            if (opcode != 5) {
                if (op->sat) {
                    z = WIDE(saturate)(z);
                }
                v = WIDE(result)(z, half || dst_half);
                if (half && !dst_half) {
                    v = WIDE(widen)(v);
                }
            }
        } else {
            unsigned bits = half ? 16 : 32;
            WideI sa = half ? WIDE(signed16)(a) : (WideI)a;
            WideI sb = half ? WIDE(signed16)(b) : (WideI)b;
            WideU shift = b & (bits - 1);
            switch (opcode) {
            case 16: v = a + b; break;
            case 17: v = (WideU)sa + (WideU)sb; break;
            case 18: v = a - b; break;
            case 19: v = (WideU)sa - (WideU)sb; break;
            case 20: v = (WideU)WIDE_COMPARE(a, b, op->condition) & 1; break;
            case 21: v = (WideU)WIDE_COMPARE(sa, sb, op->condition) & 1; break;
            case 22: v = WIDE(pick)(a < b, a, b); break;
            case 23: v = WIDE(pick)(sa < sb, a, b); break;
            case 24: v = WIDE(pick)(a > b, a, b); break;
            case 25: v = WIDE(pick)(sa > sb, a, b); break;
            case 26: v = a; break;
            case 28: v = a & b; break;
            case 29: v = a | b; break;
            case 30: v = ~a; break;
            case 31: v = a ^ b; break;
            case 48: v = (a & 0xffffff) * (b & 0xffffff); break;
            case 49:
                v = (WideU)((WideI)(a << 8) >> 8) * (WideU)((WideI)(b << 8) >> 8);
                break;
            case 50: v = a * b; break;
            case 54: v = a << shift; break;
            case 55: v = a >> shift; break;
            case 56: v = (WideU)(sa >> (WideI)shift); break;
            default: return false;
            }
            if (half && !dst_half) {
                if (opcode == 17 || opcode == 19 || opcode == 23 || opcode == 25 ||
                    opcode == 26) {
                    v = (WideU)WIDE(signed16)(v);
                } else if (opcode != 48 && opcode != 49) {
                    v &= 0xffff;
                }
            }
        }
        if (!WIDE(write)(x, op, i, dst_half, v)) {
            return false;
        }
    }
    return true;
}

static ALWAYS_SPECIALIZED bool WIDE(cat3)(WideRun *x, const FastOp *op,
                                          unsigned opcode, bool dst_half)
{
    bool half = opcode == 6 || opcode == 8;
    unsigned kind = opcode == 6 || opcode == 7 ? MOD_FLOAT :
                    opcode == 8 || opcode == 9 ? MOD_BITS : MOD_SIGNED;

    for (unsigned i = 0; i <= op->repeat; i++) {
        WideU a = WIDE(read)(x, op, 0, i, half, kind), v;
        WideU b = WIDE(read)(x, op, 1, i, half, kind);
        WideU c = WIDE(read)(x, op, 2, i, half, kind);

        if (opcode == 6 || opcode == 7) {
            /*
             * Unfused. The integer operations on the product also keep the
             * compiler from making it one operation with the sum.
             */
            WideF fa = (WideF)(half ? WIDE(widen)(a) : WIDE(flush)(a));
            WideF fb = (WideF)(half ? WIDE(widen)(b) : WIDE(flush)(b));
            WideF fc = (WideF)(half ? WIDE(widen)(c) : WIDE(flush)(c));
            WideU product = WIDE(flush)((WideU)(fa * fb));
            if (half) {
                product = WIDE(widen)(WIDE(narrow)(product));
            }
            WideF sum = (WideF)product + fc;
            if (op->sat) {
                sum = WIDE(saturate)(sum);
            }
            v = WIDE(result)(sum, dst_half);
        } else if (opcode == 3) {
            v = ((a & 0xffff) * (b >> 16) << 16) + c;
        } else if (opcode == 4) {
            v = (a & 0xffffff) * (b & 0xffffff) + c;
        } else if (opcode == 5) {
            v = (WideU)((WideI)(a << 8) >> 8) * (WideU)((WideI)(b << 8) >> 8) + c;
        } else {
            v = WIDE(pick)(b != 0, a, c);
        }
        if (!WIDE(write)(x, op, i, dst_half, v)) {
            return false;
        }
    }
    return true;
}

static ALWAYS_SPECIALIZED bool WIDE(cat1)(WideRun *x, const FastOp *op,
                                          bool from_half, bool to_half, bool copy)
{
    unsigned from = op->from, to = op->to;

    for (unsigned i = 0; i <= op->repeat; i++) {
        WideU v = WIDE(read)(x, op, 0, i, from_half, MOD_BITS);

        if (copy) {
            ;
        } else if (from >= U16 && to >= U16) {
            v = from == S16 ? (WideU)WIDE(signed16)(v) : v;
        } else if (from >= U16 && op->round == ROUND_EVEN) {
            WideF f = from >= S16 ? __builtin_convertvector(
                          from == S16 ? WIDE(signed16)(v) : (WideI)v, WideF) :
                          __builtin_convertvector(v, WideF);
            v = to == F16 ? WIDE(narrow)((WideU)f) : (WideU)f;
        } else if (from <= F32 && to == F32) {
            v = from == F16 ? WIDE(widen)(v) : WIDE(flush)(v);
        } else if (from <= F32 && to == F16 && op->round == ROUND_EVEN) {
            v = WIDE(narrow)(from == F16 ? WIDE(widen)(v) : WIDE(flush)(v));
        } else {
            for (uint32_t m = x->active; m; m &= m - 1) {
                unsigned l = __builtin_ctz(m);
                uint32_t result;
                if (convert(&x->w->lane[0], v[l], from, to, op->round, &result) !=
                    ADRENO_IR3_RUNNING) {
                    return false;
                }
                v[l] = result;
            }
        }
        if (!WIDE(write)(x, op, i, to_half, v)) {
            return false;
        }
    }
    return true;
}

static ALWAYS_SPECIALIZED bool WIDE(cat4)(WideRun *x, const FastOp *op,
                                          unsigned opcode, bool half, bool dst_half)
{
    for (unsigned i = 0; i <= op->repeat; i++) {
        WideU a = WIDE(read)(x, op, 0, i, half, MOD_FLOAT), v = { 0 };

        if (!opcode && !op->sat) {
            /* A quotient that is rounded to binary64 first rounds the same. */
            v = WIDE(result)(1 / (WideF)(half ? WIDE(widen)(a) : WIDE(flush)(a)),
                             half || dst_half);
            v = half && !dst_half ? WIDE(widen)(v) : v;
        } else {
            for (uint32_t m = x->active; m; m &= m - 1) {
                unsigned l = __builtin_ctz(m);
                uint32_t result;
                if (cat4_alu(&x->w->lane[0], opcode, op->sat, half, dst_half, a[l],
                             &result) != ADRENO_IR3_RUNNING) {
                    return false;
                }
                v[l] = result;
            }
        }
        if (!WIDE(write)(x, op, i, dst_half, v)) {
            return false;
        }
    }
    return true;
}

#define DEFINE_WIDE_2(o) \
    static bool WIDE(2_##o##_ff)(WideRun *x, const FastOp *op) \
    { return WIDE(cat2)(x, op, o, false, false); } \
    static bool WIDE(2_##o##_fh)(WideRun *x, const FastOp *op) \
    { return WIDE(cat2)(x, op, o, false, true); } \
    static bool WIDE(2_##o##_hf)(WideRun *x, const FastOp *op) \
    { return WIDE(cat2)(x, op, o, true, false); } \
    static bool WIDE(2_##o##_hh)(WideRun *x, const FastOp *op) \
    { return WIDE(cat2)(x, op, o, true, true); }
#define DEFINE_WIDE_3(o) \
    static bool WIDE(3_##o##_f)(WideRun *x, const FastOp *op) \
    { return WIDE(cat3)(x, op, o, false); } \
    static bool WIDE(3_##o##_h)(WideRun *x, const FastOp *op) \
    { return WIDE(cat3)(x, op, o, true); }
#define DEFINE_WIDE_4(o) \
    static bool WIDE(4_##o##_ff)(WideRun *x, const FastOp *op) \
    { return WIDE(cat4)(x, op, o, false, false); } \
    static bool WIDE(4_##o##_fh)(WideRun *x, const FastOp *op) \
    { return WIDE(cat4)(x, op, o, false, true); } \
    static bool WIDE(4_##o##_hf)(WideRun *x, const FastOp *op) \
    { return WIDE(cat4)(x, op, o, true, false); } \
    static bool WIDE(4_##o##_hh)(WideRun *x, const FastOp *op) \
    { return WIDE(cat4)(x, op, o, true, true); }
#define DEFINE_WIDE_1(name, from, to, copy) \
    static bool WIDE(1_##name)(WideRun *x, const FastOp *op) \
    { return WIDE(cat1)(x, op, from, to, copy); }
FAST_CAT2(DEFINE_WIDE_2)
FAST_CAT3(DEFINE_WIDE_3)
FAST_CAT4(DEFINE_WIDE_4)
DEFINE_WIDE_1(copy_f, false, false, true)
DEFINE_WIDE_1(copy_h, true, true, true)
DEFINE_WIDE_1(ff, false, false, false)
DEFINE_WIDE_1(fh, false, true, false)
DEFINE_WIDE_1(hf, true, false, false)
DEFINE_WIDE_1(hh, true, true, false)

#define ENTRY_WIDE_2(o) \
    [FAST_2 + (o) * 4] = WIDE(2_##o##_ff), [FAST_2 + (o) * 4 + 1] = WIDE(2_##o##_fh), \
    [FAST_2 + (o) * 4 + 2] = WIDE(2_##o##_hf), [FAST_2 + (o) * 4 + 3] = WIDE(2_##o##_hh),
#define ENTRY_WIDE_3(o) \
    [FAST_3 + (o) * 2] = WIDE(3_##o##_f), [FAST_3 + (o) * 2 + 1] = WIDE(3_##o##_h),
#define ENTRY_WIDE_4(o) \
    [FAST_4 + (o) * 4] = WIDE(4_##o##_ff), [FAST_4 + (o) * 4 + 1] = WIDE(4_##o##_fh), \
    [FAST_4 + (o) * 4 + 2] = WIDE(4_##o##_hf), [FAST_4 + (o) * 4 + 3] = WIDE(4_##o##_hh),
static const WideFunction WIDE(functions)[] = {
    [FAST_COPY] = WIDE(1_copy_f), [FAST_COPY + 1] = WIDE(1_copy_h),
    [FAST_CONVERT] = WIDE(1_ff), [FAST_CONVERT + 1] = WIDE(1_fh),
    [FAST_CONVERT + 2] = WIDE(1_hf), [FAST_CONVERT + 3] = WIDE(1_hh),
    FAST_CAT3(ENTRY_WIDE_3)
    FAST_CAT2(ENTRY_WIDE_2)
    FAST_CAT4(ENTRY_WIDE_4)
};

#undef WIDE_COMPARE
#undef DEFINE_WIDE_1
#undef DEFINE_WIDE_2
#undef DEFINE_WIDE_3
#undef DEFINE_WIDE_4
#undef ENTRY_WIDE_2
#undef ENTRY_WIDE_3
#undef ENTRY_WIDE_4
#undef WIDE
