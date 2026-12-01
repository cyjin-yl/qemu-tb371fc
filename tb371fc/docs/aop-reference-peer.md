# Explicit reference AOP QMP peer

## Select the profile

`-machine tb371fc,aop-profile=reference-qdss-vote` creates
`/machine/aop-peer`. The default `aop-profile=none` creates no peer.
The existing [message SRAM](aop-msgram.md) remains ordinary writable,
migratable RAM. Its default cold-zero/reset-retention behavior is unchanged.

This profile implements a QMP transport and two logical clock votes. An
additional explicit option enables the image load-state service below. It is
not captured AOP firmware, a complete clock controller, a trace engine, or a
physical frequency/power model. A passing native mailbox/clock probe would
establish only this transport/service boundary.

## Reference initialization and actual routing

The captured 4 KiB SRAM at `0x0c300000` and IPCC at `0x00408000` are reused.
The peer accepts only APSS client 8 -> AOP client 0, signal 0. It replies
through `qcom_ipcc_receive(0, 0)`; existing masking, pending, clear, migration,
and the board's real GIC SPI 229 connection remain in effect.

Descriptor offset zero contains MAIL magic `0x4d41494c`, version 1, features
zero, AOP link UP and initially disconnected channels. The reference assigns
two 0x100-byte mailboxes, including each length word: AOP at offset 0x100 and
APSS at offset 0x200. These mailbox sizes/offsets are deliberately chosen
reference inputs, not a capture of the tablet's firmware state. The peer
rejects modified geometry rather than trusting guest-controlled offsets.

The reference waits 1,000 virtual ns after an actual doorbell. Repeated
doorbells coalesce without postponing that deadline. This delay only exposes
a deterministic asynchronous boundary; it is not an AOP timing measurement.

## Link, channel and message semantics

The peer owns AOP link/channel state and ACKs of APSS state. The guest owns
APSS link/channel state and ACKs of AOP state. Internal phase is independent
of guest-writable SRAM ACK bytes:

1. APSS must acknowledge the AOP link and publish its own UP link before a
   doorbell causes the peer to acknowledge APSS link UP and notify IPCC.
2. An APSS channel-UP request opens the AOP channel and generates a notification.
3. A subsequent doorbell after APSS acknowledges AOP channel UP causes the
   APSS channel ACK. Completing this handshake does not consume a prematurely
   staged packet.
4. Only a connected channel with a new doorbell may consume a message.
   Payload publication precedes its nonzero 32-bit length. Length must be a
   multiple of four, fit the APSS mailbox, and contain a NUL terminator.
5. A supported command updates its logical vote (and, for clock votes, its
   named GPIO output) before the peer clears the APSS length and notifies IPCC.

The two supported resources are `qdss` and `qdss_ao`. Each independently
accepts the exact driver command `{class: clock, res: RESOURCE, val: VALUE}`
with VALUE 0 (off) or 1 (dynamic vote). They are votes, not Hz. There is no
invented frequency map or arbitration between these two resource names.

The vendor driver sends a 96-byte stack buffer; bytes after its first NUL
may be nonzero. The upstream driver sends a 64-byte zero-filled buffer.
The peer therefore parses only the command before the first NUL within the
published length. It copies a bounded local snapshot before validating and
parsing, so concurrent guest SRAM writes cannot invalidate the NUL check.
Trailing bytes are padding, never a second command.

Unknown classes, resources, values (including unimplemented known levels
2..7), additional keys, alternate syntax, missing NUL, invalid lengths,
modified descriptors and disconnected-channel packets remain unconsumed.
They do not generate a new completion IRQ. `last-error` and
`rejected-requests` record the refusal; `-d unimp` logs its category without
dumping payload contents. The guest's own timeout cleanup may clear length;
that is not an AOP acknowledgement.

## Optional image load-state votes

Add `-global qcom-aop-qmp-reference.image-load-state-reference=on` to the
explicit reference profile to enable the six exact commands
`{class: image, res: load_state, name: RESOURCE, val: VALUE}`. `RESOURCE` is
`adsp`, `cdsp` or `slpi`; `VALUE` is `on` or `off`. The option defaults to off,
so the existing QDSS-only profile still refuses every image command. It does
not create a peer when `aop-profile=none`.

