# Native A650 multiple render target writes

The native raster backend now sends one executed fragment shader's outputs to
independent linear render targets. It decodes the A6xx RB and SP arrays for
up to eight target slots, including disabled holes. Each active slot selects
its own shader register vector, format, GPU virtual address, row pitch and
array pitch.

Supported formats are RGBA8_UNORM (0x30), RGBA32_FLOAT (0x82) and RGBA32_UINT
(0x83). The float and integer 32-bit formats store their native register bits
in little-endian order. The RGBA8 path keeps the measured A650 transition
rule documented in adreno-a650-unorm8.md. Integer exports require the
corresponding SP UINT flag; storage/export mismatches are rejected.

Every store uses the existing permission-aware GPU DMA callback. The fragment
shader executes once per fragment, not once per attachment. A fragment or
draw is complete only after all enabled stores complete. If a later target or
page faults, previously committed target bytes and the current partial prefix
remain visible and are counted; no successful draw is manufactured.

The model visits targets in ascending slot order. This is its deterministic
synchronous scheduling, not a measured silicon failure-order guarantee.
The overlap check rejects intersecting GPU virtual-address byte ranges only.
Distinct GPU VAs can still map through the SMMU to the same physical storage;
this backend does not detect those aliases. Their behavior is outside the
validated subset, and any resulting stores follow the model's slot order.
The first enabled target supplies
the existing storage extent and legacy color-address diagnostics. Each other
target is separately bounded by its own pitch and array pitch; a short row
or layer faults rather than wrapping into adjacent memory or silently
reducing the first target's rectangle.

## Executed core validation

The CT102 development container compiled the real IR3 and raster sources
with GCC 14, -Wall -Wextra -Werror and UBSan with recovery disabled.

The existing six raster groups and twelve MRT0 joint-capture draws passed.
The new three-target regression executes the unmodified captured driver VS
and FS for all six physical input sets in both separate and merged register
modes: twelve draws and 256 fragments. It checks each full buffer, row
padding and trailing guard, including different RGBA8 and RGBA32 row strides.
Expected readback bytes enter assertions only.

For ten draws, all three target images are bit-exact against the saved
physical capture. The two perspective_w draws retain the known interpolation
difference: twelve float words and their twelve integer-bit exports differ
per draw. The original 2^-20 float error limit is unchanged; the integer
stores match the executed shader bits exactly. This work does not claim
bit-exact perspective interpolation on silicon.

Four permission cases cover read-only later targets, a six-byte partial
store and a sixteen-byte pixel crossing a permission boundary after eight
bytes. Eight state/bounds cases cover export mismatch, partial component
masks, aliases, address overflow, count mismatch, unsupported formats and
independent row/layer limits. Two cases cover disabled slots and MRT7.

## Full device regression

test_adreno_a650_mrt.py submits the existing authored native AFUC and IR3
triangle through QEMU's SQE, register queues and real SMMUv2 mappings. It
checks three complete targets and precise later-target/page permission
faults, including retained earlier writes. It needs no original firmware.

This full-device check is wired into public CI alongside the actual
physical-capture C regression. Its runtime result is reported separately
from the completed core test above. The authored AFUC integration check
does not substitute for original secure firmware startup.

Run inside a development container:

    cc -std=c11 -O2 -Wall -Wextra -Werror -fsanitize=undefined \
       -fno-sanitize-recover=all -Iinclude \
       hw/display/qcom-adreno-ir3.c hw/display/qcom-adreno-raster.c \
       tb371fc/tests/test_adreno_raster_joint.c -lm -o /tmp/a650-mrt
    /tmp/a650-mrt
    python3 tb371fc/tests/test_adreno_a650_mrt.py \
       --qemu /path/to/qemu-system-aarch64 --out /fresh/output/directory

## Primary register basis and limits

Mesa 25.1.9 a6xx.xml defines the eight RB_MRT slots (stride eight), eight
SP_FS_OUTPUT and SP_FS_MRT entries, component masks, count fields and format
codes. fd6_emit.cc independently programs matching SP/RB counts and masks.

- https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/registers/adreno/a6xx.xml
- https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/gallium/drivers/freedreno/a6xx/fd6_emit.cc

The digital scope remains full-width exports, complete RGBA masks, one
layer/sample and linear storage. Half exports, converted integer formats,
tiling, UBWC, depth, blending and display scanout remain outside this change.
GMU startup, authenticated SQE startup and Android displayed frames are not
established by these tests.
