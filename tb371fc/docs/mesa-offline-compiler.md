# Stock Mesa offline compiler: A650 compute source

## Scope and status

This slice adds one owned GLSL compute input and a dedicated cloud workflow for
the stock Mesa 25.1.9 offline IR3 compiler. It does not change Mesa, export a
machine-code file, execute the software IR3/SP model, or submit work to a GPU.
The existing native and owned QEMU test workflows are unchanged.

At authoring time this slice has not been configured, built, or executed. The
first normal workflow result must establish whether this exact configuration
builds and the stock compiler accepts the fixed input. Source review does not
supply a successful compiler result or a shader arithmetic result.

The first normal run (49133995496) configured and built the stock target
successfully, then the compile of the fixed input died with SIGSEGV
(returncode -11 after 51 ms; both compile streams zero bytes), so the gate
correctly kept passed=false. The acceptance gate has since changed from the
pure positive-statistics predicate to the negative-evidence gate described
under "Stock compile and output acceptance". The fixed input and the compile
argv form are unchanged.

The QEMU source base is
`c1987f4268549fed68bcf3205de36147c8344d80`.
The upstream source is
`chaotic-cx/mesa-mirror@4a433b82f7c88ebecda1af6b1da69440b2a6ceb4`,
tree `be61706cc32e1ec4ea8dc014a2aa36c445122dd6`.
The immutable VERSION file contains `25.1.9\n`.

## Fixed input

`tb371fc/fixtures/mesa-u32.comp` is GLSL ES 3.10 with highp
unsigned integers and local size (1, 1, 1). Bindings 0 and 1 are separate
readonly runtime SSBO arrays. Binding 2 is a writeonly output SSBO array.
The shader uses gl_WorkGroupID.x as its array index and writes the U32 product
of the two input elements. No input buffer values are supplied to the compiler;
the product is not an expression consisting entirely of source constants.

The fixed input is 557 bytes with SHA-256
`d26cd4e20ad2e90f020aa6cfb09702f277431bdba227945db9a6a71eac12b424`.
The workflow checks these actual file bytes before and after the compilation.
This source declares an intended operation. This slice does not execute or
prove that operation on the generated target instructions.

## Build entry and dependencies

The compiler target is
`src/gallium/drivers/freedreno/ir3_compiler`.
The workflow selects only the freedreno Gallium driver, leaves tools empty,
and explicitly builds that target with Ninja. The target is declared even
when tools=[]; that option controls its build_by_default property.

The fixed Meson configuration disables Vulkan drivers, display platforms,
OpenGL/GLES/GLX/EGL/GBM API frontends, LLVM, shader cache, XML configuration,
and upstream test selection. Wrap fallback is disabled. Freedreno's MSM KMD
link support remains selected because the stock executable links the existing
freedreno DRM library. A DRM link dependency does not mean the compiler makes
a device submission.

The workflow installs ordinary public distribution build packages on
ubuntu-24.04: C/C++ tools, the gdb batch debugger used only for the
negative-evidence diagnostic, Meson, Ninja, pkg-config, Python
Mako/PyYAML/packaging, Flex, Bison, libdrm development files and zlib
development files. Mesa requires
Meson >=1.3.0, Python >=3.8, C11/C++17, Mako >=0.8.0, libdrm >=2.4.109 for this
selected configuration, and zlib >=1.2.3. The recorded version commands provide
the actual versions used by the job; they are not substituted for a completed
configure/build.

There are separate directories for this repository, Mesa source, Mesa build,
and the finite public output files. Both source directories must have the
expected HEAD/tree, an empty tracked diff and no untracked files, including
ignored untracked files. The Mesa HEAD/tree are fixed above; the repository
HEAD is bound to the exact triggering GITHUB_SHA, and its tree is recorded.
All these checks run before and after the build/compile.

Twenty-five explicit upstream file identities cover the selected Meson
entrypoints, standalone GLSL, IR3 compiler/lowering/allocation/assembly,
ISA encoding/decoding, and CLI. Their bytes/SHA-256 are fixed in the workflow.
The three new repository files are captured from the triggering checkout.
Every capture records a stable regular single-link file identity and stat
tuple across named/opened/after/named observations. The final source snapshot
must equal the initial one. This does not claim a globally atomic filesystem
snapshot or protection from an unobserved A-to-B-to-A change.

## Observed defects at the pinned compiler

Isolation experiments on the pinned compiler (diagnostic branch
`codex/mesa-diag-20261214`, runs 49279957535, 49288398733 and 49358577349)
established the following defect matrix. Rows marked for both builds were
reproduced on a release (-DNDEBUG) and a debug build.