Linux's `qcom_q6v5` driver sends these 64-byte, zero-padded requests during
remote-processor preparation and releases a vote during cleanup. In the
native Linux 6.12.114 run that motivated this change, the mailbox timeout
occurred in this step before PAS authentication/reset and the remote ready
wait. This service acknowledges the load-state vote through the existing
SRAM/IPCC transaction. It does not authenticate firmware, execute a DSP,
change physical power, publish an SMEM ready state, or raise a DSP ready IRQ.
Advancing past the mailbox request therefore requires a separate native run
to establish the next observed boundary.

Read-only QOM properties `adsp-load-state`, `cdsp-load-state` and
`slpi-load-state` expose the three independent accepted votes.
`image-accepted-messages` counts successful image requests, which also count
in the transport's `accepted-messages`. Repeated on/off requests are distinct
transactions; repeated doorbells with an already cleared length do not replay
one. Image requests never alter QDSS votes or their GPIO outputs. Unknown
images, extra keys, alternate values and malformed packets remain unconsumed.

Reference reset clears these votes and their counter. A channel close retains
them. Peer VMState version 2 appends the enabled-mode marker, votes and counter;
both directions of an enabled/disabled mode mismatch fail destination load.
The loader initializes absent image fields for device-state version 1 and
requires the destination service to be disabled. This compatibility handling
is not a claim that arbitrary older whole-machine streams are compatible.

The transport does not invent an error-response wire protocol. This limited
service deliberately leaves unsupported requests to the guest timeout path.
A preexisting IPCC interrupt also cannot establish success: the mailbox
length and the actually updated service state are the relevant evidence.

## Outputs, reset and migration

The read-only QOM properties `qdss-vote` and `qdss-ao-vote` match the
corresponding named GPIO outputs. They represent accepted off/dynamic votes.
There are no QDSS frequency or trace consumers in this board yet. Further
devices must consume these outputs before their behavior can be attributed
to the votes. `accepted-messages`, `notifications`, `state`,
`work-pending` and `notification-pending` provide transport observations.

A channel/link close prevents consumption but retains the last accepted
votes. Reference reset clears the votes, cancels pending work, and resets the
64-byte descriptor plus both reference mailboxes. Other SRAM bytes survive.
These are explicit reference reset/retention conventions. They do not change
the peer-absent SRAM behavior or claim silicon power-domain semantics.

A failed IPCC insertion (for example, a full sparse pending table) leaves an
outstanding notification and retries after 100,000 virtual ns. A retry never
reexecutes the command. Notification state, phase, votes, counters and virtual
timer migrate; SRAM and IPCC retain their existing migration machinery.
The always-present SRAM device carries a fixed migration configuration marker.
For source and destination running this same binary, both directions of a
none/reference profile mismatch must fail, including migration into a
destination that has an extra peer device. The marker is set only by the
board before realization and cannot be changed through QOM. Cross-version
migration is unsupported: older raw-SRAM builds (including 79d7e978) did not
emit this marker, so these checks do not establish their mismatch rejection.
All peer RAM writes mark the SRAM dirty. Post-load restores outputs and the
timer only: it never rewrites a descriptor or reads SRAM before RAM migration
has finished.

## Source evidence and remaining uncertainty

The following pinned primary sources establish the guest-visible protocol
and command vocabulary. They do not provide the tablet's AOP firmware image,
physical mailbox initialization, clock frequencies, analog behavior or timing.

