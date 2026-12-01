# Preserve the A650 power/clock frontier

The conditional LM initialization run now stops on a real read of GMU
`0x1f8d0` at CM3 PC `0x6b7a`. No power-status implementation is added.
The accompanying `sources.json` records pinned file URLs, Git blob hashes,
symbol names and concrete mappings so a later change can extend the model
without guessing the missing inputs.

## GX GMU clock is not a sufficient GX HM clock provider

In the pinned Lenovo [debug clock driver](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/clk/qcom/debugcc-kona.c),
the GPU debug mux selects `gpu_cc_gx_gmu_clk` with `0x0f` and
`measure_only_gpu_cc_gx_gfx3d_clk` with `0x0b`. CX gfx3d sources have
their own `0x1a` and `0x1b` selections. These are distinct hardware
measurement sources.

The matching [GPU clock driver](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/clk/qcom/gpucc-kona.c)
places the GX GMU branch at `0x1064`, the CX GMU branch at `0x1098`,
and their GMU source RCG at `0x1120`. It does not export GX gfx3d control
in its clock table.

Therefore the existing QEMU `gpu_cc_gx_gmu_clk` output must not be wired
to `GX_HM_CLK_OFF` merely because both names contain GX. The debug mux
proves the GMU/gfx3d distinction; it does not by itself prove which exact
clock or gate drives `GX_HM_CLK_OFF`. That mapping is still required.

## Legacy SPTPRAC sequencing is insufficient

The pinned [Adreno family helper](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/gpu/msm/adreno.h)
returns true from `adreno_has_sptprac_gdsc()` only for A630 and the A615
family. A650 returns false. The legacy SPTPRAC enable/disable routines
guard their register writes with that helper.

Shared A6xx field names do not establish the A650 reset values of the low
six status bits. Neither zero-filling them nor copying a legacy SPTPRAC
on/off pattern is justified. The pinned `sptprac_is_on` read helper does
not have the same family guard, which is also not evidence of reset
values; software testing a mask cannot establish its initial contents.

## Known versus unknown power

The current GX GDSC reference model separates known state and power-on
state. A disabled reference is unknown. Its zero-valued output must not
be interpreted as observed power-off.

A known GX GDSC state can support the GX-power field, but that alone does
not support a successful 32-bit status read. The remaining clock/power
fields still need documented provider mappings or a separately identified
diagnostic input. CM3 reset assertion is not documented as the GMU power
status field.

## Firmware behavior

The original firmware masks the status with `0xc0`, returns state 2 if
either GX-off field is asserted, and returns state 1 otherwise. The
startup caller compares against state 2. Supplying zero would enter an
assertion path; supplying a chosen “off” value would hide the missing
hardware state. The current implementation preserves the bus fault.

The physical-device feasibility report separately records that its kernel
has neither KPROBES nor FUNCTION_TRACER and exposes no existing trace event
for these reads. No trace session or arbitrary register read was enabled.