| Frontend / argv | Debug build | Release build |
| --- | --- | --- |
| GLSL, single-token `-g650` (the argv form this workflow uses) | SIGSEGV rc=139: `getopt_long_only` scans past the end of `longopts[]` (ir3_cmdline.c:252-256 lacks its terminating sentinel) and crashes inside libc | identical stack |
| GLSL, `--gpu=650` or split `-g 650` | SIGSEGV rc=139 at ir3_cmdline.c:106 (`load_glsl`): GLSL standalone returns COMPILE_FAILURE with an empty InfoLog for every input tried, leaving `_LinkedShaders[COMPUTE]` NULL | SIGSEGV rc=139 attributed to `main` (the NULL dereference is inlined) |
| SPIR-V, minimal (no SSBO) | assertion at nir_divergence_analysis.c:1477 (reached via ir3_lower_subgroups.c:876) | rc=0 with the full four-line statistics group, but cat6=0 because the shader has no SSBO instructions |
| SPIR-V SSBO v1 (bare 4-byte StorageBuffer variable) | assertion at vtn_variables.c:2116: "Variables in the StorageBuffer storage class must have a struct type with the Block decoration" | SIGSEGV in nir_lower_sysvals_to_varyings |
| SPIR-V SSBO v2 (Block-decorated struct) | assertion at glsl_types.c:1585 (`glsl_type_cache.users > 0`, in `glsl_interface_type`, block_name "block"); warning "Unsupported SPIR-V capability: SpvCapabilityShader (1)" (spirv_to_nir.c:5041) | SIGSEGV in `glsl_interface_type` <- `vtn_handle_type` <- `spirv_to_nir` |
| TGSI, noop compute | assertion at ir3_nir.c:1442 | rc=0 with the full statistics group, but cat6=0 |

The single-token SIGSEGV is independent of the fixture bytes and of the GPU
number: `-g320`, `-g619` and `-g660`, and a no-SSBO shader, all produce the
same `getopt_long_only` + libc stack. No frontend at this pin produced a
cat6>0 statistics group, so the positive acceptance predicate (cat6>0 counts
SSBO instructions per ir3_shader.h:530) is unreachable here. The gate
therefore accepts the negative evidence described below.

## Stock compile and output acceptance

After the single target build, the produced compiler ELF is captured before
use and rechecked afterwards. It must be a little-endian ELF64 executable.
The workflow calls it exactly once with fixed arguments:

```text
<owned-build>/src/gallium/drivers/freedreno/ir3_compiler -g650 <repository>/tb371fc/fixtures/mesa-u32.comp
```

The compile uses a finite environment with no IR3_SHADER_DEBUG or
IR3_SHADER_OVERRIDE_PATH. The workflow disables shader cache at Meson setup;
it does not select a compiler debug option or modify the stock lowering.
The selected input, argv, compiler identity, stdout and stderr are bound in
the report.

Exit 0 alone is insufficient: this stock CLI also has help/no-file paths
which return 0, and the GLSL path prints NIR before target compilation.
Acceptance requires exactly one complete `; CL: NIR compiler` title and one
complete, consecutive group of the four stock `; CL prog 0/0:` statistic lines.
CL is the fixed function's compute/kernel abbreviation; CS is not that string.

The parser records instruction, NOP, non-NOP, MOV/COV, dword, resource,
category, stall and loop values. It requires nonnegative bounded decimal
counts, positive instr/non-nops/dwords, nops <= instr,
non-nops == instr - nops, and a positive cat6 count. It does not require
specific instruction counts, register counts or constlen, and permits unused
resources to have count zero. It does not equate dwords with twice instr:
repeat, inline NOPs, preamble accounting and trailing padding have distinct
rules. Category totals are not used to reconstruct a binary size.

The full stdout contains NIR, resource information and textual disassembly.
It is preserved as text output bytes, not described as exported machine code.
The cat6 predicate is a finite target-code check; it cannot establish all
SSBO bindings, exact arithmetic semantics, or a successful load/store execution.

### Negative-evidence gate

Because the positive path is unreachable at this pin (defect matrix above),
the compile stage is expected to die with SIGSEGV, and the gate classifies
that failure instead of merely recording it:

1. The ordinary compile keeps its original argv form (single-token `-g650`
   plus the fixed 557-byte fixture, identity above unchanged) and its
   original stream limits. Any nonzero exit or capture error is recorded with
   its stage and code.
2. After a failed compile, the workflow reruns the identical argv under
   `gdb -q --batch` (`run` then `bt full`; 120-second limit; each stream
   capped at 256 KiB and preserved as the public outputs `gdb.stdout` and
   `gdb.stderr`).
