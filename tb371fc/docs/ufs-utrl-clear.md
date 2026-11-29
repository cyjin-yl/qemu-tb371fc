# Legacy UFS request-list cancellation

The generic UFS core implements the standard UTRLCLR register at HCI offset
`0x5c`. A zero bit withdraws the corresponding pending legacy transfer; a one
bit preserves it. The original TB371FC driver writes `~BIT(slot)`, including
`0x7fffffff` for slot 31. This operation cancels a request; it does not create a
completed response, successful OCS, completion notification or interrupt.

## Source contract

The fixed primary source is
[tem423/android_kernel_lenovo_tb371fc at
9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1,
drivers/scsi/ufs/ufshcd.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/scsi/ufs/ufshcd.c)
(Git blob `e57ad7dee2cc369e6ef221bd7919f126566e4c57`).

- `ufshcd_utrl_clear` uses the normal write-zero-clear value. The separate
  `UFSHCI_QUIRK_BROKEN_REQ_LIST_CLR` path uses the opposite value; the model
  does not silently enable that device quirk.
- `ufshcd_clear_cmd` waits for the selected UTRLDBR bit to clear.
- A timed-out device command can return for retry once its slot is cleared.
- The driver explicitly accounts for a cleared command receiving no IRQ.

The implementation uses the core's existing synchronous `scsi_req_cancel`,
SG-list destruction and `ufs_crypto_clear_request` ownership contract. No
kernel change, forced-success response or timer-driven success is involved.

## Cancellation and asynchronous completion

All selected doorbell bits are withdrawn before cancelling the first request.
This ordering matters because synchronous SCSI cancellation can poll AIO:
another selected request can become internally complete during that poll.
Both legacy request-processing and response BHs require the doorbell bit, so a
withdrawn READY slot cannot start and a withdrawn COMPLETE slot cannot write
its response or notify the guest while cancellation is still in progress.

Each request retains its previous state until its own synchronous cancel
returns. The existing cleanup routine detaches its SCSI request, drops the
owned reference through the existing cancellation callback, releases SG
storage, zeroizes per-request crypto data and frees the cipher/bounce buffer.
It is then marked IDLE. A queued shared BH skips withdrawn or IDLE slots.
The shared BH itself is not cancelled; unselected requests continue normally.

Existing CNR/IS bits and their IRQ level remain intact. A request whose
response DMA failed can be cleared and reused. Clearing an idle bit is
idempotent, and the loop never indexes beyond the configured number of
legacy slots. Shifts for the highest slot use an unsigned 32-bit value.

Cancellation is not storage rollback. Data already transferred before the
clear can remain in guest RAM or media, including a peer transfer that
finishes while synchronous cancellation polls AIO. The guaranteed boundary
is withdrawal and cleanup without a later completion response or notification
for the selected slot. Tests separately verify that the cancelled request has
no later data changes after the clear has returned.

The key programmed into an ICE slot is not owned by an individual request and
is retained across request cancellation. Per-request key copies, cipher
objects, bounce buffers and active-request accounting are released. Explicit
slot eviction is still required before migration. HCE/reset behavior, MCQ SQ/CQ
handling and MCQ request recycling are unchanged.

## Actual runtime fixture

Run `tb371fc/tests/test_ufs_utrl_clear.py` with an integrated candidate:

```sh
python3 tb371fc/tests/test_ufs_utrl_clear.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --out /absolute/path/to/new-results
```

The 35 checks use real QTest/QMP and nonidentity SID e0 stage-1 translations.
They create actual request-UPIU and response-UPIU DMA faults, observe READY
cancellation through a single QTest batch, clear the highest slot selectively,
preserve earlier notifications, and reuse the affected slots.

A `null-co` backend with a one-second real-time latency creates actual
asynchronous SCSI reads. The fixture cancels one of two outstanding requests
while its peer completes, then clears both selected requests together to test
nested AIO completion suppression. There is no private or persistent media.
The null backend may fill a direct read buffer before its delayed completion;
the fixture therefore does not mistake an earlier data transfer for a late
completion or promise rollback.

Thirty-three encrypted requests are individually started and cancelled,
exceeding the core's 32-request resource budget. Each must reach the existing
crypto-start trace and actual SCSI cancellation, preserve the encrypted-read
destination canary and avoid response DMA, OCS change, CNR and IRQ. A subsequent
encrypted request must complete, showing that accounting and resources were
reclaimed while the programmed key remained usable. This is a crypto lifecycle
test; cipher correctness has its separate AES-XTS known-answer tests.

After explicitly evicting key and staged configuration, actual file save/load
must pass the QCOM wrapper's quiescent-request validation, and a restored slot
must accept a fresh NOP. Candidate and helper hashes, commands, trace evidence,
migration receipt and owned-process cleanup are retained.

This fixture does not execute the original driver or Android, test physical
media, or claim MCQ cancellation coverage. Native progress is recorded
separately. A passing component receipt must identify the candidate containing
the UTRLCLR change; full06 predates this implementation.

## Recorded full07 result

The integrated full07 binary `cfa34bf0ba7a90ef39cfc09688fea3dbb704b5beca51ba88926bc30c1d4276b5`, built from tree
`b207a63dc1d707eaffa8a6a64e7bf304bd10d37f`, passed all **35 checks** on
2026-11-29. Both owned QEMU processes exited through QMP quit with no forced
termination. The batch-cancellation trace observed another selected slot
becoming internally complete during nested AIO, with no response sendback.
All 33 real encrypted-request cancellations released their request resources;
a fresh encrypted read and a real quiescent migration then completed.

See [`ufs-utrl-clear-runtime.json`](../evidence/ufs-utrl-clear-runtime.json)
for the actual check list, migration stream digest, lifecycle observations,
input hashes, and the precise no-rollback boundary. This component result
does not change the separate full07 Android failure at the GENI wrapper.
