# A650 IB01 indirect-buffer submission reference

IB01 is an explicit, default-off functional policy for the fixed public A650
SQE image. It lets `CP_INDIRECT_BUFFER` and `CP_SET_MARKER` finish, which every
driver submission uses. It does not define what the controls below do in
silicon.

## Admission and identity

```text
-global qcom-adreno-a650.ib-submit-reference=on
```

The immutable property defaults to false. Read-only QOM `ib-submit-policy`
reports 0 when disabled and `0x49423031` ("IB01") when enabled. Disabled, the
four controls keep their unknown-control fault. IB01 is independent of
[ET01](a650-sqe-event-ts-throttle.md); a job that ends in a timestamp fence
needs both. The optional VMState subsection
`qcom-adreno-a650/ib-submit-reference` carries the equal-checked identity, so a
migration between different policies fails in either direction. Migration after
the SQE has started is still refused.

## Source evidence

Input: linux-firmware `qcom/a650_sqe.fw`, SHA-256
`c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b`, not in this
repository. PCs are dword indices after its first dword. Mesa names control
0x070 `CONTEXT_SWITCH_CNTL`, 0x071 `PREEMPT_ENABLE` and 0x072
`PREEMPT_TRIGGER`; it has no name for 0x023, 0x057 and 0x0ad. The table is a
static reading of the instructions, not a measurement.

| PC | Instruction role |
| --- | --- |
| 0x1a1..0x1a5 | take bit 20 of the IB size dword, shift it by the IB level, write it to 0x0ad |
| 0x1a8..0x1aa | write IBn_BASE and IBn_DWORDS |
| 0x1ae..0x1b2 | read 0x023; unless both low bits are set go to 0x1c7; 0x057 is read in the delay slot either way |
| 0x1b3..0x1c6 | only with both bits set: write 0x057, look for a following `CP_INDIRECT_BUFFER` header and queue that IB too |
| 0x1c9..0x1cb | raise IB_LEVEL |
| 0x39a, 0x39b | `CP_SET_MARKER` RM6_COMPUTE: write 0 to the reason word 0x121, then 1 to 0x072 |
| 0x02d, 0x02e, 0x05d | startup: set the preemption vector to 0xe04, write 1 to 0x071 |
| 0xe04..0xe4f | preemption routine: with 0x071 bit 0 set, 0x070 bits 0 and 2 clear and a reason other than 2 it goes 0xe08, 0xe1d, 0xe24, 0xe4b, 0xe4f, 0xe0d: it restores its registers and returns without a switch |

## Policy

| Control | Accepted | Everything else |
| --- | --- | --- |
| 0x0ad write | 0; it also marks the current packet handler as announcing an IB | size bit 20 faults |
| 0x023 read | bit 0: IB1 has nothing left to fetch; bit 1: the same for IB2 | faults outside such a handler |
| 0x057 read | 0 | faults outside such a handler; every write faults |
| 0x072 write | 1, with 0x071 bit 0 set, 0x070 bits 0 and 2 clear and the reason word not 2 | faults; every read faults |

The model has one descriptor for each IB level and no queue behind it. When the
handler reads 0x023 it has just loaded the size of its own level, so for a
non-empty IB the bits are never both set and the firmware takes its own
unqueued path; an empty IB faults on the refused 0x057 write. Back-to-back
IBs then run one after the other. That the bits mean "nothing left to fetch" is
an inference from this use and from the waits at 0x10fa and 0x1509.

The trigger completes without running the routine at 0xe04. No preemption
request can be pending, because the CP rejects `CP_CONTEXT_SWITCH_CNTL`. The
skipped path would also write controls 0x073, 0x078 and 0x09c and scratch
words 0x11b..0x11e; IB01 does not reproduce those writes.
Preemption, context switch and yield are not implemented.

## Tests and limits

- `tests/test_adreno_sqe_ib_submit.c`: authored SQE programs for each accepted
  and refused use, without firmware.
- `tests/test_adreno_a650_ib_submit.py`: the public SQE runs `CP_ME_INIT` and a
  compute job with the complete Mesa compute state on the TCG board. Three jobs
  in one boot cover IB1, IB1 to IB2, a changed program and a job without
  `CP_LOAD_STATE6`. Additional jobs cover a 128-unit program with a 127-unit
  cache preload, Mesa `SS6_BINDLESS` descriptor prefetches, and shared push
  constants read from `c2016` after a `ST6_UBO` `SB6_UAV` upload. Each must
  write exactly 128 words, then its fence and IRQ. Failures: policy off, size
  bit 20, unmapped IB, read-only output, HLSQ bindless copy missing, invalid
  bindless prefetch base/units, shared-constant upload with the mapping
  disabled, and a policy mismatch on migration. None of them may produce a
  fence or output.

- `tests/test_adreno_a650_driver_job.py`: the job that UniXNU's `a650-pm4`
  encoder wrote, unchanged, from
  [`fixtures/unixnu-a650-n2-job`](../tests/fixtures/unixnu-a650-n2-job/README.md).
  It starts with the driver's own `CP_ME_INIT` submission (fence 1). Then the
  whole 4 KiB output page must equal the encoder's expected page, followed by
  fence 42 and the IRQ.
  - Packet order: with the doorbell in front of the fence packets the page is
    complete while fence and IRQ are still absent. With one doorbell and the
    fence aimed at a stored element, the fence value survives; with the packets
    swapped the shader's value survives.
  - 21 failure cases change one thing each and pin the interrupt status, SMMU
    fault registers, stored elements and the first CP fault line. A job without
    a fence packet must look unfinished.

The order cases prove the order of packets in the stream and nothing more. The
model runs the whole dispatch inside the `CP_EXEC_CS` register write and has no
GPU caches, so every later packet sees finished data. A job with a plain
`CP_MEM_WRITE` instead of `CACHE_FLUSH_TS`, or without the cache-invalidate
events, also gives correct data here. On an A650 the dispatch is asynchronous
and cached. That `CACHE_FLUSH_TS` waits for the shaders and flushes UCHE has to
be shown on silicon.

All pinned interrupt values are this model's policy; none was measured on an
A650. The model reports a translation fault of the shader as CP `AHB_ERROR`
(0x20). It reports an endless loop, a wrong global size, an unsupported
descriptor or instruction and a store outside the descriptor at once as
`HW_FAULT` with `UCODE_ERROR` (0x06). Hardware is expected to report the
first through the SMMU, to hang on an endless loop until hang detection, and to
discard an out-of-bounds store. Do not design a driver's error handling around
these values; it also has to check buffer bounds itself.

`resinfo` is a valid A6xx instruction that this model does not implement, so a
shader that asks for the size of a storage buffer faults. `ldib` loads and
`stib` stores run.

QTest writes the buffers and the doorbell. No guest driver, Metal framework,
GMU, zap shader or physical GPU takes part.
