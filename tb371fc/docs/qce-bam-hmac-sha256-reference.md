# QH01: bounded HMAC-SHA256 through the existing QCE/BAM DMA path

This is an explicit software reference profile, **not a measured SM8250
cryptographic identity**. It reuses the QS01 device, descriptor walker, SMMU
address space, result writes, pipe state and interrupt path. It does not enable
a normal Linux QCE probe or release any interconnect dependency.

## Admission and identity

Both profiles default off. QH01 is selected with:

```text
-machine tb371fc,qce-hmac-sha256-reference=on,qce-sha256-reference-sid=0x592
```

The existing `qce-sha256-reference-sid` is the common explicit SID input for
these two SHA256 modes. Its unknown sentinel is still `0xffffffff`; the
existing fixed DT-set admission applies. It is not a measured per-pipe SID.
The QOM device remains `/machine/qce-bam-sha256` with type
`qcom-sm8250-qce-bam-sha256`.

QH01 (`0x51483031`) is mutually exclusive with QS01 and the old cold-control
reference. Both machine flags and device properties are fixed after creation.
QH01 rejects normal TCG admission before creating an active reference device.
Only the selected device drives the shared GIC input, preserving the existing
inactive-peer IRQ isolation.

This profile accepts **one first+last request with 1..65536 message bytes**.
Empty hardware requests, continuation/update/final state import, other hashes,
other HMAC modes, encryption, arbitrary descriptors and unmodelled registers
remain rejected. The fixed driver returns from its empty-message path without
issuing a BAM request. That fact does not establish correct software HMAC for
an empty message, and QH01 makes no such claim. No supplied source establishes
a zero-byte BAM request that should be accepted here.

## Fixed primary source contract

Linux v6.12.114 is pinned to
`85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e` in the upstream stable mirror.
These source files are ordinary public inputs:

| Source | SHA256 | Relevant contract |
| --- | --- | --- |
| [common.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/common.c) | `040772aadaf603c15e19160b492b8e4e53fc6b57ad77e27cd6bac3ea52439c8b` | CONFIG, AUTH_KEY word order, IV, byte-count programming and GO |
| [sha.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/sha.c) | `79eb37d0a9ceccbf3a2a8a91158409a82975a6b6ce72dad1e6bc5460c9ebd7ae` | Key normalization, 64-byte hardware key, first+last digest and no-BAM empty-message branch |
| [regs-v5.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/regs-v5.h) | `185069a4766961d8c570ff8f50f2696fd7ce290f61979175581573c76334a94e` | AUTH_KEY offsets and HMAC/FIRST/LAST bit positions |
| [common.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/common.h) | `a685dd5562a5058597d6941edc921882e69f80a2ff14490bc9cffb802c10d002` | QCE_SHA_HMAC_KEY_SIZE is 64 |
| [dma.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/crypto/qce/dma.h) | `1cff7f8891307dccc07744612f2b2a20a6e090c50dacd40166db3920fb8727f8` | Result structure fields and aligned allocation |

The unchanged [QS01 source contract](qce-bam-sha256-reference.md) records the BAM,
DT and SMMU sources and the descriptor limits reused here.

### Key and register programming

Linux `qce_ahash_hmac_setkey()` clears its whole 64-byte key buffer. Keys of
at most 64 bytes are copied into that buffer; longer keys are hashed through
`sha256-qce` and the digest is written into the already zeroed buffer.
`qce_ahash_async_req_handle()` passes a length of 64 to the hardware setup.

QH01 therefore consumes an **already normalized and padded 64-byte key**. It
has no original-key-length input and performs no second key normalization.
AUTH_KEY0..15 are the QCE-relative offsets `0x3040..0x307c`. Each MMIO value
is converted back to four big-endian bytes, matching
`qce_cpu_to_be32p_array()` followed by `writel()`. All 16 words, including
explicit zero words, must have been written for the current request.

The existing register sequence remains CONFIG big-endian `0xe004b`,
standard SHA256 IV, four zero input byte-count words, AUTH configuration
`0x30241`, matching message/auth sizes, zero start/encryption, CONFIG
little-endian `0xe024b`, then GO `5`. The new configuration differs from
QS01 `0x30201` only by the source-defined HMAC mode bit.

