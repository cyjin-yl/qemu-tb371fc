# A650 ET01 event timestamp reference

ET01 is an explicit, default-off functional policy for the fixed public
A650 SQE image. It does not define physical reset values, queue occupancy or
timing for undocumented registers.

The source analysis and authored throttle test are adapted from QEMU
proposal [#169](https://github.com/cyjin-yl/qemu-tb371fc/pull/169),
commits `910715120583a1a31a4808a0560d6d42d052b270` and
`16c03139da90adc6fd85069b22ca149084fd8dfe`. That proposal distinguishes
instruction observations, a counter hypothesis, and model policy. This
integration additionally makes that policy opt-in and binds its migration
identity. It retains the later native timestamp/cache-flush path already in
the integration base; it does not import the proposal's older board or
workflow.

## Admission and identity

Enable only deliberately:

```text
-global qcom-adreno-a650.event-ts-reference=on
```

The immutable device property defaults to false. Read-only QOM
`event-ts-policy` reports 0 when disabled and `0x45543031` ("ET01") when
enabled. `event-ts-writes` and `event-ts-pending` are observations of the
implemented state, not physical performance counters.

With ET01 disabled, control reads/writes at 0x033/0x03b retain the previous
unsupported-control fault behavior. EVENT_CMD bit 4 and indexed
CP_SQE_STAT access also remain unsupported. Existing timestamp writes and
cache-flush retirement **without bit 4** retain their earlier behavior.
The existing CPU-only backend restriction remains; this policy does not
enable host graphics forwarding.

ET01 accepts an explicit hypothesis for 0x033/0x03b, an explicit zero-word
policy at CP_SQE_STAT index 0x2a, and EVENT_CMD bit 4 retirement. The opt-in
does not make arbitrary firmware a qualified input. The public test is
restricted to the exact file below and reports physical hardware,
full-board, stock Android and macOS qualification as false.

## Fixed public input and source evidence

The qualified-input candidate is linux-firmware `qcom/a650_sqe.fw` at
`4bdcd62d61a8662934d8c7e52b3701ea3a9558e7`:

- bytes: 31,964;
- SHA-256:
  `c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b`;
- version word: `0x016dd112`.

The firmware remains an external input. No firmware is added to this
repository. Instruction PCs below are dword indices after its first dword.

The proposal's instruction analysis identifies this sequence:

| PC | Instruction role | What follows from the sequence |
| --- | --- | --- |
| 0x147 | write control 0x032 | existing cache-flush increment |
| 0x148 | OR event argument with 0x8 | existing cache-flush retirement bit |
| 0x152 | call routine 0x15e | enter the timestamp admission loop |
| 0x161 | read control 0x03b | obtain one input to the comparison |
| 0x164–0x167 | select CP_SQE_STAT index 0x2a, read, shift right 12 | obtain an indexed status value |
| 0x169–0x16a | mask 0xf, add to control value | compare the four-bit field plus the control value |
| 0x16b–0x16c | compare with 4 and loop | wait until that sum is below 4 |
| 0x16e | write control 0x033 | perform one write after admission |
| 0x16f–0x170 | return, OR event argument with 0x10 | carry bit 4 into the caller's event command |
| 0x154–0x156 | EVENT_CMD then four timestamp words | issue the timestamp transaction |

The source-only inspector
`tb371fc/scripts/inspect_a650_sqe_event_ts.py` checks the proposal's
instruction shapes and reports the complete input hash. Its full-image
caller and access counts require an actual invocation on the pinned file;
a source review alone is not a new firmware observation.

The three earlier increment/count pairs and cache-flush bit 3 have Mesa
register descriptions. The adjacent 0x033/0x03b pair and bit 4 are a
hypothesis supported by this particular instruction sequence. Neither that
adjacency nor successful model execution establishes silicon semantics.

## ET01 state and completion policy

1. A write to control 0x033 increments a 32-bit pending count at 0x03b.
   Reset starts it at zero. The count is read-only to SQE instructions.
   Overflow and attempts to overwrite it fault.
2. SQE-only indexed reads of CP_SQE_STAT[0x2a] return a **whole zero word**.
   The fixed image uses bits 15:12 in this loop. The other 28 bits are also
   policy values; they are not established by the sequence. Host indexed
   reads and every other index remain unsupported.
3. A timestamp event with EVENT_CMD bit 4 requires a pending count.
   Before any side effect, the device validates the native event code,
   all four tuple fields, alignment, pending cache-flush count when bit 3
   is present, and the ET01 count when bit 4 is present.
4. The supplied sequence value is written through the existing GPU SMMU
   DMA path. Only after that write succeeds does the device retire one
   ET01 count. A failed translation or memory write retires nothing and
   cannot raise CP_CACHE_FLUSH_TS.
5. The existing pipeline phase transitions accept one completion for that
   event. A successful timestamp write is counted once. It is not inferred
   from ring-pointer advancement.
6. If requested by the tuple, CP_CACHE_FLUSH_TS is raised after the write
   and both requested retirements. Other existing CP fault behavior is
   unchanged.

Returning zero is suitable for this synchronous policy, not a claim that a
physical A650 has an empty queue at every read. The instruction sequence
does not establish what the four-bit field represents, when hardware
retires work, any physical reset value, or behavior under asynchronous
load. Other GPUs' status dumps do not resolve those A650 unknowns.

## Reset and migration

Device reset clears the new observations and the SQE count while retaining
the immutable ET01 setting. This is explicit model reset policy.

The existing main VMState v1 fields are unchanged. ET01 adds an optional
`qcom-adreno-a650/event-ts-reference` subsection carrying the equal-checked
ET01 identity. An enabled destination requires that subsection; an enabled
source cannot load into a disabled destination. Old disabled streams
remain compatible with disabled destinations. A quiescent restore resets
the native SQE's unused execution state and the zero observations.

The existing pre-save prohibition on started SQE or used SP state remains.
This slice does not serialize active microcode, an in-flight timestamp,
pending shader work or an external graphics session.

## Authored verification scope

The standalone C test uses authored instructions against the real SQE
core, with ET01 explicitly enabled. It covers retirement, four pending
events holding a fifth, status-field participation in the authored loop,
underflow, read-only count rejection and the disabled-policy control
fault. The existing stopped-control C tests remain unchanged.

The integration's public-file tests use the driver's original ring
and the Rust encoder's original words. The enabled cases require a real
fence-page DMA write and IRQ, not a return-code substitute. An unmapped
fence-page case requires unchanged memory, no retirement and no fence IRQ.
IRQ evidence is the intercepted A650 sysbus output. GIC delivery and EL1
handling remain outside these cases. The prior default-off two-case
boundary gate remains a separate contract.

The finite profile test covers default-off admission, immutable realization,
an observable reset witness, quiescent same-identity migration, and both
mismatch directions. The off-to-on rejection requires this A650 profile's
native diagnostic and loading section. On-to-off requires the native
subsection and equal-identity direction `0 != 45543031`. A generic nonzero
exit is insufficient. The driver public-file case separately attempts
migration after actual SQE execution and requires the existing active-state
refusal; the cold fixtures do not stand in for that check.

The authored inventory is driver **13**, Rust **13**, unmapped **10**, plus
**5** profile checks. Four ordinary Python methods exercise the strict
judges using authored result objects, including false/zero type substitutions,
wrong policy or scope, successful flags with contradictory DMA/retirement/IRQ
observations, reordered checks, and the exact migration refusal evidence.
These unit objects are not captured execution results.

The new companion `ci_adreno_event_ts_reference.py` reuses the existing
complete driver/Rust provenance regeneration, fixed public download and
model-only launcher. It checks all case names, details and typed observations,
the actual process exits, the same executable hash before/after, and retained
firmware, producer, helper and guard identities. The profile test's executable
argument is the generated model-only launcher, so its local `qemu_sha256`
names that launcher; the companion separately records and checks the real
ELF's `qemu_sha256` and `qemu_bytes`, plus `launcher_sha256`. Overall pass
is committed only after private temporary-directory cleanup succeeds.
Public summary fields name
the ET01 policy and keep physical hardware, full-board, stock Android and
macOS qualification flags false. Its authenticated 64-byte source window
is labelled a source window, not the stopped-PC result of the default gate.

The workflow adds only the standalone C test, normal/optimized ordinary
judge tests and the new explicit ET01 runner. The unchanged default-off
driver **10** / Rust **12** boundary, native timestamp/cache-flush checks
without bit 4, BWMON **32**, QCE **38**, **112** component cases and original
Linux/UFS steps remain separate gates. Authored expectations are not
execution receipts. Each combined source tree and newly built executable
needs its own normal CI result.

## Limits

ET01 provides a usable, explicitly labelled model policy for one public
firmware path. It neither completes the GPU nor qualifies stock firmware,
original secure startup, arbitrary PM4, Android graphics, macOS or
physical display behavior. A later asynchronous implementation or new
firmware input needs its own source evidence, policy identity and tests.
