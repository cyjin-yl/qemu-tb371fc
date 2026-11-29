# UFS inline crypto core reference

This port supplies actual AES-256-XTS encryption and decryption in the shared
UFS core. It is disabled by default. The PCI and generic sysbus transports expose
`crypto=on`; the SM8250 wrapper selects its reference geometry and secure-call
policy separately.

## Fixed primary sources

The upstream implementation is Christian Hergert's
[`chergert/qemu`](https://github.com/chergert/qemu), with the six-commit interval
from base `0f58166adf713b2b56bab39c6a822e6359ceb66e` through
[`3c43452d1475250a6b9b4c2c6520cdfdf8bc4835`](https://github.com/chergert/qemu/commit/3c43452d1475250a6b9b4c2c6520cdfdf8bc4835).
The imported `crypto.c`, `crypto.h`, `sg.c`, `transfer.c`, `transform.c`, and
unit tests retain the upstream copyright and license notices.

Two subsequent source-backed enumeration fixes are also included:

- [`de6a26754e2f1d3104a52fcecf8ded1ea2557125`](https://github.com/chergert/qemu/commit/de6a26754e2f1d3104a52fcecf8ded1ea2557125)
  reports query errors in the response UPIU while leaving OCS successful, and
  returns disabled unit descriptors for unconfigured standard logical units.
- [`b837b7af0e9d2e0c908ecc6164c7b5c0040fa638`](https://github.com/chergert/qemu/commit/b837b7af0e9d2e0c908ecc6164c7b5c0040fa638)
  clears the synthetic SCSI power-on Unit Attention during UFS device
  initialization. Other SCSI errors retain their ordinary response semantics.

The upstream test-only wrapped-key mailbox is not part of this port. No raw-key
helper is described as a hardware-wrapped or OEM key implementation.

## Data path and resource bounds

The advertised algorithm is AES-256-XTS, with a 64-byte key and 512-byte or
4096-byte data units. Each unit uses a 128-bit tweak containing the little-endian
64-bit DUN followed by eight zero bytes. The transform rejects a DUN range that
would wrap. The cipher backend must provide AES-256-XTS; realization fails if
the selected QEMU build contains only the cipher stub.

Encrypted reads and writes retain the request's original DMA address space.
Offset-aware scatter/gather helpers walk the PRDT across transfer callbacks and
reject logical-range or DMA-address overflow. The PRDT offset retains the full
16-bit field multiplied by four. Its base-address addition is checked before
DMA. Each encrypted request has at most one 128 KiB bounce buffer, one cipher,
and one private key snapshot. At most 32 encrypted requests may own these
resources across legacy slots or MCQ queues.

Preflight checks cover CAP.CS, HCE.CGE, the command type, keyslot activity,
algorithm, data-unit size, LU availability, supported READ/WRITE command,
direction, requested transfer length, PRDT coverage, and DUN range. Rejected
crypto requests return the appropriate crypto OCS and do not write a normal
response UPIU. A disabled legacy crypto request is rejected before fetching its
UPIU or PRDT. The existing MCQ contract still fetches only the request header
to preserve the completion's task tag and LUN, without fetching a rejected PRDT.

Plain requests keep the repository's existing PRDT fitting, residual handling,
missing-LU discovery response, SYNCHRONIZE CACHE(16) adaptation, task management,
and MCQ interrupt behavior. The transport split remains intact.

## Key lifecycle and migration boundary

`ufs_crypto_program_raw_slot()` accepts exactly 64 raw key bytes and a data-unit
size in bytes. It validates the complete replacement before modifying an
existing slot. Programming before HCE/CGE is allowed; request submission still
requires the enabled engine. Programming and explicit eviction use the actual
configured slot count.

MMIO key dwords are write-only. An in-flight request retains its own key
snapshot when a slot is reprogrammed or evicted. The repository's existing HCE
reset semantics take precedence over the upstream experiment: reset cancels
outstanding I/O, releases snapshots, clears keys and staged configuration, and
requires host software to reestablish its queues. PCI and generic sysbus system
reset invoke the same controller reset contract. Reset preserves the selected
crypto geometry and reconstructs its capabilities.

`ufs_crypto_has_slot_state()` reports active keys, cached configuration, or any
nonzero byte of the complete 128-byte staging entry or active key. Generation
counters alone do not count as slot state. Explicit eviction clears the complete
slot, including staged metadata. The wrapper uses this predicate and its
existing request-quiescence check to block migration while secret or staged
state exists. This port does not serialize plaintext keys.

The generic layout has 32 slots at `0x2000`. The SM8250 wrapper's explicit
reference layout uses 16 slots at `0x1000`, below existing vendor registers;
CCAP and MMIO bounds are derived from that selection. This layout is a virtual
reference contract, not a captured physical register measurement.

## Verification scope

The transform unit tests include independent ciphertext SHA-256 known answers
for both data-unit sizes and several DUNs, segmented transforms, and error
paths. The scatter/gather tests exercise fragmented transfers, range and DMA
failures, encrypted chunk processing, and buffer bounds. Additional raw-slot
tests verify replacement rejection without key loss, slot bounds, geometry
retention, and every byte of staged state for the migration predicate.

The PCI runner requires all 41 ARM `virt` UFS tests to execute without skipped
or missing cases. These include actual backing-file ciphertext checks, legacy
and MCQ operation, fragmented PRDTs, backend failures, concurrent requests,
resource limits, rekey/eviction while I/O is active, reset, malicious fields,
default-off rejection, and existing plain-I/O/query regressions. Results from
these tests establish digital model behavior; they do not establish the
meaning of the original device's opaque OEM key payloads or decrypted access
to any particular production data volume.
