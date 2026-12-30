# NativeMetal A650 compute in the software SP/IR3 core

This slice connects an unchanged NativeMetal compiler output to the production
SP/IR3 interpreter. Its scope is compute-core execution and the descriptor/DMA
callback contract. PM4 submission, SQE/GMU startup, device interrupts and physical
hardware remain separate integration requirements.

## Fixed input and independent oracle

The [fixture sources](../tests/fixtures/nativemetal-a650-compute/README.md) fix
NativeMetal commit `29d42d6bc9e5dc6467b9df9e60cfd3058c7c81fb` and Mesa commit
`85fda3b36405bcaea8bffc64aa4f2651dc90770d`. They include the original authored AIR
and its 128-byte A650 IR3 output, not an Apple shader, firmware dump or execution
receipt. The runner verifies both input hashes before compilation or execution.

The AIR computes `out[gid.x] = 3 * gid.x + 7`. The test programs A650 Gen3 SP/HLSQ
state, runs two workgroups of 64 invocations, and then compares all 128 output
words with that source-level formula. The memory callbacks neither decode IR3
nor calculate shader output. The nonzero second workgroup distinguishes a
single shared-register issue from mistakenly shifting the same WGID once per
fiber. Both output guards and the unwritten part of a failed dispatch are
checked.

The shader's first instruction writes `r48.x`; its output instruction is
`stib.b.untyped.1d.u32.1.imm.base0`. The binary is never patched to avoid either
operation. Existing standalone IR3, register-limit and SP tests run alongside
the compiler-produced input.

The SP applies the full/half vec4 register footprints from `SP_CS_CTRL0` before
seeding system inputs. In merged mode, half-register capacity derives from the
full footprint. Unsupported capacities and LOCALID/linear-ID mappings beyond
that footprint fail before shader fetch. This fixture uses its real one-vec4
full footprint, with four full and eight merged half registers per invocation.

## Supported shared/scalar execution

Supported scalar writes include integer cat1 moves and same-width integer cat2
operations with a destination in the `r48`–`r55` shared bank. Cat2 inputs must
be shared registers, constants or immediates. The default path requires a
single THREAD64 wave with 1–64 invocations. All bound fibers must participate
and scalar-thread mode must be off.

An individual fiber yields `WAIT_SCALAR` without advancing its PC or changing
the bank. The SP waits for every bound active fiber to reach the same instruction
and PC. It validates the execution budget, evaluates the operation against a
temporary bank, and commits once. Only then does it advance waiting fibers. A
failure during a repeated operation cannot publish a partially updated bank.

The G6 group-scalar option also supports integer moves and arithmetic across
larger groups or THREAD128. Fibers that reached END stay retired. All other
fibers must agree on the PC and instruction. A direct register move requires
identical inputs from every remaining fiber. The issue consumes one logical
instruction per waiting fiber. Barriers still require the entire bound group.

Relative inputs, mismatched rendezvous, mixed END/barrier states and
unsupported wave configurations fail explicitly.
Existing multiwave programs that only read shared system inputs retain their
previous execution path. `instructions` counts logical lane executions;
`scalar_instructions` counts committed shared issues. Neither is a cycle model.

## STIB and descriptor access

The IR3 decoder distinguishes the A6xx IBO encoding from the older LDG/STG
encoding. Supported stores are bindless, immediate-descriptor, untyped 1D U32
STIB with 1–4 components and base slots 0–4. Image/typed, indirect-index,
immediate-offset and other unsupported forms stop without writing data.

The SP resolver reads `SP_CS_BINDLESS_BASE` and fetches a real 64-byte descriptor
through the owner's checked GPU-VA read callback. It accepts the documented
linear BUFFER subset with XYZW or XYZ1 swizzle, `STRUCTSIZETEXELS=1`, and R16_UINT
or R32_UINT views. The pinned FDL constructor changes missing alpha to ONE, so
an identity API view of these formats produces XYZ1. Both formats and both
supported descriptor forms have independent output checks. The resolver
validates the entire descriptor and the store range before calling the owner's
GPU-VA write callback.

Before the descriptor read, the slot's `HLSQ_CS_BINDLESS_BASE` copy must equal
the SP value in both words. Drivers always write both. What the hardware does
when they differ is not known, so a mismatch stops as unsupported and reports
the HLSQ register.

The U32 instruction coordinate has a four-byte stride in both descriptor
formats. Descriptor element size determines `NUM_ELEMENTS` and
`STARTOFFSETTEXELS` in bytes; it does not change the instruction's U32 store
width. Sources include the pinned Mesa XML, actual `fdl6_buffer_view_init()`
descriptor constructor, and `emit_intrinsic_store_ssbo()`. Refer to the fixture
README for field locations and independent test encodings.

Unknown descriptors, unsupported metadata, arithmetic overflow and buffer
range violations fail explicitly. This slice does not infer physical hardware's
out-of-range discard or return-value behavior. Descriptor reads and output
writes have separate fault addresses and access directions.

Successful writes must report their complete byte count. Failed writes retain
the exact committed prefix, including a failure inside a DWORD; neither the
interpreter nor the SP rolls those bytes back. END or wait statuses returned by
a descriptor resolver are invalid and cannot turn into shader completion.
Dispatch completion requires every invocation to reach the shader's END.

## Shared constants

`HLSQ_SHARED_CONSTS.ENABLE` maps DWORDs 2016..2047 (`c504..c511`) to the CS
shared constant pool independently of the per-stage `CONSTLEN` range. Ordinary
constants remain bounded by `CONSTLEN`; only the 32-DWORD shared window is
authorized in addition. The device's `CP_LOAD_STATE6_FRAG` `SS6_DIRECT`
`SB6_UAV` `ST6_UBO`/`ST6_UAV` handler fills only that window, counting
`DST_OFF` and `NUM_UNIT` in DWORDs. The SP configuration exposes the mapping
through `AdrenoSPOps.shared_consts_enabled`. Both the preamble and the main
shader fault on unwritten shared constants and on ordinary constants outside
`CONSTLEN`, even if an earlier job loaded them. `SP_MODE_CNTL` bit 0 selects
packed or demoted half-constant loads for the IR3 core. The reset value 0 and
an explicit zero write select packed constants.

## Running the focused contract

Run in an authorized cloud environment, with an absent or empty output directory
outside the repository:

```sh
python3 tb371fc/tests/run_adreno_sp_nativemetal.py \
  --out /absolute/cloud/output/a650-nativemetal-sp \
  --cc cc --sanitizers address,undefined
```

The [dedicated workflow](../../.github/workflows/a650-nativemetal-sp.yml) runs the
same command on a GitHub-hosted runner. The runner records source/input hashes,
compiler identity, build and execution exit codes, sanitizer settings and actual
case names. Outputs and runtime results stay outside the code repository. If
the execution environment cannot run LeakSanitizer, `--no-leak-check` explicitly
disables and records it; there is no silent retry or sanitizer fallback.

The compiler-produced fixture covers R32 and R16 views, descriptor-read failure,
unchecked descriptor reads, invalid descriptor formats and zero `NUM_ELEMENTS`
ranges, read-only and missing output mappings, whole-element interruption and an
interrupted DWORD write. Its byte-addressed callbacks are a memory/permission
fixture, not an SMMU page-table walker. These cases establish no PM4, OEM firmware,
fence/IRQ, Metal-device, WindowServer or physical-GPU result. A650 runtime support
still requires the driver-generated Gen3 state and the complete submission,
translation, completion and readback chain to be independently validated.
