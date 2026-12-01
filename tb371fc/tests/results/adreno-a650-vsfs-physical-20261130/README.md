# Bounded joint VS/FS physical probe

## Status

The new six-case program has **not run on the physical TB371FC in this session**.
Its Python and analytic-input checks pass in the development container. The
tablet relay is unavailable. A newly available Windows relay was inspected
through its existing ADB server: the only transport is a redroid x86_64 emulator,
not the physical A650 target. No test was run on that emulator.

`readiness.json` separates current capability, earlier physical evidence and
the sibling's native-core execution result. The private connection observation
file retains the exact relay responses; the readiness summary omits network
addresses and account paths.

## What the new program is intended to test

One ES 3.0 program takes four attributes: position, color, gate and clip W.
The vertex shader transforms position and color, exports the transformed clip
position to both gl_Position and transform feedback, and emits nonconstant
color/gate varyings. The fragment shader performs arithmetic, chooses between
two distinct color expressions, and writes three MRT attachments.

| Case | Expected covered pixels | Expected low / high branch pixels | Distinguishing change |
| --- | ---: | ---: | --- |
| identity | 28 | 12 / 16 | Nonconstant color and gate across the triangle |
| vertex_transform | 6 | 2 / 4 | Scale and offset change the actual footprint |
| varying_inputs | 28 | 15 / 13 | Different vertex colors/gates and a separated branch threshold |
| fragment_uniforms | 28 | 22 / 6 | Different fragment gains, bias and threshold |
| combined_reflection | 10 | 7 / 3 | Reversed winding, translation and both VS/FS arithmetic changes |
| perspective_w | 28 | 18 / 10 | Distinct clip W values 1, 2 and 4 |

The perspective case has clip positions (-1,-1,0,1), (2,-2,0,2), and
(-4,4,0,4). Its screen footprint matches identity but its varying values use
sum(lambda * varying / W) / sum(lambda / W). The CPU reference also computes
screen-linear interpolation and verifies that the resulting image differs.
The physical pass condition rejects that incorrect screen-linear image.

Transform feedback records eight floats per vertex, in order:
capture_position.xyzw, v_color.xyz, v_gate. All 24 floats are compared exactly
against the dyadic VS arithmetic reference and are retained as raw bytes.

The MRT outputs are intentionally different:

- location 0, RGBA8: value.xyzw;
- location 1, RGBA32F: value.wzyx;
- location 2, RGBA32UI: floatBitsToUint(value.yxwz).

After undoing these known permutations, the float and integer exports must
agree bit for bit. Attribute locations, fragment-output locations and transform
feedback names/types/order are queried and saved for both program objects.
This gives the native descriptor analysis a way to distinguish output bindings
when a new binary becomes available.

The RGBA8 reference uses the previously measured A650 mapping with the common
step 0x1.0101p-8. Analytic float comparisons allow an absolute error of 2^-20.
Every chosen reference value is more than four times that tolerance away from
a byte-quantization threshold, and every gate is more than that distance from
its branch threshold. These design checks reduce ambiguous last-bit failures;
they are not substitute physical measurements.

## Program-binary round trip

The source program is linked with PROGRAM_BINARY_RETRIEVABLE_HINT and the three
transform-feedback varyings. Six draws save:

- exact attribute input bytes;
- raw transform-feedback bytes;
- RGBA8, RGBA32F and RGBA32UI readbacks, including untouched sentinel pixels;
- expected values, binary32 words, hashes, branch counts and GL errors.

The probe captures program.bin, unbinds and deletes the original program,
creates a different program object, and calls glProgramBinary with the exact
saved bytes. It checks LINK_STATUS and GL errors, queries all bindings again,
restores every uniform, and reruns the same six inputs. Each second-pass TF
buffer and attachment must match the first pass byte for byte. A second
glGetProgramBinary result is preserved as reloaded-program.bin.

The returned binary need not be byte-identical to the first serialization:
the report records that fact separately. If serialization changes, the stage
extractor should compare the native streams before claiming native instruction
identity. The API round trip does not establish that the driver's implementation
never recompiles internally.

The OpenGL ES 3.0 specification's ProgramBinary rules motivate the explicit
link-status check and uniform restoration:
https://registry.khronos.org/OpenGL/specs/es/3.0/es_spec_3.0.pdf

## Running

The source uses only Python's standard library, ctypes, and the Android vendor
/system/lib64/libEGL.so and /system/lib64/libGLESv2.so libraries. Use the same
already authorized Termux/Python environment as the earlier real-device probes.
Place the script in a private work directory and run it in a visible tmux
session:

```sh
python3 gles_vsfs_joint_probe.py --out vsfs-physical-001
```

The output directory must be new; existing evidence is never overwritten.
The program checks for an Adreno 650 renderer and EXT_color_buffer_float.
It returns nonzero for setup, shader, link, GL, readback or comparison failure.
The final result requires all checks to pass. A full successful physical run
contains 12 completed draws, six from each program object.

To reproduce only the offline checks in the development container:

```sh
python3 gles_vsfs_joint_probe.py --offline-check --out vsfs-offline-new
```

The accepted offline result in this delivery is offline-003/result.json.
The first offline attempt caught an incorrect expected coverage assertion for
the reflected triangle; the second identified a branch input exactly on a
threshold. The final source uses the measured coverage convention and moves
that branch threshold to a separated value. Earlier attempt directories and
logs are retained in the development workspace.

## Evidence boundary

The earlier captured program.bin did execute a simple VS and FS together on
the physical A650. Its vertex shader selected a fullscreen triangle from
gl_VertexID, and its fragment shader exported a uniform highp color. The
sibling extraction work identifies both native stages in that same binary and
executes them in the IR3 core. Those results are useful baseline evidence.

They do not establish that this new transform/varying/conditional/perspective
program runs on the device, that its binary reload succeeds, that a complete
QEMU draw consumes it, or that all VS/FS features are implemented. Those claims
require their respective execution evidence. This delivery contains no new
physical program.bin or fabricated readback.