- [Qualcomm vendor msm_qmp.c at a70fac8a](https://github.com/aosp-mirror/kernel_msm/blob/a70fac8a1606e46484717ac9f39f3348d4b47e6e/drivers/mailbox/msm_qmp.c):
  descriptor layout, bidirectional state/ACK transitions, payload publication,
  length-zero completion and separate lower-level doorbell completion.
- [Qualcomm clk-aop-qmp.c at a70fac8a](https://github.com/aosp-mirror/kernel_msm/blob/a70fac8a1606e46484717ac9f39f3348d4b47e6e/drivers/clk/qcom/clk-aop-qmp.c):
  blocking mailbox client, fixed 96-byte packet, QDSS proxy prepare vote and
  the qdss/qdss_ao resources.
- [Qualcomm clock binding at a70fac8a](https://github.com/aosp-mirror/kernel_msm/blob/a70fac8a1606e46484717ac9f39f3348d4b47e6e/include/dt-bindings/clock/qcom,aop-qmp.h):
  OFF=0, DYNAMIC=1, and the additional unimplemented performance levels.
- [Upstream qcom_aoss.c at 141b164b](https://github.com/torvalds/linux/blob/141b164bbe186423e295b139e40e8e2d11cf1341/drivers/soc/qcom/qcom_aoss.c):
  independent link/channel handshake and 64-byte QDSS off/on requests.
- [Linux v6.12 qcom_q6v5.c](https://github.com/torvalds/linux/blob/v6.12/drivers/remoteproc/qcom_q6v5.c)
  and [qcom_q6v5_pas.c](https://github.com/torvalds/linux/blob/v6.12/drivers/remoteproc/qcom_q6v5_pas.c):
  exact image load-state command, on/off lifecycle and ADSP/CDSP/SLPI names;
  the implementation was also checked against the actual 6.12.114 build source.
- [Captured geometry](../evidence/aop-msgram-20261123/geometry.json):
  public allowlisted SRAM and IPCC route fields. No firmware mailbox size,
  offset or clock frequency is inferred from this inventory.

Native production-kernel tests must still distinguish removal of a transport
timeout from full AOP functionality. Other AOP services, performance levels,
remote-originated messages and real QDSS execution remain unsupported.

## Acceptance gate

Run `python3 tb371fc/tests/test_aop_reference.py --qemu /path/to/qemu-system-aarch64
--out /tmp/aop-reference-test` with a fresh short output directory.
The independent public gate requires exactly 30 unique passing groups:
20 compiled-device protocol/service/IRQ checks, six completed two-process
migrations, two profile-mismatch migration rejections and two profile checks.
Subcases inside a group are reported as such and are not added to the group
count. The existing ten-check raw-SRAM gate remains separate.

The six completed migrations cover idle votes/GPIO output restoration, a
message with one virtual ns left, a pending link negotiation, an unconsumed
unknown command, a masked real IPCC reply and a notification retry while the
IPCC pending table is full. The two expected failures require a nonzero
destination exit plus the SRAM device's load-failure diagnostic with the
specific expected source/destination 0/1 inequality. They are recorded
separately as rejected attempts, never counted as completed migrations.

The tests observe actual named vote GPIO outputs where needed. They never
intercept the IPCC IRQ; those cases inspect the real GIC pending state.
QTest drives registers and shared RAM directly and does not execute the
vendor CPU driver. Native driver validation remains a separate requirement.

The independent opt-in image gate is
`python3 tb371fc/tests/test_aop_load_state.py --qemu /path/to/qemu-system-aarch64
--out /tmp/aop-image-test`. Its 13 groups cover seven protocol/state/IRQ cases,
default-disabled refusal, three completed two-process migrations and two
enabled-mode mismatch rejections. The migrations preserve accepted votes,
a pending request with one virtual ns remaining and a masked real IPCC reply.
This gate leaves the original 30-group QDSS and ten-group raw-SRAM gates intact
and runs as its own public workflow step.

## Read-only production-kernel observation

Add `--observe-aop-peer` to `tb371fc/scripts/diagnose_kernel.py` together
with an explicit `aop-profile=reference-qdss-vote` machine option. The
diagnostic stops the guest and stores the observation under `aop_peer`
in its existing `diagnostic.json`. The kernel, QEMU and supplied DT hashes
remain part of the surrounding diagnostic.

The observer uses only QMP `query-status` and `qom-get`. It checks a
stable stopped state before and after reading all nine peer properties:
state, accepted/rejected counters, last-error, both votes, notification count,
pending work and pending notification. Boolean fields must be booleans;
counters must be nonnegative uint64 integers, with booleans explicitly rejected
as integers. Unknown states or missing QOM fields make the result inconclusive.

| Verdict | Required evidence |
| --- | --- |
| `reference-exchange-observed` | Connected peer, a positive accepted-command counter, a positive notification counter and no outstanding completion notification |
| `reference-exchange-not-observed` | Complete, well-typed stopped snapshot that does not meet those conditions |
| `observation-inconclusive` | Missing device/property, malformed data, an unstable/running guest, wrong profile or no completed observation point |

The notification counter includes handshake traffic. A pending completion
therefore prevents an observed verdict even when the notification total is
positive. A current off vote does not erase evidence of earlier supported
commands. This observer establishes a reference model exchange; it does not
prove a particular guest function's return value or that the guest handled
the delivered IRQ. It always states `aop_firmware_executed=false`,
`android_boot_passed=false` and `guest_memory_written=false`.

Fourteen unit-test methods cover the classifier and diagnostic option guard.
Those tests use monitor fixtures and are not production-kernel execution
receipts. A native diagnostic must provide the separate actual QMP snapshot.