STATUS-clear and a new big-endian CONFIG programming phase clear the key
written-mask. They do not silently substitute an old key for missing writes.
AUTH_KEY reads remain unsupported: the fixed driver writes these registers
but establishes no readback semantics. QTest's diagnostic snapshot includes
the authored key words and mask; it is not a guest register or a hardware
key-read capability.

## Real data path and completion

There is one descriptor/DMA path shared with QS01, not a second HMAC engine.
Doorbells publish tails without executing work. GO first validates the
profile, complete register/key programming and both pipes, then snapshots the
real descriptor chains through the configured SMMU translation. It reads all
input segments from guest RAM and invokes the existing QCrypto HMAC-SHA256
API with the full 64-byte programmed key. The temporary QCrypto context is
created and freed within GO; no opaque host context is retained or migrated.

Each output segment is written through the same translated memory-only DMA
path. Only after **all** output writes succeed do both pipe heads advance,
STATUS become DONE, the completion count increase and the BAM EOT/interrupt
state change. A descriptor, input, output or cryptographic-backend failure
retains the existing sticky fault classes and does not fabricate completion.
A late output failure can leave bytes already written in RAM: there is no
transactional rollback claim.

QH01 inherits the bounded FIFO, descriptor flag/size/count, 32-bit address,
translation-required, mask/W1C and reset contracts from QS01. It does not
turn SMMU translations into traffic measurements or treat a QTest transaction
as native Linux delivery.

### Result policy and limits

The result allocation is 128 bytes, following the fixed driver's aligned
104-byte result structure. The first 32 bytes contain the computed
HMAC-SHA256 digest. QH01 explicitly chooses the following reference policy
for the remaining fields:

| Byte range | QH01 value |
| --- | --- |
| 32..63 | Zero unused authentication words |
| 64..67 | Big-endian message length N |
| 68..79 | Zero remaining byte-count words |
| 80..95 | Zero encryption IV |
| 96..99 | Big-endian DONE value 2 |
| 100..127 | Zero STATUS2 and allocation padding |

The driver sources do **not** prove whether the physical HMAC final
byte-count includes an ipad block, opad block or only message bytes. Choosing
N here preserves the bounded single-shot reference interface; it is not a
claim about a captured hardware result. Continuation remains unsupported, so
this policy must not be used to seed a later request.

No hardware execution latency is invented. GO is synchronous functional
execution. Successful HMAC does not qualify physical cryptography, normal
QCE probing, the qcrypto module cohort, native interrupt delivery, Linux
crypto self-tests, or the global ICC/L3 sync barrier.

## Reset and migration

System reset clears the QH01 key words and written-mask as well as the shared
QS01 state. Pipe reset retains its existing pipe-only meaning and does not
pretend to erase a global key. Rejected MMIO writes do not partially update
the key or the shared request state.

The existing v1 parent fields remain in their original order and retain the
176-byte payload. QS01 and disabled devices emit no new subsection. QH01
uses the already-equal-compared `profile` word to distinguish its identity,
and emits a version-1 `/hmac-key` subsection containing:

1. The equal-compared QH01 profile word.
2. The key written-mask.
3. Sixteen key words in the same word order as the register state.

The receiver's parent pre-load clears the new key state and subsection
presence marker. The child rejects a wrong profile, duplicate subsection,
unexpected profile or out-of-range mask; the parent rejects a missing
subsection before restoring IRQ state. The old parent and pipe VMState field
lists remain unchanged. QS01, QH01 and off are not silently interchangeable,
and the existing explicit SID equality remains required.

Prepared, completed and faulted states may be restored while paused.
Loading does not read descriptors, recompute an HMAC, write RAM, advance a
head or execute GO. A prepared request needs a later explicit GO; a completed
or faulted request must not replay during restoration.

## Authored validation and scope

This document accompanies a source-only candidate. It is not a test receipt.
No compiler, QTest, guest, device or CI was run while authoring it.