3. The report gains a `negative_evidence` field. It is established only when
   all of the following hold:
   - the direct compile returncode is -11 (SIGSEGV; shell convention 139);
   - gdb observes "Program received signal SIGSEGV" under the identical argv;
   - the backtrace contains a `getopt_long_only` frame;
   - the backtrace contains libc frames;
   - the backtrace contains the `main` caller frame.

   This is the boundary-1 signature: the pinned `ir3_cmdline.c` `longopts[]`
   array lacks its terminating sentinel, so the single-token `-g650` argument
   makes `getopt_long_only` scan past the array end and crash inside libc.
   The failure is thereby attributed to the upstream pin rather than to the
   fixed fixture, which the fixture-independent reproduction in the defect
   matrix supports.
4. `passed` now requires the final retention to be complete, no stage or
   retention error, and either a completed positive compile or an established
   negative evidence. If the compile ever exits 0, the original positive
   predicate (one complete `; CL: NIR compiler` title, one complete
   consecutive group of four `; CL prog 0/0:` statistic lines, positive
   instr/non-nops/dwords, nops <= instr, non-nops == instr - nops, and
   cat6 > 0) still applies verbatim.

The predicate change is a stronger attribution assertion, not a relaxation:
the old predicate demanded proof that a full compilation happened, which is
impossible at this pin; the new predicate demands proof of exactly where the
failure comes from, with the gdb backtrace and both bounded output streams
preserved as public evidence. The report schema is
`tb371fc-mesa-stock-offline-compiler-v2` for the new field and predicate.

## Limits and failure handling

The only trigger is a first-attempt ordinary push to
`codex/mesa-offline-compiler-20261213-847964cc` in this repository.
There is no workflow_dispatch, pull-request build, retry path, or device job.

The job limit is 45 minutes; dependency installation has a 10-minute step
limit and the build/compile/report step has a 35-minute limit. Inside that
step, the polling deadlines are 180 seconds for configure, 1800 seconds for
Ninja with two parallel jobs, 60 seconds for the one offline compile, and 120
seconds for the one gdb negative-evidence diagnostic run. Termination has two
additional bounded waits of at most five seconds each. The step/job limits
still apply. These are separate limits, not a static claim that future
execution will finish within their sum or the outer job.

The Python controller reads the command stdout/stderr pipes incrementally.
Each configure/build stream is capped at 16 MiB; compiler stdout is capped at
1 MiB and stderr at 256 KiB; each gdb diagnostic stream is capped at 256 KiB.
On overflow or timeout it terminates the owned process group. It preserves
only the received prefix within the declared stream limit and marks capture
incomplete; it never qualifies a truncated stream. This is a streaming cap,
not a post-exit file-size check. Bounded failure tails are separately printed
for diagnosis.

The compiler ELF capture limit is 256 MiB. The final pretty ASCII JSON,
including its actual completion timestamp and trailing LF, is limited to
128 KiB. A report-budget failure emits a small failed report rather than
publishing an oversized result. No ELF, build directory, arbitrary path or
unbounded stream is uploaded. The artifact contains only the report and the
eight named, bounded configure/build/compile/gdb output files.

After parsing, all retained source identities, the compiler ELF, and every
existing public output file are rechecked. A positive result requires the
complete six-file configure/build/compile output inventory; an established
negative-evidence result requires the complete eight-file inventory including
the gdb streams. A source, tool or output retention error prevents success.
Configure/build/compiler failures retain their stage and finite error code; a
retention error remains a separate field.

The successful result is restricted to this stock offline compilation.
Raw binary export, software IR3/SP execution, GPU execution, firmware use,
native driver qualification and shader arithmetic execution verification
remain false.

## Fixed source evidence and next boundary

The following links name the exact upstream commit, not a moving branch:

- [CLI: .comp selection, NULL-device compiler construction and dump_info](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/gallium/drivers/freedreno/ir3/ir3_cmdline.c)
- [Compiler target and link dependencies](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/gallium/drivers/freedreno/meson.build)
- [CL stage name and variant metadata](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_shader.h)
- [Assembly, normal variant initialization and textual statistics](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_shader.c)
- [Physical size, repeat and instruction accounting](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3.c)
- [Root options and dependency checks](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/meson.build)

The stock CLI zero-initializes its variant rather than using the normal
driver allocator. In particular, normal merged-register and resource-default
initialization must not be silently inferred from -g650. The current output
also lacks a complete binary export. A future binary/metadata export and
software-model admission would require an explicitly reviewed source change
and independent execution evidence. This slice makes neither change.
