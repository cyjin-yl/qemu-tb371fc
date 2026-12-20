# QN01 bounded QCE/BAM hash reference

## Scope and status

QN01 is an explicit, default-off software reference policy that admits normal
TCG machine creation. It implements the bounded, nonempty first+last SHA256 and
HMAC-SHA256 request shape used by fixed Linux v6.12.114. It does not claim a
physical QCE identity, measured DMA routing, a completed native driver probe,
native Linux requests, or closure of the interconnect dependency graph.

This source checkpoint has not been compiled or executed. The accompanying
QTest source authors 40 ordered checks and owns 54 QEMU children when all checks
run. These are an inventory, not observed passes. A successful normal-TCG
machine creation with -S means admission only, not CPU execution.

QS01 and QH01 remain QTest-only. The old cold-control device, its versioned
profile, and its migration fields are unchanged. QN01 is mutually exclusive
with QS01, QH01, and the enabled cold-control reference.

## Explicit machine inputs

The new machine boolean is:

- qce-native-hash-reference=on

It requires the existing scalar:

- qce-sha256-reference-sid=<explicit SID from the fixed DT set>

The scalar defaults to 0xffffffff, which is unknown and rejected for any active
profile. It is not automatically selected. The child property is
native-hash-reference. The new migration profile word is QN01 (0x514e3031).

Both descriptor-fetch DMA and input/result DMA use the one explicitly selected
SMMUv2 AddressSpace. That shared routing is QN01 software policy. Fixed DT
declares the same six SID/mask pairs for the BAM and crypto devices but does not
prove which physical request uses which SID. No per-pipe physical mapping or
identity-map fallback is supplied by this profile.

Every DMA operation requires the existing strict translation-enabled admission
and a successful real AddressSpace memory transaction. That admission query is
not itself a page-walk or permission success. Payload and descriptor reads still
fail if their actual translation or memory access fails.

## Fixed primary-source contract

All Linux links below are pinned to v6.12.114 commit
85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e.

- [QCE probe, version, queue, and completion](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/core.c):
  7033 bytes, SHA256 52c8e2822fc43945894009ff68ae65455cf8f9933d9bfe673bc8c929c056b7b2.
- [QCE DMA submission](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/dma.c):
  2931 bytes, SHA256 b9914983296103f131d20c9c351f6d41cb6241c4176ece524d0e7330373d3467.
- [SHA/HMAC request and key preparation](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/sha.c):
  13995 bytes, SHA256 79eb37d0a9ceccbf3a2a8a91158409a82975a6b6ce72dad1e6bc5460c9ebd7ae.
- [QCE register programming](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/common.c):
  15832 bytes, SHA256 040772aadaf603c15e19160b492b8e4e53fc6b57ad77e27cd6bac3ea52439c8b.
- [QCE register definitions](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/regs-v5.h):
  9224 bytes, SHA256 185069a4766961d8c570ff8f50f2696fd7ce290f61979175581573c76334a94e.
- [BAM v1.7 DMA driver](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/dma/qcom/bam_dma.c):
  40549 bytes, SHA256 4ab418b67ad74686d664879f4c008c9825f0997b698651f3877b172077771e53.
- [SM8250 nodes](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/arch/arm64/boot/dts/qcom/sm8250.dtsi):
  177179 bytes, SHA256 e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af.
- [AF_ALG one-shot selection](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/crypto/algif_hash.c):
  a single completely extracted, non-MSG_MORE send selects crypto_ahash_digest;
  it waits for the real async completion. This is a possible later native
  consumer path, not an executed test in this patch.

The native driver's probe gets optional clocks, obtains and votes the memory
ICC path, requests DMA channels, reads the QCE version, and registers algorithms.
BAM's controlled-remotely DT path can bind without submitting any descriptor.
Neither bind nor a version read proves an actual hash request.

The fixed ahash table registers exactly sha256-qce and hmac-sha256-qce. HMAC
keys longer than 64 bytes are first hashed using sha256-qce; shorter keys are
copied into an initially zeroed 64-byte buffer. QN01 therefore permits SHA and
HMAC requests on the same device, selected by each request's AUTH_SEG_CFG.

## Implemented request shape

The existing engine is shared, not duplicated:

- QCE base 0x01dfa000; BAM base 0x01dc4000.
- Pipe 4 is input and pipe 5 is output; both use EE0 and BAM SPI272 / GIC INTID304.
- Pipe reset 1 then 0, descriptor address, FIFO size, IRQ enable, EE mask, and
  control use the fixed v1.7 offsets. Control is 0x22 for input and 0x2a for output.
- Eight-byte little-endian descriptors contain address32, length16, and flags16.
  Each length is nonzero and at most 32760. A request has at most 64 descriptors
  on each side. Its final descriptor requires EOT; intermediate flags are zero.
