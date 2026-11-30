# Independent raster stage-input interface verification

The standalone production IR3 and raster cores were compiled from a read-only
snapshot of the integration candidate. No production file was changed by this
review. The exact seven snapshot hashes and build/run commands are in
`result.json` and `source-snapshot.json`.

All 11 interface cases passed:

1. Zero VFD with decode-step zero, unavailable vertex-fetch configuration, and
   unreadable vertex/palette buffers still completes using the original
   captured VS/FS and the explicit stage constant callback. No vertex or palette
   DMA occurs. The first pixel equals the original physical MRT0 bytes.
2. Missing constant callback faults before shader fetch.
3. The callback refusing FS constants faults before shader fetch.
4. A null FS validity array faults before shader fetch.
5. Constant capacity smaller than HLSQ CONSTLEN faults before shader fetch.
6. A hole inside the FS repeated constant source faults at FS PC 0.
7. A VS indirect constant hole faults at VS PC 5, after the real earlier native
   instructions execute.
8. FS CONSTLEN zero does not expose otherwise available callback data.
9. An FS full2 allocation cannot execute the original FS write to r2.
10. FS output extraction after END still rejects an unallocated MRT0 register.
11. Vertex-ID system input preload rejects a destination outside the VS allocation.

Every negative case preserves all target bytes, with zero color-write callbacks,
zero completed fragments, and zero completed triangles. The successful case also
leaves unused allocated constant slots invalid, verifying that only actual reads
require established words.

The test inherits fixture helpers from `test_adreno_raster.c` through a renamed
main function. It does not execute that file's test main or replace either
production core. Clipping coverage variants belong to the separate reviewer;
this suite focuses on VFD, constant, and register-allocation interfaces.

## Reproduction after integration

Run inside the development container from the repository root:

```sh
cc -std=c11 -O2 -Wall -Wextra -Werror -Iinclude \
  hw/display/qcom-adreno-ir3.c hw/display/qcom-adreno-raster.c \
  tb371fc/tests/test_adreno_raster_stage_inputs.c -lm \
  -o /tmp/test-adreno-stage-inputs

/tmp/test-adreno-stage-inputs \
  tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program/vs-code.bin \
  tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program/fs-code.bin \
  tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program/vs-constants.bin \
  tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program/physical-rgba32ui.bin \
  tb371fc/evidence/adreno-stage-inputs-20261130/physical-rgba8.bin
```

The original code and color artifacts come from the preserved Qualcomm GLES
program capture. This verification makes no new physical-device-run claim and
does not replace the separate QEMU/SQE integration tests.
