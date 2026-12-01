/* SPDX-License-Identifier: MIT */
/* Independent regression reproducer: declared SP footprint must bound GPRs. */
#define main inherited_raster_test_main
#include "base/tb371fc/tests/test_adreno_raster.c"
#undef main

int main(void)
{
    const unsigned counts[] = { 5, 6, 0 };
    const uint8_t orange[] = { 255, 64, 0, 255 };
    printf("{\"baseline\":\"167c7be88f28438ddd0c270bd2b5ac6c1c581cdb\",\"cases\":[");
    for (unsigned i = 0; i < sizeof(counts)/sizeof(counts[0]); ++i) {
        Fixture *f = fixture();
        AdrenoRasterResult r;
        f->reg[0xa980] = (f->reg[0xa980] & ~(63u << 7)) | (counts[i] << 7);
        draw(f, ADRENO_RASTER_COMPLETE, &r);
        check_pixels(f, 0, orange);
        printf("%s{\"full_vec4_count\":%u,\"sp_fs_ctrl0\":%u,\"max_written_scalar\":20,\"declared_scalar_capacity\":%u,\"model_status\":\"complete\",\"fragments\":%u}",
               i ? "," : "", counts[i], f->reg[0xa980], counts[i] * 4,
               (unsigned)r.fragments_completed);
        free(f);
    }
    puts("]}");
    return 0;
}