- One published unconsumed tail per pipe is accepted. Doorbells only publish
  tails and do not hash or complete DMA.
- The request is 1..65536 input bytes and exactly 128 output bytes. Both complete
  descriptor lists are read before any input or result buffer is touched.
- STATUS=0 and BE CONFIG start a programming phase. CONFIG values remain the
  source-derived 0x000e004b and 0x000e024b; GO is exactly 5.
- AUTH_SEG_CFG selects 0x00030201 for SHA256 or 0x00030241 for HMAC-SHA256.
  Both require the standard SHA256 IV, all four initial byte-count words zero,
  auth start zero, matching auth/segment length, and encryption disabled.
- HMAC requires all 16 big-endian AUTH_KEY words in the current programming
  phase. The model uses the complete normalized/padded 64-byte buffer; it does
  not guess the original key length or normalize it again.
- QN01 SHA ignores the key contents. Starting another phase invalidates the
  key-written mask, so a later HMAC cannot rely on a stale mask.
- Only after all output writes succeed are FIFO heads advanced, DONE asserted,
  the completion counter incremented, and descriptor-requested EOT/INT status
  presented through the existing pipe/EE masks and real IRQ output.
- W1C, mask changes, and retained peer status preserve the existing IRQ rules.

The virtual version word 0x05030001, synchronous completion with no modeled
latency, unused result zeros, and message-only final HMAC byte count remain
explicit reference policies, not silicon measurements.

## Rejection and lifecycle boundaries

Unsupported widths, alignment, unknown registers/values, zero-length requests,
continuation/nonstandard IV or byte counts, invalid descriptors, disabled or
bypassed translation, and actual DMA failures do not fabricate completion.
Execution faults retain the existing sticky fault/STATUS behavior and do not
advance either head, set DONE, or raise a BAM completion interrupt. Bytes written
before a later output failure are not rolled back. Unsupported normal guest
operations may cause a bus error or remain uncompleted; this is not a general
native error-recovery implementation.

The fixed driver's empty-digest branches do not submit BAM work. QN01 does not
infer correct empty-HMAC software behavior from the absence of a hardware request.
Streaming updates/finalization, save/restore of intermediate hash contexts,
other algorithms, extra BAM channels, pause/resume, and hardware timing are
outside this slice.

Reset clears the existing engine, both pipes, completion count, key and mask.
It does not perform DMA. The unchanged v1 parent fields compare ABI, profile,
shared SID, and virtual version before accepting mutable state.

QN01 always emits the existing hmac-key subsection shape under profile QN01,
even for a SHA-only state or an empty key mask. QS01/off still emit no subsection;
QH01's field order, values, and needed predicate are unchanged for QH01 machines.
Pre-load clears key state and presence. Subsection identity, duplicate presence,
mask range, missing/extra presence, and the final engine invariants must all pass
before IRQ restoration. Loading state never consumes a descriptor or replays GO.

## Authored component test

The new entry point is
`tb371fc/tests/test_qce_bam_native_hash_reference.py`. It accepts the existing
`--qemu` guarded-launcher path and a fresh `--out` directory. It rejects Python
`-O`, because the unchanged shared QMP/QTest transport uses assertions. No
workflow or artifact pin is added by this candidate.

```sh
python3 tb371fc/tests/test_qce_bam_native_hash_reference.py \
  --qemu "$GUARDED_QEMU_LAUNCHER" --out "$QN01_OUTPUT"
```

The command is for the authorized cloud component workflow. It is not an
instruction to execute on a tablet, workstation, or an unguarded host. The test
records launcher bytes/SHA separately; that identity is not automatically the
identity of the underlying QEMU ELF.

| Authored group | Checks | Owned children | Required behavior |
| --- | ---: | ---: | --- |
| Off / paused TCG / legacy profiles | 4 | 4 | Off has no aperture or DMA; paused TCG does not continue or touch guest memory; QS01 and QH01 retain their separate algorithm rejection and working request paths. |
| Admission rejection | 8 | 8 | Missing/out-of-set SID, SID while off, conflicting profiles, and legacy QS01/QH01 normal-TCG admission are rejected. |
| Data and lifecycle | 14 | 14 | Same-device SHA-HMAC-SHA, real-DMA long-key normalization, 65536-byte scatter, current-phase key mask, atomic programming rejection, immutable properties, SMMU bypass rejection, descriptor/payload faults, late output fault, real GIC304 W1C/masks, and reset. |
| State restoration | 4 | 8 | Prepared SHA, partial HMAC key, completed HMAC, and fault restore exact state and RAM without replay. |
| Profile / SID migration rejection | 7 | 14 | Both directions with off/QS01/QH01 and a different shared SID fail in this exact device section with the expected destination/source value direction. |
| Key-subsection rejection | 3 | 6 | Missing, duplicate, and invalid-mask key subsections fail the exact QN01 diagnostic. |
| Total | 40 | 54 | Every owned process must be waited/reaped with the declared code; expected inventory is 36 exits 0 and 18 exits 1. |

