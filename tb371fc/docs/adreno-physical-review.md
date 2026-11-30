# A650 physical raster comparison

The **2026-11-30 continuation** reaches 26/26 matches through both authored
AFUC and the original CP_DRAW handler. See [the integrated results](gpu-native-progress-20261130.md)
and [the explicit-highp color investigation](adreno-a650-unorm8.md). The
original captures and their limitations below remain part of the evidence.

The saved references are actual `glReadPixels` captures from the TB371FC's
Adreno 650. The native diagnostic executes the existing authored AFUC
program, native VFD/VS/FS instructions, and SMMU color writes. It changes only
the guest vertex and palette input bytes. It does not supply the captured
pixels to an emulated rendering implementation.

This compares bounded rendering behavior. The physical side uses the vendor
GLES compiler; the native side uses the fixture's hand-authored IR3. Their
shader machine code and complete register state are not claimed to match.
Neither path establishes original SQE secure startup, Android rendering,
textures, depth, blending, MSAA, UBWC, physical display, or acceleration.

## Reproduce the comparison

Use a QEMU binary built with the TB371FC machine and the repository's Python
test helpers. The SMC mailbox helper also requires AArch64 GNU binutils
(`aarch64-linux-gnu-as`, `objcopy`, `objdump`, and `readelf`). The default
authored-AFUC mode needs neither OEM firmware nor access to a physical device.
The original-handler mode requires the external captured image via `--sqe`.

```sh
python3 tb371fc/tests/test_adreno_a650_physical.py \
  --qemu /path/to/qemu-system-aarch64 \
  --out /path/to/new-physical-comparison

python3 tb371fc/tests/test_adreno_a650_physical.py \
  --qemu /path/to/qemu-system-aarch64 --geometry-only \
  --out /path/to/new-geometry-comparison
```

The default corpus has 26 cases. Geometry mode selects the 21 cases whose
actual palette bytes encode `(1, 0.25, 0, 1)`, and validates their captured
changed-pixel color `[255, 64, 0, 255]`. It explicitly lists the five excluded
color diagnostics. Selection does not depend on a hard-coded count or a
passing/failing prediction.

Each case starts a separate QEMU process. A mismatch, native fault, or timeout
is recorded before continuing to the next case. `--timeout-per-case` bounds
each subprocess group (60 seconds by default); a timed-out QEMU child is
terminated with its test process. Every selected case must produce matching
pixels, padding, and successful native completion for the suite to return
zero. There are no expected failures or color-specific pass exceptions.

`summary.json` records the QEMU and input hashes, selected/excluded cases,
execution scope, observed native counters, and the final status. It is updated
after every case and cannot report success while incomplete. Each case also
has `comparison.json`, its generated native fixture, the physical RGBA8
reference, native visible pixels, subprocess logs, and the original native
test's full target/readback/result files. Pixel coordinates use the lower-left
origin; padding is checked separately from visible pixels.

To generate inputs without executing QEMU:

```sh
python3 tb371fc/tests/make_adreno_physical_fixtures.py \
  --base tb371fc/tests/fixtures/adreno-a650-triangle.json \
  --cases tb371fc/tests/fixtures/adreno-a650-physical-edges.json \
  --out /path/to/new-edge-inputs
```

The generator verifies the original fixture hash, capture hashes, exact
float32 input bytes, and quantization input bit patterns. It derives target
padding from the native input and visible pixels from the capture. Native
instruction and byte counters are derived fixture checks, not physical GPU
counter measurements. The original fixture must retain SHA-256
`ec0a5fafa7f479bbfe358a07d1ca804171308829323b3dc0960e30c071370f12`.

## Preserved evidence

All paths below are relative to `tb371fc/tests/fixtures/`.

| Manifest | Cases | Fixed-orange geometry | Color diagnostics |
| --- | ---: | ---: | ---: |
| `adreno-a650-physical-cases.json` | 6 | 5 | 1 |
| `adreno-a650-physical-edges.json` | 17 | 16 | 1 |
| `adreno-a650-physical-quantization.json` | 3 | 0 | 3 |

Their SHA-256 values are, respectively:

- `c8df35191ac547bc6692fec812ff717f0d2e204dc412b7e50a5858220016c272`
- `cb967744ac63910eb331110f36b6511e68344889851c494f4ecf379003dddbc9`
- `77db82ae7a6d769fda19dfe08ab0bc34f75397152c020b6385f3f29febed3cda`

`gles_triangle_probe.py` is preserved byte-for-byte from the capture, SHA-256
`f07574fa1dbc2dfb48514b5ed85b57df9115b8346531a3827796520f533df098`.
On a suitably configured physical TB371FC Python environment, its
`--cases-json`, `--all-cases`, and `--out` arguments reproduce a selected
manifest through ordinary EGL/GLES. That is a separate explicit device task;
the native comparison runner never starts it. Existing references are checked
against newly read pixels and are not substituted for readback.

