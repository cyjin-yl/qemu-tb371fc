# A650 SQE: the event-timestamp throttle (control 0x033 / 0x03b)

Status: **binary-inferred**, then model-tested. Nothing here was measured on
the tablet; what a tablet run would add is listed at the end.

## What was blocking

Every fence of UniXNU's NativeAdreno ring is `CP_EVENT_WRITE` CACHE_FLUSH_TS.
Before it issues that event, the A650 microcode runs a routine that reads SQE
control 0x03b and `CP_SQE_STAT` index 0x2a and loops until their sum is small
enough. Mesa names neither, so the model stopped at the first read and no
unmodified firmware could ever reach the fence.

The model had left them unimplemented because a value chosen freely would
decide whether the GPU can signal a fence. This document replaces the free
choice with the protocol the microcode itself spells out.

## Source

linux-firmware `qcom/a650_sqe.fw`: 31,964 bytes, SHA-256
`c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b`, version
word 0x016dd112. PCs are instruction indices after the file's first dword.
The tablet's own SQE image is a different file (31,632 bytes, `b4c27420…`)
and was not available for this work; the owner has seen the same loop in it
one instruction later.

`tb371fc/scripts/inspect_a650_sqe_event_ts.py <a650_sqe.fw>` finds everything
below by instruction shape, prints the PCs with the file's hash, and fails if
any shape is missing. Run it on the tablet image before relying on this for
that image.

## What the microcode does

The CP_EVENT_WRITE handler clears `$04` and dispatches on the event number.
For CACHE_FLUSH_TS (PC 0x145):

| PC | Instruction | Meaning |
| --- | --- | --- |
| 0x147 | `cwrite $00, [0x032]` | count one pending cache flush |
| 0x148 | `or $04, $04, 0x8` | ask the event to retire it |
| 0x152 | `call #015e` | the throttle, below |
| 0x154–0x155 | `$addr = 0xe7 << 24`; `$data = $04 \| 0x5` | EVENT_CMD |
| 0x156– | `$addr = 0xe8 << 24`; four `$data` writes | the timestamp tuple |

The throttle (PC 0x15e–0x170):

| PC | Instruction | Meaning |
| --- | --- | --- |
| 0x161 | `cread $0a, [0x03b]` | tuples counted and not yet retired |
| 0x164–0x167 | select `CP_SQE_STAT` index 0x2a, read the data, `ushr 12` | |
| 0x169–0x16a | `and 0xf`; `add $08, $08, $0a` | field + count |
| 0x16b–0x16c | `cmp $09, $08, 4`; `brne $09, b2, #0161` | loop unless the sum is below 4 |
| 0x16e | `cwrite $00, [0x033]` | count this tuple |
| 0x16f–0x170 | `ret`; delay slot `or $04, $04, 0x10` | ask the event to retire it |

So CACHE_FLUSH_TS issues EVENT_CMD 0x1d, and any other timestamp event 0x15.

Across the whole image:

- control 0x033 is written at 0x16e and nowhere else; control 0x03b is read
  at 0x161 and nowhere else; neither is otherwise touched;
- the routine has one caller, 0x152, and no branch enters it from outside;
- the EVENT_CMD at 0x155 is the only one whose immediate has TS_WRITE (bit 2),
  and the only one fed from the register that receives bit 4 on this path.
  Three others write a register instead of an immediate (0x185, and the
  preemption-restore replays at 0x1ca2 and 0x1ca8); the script lists them;
- both writes of control 0x032 (0x147, 0x17c) are followed by EVENT_CMD bit 3.

## Why this is a protocol and not a guess

Mesa documents the first three pairs
([control registers](https://gitlab.freedesktop.org/mesa/mesa/-/blob/main/src/freedreno/registers/adreno/adreno_control_regs.xml),
[pipe registers](https://gitlab.freedesktop.org/mesa/mesa/-/blob/main/src/freedreno/registers/adreno/adreno_pipe_regs.xml)):
a write to 0x030/0x031/0x032 increments the counter at 0x038/0x039/0x03a,
and the pipeline decrements it when the matching work has passed:
`WFI_PEND_DECR`, `QUERY_PEND_DECR`, and for the third EVENT_CMD bit 3,
"decrement CACHE_FLUSH_PEND_CTR when event happens".

0x033/0x03b sit in the next slot of both rows. The microcode writes 0x033
exactly once per timestamp tuple and, on that same path and no other, sets
the next EVENT_CMD bit. That is the third pair's construction, one bit along.
The loop then waits for a value that only the pipeline can lower, as the
waits on 0x03a at 0x557 and 0xa58 do.

What the model takes from this:

1. A write to control 0x033 increments control 0x03b.
2. An event issued with EVENT_CMD bit 4 retires one count when its timestamp
   write has happened. The device reports that with
   `qcom_adreno_sqe_event_ts_complete()`; retiring with nothing pending is a
   fault.
3. Control 0x03b is read-only to the microcode.
4. `CP_SQE_STAT` index 0x2a, bits 15:12, counts tuples the pipeline still
   holds. The microcode treats field + count as an occupancy with room for
   four. This pipeline finishes a tuple inside the SQE instruction that
   completes its event, so it holds none whenever the SQE reads the field.

## What stays unknown, and how the model keeps it visible

- **The rest of `CP_SQE_STAT[0x2a]`.** Only bits 15:12 are used. The model
  answers this index for the SQE's own read only, with the other bits clear.
  The host's indexed read of `CP_SQE_STAT` stays unsupported, as does every
  other index, so no guest can observe a made-up status word.
- **Where exactly the hardware retires a count** (on entering a timestamp
  queue, or when the write lands) and what the field reads while tuples are
  in flight. A synchronous pipeline never has one in flight, so the model
  does not depend on either. An asynchronous one would.
- **Reset values.** Both read 0 after reset here. The tablet completed its
  fences back to back on 2026-10-24, which a non-zero idle sum of 4 or more
  would not allow; values 1–3 are not excluded by that run.

Two public crash dumps in Mesa's test data show `CP_SQE_STAT[0x2a]` as 0, but
they are an A618 and an A7xx GPU, so they only show the field is not a
constant marker there.

## Tests

- `tb371fc/tests/test_adreno_sqe_event_ts_throttle.c` (CI, sanitizers, no
  firmware): a program written for the test follows the protocol against the
  real SQE core. Retired tuples never wait; four unretired ones hold the
  fifth until one is retired; the status field counts toward the limit and
  only bits 15:12 do; a retirement with nothing pending and a write of 0x03b
  fault.
- `tb371fc/tests/test_adreno_a650_native_ring_fence.py` (external SQE file):
  with the public image, UniXNU's own ring words now leave the loop and stop
  at PC 0x155, where the device refuses EVENT_CMD 0x1d because it does not
  execute timestamp events yet.

## What a tablet run would add

UniXNU's `tb371fc-gpu-sqe=1` probe reads `CP_SQE_STAT` and looks for a
control-register mirror. A run would show the idle value of index 0x2a and,
if the mirror exists, of control 0x03b, and whether either moves between
fences. A non-zero idle value would mean the reset values above are wrong.