The test imports the unchanged QS01/QH01 register helpers and owned transport.
It checks their source hashes before/after, rather than copying the DMA engine.
The same-device long-key case obtains its normalized key from the actual SHA
result DMA bytes, then programs the complete 64-byte buffer for HMAC. Independent
Python hashlib/HMAC results and the fixed RFC 4231 case 2 and case 6 digest
literals check the result. Every success compares the entire 128-byte result,
both FIFO heads, actual status, completion count, and real GIC distributor
pending state. GIC304 pending is not a claim of CPU/EL1 interrupt delivery.

The key-subsection fixtures start from newly captured paused QEMU migration
streams. They require a unique full 176-byte parent payload, the complete
113-byte key subsection, and this device's FULL-section/header/footer framing.
Only the identified key subsection is changed; the original stream remains
byte-identical. No unrecognized stream, unrelated device, or generic nonzero
exit can satisfy a migration rejection.

The JSON report is `qce-bam-native-hash.json`, with schema
`tb371fc-qce-bam-native-hash-reference-v1`, policy `QN01`, ordered `checks`,
`migrations`, and actual `cleanup` records. `all_passed` is set only after the
complete inventory, cleanup, launcher, and source-identity checks. The fields
`physical_hardware_tested`, `normal_guest_tested`, `qcrypto_probe_claimed`,
`icc_dependency_closed`, and `cpu_execution_tested` remain false. The separate
`normal_tcg_paused_admission_tested` records only the explicit paused machine
admission check. Failure retains the completed subset and a typed error; it
does not convert the incomplete inventory into success.

## Later native qualification

A future isolated native consumer must separately prove the actual signed
qcrypto module, exact sha256-qce / hmac-sha256-qce selection, original full-DT
dependencies, real descriptor and payload DMA, BAM completion interrupt/callback,
result bytes, and unchanged input artifacts. A normal TCG -S admission check,
a QTest success, an algorithm registration, and a qualified module bundle are
different observations.

No force_sync, init-floor clearing, disabled dependency, fake probe result, host
hardware forwarding, or relaxed CPUFreq/L3 gate is part of QN01.

## QN01 DMA observation contract

This additive source slice does not change the request, register, DMA, IRQ,
reset, or migration rules above. It adds two dynamically enabled trace events
only for `qce-native-hash-reference=on`. QS01, QH01, and off remain silent for
these event names. The original 40-check component inventory is unchanged.
The new observation tests require their own normal cloud execution; source
review and a previously qualified parent binary are not that execution.

| Event | Emission point | Finite fields |
| --- | --- | --- |
| `qcom_sm8250_qce_native_dma` | Only after an existing translated descriptor read, input read, or result write returns `MEMTX_OK`. | Explicit SID, `completed_before`, phase, one-based ordinal within that phase, byte count, `memtx_ok=1`. |
| `qcom_sm8250_qce_native_terminal`, `completed=0` | After the existing execution-fault/status update, with no head advance or completion IRQ. | SID, unchanged before/after completion counts, failing phase, existing fault class. |
| `qcom_sm8250_qce_native_terminal`, `completed=1` | After all 128 result bytes succeed, both heads and DONE/completion causes are updated, and the existing IRQ output is updated. | SID, before/after completion counts, phase `commit`, fault zero. |

DMA phases are `descriptor_input`, `descriptor_output`, `input`, and
`output`. A successful descriptor read is logged before validating its contents;
it proves the memory access, not acceptance of that descriptor. A later invalid
descriptor produces fault class 2. The execution-failure phase can additionally
be `hash` for the existing hash-backend fault class 3. Failed memory accesses
produce no DMA-success event; they retain the existing fault class 1.

No event contains a key, payload, result digest, descriptor contents, or guest
address. These events do not add a new hardware policy or migration field.
A rejected register/configuration write, including GO admission rejection,
continues to use the existing guest-error diagnostic and emits neither of these
events. A repeated GO after a sticky fault or completed request therefore does
not manufacture another terminal event. Absence of these events alone is not a
proof that no configuration was attempted.

The association field is the existing count of successfully completed requests,
not a unique transaction identifier. Reset clears it; restore can move it to the
saved value; failed attempts do not advance it. Different launches, resets, or
failed attempts can reuse the same SID/count pair. Consumers must retain stream
order and launch/reset/restore context, and must not join attempts by that pair
alone. No begin event or persistent transaction state is introduced.

Both descriptor loops stop before a 65th read. At most 64 input-descriptor reads,
64 output-descriptor reads, 64 input reads, and 64 output writes can succeed for
one GO, followed by one terminal event: at most 257 events. A one-descriptor
input and one-descriptor result succeeds with four DMA events and one terminal
event. Every accepted execution path emits at most one terminal. Unsupported
GO programming emits zero events under this contract.

