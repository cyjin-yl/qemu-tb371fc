# QCE/BAM single-shot SHA256 reference (QS01)

QS01 is a separate, default-off, QTest-only digital data path. It is not
silicon identification, a physical throughput measurement, or normal Linux
QCE/ICC qualification. The existing cold-control v1 type, child name,
source files and VMState section remain unchanged.

## Selection and identity

Select the machine's `qce-sha256-reference=on` and an explicit
`qce-sha256-reference-sid=<SID>`. The latter defaults to unknown
(`0xffffffff`), not to a physical SID. Its value must match one of the six
SID/mask entries in the fixed mainline SM8250 QCE/BAM DT. The DT does not
identify which stream carries each pipe's real transactions.

The new `/machine/qce-bam-sha256` type has an independent QS01/profile/SID
migration guard, including an off identity. Off has no mapped aperture,
DMA or asserted IRQ. On is rejected outside QTest and when the old
`qcom-sm8250-qce-bam.enabled-reference` profile is enabled, since the
apertures overlap. Cold v1 section/schema compatibility is preserved;
whole-board streams containing this new section are not claimed to load
into an older binary that does not know the type.

Only the selected profile connects to the shared GIC input. Its inactive
peer remains disconnected, so that peer's reset/post-load deassertion
cannot overwrite the selected device's IRQ level. This does not depend
on migration section order. The old cold contract permits only zero
pending status; its existing control-state migration tests remain
applicable. QS01's completed-request migration test checks an actual
asserted BAM IRQ and restored GIC pending state.

## Actual source protocol