The separate entry point is
`tb371fc/tests/test_qce_bam_hmac_sha256_reference.py`,
with `--qemu PATH --out NEW_DIRECTORY`. The output directory must not
exist. The reused transport owns and reaps only its own children; forced
cleanup, an unexpected process exit, changed ELF/test input, incomplete case
inventory or any assertion prevents `all_passed`. Optimized Python is
explicitly rejected because the unchanged transport uses assertions.

The source declares 47 ordered checks: default-off and QS01 isolation (2),
admission refusals (6), public RFC 4231 vectors (6), HMAC/key/DMA/GIC/reset
cases (19), successful paused migrations (4), exact profile/SID rejection
directions (5), and key-subsection validation (5). It creates 61 owned QEMU
children if all cases reach completion. The 14 migration cases comprise four
actual restores and ten expected destination exit-1 refusals.

The six public [RFC 4231](https://www.rfc-editor.org/rfc/rfc4231.html) cases
include short keys and keys longer than 64 bytes. Python's standard-library
oracle is first checked against the fixed public digest, and the full actual
128-byte DMA result is compared. Long keys are normalized by the authored
host fixture before MMIO. This does not exercise the fixed Linux driver's
separate `sha256-qce` setkey request or claim native HMAC registration.

The migration fixtures identify the captured full parent section, its native
header/footer, all 176 parent bytes, and the complete 113-byte subsection
(41-byte marker/name/version framing plus 72-byte payload). Missing, repeated
and invalid-mask QH01 subsections, and unexpected subsections on QS01/off,
are derived only within that identified span. The original saved stream and
every byte outside the span remain unchanged. Each refusal requires this
device's native error section and exact identity or key diagnostic, exit 1,
no destination resume and no guest-memory access. These are diagnostic
fixtures, not compatible producer formats.

The old QS01 38-check suite and old cold-control sources/tests remain
unchanged and must still run in normal cloud qualification. Empty HMAC
messages and continuation remain outside this reference contract.

## Existing Linux delivery boundary

The separate, completed [data-only configuration review
48896601931](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/48896601931)
read the same previously retained USB runtime archive; it did not launch
another guest. Its effective config is 297320 bytes with SHA256
`a2c3e319543e9113c6ec4a3602941798e69bbe0171d557effc7e607515e514c1`.

That input has QCE as a module and enables QCE SHA, SKCIPHER, AEAD and
ENABLE_ALL. The separate ENABLE_SHA/ENABLE_SKCIPHER/ENABLE_AEAD selection
symbols are unset; ENABLE_ALL must not be described as hash-only. BAM DMA
and the SHA256, HMAC and cryptomgr implementations are built in. QCE is
neither in the built-in inventory nor in the delivered 21-module cohort.

The same input explicitly enables CRYPTO_MANAGER_DISABLE_TESTS.
CRYPTO_TEST is a module without a delivered tcrypt module; EXTRA_TESTS was
absent/unknown in that literal review, and USER_API_HASH is unset. These
facts identify delivery and native-test limitations. They do not establish
a QCE native probe, a completed crypto self-test, physical cryptography or
an ICC provider reaching sync_state. QH01 does not alter that kernel,
module set, full DT or global sync barrier.

### Cloud report gate

The additional workflow steps run four ordinary report-contract methods in
normal and optimized Python, followed by the QH01 QTest suite and an independent
finite report reader. The ordinary methods use authored receipts only: their
acceptance is not a QEMU execution result. They exercise ordered inventory,
literal booleans, exact expected child exits/cleanup, native migration identity,
subsection evidence, and retained source/binary/stream identities.

`check_qce_bam_hmac_report.py` does not import the model or QTest suite and
does not execute a payload. It reads the retained report, per-child cleanup
records and migration files, binds them to the actual compiled ELF and three
test/transport sources, and requires all 47 names, 61 owned children and
14 migrations. Four physical/native/ICC qualification flags remain false.
These are newly authored CI steps, not results inherited from b08 or ET01.
Removing the two added steps and their migration-artifact exclusion restores
the b08 workflow exactly. Migration streams are verified in the same job and
excluded from its public artifact upload; their finite identities remain in
the reports.