A later output failure preserves earlier successful output events and the
bytes already written, while the terminal record remains `completed=0`.
Reports must retain that ordered partial history, not discard it as an
unsuccessful transaction. This includes only complete successful AddressSpace
calls: if a single call returns an error after internally transferring some
bytes, this interface cannot quantify that intra-call partial transfer.

The fixed build defaults to the `log` trace backend
(`meson_options.txt`), and `tb371fc/scripts/build.sh` does not override it.
The existing owned QTest transport already opens a stderr sink with
`-d unimp,guest_errors,invalid_mem`; `util/log.c` adds `LOG_TRACE` when
`CONFIG_TRACE_LOG` is built. The observation test enables these two exact names
with QMP `trace-event-set-state` and confirms `trace-event-get-state` returns
`enabled`. QMP toggles events; it does not create a sink. Missing events, a
different/unavailable backend, malformed event lines, or an absent log fail the
test rather than silently skipping it.

An event from an actual normal guest can later be bound to that launch's complete
trace and serial evidence. This source change itself provides no native Linux
probe, AF_ALG execution, CPU interrupt-handler, full-board, or ICC-sync
qualification. QTest RAM and real GIC distributor observations remain component
evidence, not normal CPU/EL1 execution.

### Observation test inventory and report

The separate entry point is
`tb371fc/tests/test_qce_bam_native_observation.py --qemu <guarded-launcher> --out <fresh-directory>`.
It refuses `-O` and imports the unchanged QN01/QS01/QH01 setup/transport helpers.
It does not replace or alter their existing inventories. All eight cases below
are authored source until their own cloud job actually executes them.

| Ordered check | Actual operation required before event acceptance |
| --- | --- |
| `same-device-order-and-reset-counter-reuse` | SHA, HMAC, SHA, reset, then SHA; compare four full results and real GIC304 pending. Require 20 ordered events, counters 0/1/2/0 before the four requests, and no extra event from rejected repeated GO. |
| `maximum-257-events-single-terminal` | 64 input descriptors and 64 output descriptors with actual scatter DMA; exactly 256 DMA events followed by one successful terminal. |
| `descriptor-input-fault-no-success` | Unmap the descriptor page through the authored SMMUv2 table; require one failed terminal, no successful DMA, unchanged output/heads, and no completion IRQ. Repeated faulted GO adds nothing. |
| `descriptor-read-success-before-validation-fault` | Read a mapped descriptor whose zero length is invalid; require its successful eight-byte read before a descriptor-class failed terminal and no payload DMA. |
| `input-payload-fault-no-completion` | Valid mapped descriptors followed by an unmapped input; require two descriptor-success events and an input-phase failed terminal, without output or completion. |
| `late-output-fault-retains-successful-prefix` | Two result descriptors; the second is unmapped. Independently compare the first 64 RAM bytes against the result and the remaining sentinel, retaining the first output event before the failed terminal. No replay or extra terminal on repeated GO. |
| `qs01-events-silent` | Complete a real QS01 request and check its full result/GIC304 while these QN01 event names remain silent. |
| `qh01-events-silent` | Complete a real QH01 request and check its full result/GIC304 while these QN01 event names remain silent. |

Every child is created and cleaned up by the existing owned transport. The
result gate requires eight actual waited/reaped exits 0, no forced termination,
and the unchanged EOF/drain checks. Each child's retained stderr identity must
match the cleanup identity before `complete_after_actual_wait` becomes true.
Event collection happens even when the operation check fails, and before any
expected-sequence comparison, so a failing case keeps its successful partial
output events. Each event has its physical LF line, complete line byte count and
SHA256, and parsed finite fields; the original full stderr remains beside it.
The per-child read is bounded to 4 MiB of stderr, 257 selected events, and 512
bytes per selected line. A limit violation rejects the case without claiming a
complete scan.

The report is `qce-bam-native-observation.json`, schema
`tb371fc-qce-bam-native-observation-v1`, with policy `QN01`, eight ordered
`checks`, `cleanup`, and before/after helper and guarded-launcher identities.
A fully passing authored inventory has 289 selected events: nine terminals,
five successful and four failed. The source asserts this complete inventory,
including the zero-event legacy cases. `all_passed` is assigned only after
ordered event/data checks, cleanup, retained stderr binding and source/launcher
immutability checks. Partial event histories stay in the report on failure.

The five qualification fields `physical_hardware_tested`,
`normal_guest_tested`, `qcrypto_probe_claimed`, `icc_dependency_closed`, and
`cpu_execution_tested` remain false. The launcher hash is explicitly a launcher
identity; a later workflow must separately retain and verify its QEMU ELF.
