# A650 SQE: the event-timestamp throttle (control 0x033 / 0x03b)

Status: the instruction sequence is **binary-observed** in one public image,
and by the script alone in the tablet's own image (2026-12-16, below).
The counter meaning is a **hypothesis** that the sequence supports. The reset
values, the status field's value and the retirement point are the functional
model's **policy**. No register value here was measured on the tablet. The three are
kept apart below; what a tablet run would add is listed at the end.

## What was blocking

Every fence of UniXNU's NativeAdreno ring is `CP_EVENT_WRITE` CACHE_FLUSH_TS.
Before it issues that event, the A650 microcode runs a routine that reads SQE
control 0x03b and `CP_SQE_STAT` index 0x2a and loops until their sum is small
enough. Mesa names neither, so the model stopped at the first read and no
unmodified firmware could ever reach the fence.

The model had left them unimplemented because a value chosen freely would
decide whether the GPU can signal a fence. This document records the
instruction sequence the microcode uses, the hypothesis it supports and the
policy the model adopts so that sequence can run.

## Source

linux-firmware `qcom/a650_sqe.fw`: 31,964 bytes, SHA-256
`c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b`, version
word 0x016dd112. PCs are instruction indices after the file's first dword.
The tablet's own SQE image is a different file: 31,632 bytes, SHA-256
`b4c27420fd6a5c6b511b254cc0fad8cdd40eea38ceb3418f895a1084f4460487`, version
word 0x016dd093. It was not available when the tables below were read by
hand. On 2026-12-16 the script (SHA-256 `e771c60c…`, this commit's parent)
was run on the tablet itself against `/vendor/firmware/a650_sqe.fw`, read in
place under stock Android; the file was not copied off the device.

It found every shape, one to four instructions away from the public image:

| | public 0x016dd112 | tablet 0x016dd093 |
| --- | --- | --- |
| routine | 0x15e | 0x15f |
| 0x03b read / loop branch | 0x161 / 0x16c | 0x162 / 0x16d |
| 0x033 write / bit 4 delay slot | 0x16e / 0x170 | 0x16f / 0x171 |
| direct caller / EVENT_CMD write | 0x152 / 0x155 | 0x156 / 0x159 |
| 0x032 writes | 0x147, 0x17c | 0x14b, 0x17d |
| EVENT_CMD writes: whole immediate / OR into `$04` / no immediate | 6 / 5 / 3 | 6 / 5 / 3 |
| control accesses through a base register (undetermined) | 123 | 149 |

In the tablet image too, 0x159 is the only attributed write whose immediate
field has TS_WRITE, and no field has bit 4. The same limits apply as for the
public image, and the tablet image was not read by hand: the per-instruction
tables below are the public image's. This says the two images share the
sequence the script checks. It says nothing about what the tablet's hardware
returns for index 0x2a or holds in 0x03b.

`tb371fc/scripts/inspect_a650_sqe_event_ts.py <a650_sqe.fw>` finds the
sequence below by instruction shape, prints the PCs with the file's hash, and
fails if a shape is missing or the image ends inside one.

Its reach is narrower than the image, and its report says so:

- It resolves control accesses whose base register is `$00`, including the
  form that also asks for the base to be updated (bit 14): with `$00` the
  update is discarded and the access still happens. "0x033 is written once,
  0x03b is read once" is a statement about those. The public
  image also has 123 control accesses through a non-zero base register, whose
  target is a run-time value; the report counts them as undetermined.
- It attributes a `$data` write to EVENT_CMD only in straight-line code after
  an immediate `$addr = 0xe7 << 24`: it stops when `$addr` or `$usraddr` may
  be written again, and at the delay slot of the first branch, call or
  return. Ten selections in the public image end at such a point; writes
  beyond it are not followed.
- For the fourteen writes it attributes in the public image, what it knows
  differs by form:
  - six write a whole immediate (0x274, 0x278, 0x4c3, 0xa5f, 0xdf9, 0xe7d).
    Their final value is known, and none has TS_WRITE or bit 4;
  - five OR an immediate into `$04` (0x13e, 0x155, 0x178, 0x17b, 0x17e).
    Only the immediate field is known. 0x155 is the one whose field has
    TS_WRITE; no field has bit 4. What `$04` already holds is not traced, so
    the script does not rule those bits out of the other four final values;
  - three have no immediate (0x185, 0x1ca2, 0x1ca8) and are not read at all.
- It does not look for EVENT_CMD writes through a computed `$addr`, or for
  calls and jumps through a computed target. "One caller" means one direct
  `call`, and no relative branch into the routine from outside it.
- Next to each `$00`-based 0x032 write it finds an OR setting bit 3. At
  PC 0x17e that OR is itself an attributed EVENT_CMD write. An OR into
  `$data` after the address has been selected again is not counted as one.
  At PC 0x148 it sets the bit
  in `$04`, and the report says the path from there to a write was not
  traced; the table below gives that path as read by hand (0x148 to 0x155
  through the call), not as something the script checked.

`tb371fc/scripts/test_inspect_a650_sqe_event_ts.py` runs in CI on authored
images and holds each of these limits, and truncated input, in place.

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

Within the forms the script resolves (listed above), across the image:

- among `$00`-based control accesses, 0x033 is written at 0x16e and nowhere
  else, 0x03b is read at 0x161 and nowhere else, and neither is otherwise
  touched. Accesses through a base register are not resolved;
- the routine has one direct caller, 0x152, and no relative branch enters it
  from outside;
- among attributed EVENT_CMD writes, the one at 0x155 alone has TS_WRITE
  (bit 2) in an immediate field, and none has bit 4 there. This is about
  immediate fields. Final values are known only for the six whole-immediate
  writes; for the rest see the list above;
- both `$00`-based writes of control 0x032 (0x147, 0x17c) have an OR setting
  bit 3 within three instructions. At 0x17e that OR is the EVENT_CMD write;
  at 0x148 it reaches EVENT_CMD at 0x155 by the hand-read path in the table.

That `$04` holds only bit 3 and bit 4 when 0x155 runs, giving 0x1d, is also
a hand reading of the handler (it clears `$04` on entry), not a script result.

## What the sequence supports, and what it does not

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

**Hypothesis this supports:** 0x033/0x03b are a fourth increment/count pair
that throttles timestamp tuples, and EVENT_CMD bit 4 asks the pipeline to
lower the count.

**What it does not establish:**

- that `CP_SQE_STAT[0x2a]` bits 15:12 are the occupancy of a particular
  hardware queue. The sequence only shows a 4-bit quantity that is added to
  the count and compared with 4. A queue depth is one reading; a credit or
  state field that happens to be small when idle is another;
- where the hardware lowers the count: when the tuple enters a later stage,
  when its write lands, or elsewhere;
- the reset value of either, or any value while tuples are in flight;
- anything about the other 28 bits of that status word.

## The functional model's policy

These are choices, made so the unmodified firmware's fence path can run. They
are not hardware facts and must not be cited as measured reset or status
semantics. A profile that claims qualification against the tablet has to
scope this behaviour explicitly as inferred.

1. A write to control 0x033 increments control 0x03b. Control 0x03b starts
   at 0 and is read-only to the microcode.
2. The device lowers the count once, with
   `qcom_adreno_sqe_event_ts_complete()`, when an event issued with EVENT_CMD
   bit 4 has written its timestamp through the SMMU. A failed write lowers
   nothing. Lowering with nothing pending is a fault.
3. `CP_SQE_STAT` index 0x2a reads as 0 to the SQE. The device finishes a
   timestamp inside the SQE instruction that completes its event, so under
   the occupancy reading nothing is ever in flight when the SQE looks. Under
   another reading the idle value could be 1–3 and the loop would still exit;
   it could not be 4 or more, because the tablet completed its fences back to
   back on 2026-10-24.
4. The word is returned whole, so the microcode does consume the 28 bits
   that nothing establishes. This image uses only bits 15:12 at its one read
   of the index; the inspection script checks that shape, and an image that
   used other bits would be running on an invented value. The index is not
   answered for the host's indexed read, and no other index is answered at
   all, which keeps the invented bits away from the guest CPU but not from
   the SQE.

Alternatives kept open: an asynchronous pipeline would need the real
retirement point and in-flight values; a non-zero idle value would change
item 3 and possibly the reset value in item 1.

Two public crash dumps in Mesa's test data show `CP_SQE_STAT[0x2a]` as 0, but
they are an A618 and an A7xx GPU, so they say nothing about the A650.

## Tests

- `tb371fc/tests/test_adreno_sqe_event_ts_throttle.c` (CI, sanitizers, no
  firmware): a program written for the test follows the sequence against the
  real SQE core. Retired tuples never wait; four unretired ones hold the
  fifth until one is retired; the status field counts toward the limit and
  only bits 15:12 do; a retirement with nothing pending and a write of 0x03b
  fault.
- `tb371fc/tests/test_adreno_a650_native_ring_fence.py` (external SQE file):
  with the public image, UniXNU's own ring words consume the whole ring,
  write the supplied sequence number to the fence address and nowhere else,
  retire the one counted tuple exactly once and raise only CP_CACHE_FLUSH_TS.
  With the fence page unmapped the write fails, the tuple stays pending and
  no fence interrupt appears.

The timestamp execution in the device is the path first written for #143;
this change adds bit 4 and the retirement to it. An SQE that is running
still refuses migration.

## What a tablet run would add

UniXNU's `tb371fc-gpu-sqe=1` probe reads `CP_SQE_STAT` and looks for a
control-register mirror. A run would show the idle value of index 0x2a and,
if the mirror exists, of control 0x03b, and whether either moves between
fences. The samples come after boot, initialisation or a submit, so earlier
activity may already have changed the registers: a non-zero idle value has
to be checked against what preceded the sample and what the model expects at
the same stage, and a zero one is only consistent with the policy. Either
way the reset values stay to be verified independently.
