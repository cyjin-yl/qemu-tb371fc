# A650 F32 to RGBA8: physical precision isolation and measured conversion

## Result

The native raster path now matches all **26 / 26** preserved physical cases.
The unchanged PR96 binary still matches **22 / 26** under the same runner:
`fractional_color`, `half_color`, `quant_base`, and `quant_prev_ulp` fail.
The 21 geometry cases remain exact. No saved physical reference or original
triangle fixture was changed.

This change models the observed conversion of full-width fragment outputs to
linear RGBA8 on the tested Adreno 650. It does not establish original SQE/GMU
startup, Android rendering, acceleration, or behavior of other render formats.

Evidence is preserved in
[`tests/results/adreno-a650-unorm8-20261130`](../tests/results/adreno-a650-unorm8-20261130/).
The original 26-case comparisons are
[`native-new26-summary.json`](../tests/results/adreno-a650-unorm8-20261130/native-new26-summary.json)
and [`native-old26-summary.json`](../tests/results/adreno-a650-unorm8-20261130/native-old26-summary.json).
[`analysis.json`](../tests/results/adreno-a650-unorm8-20261130/analysis.json)
records all 255 transition boundaries and the complete-domain model comparison.

## Why the earlier probes did not isolate conversion

The old physical GLSL ES 1.00 probe assigned a uniform to `gl_FragColor`.
That built-in's declared precision left a compiler/output precision confound,
and its compiled IR3 was not captured. Consequently the old differences alone
did not justify changing a general F32 to UNORM conversion rule.

The new probe uses an explicitly highp GLSL ES 3.00 uniform and three
simultaneous outputs from the **same fragment invocation**:

- `highp vec4` to RGBA8.
- The same `highp vec4` to RGBA32F.
- `floatBitsToUint(color)` to RGBA32UI.

Dithering, blending, depth, culling, scissor, and coverage are disabled. Each
input is supplied as exactly recorded binary32 words. All float and integer
attachment readbacks preserve every input bit, including signed zero and the
smallest positive subnormal. The original five color cases reproduce their
old RGBA8 bytes unchanged.

The driver reports `Adreno (TM) 650` and
`OpenGL ES 3.2 V@0502.39 (GIT@ec028f8cac, Ic8928a1631, 1661241016)`.
Each capture records that driver identity, complete shader source, probe hash,
GL checks, exact input/readback bytes, and attachment hashes. The three exact
probe sources are included beside the captures.

The bounded physical experiments were:

| Capture | Work | Purpose |
| --- | --- | --- |
| `mrt-001` | Five 1x1 draws | Reproduce all original color inputs with explicit highp plus float/bit controls |
| `boundaries-001` | 324 1x1 draws | Original five vectors plus all 255 quantization boundaries at -2, -1, 0, +1, +2 binary32 ULPs; one zero padding scalar |
| `clamp-001` | Four 1x1 draws | Negative values, signed zeros, 1, values above 1, normal/subnormal endpoints and interior output codes |

The regression uses the 328 vectors in the last two captures: **1312 measured
channels**, comprising 1275 boundary samples, 20 original color channels,
16 clamp/interior channels and one packing zero. The first five-vector capture
is retained as an independent repeat, not counted again in that regression.

## Captured fragment instructions

All three captures retrieved the same 1381-byte vendor program binary, format
`0x8740`, SHA-256:

`e66fd7b261cb4468bd8ed1c4e6ccab038c62acb026118d2d17736428c90c2e1b`.

Its first four bytes are the little-endian inflated length, followed by a zlib
stream. The inflated payload is 10716 bytes with SHA-256:

`be655193d8acba4c0004c4bd42211dfd55d4d76695a023cfa5eed66949a68535`.

At payload offset `0x960`, the identified fragment instruction sequence is:

| Encoded instruction | Decode |
| --- | --- |
| `20244b00_00000000` | `(rpt3)mov.f32f32 r0.x, (r)c0.x` |
| `20044b04_00000000` | `(rpt3)mov.f32f32 r1.x, (r)r0.x` |
| `20044b08_00000000` | `(rpt3)mov.f32f32 r2.x, (r)r0.x` |
| `03000000_00000000` | `end` |

The source/destination type fields are both F32 for each move; there is no
half conversion or arithmetic in this stream. The decoder checks the pinned
words, repeat fields, register operands, and type fields using Mesa 25.1.9
[`src/freedreno/isa/ir3-cat1.xml`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/isa/ir3-cat1.xml).
This is a narrow inspection of the captured program, not a general parser for
all Qualcomm program binaries. Combined with the simultaneous exact F32/U32
readbacks, it removes the earlier output-precision ambiguity for these inputs.

## Measured mapping and its scope

The implemented finite-input mapping uses the exact step

```text
d = 0x010101 / 2^24 = 0x1.0101p-8
  = binary32 word 0x3b808080

x <= 0: 0
x >= 1: 255
otherwise: floor(x / d + 0.5), evaluated in binary64
```

The step is the normalized value of three replicated copies of an 8-bit code
in 24 bits. That identity provides a compact description of the observed
mapping; it is **not a claim that the silicon performs this division or uses
this internal fixed-point layout**.

