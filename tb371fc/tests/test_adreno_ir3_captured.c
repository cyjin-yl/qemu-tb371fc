/* SPDX-License-Identifier: MIT */
/*
 * Execute unmodified code extracted from the captured Qualcomm GLES program.
 * Inputs and expected raw outputs come from that capture and its GLSL source.
 * This is a scalar-core replay, not a claim that a hardware command stream,
 * stage register setup, or a new physical-device run was captured here.
 */
#include "hw/display/qcom-adreno-ir3.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

static void read_exact(const char *path, unsigned char *data, size_t bytes)
{
    FILE *f = fopen(path, "rb");
    CHECK(f);
    CHECK(fread(data, 1, bytes, f) == bytes);
    CHECK(fgetc(f) == EOF && !ferror(f));
    CHECK(fclose(f) == 0);
}

static uint32_t le32(const unsigned char *p)
{
    return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

int main(int argc, char **argv)
{
    unsigned char vs[512], fs[32], constant_bytes[32], color_bytes[80];
    uint32_t constants[8], colors[5][4];
    uint8_t valid[8];
    static const uint32_t positions[3][4] = {
        { 0xbf800000, 0xbf800000, 0, 0x3f800000 },
        { 0x40400000, 0xbf800000, 0, 0x3f800000 },
        { 0xbf800000, 0x40400000, 0, 0x3f800000 },
    };
    AdrenoIR3State s;
    CHECK(argc == 5);
    read_exact(argv[1], vs, sizeof(vs));
    read_exact(argv[2], fs, sizeof(fs));
    read_exact(argv[3], constant_bytes, sizeof(constant_bytes));
    read_exact(argv[4], color_bytes, sizeof(color_bytes));
    for (unsigned i = 0; i < 8; i++) constants[i] = le32(constant_bytes + i * 4);
    for (unsigned i = 0; i < 5; i++)
        for (unsigned j = 0; j < 4; j++)
            colors[i][j] = le32(color_bytes + i * 16 + j * 4);

    unsigned invocations = 0;
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned id = 0; id < 3; id++) {
            adreno_ir3_init(&s, constants, 8, merged);
            CHECK(adreno_ir3_configure_registers(&s, 1, 1));
            memset(valid, 1, sizeof(valid)); s.constant_valid = valid;
            CHECK(adreno_ir3_reg_write(&s, 0, false, id));
            CHECK(adreno_ir3_run(&s, vs, sizeof(vs), 64) == ADRENO_IR3_END);
            CHECK(s.pc == 7 && s.executed == 8);
            CHECK(!memcmp(s.r, positions[id], sizeof(positions[id])));
            invocations++;
        }
        for (unsigned color = 0; color < 5; color++) {
            adreno_ir3_init(&s, colors[color], 4, merged);
            CHECK(adreno_ir3_configure_registers(&s, 3, 0));
            CHECK(adreno_ir3_run(&s, fs, sizeof(fs), 64) == ADRENO_IR3_END);
            CHECK(s.pc == 3 && s.executed == 4);
            for (unsigned output = 0; output < 3; output++)
                CHECK(!memcmp(s.r + output * 4, colors[color], 16));
            invocations++;
        }
    }

    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(adreno_ir3_configure_registers(&s, 3, 0));
    s.r[0] = 0xdeadbeef;
    CHECK(adreno_ir3_run(&s, fs, sizeof(fs), 64) == ADRENO_IR3_BAD_CONSTANT);
    CHECK(s.pc == 0 && s.executed == 0 && s.r[0] == 0xdeadbeef);

    adreno_ir3_init(&s, colors[0], 4, false);
    CHECK(adreno_ir3_configure_registers(&s, 3, 0));
    memset(valid, 1, sizeof(valid)); valid[2] = 0; s.constant_valid = valid;
    for (unsigned i = 0; i < 4; i++) s.r[i] = 0xdeadbeef;
    CHECK(adreno_ir3_run(&s, fs, sizeof(fs), 64) == ADRENO_IR3_BAD_CONSTANT);
    CHECK(s.pc == 0 && s.executed == 0);
    for (unsigned i = 0; i < 4; i++) CHECK(s.r[i] == 0xdeadbeef);

    adreno_ir3_init(&s, constants, 8, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 1));
    memset(valid, 1, sizeof(valid)); valid[3] = 0; s.constant_valid = valid;
    s.r[1] = 0xdeadbeef;
    CHECK(adreno_ir3_reg_write(&s, 0, false, 0));
    CHECK(adreno_ir3_run(&s, vs, sizeof(vs), 64) == ADRENO_IR3_BAD_CONSTANT);
    CHECK(s.pc == 5 && s.executed == 5);
    CHECK(s.r[0] == 0xbf800000 && s.r[1] == 0xdeadbeef);

    adreno_ir3_init(&s, colors[0], 4, false);
    CHECK(adreno_ir3_configure_registers(&s, 2, 0));
    s.r[8] = 0xdeadbeef;
    CHECK(adreno_ir3_run(&s, fs, sizeof(fs), 64) == ADRENO_IR3_BAD_REGISTER);
    CHECK(s.pc == 2 && s.executed == 2 && s.r[8] == 0xdeadbeef);
    CHECK(!memcmp(s.r, colors[0], 16) && !memcmp(s.r + 4, colors[0], 16));
    printf("{\"passed\":true,\"native_invocations\":%u,"
           "\"vs_vertices_per_register_mode\":3,\"fs_cases_per_register_mode\":5,"
           "\"register_modes\":2,\"negative_cases\":4,"
           "\"scope\":\"captured native scalar-core replay; no new hardware run\"}\n",
           invocations);
    return 0;
}
