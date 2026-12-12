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