The fixed source for registers, descriptors and driver order is Linux
[v6.12.114 QCE common.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/crypto/qce/common.c),
[regs-v5.h](https://github.com/gregkh/linux/blob/v6.12.114/drivers/crypto/qce/regs-v5.h),
[SHA](https://github.com/gregkh/linux/blob/v6.12.114/drivers/crypto/qce/sha.c),
[DMA](https://github.com/gregkh/linux/blob/v6.12.114/drivers/crypto/qce/dma.c)
and [BAM](https://github.com/gregkh/linux/blob/v6.12.114/drivers/dma/qcom/bam_dma.c).

The union starts at 0x01dc4000; QCE is at union+0x36000
(0x01dfa000). BAM pipe4 input and pipe5 output use the v1.7 register map:
pipe registers at union+0x17000/0x18000, CTRL+0,
RESET+4, IRQ_STATUS/CLEAR/ENABLE+0x10/0x14/0x18, completed offset+0x800,
published tail+0x818, FIFO address+0x81c and size+0x820.
Descriptors are LE addr32/size16/flags16. INT is bit15; EOT is bit14.
Fixed control values are input0x22/output0x2a.

The real QCE driver publishes RX and TX doorbells before programming QCE
and writing GO. QS01 therefore snapshots only tails on doorbell writes.
GO=5 is admitted only for a completely programmed first+last SHA256
request: AUTH_CFG=0x30201, standard initial IV, zero incoming bytecounts,
AUTH_START=0, ENCR_CFG=0 and equal input/segment sizes. The exact
driver expression `config &= ~HIGH_SPD_EN_N_SHIFT` produces
BE/LE CONFIG values **0xe004b/0xe024b** for burst64/pipepair2. QS01 accepts
those real values, not a silently corrected bitmask.

BAM and QCE revision reads are explicitly virtual profile identities,
not measured silicon. ENGINES_AVAIL advertises the implemented SHA
engine class only; the QS01 admission contract still supports just
single-shot SHA256, not SHA512, HMAC or every possible SHA operation.

## Data, translation and completion

Each pipe permits one published batch with at most64 descriptors.
Descriptor FIFOs are 8-byte aligned, 16..32760 bytes and multiples of8.
Each descriptor carries 1..32760 bytes; the input sum is 1..65536 bytes,
the output sum exactly128. Only the final descriptor may carry flags
and must carry EOT; INT may also be set. Unsupported descriptor controls
reject. Completed ring offsets wrap modulo the programmed FIFO size.

The board links the real apps SMMU; there is no system-memory fallback.
The small `arm_smmuv2_dma_translation_enabled()` query checks only
CLIENTPD, unique stream matching, TRANS selection and SCTLR.M under the
existing lock. It has no pagewalk, fault, IRQ, TLB or accounting side
effects. A true result is not DMA success. Every actual read/write still
goes through the ordinary SID AddressSpace with memory-only attributes,
so context format, page tables, AF, permissions and stream blockers
remain authoritative. The synchronous QTest path holds its normal BQL
across admission and transfer. Architectural bypass cannot satisfy this
reference contract.

GO reads both descriptor lists, reads actual input bytes, computes
SHA256 with QEMU's existing QCrypto backend, and writes the result
through actual DMA. Every required operation must return MEMTX_OK
before either completed offset advances, STATUS.DONE is set, or the
masked BAM interrupt reaches SPI272 (GIC INTID304). Unsupported MMIO or
configuration rejects without changing modeled state. Execution faults
are explicit and sticky until system reset, produce no DONE/completion
IRQ and do not advance heads. A late write failure does not promise
rollback of guest bytes already written.

The bus delivers complete 1/2/4/8-byte accesses, including unaligned
ones, to the existing callback checks; only aligned 4-byte operations
are accepted. This prevents QTest's AddressSpace path from splitting a
rejected 8-byte GO write into a valid 4-byte GO followed by another
access. Both `valid` and `impl` use 1..8 and unaligned delivery; the
device callback still rejects unsupported size/alignment before state
changes. The negative tests retain the complete-state and guest-output
checks for these accesses.

Pipe enable/reset is the implemented control gate. The selected source
DT is remotely managed and supplies no QCE/BAM clocks; this piece adds
no invented physical clock/reset handoff or power-success values.
There is no modeled hardware latency or asynchronous work queue.

## Result bytes and explicit reference policy

The [Linux result layout](https://github.com/gregkh/linux/blob/v6.12.114/drivers/crypto/qce/dma.h)
is 104 bytes rounded to128. Linux copies the first32 auth-IV bytes
directly as SHA256. Fixed vendor
[qce50.c](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/drivers/crypto/msm/qce50.c)
decodes bytecounts and status as big-endian, and
[qcrypto.c](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/drivers/crypto/msm/qcrypto.c)
documents the byte-count/low-word-first import.

| Offset | QS01 contents | Qualification |
| --- | --- | --- |
| 0..31 | SHA256 of bytes actually read | Real computed digest |
| 32..63 | Zero | Unused auth-IV reference policy |
| 64..67 | BE32 actual input byte count | Single-shot reference projection |
| 68..79 | Zero | Other bytecount words; continuation unsupported |
| 80..95 | Zero | Unused encryption IV policy |
| 96..99 | BE32 DONE bit1 | Written after input/hash, before DMA completion publication |
| 100..103 | Zero | STATUS2 reference policy |
| 104..127 | Zero | Padding reference policy |

This does not establish the silicon's final padding count or unused
bytes. Physical measurement remains unclaimed. The actual MMIO STATUS
is independently checked by the real Linux driver; a result-buffer
word alone is not completion proof.

## Migration and limits

The new type's v1 state binds QS01, enabled/off identity, declared SID
and virtual version before loading mutable fields. Pipe configuration,
published/completed offsets, IRQ masks/pending, QCE configuration,
faults and completion count migrate. Loading does not run GO, consume a
descriptor or touch a DMA buffer. Invalid state rejects before this
device derives its IRQ. Other device migration is not qualified by this
test.

Still unsupported: empty hardware requests, continuation, HMAC,
AES/AEAD, secure GO/key operations, 64-bit addresses, other pipes,
unknown controls, normal guest operation and physical timing.
`qcrypto.ko`, its actual algorithm/self-test configuration and the rest
of its functional requirements remain separate delivery/model work.
No provider is fake-bound and no ICC dependency or sync floor is removed.

## Reproducible tests

The dedicated fixture uses the existing QMP/QTest process transport,
authored 4KiB stage1 tables with different IOVA/PA, independently
authored descriptors and Python hashlib expectations. It checks data
and result bytes, lack of progress without GO, masks/W1C and real GIC,
permission/mapping and disabled-translation rejection, unsupported
operations, reset and migration without replay. It emits bounded
summary identities and preserves transport/cleanup records separately.
A source review is not a passing execution; a normal cloud CI receipt
must state the exact binary, source and actual checks.

The fixture's source inventory is 38 named checks. Its exact invocation is:

```sh
python3 tb371fc/tests/test_qce_bam_sha256_reference.py \
  --qemu <dedicated-tb371fc-qemu-system-aarch64> --out <new-output-directory>
```

The command is for the authorized cloud test lane. It is not a normal
guest command and does not load a kernel. The test refuses Python -O
because the retained transport uses assertions. No test retry is built
in; bounded socket polling and migration waiting do not restart a case.
All children must be explicitly reaped, and forced cleanup fails the
result. Success requires the exact38 inventory, all rows true, unchanged
QEMU file identity and successful transport cleanup.

The read-only QOM `reference-state` is an instrumented complete state
snapshot, not a hardware register. It includes profile/SID/version,
configuration, masks/pending, programmed-field bitmap, fault, both pipe
offsets and completion count. Comparing snapshots is a rejection check;
digest/translation/IRQ assertions independently read actual guest RAM,
MMIO and GIC state. No public setter seeds successful work.
