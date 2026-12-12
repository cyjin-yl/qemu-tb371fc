# NativeMetal A650 compute input

These are fixed regression inputs for `test_adreno_sp_nativemetal.c`, not device
dumps or execution receipts. The AIR was authored for the test and is MIT
licensed. No Apple metallib, OEM firmware, or captured private shader is included.

## Source and reproduction

- NativeMetal source: [`29d42d6bc9e5dc6467b9df9e60cfd3058c7c81fb`](https://github.com/cyjin-yl/NativeMetal/tree/29d42d6bc9e5dc6467b9df9e60cfd3058c7c81fb),
  based on upstream `e6fc48081f8ccf01c17d11fe4aabb98128549158`.
- AIR source: `cpp/air-to-nir/tests/a650_compute.ll`, copied here unchanged.
  Its other entries remain in the source to preserve the original test input;
  this test consumes only `a650_compute`.
- Mesa compiler source: `85fda3b36405bcaea8bffc64aa4f2651dc90770d`.
- Target: `0x06050002`, native A6XX / A650 Gen3; local size `64,1,1`.
- Request flags: `ALLOW_FP16 | BINDLESS | VERIFY_MTLB_SHA | CAPTURE_DISASM |
  CAPTURE_NIR`. The producer wraps the hand-authored bitcode in a real synthetic
  MTLB and selects the named compute entry.

| Input | Bytes | SHA-256 |
| --- | ---: | --- |
| `a650_compute.ll` | 3473 | `564da28076bb1a6ab21ba94edf86a97951b2ce0720382946e6645b4002f380cb` |
| `a650_compute.ir3.bin` | 128 | `dafa26fa0ef52004950b17c41312c60cfdb77bb15a34de4817d330fa29f05707` |

Regenerate through NativeMetal's `cpp/air-to-nir/tools/run_a650_tests.py` at the
fixed revision, with the pinned Mesa source and its corresponding compiler-only
build. Give the producer an output directory outside both repositories. Its
`artifacts/a650_compute.ir3.bin` is the input used here. The producer performs
independent exact-chip ISA decoding; raw reflection, build logs, and runtime
summaries stay outside this code repository. The separate UniXNU Mesa 26.3.1
system-metallib corpus is not the source of this fixture.

The shader's active instruction sequence is:

```text
shl.b r48.x, r48.x, 6
(ss)(nop3) add.u r0.x, r48.x, r0.x
(nop3) mul.u24 r0.w, r0.x, 3
(nop3) add.u r0.w, r0.w, 7
(rpt2)nop
stib.b.untyped.1d.u32.1.imm.base0 r0.w, r0.x, 0
end
```

Do not replace its shared-register write or bindless store with instructions
already accepted by the model. This test is intended to exercise those forms.

## SP input contract

The actual compiler output uses one full-register vec4, merged registers,
THREAD64, zero constant vec4s, a single 128-byte instruction block, local ID in
`r0.xyz`, and workgroup ID in `r48.xyz`. Its NIR selects bindless descriptor set 0,
index 0 for the writable `[[buffer(0)]]`. Its source-level meaning is:

```c
out[gid.x] = 3 * gid.x + 7;
```

The test programs A650 Gen3 register indices independently from Mesa's
[`a6xx.xml`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/registers/adreno/a6xx.xml):
`SP_CS_CONST_CONFIG=0xb987`, `NDRANGE=0xb990..0xb996`, system-value mapping
`0xb997`, and WGE `0xb998`. Unused WGSIZE/WGOFFSET/linear-local-ID inputs are
disabled with `0xfc`; this is fixture state, not an invented reflection field.
`SP_CS_CNTL_0` is `0x80000080`: MERGEDREGS bit 31 plus a FULLREGFOOTPRINT of 1
in bits 7..12. An encoding of `0x80001000` would request 32 full-register vec4s.
The test checks every completed fiber's effective allocation: four full scalar
registers and eight merged half scalar registers. Setting the register value
alone is not sufficient if the execution core ignores the allocation.
The C ABI's `cs_wgsize_constid` is a driver-parameter constant offset and must not
be interpreted as a shared GPR ID.

The descriptor is an independently encoded, linear A6xx buffer view. Its fields
come from the pinned
[`a6xx_descriptors.xml`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/registers/adreno/a6xx_descriptors.xml),
[`a6xx_enums.xml`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/registers/adreno/a6xx_enums.xml),
and the actual buffer construction in
[`fdl6_buffer_view_init`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/fdl/fd6_view.cc).
The test does not call a descriptor encoder from the model.

The original seven cases retain hand-authored `XYZW` swizzles (low 16 bits
`0x6880`); they are not presented as byte-exact FDL constructor output. The two
additional `r32_fdl_xyz1_two_workgroups` and `r16_fdl_xyz1_two_workgroups` cases
use FDL's actual `XYZ1` swizzle. In the pinned `fd6_view.cc`,
`fdl6_format_swiz()` sets W to `PIPE_SWIZZLE_1` for formats without alpha, and
`fdl6_texswiz()` composes it with the requested XYZW swizzle. R16_UINT and
R32_UINT therefore have low bits `0xa880`: full DWORD 0 is `0x0600a880` and
`0x12c0a880`, respectively. All twelve cases use the same unchanged IR3
binary; the three descriptor-gate negatives reuse the R32 view and its
hand-authored swizzle.

| Field | R32_UINT view | R16_UINT view |
| --- | --- | --- |
| `FMT`, descriptor DWORD 0 bits 22..29 | `0x4b` | `0x18` |
| `NUM_ELEMENTS`, DWORD 1 | 128 | 256 |
| `STARTOFFSETTEXELS`, DWORD 2 bits 16..21 | 8 | 16 |
| `STRUCTSIZETEXELS`, DWORD 2 bits 4..15 | 1 | 1 |
| `TYPE`, DWORD 2 bits 29..31 | 4 (buffer) | 4 (buffer) |
| Logical output extent | 512 bytes | 512 bytes |
| Offset from 64-byte-aligned base | 32 bytes | 32 bytes |

Mesa's construction divides the byte range and byte offset by the view format's
element size. Its
[`write_buffer_descriptor`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/vulkan/tu_descriptor_set.cc)
places an R16_UINT descriptor first when `storage_16bit` is supported, including
A650. Its
[`emit_intrinsic_store_ssbo`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/ir3/ir3_a6xx.c)
still emits `TYPE_U32` for this 32-bit store. Therefore the instruction's index
has a four-byte stride in **both** views; descriptor element size only determines
the view's byte extent and starting offset. No A7xx SSBO-emulation metadata is
provided or assumed.

## Test oracle and scope

Two 64-thread workgroups produce 128 output words. The test initializes memory
with a poison byte, lets the actual IR3/SP implementation run, then compares each
word against the independently authored AIR formula and checks both guards.
Group 1 matters: a shared `r48.x` shifted separately by every fiber would produce
incorrect indices there even if group 0 happened to pass.

The shared/scalar execution slice is deliberately restricted to one THREAD64
wave per workgroup, at most 64 fibers, and supported full-width 32-bit integer
cat2 shared-register ALU operations. The two workgroups are independent single
waves. These tests do not establish multiwave, THREAD128, other shared writes,
floating-point/half scalar operations, or divergent shared/scalar execution.

Negative cases deny descriptor reads, report a successful descriptor read
without `ADRENO_SP_CHECKED_READ`, zero the descriptor format field, shrink
`NUM_ELEMENTS` to zero so the first store is out of range, deny output writes,
remove the output mapping, or deny writes beginning at output element 96. A further case denies
the third byte of element 96: the first two little-endian bytes must be committed,
the other two must remain poisoned, and the fault must report two completed
bytes at `output + 386`. They require an actual
STIB memory fault at instruction 5, preserve committed writes, leave the
unwritten bytes poisoned, and never report dispatch completion. The prefix case
exercises this model's deterministic execution order; it does not assert an
ordering guarantee between physical GPU invocations. Descriptor out-of-bounds
hardware return values are not guessed by these tests.

The callbacks implement a small byte-addressed GPU-VA memory/permission fixture.
They never compute shader output, decode IR3, or substitute a host graphics API.
They are not an SMMU page-table walker. This standalone test does not execute
PM4, SQE/GMU firmware, a NativeAdreno submission, fences/IRQs, Metal discovery,
WindowServer, or physical hardware. Those integrations require separate tests.

The focused executable accepts one argument, the absolute shader input path:

```text
test_adreno_sp_nativemetal /absolute/path/to/a650_compute.ir3.bin
```

Each successful case prints `PASS <case-name>`. Any failed condition exits
nonzero. Run the compiler and executable only in the authorized cloud/CI
environment; keep test outputs outside the repository.