For each conventional midpoint `(k + 0.5) / 255`, the probe samples the nearest
binary32 value and its two neighbors on either side. Here `L` denotes output
`k` and `H` denotes output `k+1`:

| Boundary index | Number of boundaries | Observed pattern at -2,-1,0,+1,+2 ULP |
| --- | ---: | --- |
| `k = 0..127` | 128 | `LHHHH` |
| `k = 128..254` | 127 | `LLHHH` |

For the replicated-step mapping, the exact midpoint is
`(2*k+1) * 0x010101 / 2^25`. The lower 128 midpoints have at most 24 significant
bits and are exactly representable as binary32. The upper 127 have 25
significant bits and lie between two binary32 values. Every physically measured
first-high word and its immediately preceding low word agree with this rule.

The evidence verifier compares three monotone candidate models:

1. Binary64 division by the exact replicated step above.
2. Binary64 multiplication by the binary32 successor of 255,
   `255 + 2^-16`.
3. Binary64 multiplication by 255 after taking the input's binary32 successor.

For each model, it binary-searches the minimum input word producing each output
code 1 through 255, and compares those 255 words to exact rational midpoints and
the physical observations. All transitions agree. Since these models are
monotone, their complete partitions of binary32 values in [0,1] agree:
**1065353217 nonnegative encodings**, including subnormals.

That is an equivalence proof between candidate models, not an exhaustive
physical sweep. The physical evidence consists of the bounded samples above.
The implementation adopts one compact model for those observed transitions;
it does not distinguish the silicon's internal arithmetic among equivalent
observable models.

For comparison, the old binary64 `x*255` rule disagrees with 255 captured
boundary channels; rounding the multiply to binary32 still disagrees with 128.
Adding `1/510` before a binary32 multiply also disagrees with 128. These failed
candidates were rejected rather than fitted per case.

## Regression and integration checks

[`test_adreno_raster.c`](../tests/test_adreno_raster.c) now loads the **literal
physical input/output vectors** from
[`adreno-a650-unorm8-captures.inc`](../tests/fixtures/adreno-a650-unorm8-captures.inc).
Expected bytes are extracted from the preserved physical JSON, never generated
by the conversion formula. Every vector executes the existing guest palette
load, FS IR3, coverage, and render-target write path. Checks cover all visible
pixels, untouched row padding, fragment counts and byte counts.

The standalone raster suite passes all six groups under UBSan with
`-fsanitize=undefined -fno-sanitize-recover=all -Wall -Wextra -Werror`.
The old raster source, compiled against the new regression, fails as expected
at the previously unsupported half color. Non-finite colors still fail closed
without render-target writes.

The full QEMU was relinked from the verified PR96 build with only the raster
object replaced. The resulting binary SHA-256 is:

`cd8064bd7de734ae755f337f242fdba2a5c46f31d25faf61c080db9e8de7aa58`.

The original binary SHA-256 is:

`8f5dbd589a2c1b7c788a4639d9c022abc36a0f41acf7b62a2b4fe4bbdea5dd90`.

| Same preserved physical suite | Old binary | New binary |
| --- | ---: | ---: |
| Geometry | 21 / 21 | 21 / 21 |
| Color | 1 / 5 | 5 / 5 |
| Total | 22 / 26 | 26 / 26 |
| Timeouts | 0 | 0 |

Both runs use the identical physical runner and manifests. The original
`adreno-a650-triangle.json` remains exactly 11158 bytes with SHA-256
`ec0a5fafa7f479bbfe358a07d1ca804171308829323b3dc0960e30c071370f12`.
The three old physical manifests and the original GLES probe also remain
byte-for-byte unchanged.

The ordinary 26-case runner still labels the historical color fixtures as
precision diagnostics because their original capture provenance remains ES1.
This document and the new ES3 evidence supply the independent precision
cross-check; the historical metadata is not retroactively rewritten.

## Reproduction

Run the evidence/threshold verifier from the repository root:

```sh
python3 tb371fc/tests/test_adreno_a650_unorm8.py --out /tmp/unorm8-analysis.json
```

Compile the standalone integration regression in the development container:

```sh
cc -DQCOM_ADRENO_SQE_STANDALONE -std=c11 -O1 -g \
  -Wall -Wextra -Werror -fsanitize=undefined -fno-sanitize-recover=all \
  -Iinclude hw/display/qcom-adreno-ir3.c hw/display/qcom-adreno-raster.c \
  tb371fc/tests/test_adreno_raster.c -lm -o /tmp/test-adreno-raster
/tmp/test-adreno-raster
```

The physical probe sources can reproduce the captures on the same device.
Each requires a new `--out` directory and refuses to overwrite an earlier
capture. They use only ordinary GLES calls and do not touch debugfs, devmem,
GPU power controls, reset interfaces, or kernel registers.

Build command records, UBSan logs, and old/new full-suite summaries are kept in
the evidence directory. Original CP_DRAW sequencing and GMU firmware progress
are separate integration gates; passing these color checks does not bypass
those gates.