The manifests contain the full measured visible bytes, hashes, renderer and
driver identity, input float32 values, and capture source hashes. Their
`capture_result_relative_path` fields refer to the original capture archive
for each suite, not an additional required repository file. Complete raw
capture artifacts remain separate from this portable oracle corpus.

## Edge ownership

In lower-left window coordinates, normalize a triangle to CCW and evaluate
`E = dx * (py - ay) - dy * (px - ax)` at pixel centers. The captured A650
single-sample masks accept `E > 0`, or `E == 0` when
`dy < 0 || (dy == 0 && dx > 0)`. Opposite shared edges therefore have one
owner. Horizontal, vertical, and both diagonal common-edge pairs were
captured independently, with both winding orders. The 8x8 window-boundary
triangle captures 28 pixels; center samples on its descending hypotenuse
are excluded.

This concrete ownership rule comes from the physical captures. The general
requirement that an interior shared-edge sample belong to exactly one of
two triangles is specified by
[OpenGL ES 3.2, Appendix B, corollary 8](https://registry.khronos.org/OpenGL/specs/es/3.2/es_spec_3.2.pdf).

## Original color-precision uncertainty and its follow-up

The original ES 1.00 capture alone could not isolate the precision boundary.
The later ES 3.00 highp MRT experiment preserves input bits in float and
integer attachments, inspects the driver shader binary, and measures every
RGBA8 transition neighborhood. The following explains why that additional
experiment was necessary.

The captured fragment source is:

```glsl
precision highp float;
uniform vec4 color;
void main() { gl_FragColor = color; }
```

It has no `#version` directive and uses GLSL ES 1.00. In
[GLSL ES 1.00 revision 17, section 7.2, printed page 61](https://registry.khronos.org/OpenGL/specs/es/2.0/GLSL_ES_Specification_1.00.pdf),
the built-in declaration is `mediump vec4 gl_FragColor;`. Section 4.5.3 says
the default precision statement applies to declarations without a precision
qualifier; it does not change this built-in declaration. Section 4.5.2 allows
implementations to use more precision than the declared minimum. Thus the
source does not establish the exact physical SP output bit pattern or its
register width. The capture did not include compiled IR3.

This does not prove the driver exports float16. In particular, the adjacent
float32 inputs around 0.7 produce different captured bytes; a uniform f32 to
f16 conversion would collapse those inputs. It establishes a specific
then-unresolved compiler/output/format-conversion boundary.

| Case | Input float32 words, RGBA order | Captured RGBA8 |
| --- | --- | --- |
| `fractional_color` | `3dcccccd 3f000000 3f666666 3f400000` | `26 128 230 191` |
| `half_color` | `3f000000 3f000000 3f000000 3f000000` | `128 128 128 128` |
| `quant_base` | `3e99999a 3f333333 3c20a0a1 3f7f7f7f` | `77 179 3 255` |
| `quant_prev_ulp` | `3e999999 3f333332 3c20a0a0 3f7f7f7e` | `77 178 3 254` |
| `quant_next_ulp` | `3e99999b 3f333334 3c20a0a2 3f7f7f80` | `77 179 3 255` |

Each color capture has four covered pixels with the listed value. The last
two rows are constructed by subtracting/adding one to each base float32 word,
not by recomputing a decimal ratio. Ordinary double scaling and binary32
scaling with nearest/up or nearest/even rounding do not explain all these
captures. A fitted epsilon, per-value whitelist, or guessed tie mode would
not establish the missing hardware behavior.

[OpenGL ES 3.2 section 2.3.5](https://registry.khronos.org/OpenGL/specs/es/3.2/es_spec_3.2.pdf)
describes clamping and normalized-integer conversion without selecting a
unique implementation's tie rule. Mesa's
[Turnip clear helper](https://chromium.googlesource.com/external/gitlab.freedesktop.org/mesa/mesa/+/6a7d3020a781a191e21c35ed9410d9da73e0de4a/src/freedreno/vulkan/tu_clear_blit.cc)
also explicitly works around conversion differences between its 2D and 3D
hardware paths; its software clear rounding is not an RB specification.

The 2026-11-29 edge change left color conversion unchanged. The subsequent
explicit-highp program, inspected machine code and complete transition
neighborhoods establish the [observable finite RGBA8 mapping](adreno-a650-unorm8.md)
now implemented by the raster model. All five original color cases pass.
Their saved expected bytes remain unchanged, and future differences continue
to fail the suite.

Runner integrity checks are separate from GPU acceptance:

```sh
python3 tb371fc/tests/test_adreno_physical_runner.py -v
```

They verify evidence consistency, geometry selection, continued execution
after a deliberately injected mismatch, rejection of a false success flag,
padding/truncated-readback failures, and a real subprocess timeout. Mocked
subprocess results in those unit checks are never physical GPU observations.
