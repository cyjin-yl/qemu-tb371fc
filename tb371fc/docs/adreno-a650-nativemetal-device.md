# NativeMetal compute through the A650 device

The A650 device accepts the five 64-bit `SP_CS_BINDLESS_BASE` register pairs,
DWORD indices `0xa9e8..0xa9f1`. Both its MMIO and SQE register interfaces use the
existing configuration-register storage. The SP resolver reads that same
storage through `adreno_sp_read_reg`; descriptor and output accesses use its
existing GPU-VA callbacks and the board's SID0 SMMU address space. No new host
graphics path, ready flag, completion shortcut, or descriptor encoder is added.

A6xx programs the same bases a second time in `HLSQ_CS_BINDLESS_BASE`, DWORD
indices `0xb9c0..0xb9c9`. The device stores both arrays and the resolver
requires them to agree; see [SP](adreno-a650-nativemetal-sp.md#stib-and-descriptor-access).

A driver also writes the following state for every compute job. Bits outside
the `a6xx.xml` fields are refused as an unknown write.

| Register | Behaviour |
| --- | --- |
| `SP_CS_PVT_MEM_*` `0xa9b6..0xa9b9`, `0xa9bd` | stored; private-memory instructions are unsupported and fault |
| `SP_CS_TSIZE` `0xa9ba`, `SP_CS_USIZE` `0xaa00` | stored; no accepted compute instruction consumes them |
| `SP_CS_BOOLEAN_CF_MASK` `0xa9b2` | only 0: the feature is not implemented |
| `SP_MODE_CNTL` `0xab00` | stores demotion, ISAM mode and shared-constants enable bits; bit 0 selects how the IR3 core reads half constants, and its reset value 0 selects packed constants |
| `HLSQ_SHARED_CONSTS` `0xbb11` | stores enable bit 0; when set, DWORDs 2016..2047 (`c504..c511`) map to the CS shared constant pool |
| `SP_UPDATE_CNTL` `0xbb08` | write-only. `CS_STATE` drops the program loaded by `CP_LOAD_STATE6`. The model holds no other queued load: descriptors are read on every access, and constant storage remains until overwritten. A write while an inline load still expects data is refused |

A dispatch always fetches its program from `SP_CS_BASE`. The copy that
`CP_LOAD_STATE6` loaded is compared, never executed: a dispatch faults if that
load came from another address or if bytes within the loaded prefix changed in
memory. A shorter preload (for example the 127-unit cache preload Mesa emits
for a larger `SP_CS_INSTR_SIZE`) is compared only over its loaded prefix; the
remaining instructions come from guest memory through the checked fetch, never
from a fabricated cache. A missing load is accepted. The model therefore
checks that a driver's load agrees with `SP_CS_BASE`; it does not show that the
load is needed or what silicon runs without it.

`CP_LOAD_STATE6_FRAG` with `SS6_BINDLESS` is Mesa's descriptor-cache prefetch in
pipeline bind state. The model has no descriptor cache: descriptors are read
from guest memory on every use, so the prefetch changes no value or result.
The request is accepted when `DST_OFF` is zero, `NUM_UNIT` is nonzero, the
state block is not reserved 6/7, the high qword is zero and the bindless base
set index is in 0..4; other requests fault at `HLSQ_LOAD_STATE_FRAG_CMD`.

With `HLSQ_SHARED_CONSTS` enabled, `CP_LOAD_STATE6_FRAG` `SS6_DIRECT`
`SB6_UAV` `ST6_UBO`/`ST6_UAV` fills the CS shared constant pool. `DST_OFF` and
`NUM_UNIT` count DWORDs, only the 32 DWORDs mapped to `c504..c511` are
accepted, and only loaded DWORDs become valid constants. Ordinary CS uploads
that overlap this window are refused. Ordinary constants remain bounded by
the declared `CONSTLEN`. The shared window is authorized separately, even
when `CONSTLEN` is zero. A shader reading an unloaded shared constant,
an ordinary constant beyond `CONSTLEN`, or `c504..c511` without the shared
mapping faults. `SP_MODE_CNTL` bit 0 controls half-constant demotion for the
IR3 core. Its reset value 0 and an explicit zero write select packed constants.

The register array is defined in pinned Mesa
[`a6xx.xml`](https://gitlab.freedesktop.org/mesa/mesa/-/blob/85fda3b36405bcaea8bffc64aa4f2651dc90770d/src/freedreno/registers/adreno/a6xx.xml).
The [fixed fixture documentation](../tests/fixtures/nativemetal-a650-compute/README.md)
records the compiler provenance, instruction digest, register reflection and
independent descriptor encoding. The device test consumes that existing
128-byte IR3 file unchanged:

`dafa26fa0ef52004950b17c41312c60cfdb77bb15a34de4817d330fa29f05707`

## Device consumer

`tests/test_adreno_a650_nativemetal.py` uses the existing TCG mailbox/QTest
transport through `scripts/model_only.py`, with `sp-backend=cpu` explicitly set.
An authored AFUC stream writes the compute configuration and all five register
pairs, performs an indirect shader load, and submits an ordered
EVENT/START/HLSQ_DISPATCH/PC_DISPATCH/HLSQ_EVENT/PC_EVENT/END sequence. This
executes the production SQE, A650 register callbacks, SP and IR3 implementation.
It does not call the standalone SP fixture callbacks.

Shader, descriptor and output use distinct GPU VAs above 4 GiB and ordinary
guest RAM backing below 4 GiB. The test installs real AArch64 page tables and
selects the existing SID0/CB2 translation path with a TCG SMC. A descriptor
with no valid mapping and an output page with a read-only PTE separately test
the production read and write permission paths. A shader's successful output
alone would not establish either fault path. CB2's FAR, FSR and FSYNR0 must
identify the descriptor translation read or the first output permission write,
respectively; an unrelated DMA failure cannot satisfy either negative case.

| Case | Required result |
| --- | --- |
| Register contract | Ten SP and ten HLSQ DWORD values and the compute state above round-trip; a bit outside each field (including `SP_MODE_CNTL` bits 4..31 and `HLSQ_SHARED_CONSTS` bit 1) is refused; immediate neighbours `0xa9e7` and `0xa9f2` increment unknown read/write counters and cannot change accepted slots; model reset clears the array |
| R32_UINT XYZ1 | Two 64-thread workgroups write all 128 words as `3*i+7`; every other byte in the output page remains poisoned |
| R16_UINT XYZ1 | Same unmodified U32 shader and byte output through the independently encoded R16 buffer view |
| Descriptor unmapped | SMMU read fault, no output bytes, no completed compute |
| Output read-only | SMMU write fault, no output bytes, no completed compute |
| SQE neighbour before/after | Unsupported SQE register write faults before dispatch; no shader or output completion |

Successful compute additionally requires the full front-end sequence to reach
its final WAITIN PC with the engine idle, no unknown accesses, no CP fault and
no RBBM interrupt or IRQ. Fault cases require the existing error interrupt and
busy/fault state; an error IRQ is not treated as a successful completion.

Only **slot 0** is selected by the fixed shader. Slots 1..4 have register
admission, independent readback and reset coverage; this test makes no shader
execution claim for those slots. The descriptor read does not contribute to
the IR3 global-load byte counter, so the missing-descriptor negative is the
consumer's read-path check.

The new registers inherit the existing `regs[]` reset and VMState handling.
There is no new migration field or format change. Pre-start register values
are already inside the serialized array. Migration after SQE/SP use remains
rejected by the existing `started || sp_state_used` gate, because those native
execution states are not serialized. The consumer does not test migration,
and its model-reset check supplies no physical reset-value evidence.

## Invocation and evidence limits

After building with `tb371fc/scripts/build.sh`, the board job can reuse that
same ELF without compiling QEMU a second time:

```sh
python3 -B tb371fc/tests/test_adreno_a650_nativemetal.py \
  --qemu "$RUNNER_TEMP/qemu-build/qemu-system-aarch64" \
  --qemu-sha256 "$TB371FC_INTEGRATION_SHA" \
  --out "$RUNNER_TEMP/tb371fc-results/a650-nativemetal-device"
```

`TB371FC_INTEGRATION_SHA` must be computed from that actual ELF by the caller.
The consumer rejects wrapper scripts as `--qemu`, records the ELF digest before
and after the cases, and records the model-only wrapper's identity separately.
Each case leaves its actual checks and output in the external result directory.
Source files, helper identities, device backend, authored program digest and
fixed shader digest are included. The script never treats a standalone SP
result as execution of the QEMU ELF.

This is a bounded device-level regression specification, not an execution
receipt. A source change or successful standalone test does not establish that
the device consumer ran. Actual CI results must remain outside the source repo.
The original PM4 handlers are covered by the
[IB01 test](a650-sqe-ib-submit.md), not by this consumer.
Authored AFUC is not original SQE/GMU/ZAP startup or a PM4 `CP_EXEC_CS` handler;
the consumer does not establish firmware boot, NativeAdreno/Metal submission,
fences, display, physical GPU behavior or full macOS graphics support. Existing
unknown OEM SQE controls and public-firmware stop conditions are unchanged.
