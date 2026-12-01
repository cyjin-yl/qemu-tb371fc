# A650 RPMh initialization configuration reference

This explicit profile records the finite configuration writes in the frozen
Linux 6.12.114 A650 `a6xx_gmu_rpmh_init()` path. It does not execute RSCC/PDC
sequences or provide a firmware, power, GPU, or display completion result.

Enable it with
`-M tb371fc,gmu-rpmh-config-reference=on,rpmh-profile=off`. The default is off.
This configuration reference requires `rpmh-profile=off`: the existing RPMh
`reference` and `file` profiles already own the same 64 KiB GPU RSCC window
for their GPU TCS model. The board rejects either combination before mapping
devices, preserving a single owner. The current component suite checks both
startup rejections without opening QMP or QTest protocols.
The option is fixed after machine creation. When off, neither new MMIO
responder nor the configuration device exists; the existing RPMh profiles
remain independently available.

## Why this range

[The compact native09 diagnosis](../evidence/gmu-rpmh-config/native09-offline.json)
binds the previous QEMU source/binary, original result and serial log, frozen
kernel function, generated register definitions, and actual DTB. The OS's five
code words match the frozen ELF. Its first failing store is
`a6xx_gmu_rpmh_init+0xd8`, `str w11, [x10]`, with value `0x01000000`.
Source plus the qualified DT gives the intended target `0x03de0010`.
This is an offline source/DT attribution, not a live virtual-to-physical
translation.

The diagnosis establishes the first store's failure. The remaining 18 writes
below are the source-intended A650 path, not an observed successful transaction
trace. The initializer performs no read, read/modify/write, or completion poll.
It precedes `clk_bulk_prepare_enable()` in the later resume path, so this
configuration-only model does not invent a firmware-clock prerequisite.

The old GMU has sparse AP ITCM/DTCM/CX/AO windows. Its M3 RSCC aliases target
system memory at `0x03de0000`; with `rpmh-profile=off`, there is no existing
responder there. In that profile the new single RSCC owner also serves those
existing aliases; it does not replace the native GMU or run the M3. Existing
GPUCC and SoC PDC windows do not overlap these two resources.

## Exact write contract

Both guarded resources are 64 KiB: RSCC at `0x03de0000`, and GMU PDC at
`0x0b290000`. Only aligned, 4-byte writes matching an entry's exact value
succeed. An incorrect value, width, alignment, offset, or any guest read returns
`MEMTX_ERROR`. The entire 8-byte transaction is delivered to the handler and
rejected before any latch changes; it is not split into accepted word writes.

The index is the immutable QOM mask-bit and string-word order:

| Index | Resource | Byte offset | Exact value |
| ---: | --- | ---: | ---: |
| 0 | RSCC | 0x010 | 0x01000000 |
| 1 | RSCC | 0x02c | 0x00000001 |
| 2 | RSCC | 0x038 | 0x00000000 |
| 3 | RSCC | 0x034 | 0x00000000 |
| 4 | RSCC | 0x040 | 0x00000000 |
| 5 | RSCC | 0x03c | 0x00000000 |
| 6 | RSCC | 0x048 | 0x80000000 |
| 7 | RSCC | 0x044 | 0x00000000 |
| 8 | RSCC | 0x400 | 0x00000000 |
| 9 | RSCC | 0x020 | 0x00004520 |
| 10 | RSCC | 0x024 | 0x00004510 |
| 11 | RSCC | 0x028 | 0x00004514 |
| 12 | RSCC | 0x600 | 0xeaaae5a0 |
| 13 | RSCC | 0x604 | 0xe1a1ebab |
| 14 | RSCC | 0x608 | 0xa2e0a581 |
| 15 | RSCC | 0x60c | 0xecac82e2 |
| 16 | RSCC | 0x610 | 0x0020edad |
| 17 | GMU PDC | 0x4520 | 0x00000000 |
| 18 | GMU PDC | 0x4500 | 0x80000001 |

Each entry can be written independently and repeated. The model records
accepted writes without requiring their order. Recording all 19 entries
creates no ready or completion event.

The STATUS0 entry accepts only the bit-24 configuration value. In particular,
bit 16 is not writable ACK storage. The five sequence words accept only the
listed constants; no arbitrary program is accepted or executed. PDC enable is
a recorded configuration request. The A650 `pdc_in_aop` branch skips the PDC
sequence/TCS program, and this model does not map `gmu_pdc_seq` at
`0x0b490000`.

Rejecting all reads describes this profile's limited contract. It does not
claim that the physical registers are all write-only. Later RSCC status and
GMU REQ/ACK handshakes remain separate unsupported work. A Linux
`GMU_STATUS_FW_START` software flag is not evidence of firmware completion:
the frozen driver can set it even after its firmware initialization poll fails.

## Read-only observation

The enabled device is `/machine/gmu-rpmh-config`, type
`qcom-sm8250-gmu-rpmh-config`. It is board-created and not user-creatable or
hotpluggable.

| Property | Type | Meaning |
| --- | --- | --- |
| reference-identity | uint64 | 0x47524331, explicit GRC1 reference identity |
| enabled-reference | bool | True because this device only exists when selected |
| valid-write-mask | uint64 | Bits 0–18 record accepted writes in the table order |
| latched-config-words-hex | string | 19 concatenated 8-digit lowercase hex words in table order |
| accepted-writes | uint64 | Successful transactions, including repeats |
| rejected-reads | uint64 | Rejected complete read transactions |
| rejected-writes | uint64 | Rejected complete write transactions |
| sequencer-execution-modeled | bool | Always false |
| ack-source-bound | bool | Always false |

Counters saturate at `UINT64_MAX`. System reset clears the latches, valid mask,
and access counters while preserving the immutable opt-in. A zero word with
its valid bit clear means no accepted write has been recorded; it is not a
claim about silicon reset values. Rejected accesses leave every latch, valid
bit, and accepted-write count unchanged.

The existing `/machine/gmu` gains a read-only `rpmh-config-reference` indicator.
Only the board's pre-realize C API can bind that flag. There is no independent
writable global/QOM property that can enable mappings while bypassing the
migration guard.

There are no new IRQ, DMA, timer, clock, firmware-ready, HFI, PLL, PHY, or
display-completion producers.

## Migration and snapshots

The enabled profile has no migration or snapshot contract. It installs an
outgoing migration blocker and fails `-only-migratable` admission. The existing,
always-present `tb371fc-gmu` VMState v2 also has pre-save and pre-load guards.
This covers genuine old incoming streams that contain the original GMU section
but have no knowledge of the new configuration device.

The guard flag is destination configuration and is not serialized. The original
v2 field list, field order, minimum/current versions, and post-load hook are
unchanged. The default-off profile adds no VMState section or responder.
Default-off wire compatibility still requires actual old-binary tests; these
source invariants alone are not a runtime qualification.

## Build and qualification evidence

The corrected production commit is
`f7c481a7f1a1a0896e56f7b3bd03866422b8ad5a`, with tree
`834f48033c075aadd3c81afbe8a10c8a2ca75f17`.
Its six production file identities are in the
[pre-build source manifest](../evidence/gmu-rpmh-config/production-source.json).
That manifest records its own freeze time; its pending-build flags are not the
later build result.

The three attempts remain separate:

| Attempt | Actual outcome | Evidence |
| --- | --- | --- |
| 01 | Configure failed before C compilation because the added offline setting could not supply the wheel build dependency. | [Original failed receipt](../evidence/gmu-rpmh-config/build01-failed.json) |
| 02 | Configure succeeded with the prior qualified download policy; compilation rejected the initial integer callback against QEMU's boolean VMState errp interface. | [Original failed receipt](../evidence/gmu-rpmh-config/build02-failed.json) |
| 03 | After the three-line boolean correction, configure and the requested aarch64 target completed; all 12 child commands exited 0 and were reaped without forced cleanup. | [Original completed receipt](../evidence/gmu-rpmh-config/build03-result.json) |

The [callback correction](../evidence/gmu-rpmh-config/bool-callback-correction01.json)
records the compiler diagnostics and exact diff. The actual declarations and
call sites require `false` to reject and `true` to permit a load/save.
No VMState field, field order, or version changed in the correction.

Attempt 03 reused only the isolated, unqualified output from failed attempt 02.
Its [exact build recipe](../evidence/gmu-rpmh-config/build03.py) reconfigured
against the corrected source, verified the source and dependency copies before
and after, and produced a separate read-only archive. The retained qualified
734/f262 executable was unchanged.

The completed build took 347.427179 seconds. Its executable is 70,687,664 bytes,
SHA256
`5851eeb90fca7c8323fc9f51720b604d11d85612469146c8831ea5eedc817eb2`.
The build output and archive have different inodes and identical content hashes;
the archive mode is 0555. Root review independently rehashed the archive and
rechecked the frozen source commit/tree, clean build clone and all six production
file hashes.

The [actual Python package list](../evidence/gmu-rpmh-config/build03-python-packages.json)
records the resulting build environment, including wheel 0.48.0, pip 25.1.1,
qemu.qmp 0.0.6 and meson 1.7.0. The retained configure log does not establish an
exact download URL, so no such URL is asserted.

### Compiled qualification

The same archived 5851 executable passed all three serial test groups. The
[original outer receipt](../evidence/gmu-rpmh-config/compiled-validation02.json)
binds the actual build, executable, fixtures, helpers, two genuine old binaries
and each raw result. All twelve input identities, including integer nanosecond
metadata, matched before and after.

| Group | Actual checks | Genuine old comparisons | QEMU processes | Rejected accesses | Original result |
| --- | ---: | ---: | ---: | ---: | --- |
| GMU configuration | 24 | 2 | 12 | 104 | [GMU result](../evidence/gmu-rpmh-config/gmu-qtest02.json) |
| Retained QFPROM word | 35 | 2 | 34 | 76 | [Word result](../evidence/gmu-rpmh-config/qfprom-word-qtest02.json) |
| Retained QFPROM legacy | 39 | 0 | 39 | 177 | [Legacy result](../evidence/gmu-rpmh-config/qfprom-legacy39-qtest02.json) |

All 85 QEMU processes were actually waited and reaped with their expected exit
codes. Expected startup and incoming-load rejections exited 1; normal cases
kept the strict acknowledged-quit contract. There was no forced cleanup.
The three fixture processes exited 0 and left no owned process-group members.
The tests issued no `cont` or RAM command and did not execute a Linux guest.

The GMU run accepted all 19 source-derived writes, then their identical repeats:
the valid mask was `0x7ffff` and accepted count was 38. Its 57 rejected writes
and 47 rejected reads left every latch, mask bit and accepted count unchanged.
The two wide writes whose halves could otherwise each match valid words were
rejected as complete transactions. Reset cleared the diagnostic epoch and
latches; a subsequent reverse-order sequence accepted all 19 entries.
No GMU IRQ raise or completion value was observed. Saturation at the 64-bit
counter limit is source-reviewed but was not exercised by this finite run.

The genuine old GMU executable was 734/f262. The default-off case migrated
new-off to old-off to new-off, and the existing v2 section rejected genuine
old incoming streams and snapshots when the new profile was enabled. All five
recorded comparisons of the paused/default-off GMU v2 payload matched the full
196,675 bytes, SHA256
`3b9267b6885042f189e040f5128801f94485e4b814dee15c920d04f4f461e8df`.
This establishes the exercised paused-state compatibility; it is not a test of
every non-default GMU state. The word fixture's separate genuine-old reference
was d860/1b12, before word mode existed.

The fixture used for this archived run was 38,457 bytes, SHA256
`88db8d11864a27840da73fd7fac3bc5490a5a222e93ccda4da525b8f94f7e82e`.
The [current fixture](../tests/test_gmu_rpmh_config.py) additionally checks
the conflicting RPMh profiles described above.
The [executed outer wrapper](../evidence/gmu-rpmh-config/compiled-wrapper02.py)
and [explicit binding](../evidence/gmu-rpmh-config/compiled-binding02.json)
preserve the bounded orchestration. It allows at most 600 seconds per group,
1800 seconds for the sequence, 1 GiB of output and 64 MiB of combined logs per
group, with a 32 MiB single-log cap. These are ceilings, not measured resource
use.

#### Preserved first fixture attempt

The first fixture attempt stopped after its first check, before any MMIO,
qtest, RAM or `cont` command. Its HMP memory-map string contained 900 CRLF
line endings; the original parser only recognized LF. The
[failed component result](../evidence/gmu-rpmh-config/gmu-qtest01-failed.json),
[failed outer result](../evidence/gmu-rpmh-config/compiled-validation01-failed.json)
and [actual QEMU cleanup](../evidence/gmu-rpmh-config/gmu-qtest01-cleanup.json)
remain separate. The sole QEMU exited 0 after an acknowledged quit and was
actually reaped without forced cleanup.

The [exact parser correction](../evidence/gmu-rpmh-config/compiled-parser-correction.diff)
adds optional carriage returns to two regexes. It preserves the strict AP
`memory`/root-`system` selection, unique FlatView requirement, and both exact
resource ranges/names. Six [pure parser checks](../evidence/gmu-rpmh-config/compiled-parser-checks.json)
covered the recorded CRLF response, equivalent LF response, old-parser failure,
duplicate AP view, wrong root and missing PDC resource. Production C was
unchanged. The corrected fixture and wrapper used new paths and the successful
run used a fresh output directory; no original attempt was overwritten.

### Native Linux observation

The completed native11 observation used the same four media02 inputs and
non-debug kernel command line as native09. The execution changes were the
archived 5851 executable, explicit `gmu-rpmh-config-reference=on`, and nine
read-only observations of the new device. The [bound plan](../evidence/gmu-rpmh-config/native11-plan.json),
[binding receipt](../evidence/gmu-rpmh-config/native11-binding.json) and
[actual preflight](../evidence/gmu-rpmh-config/native11-preflight.json)
separate the new compiled qualifications from the historical reference-word
selection.

The [original terminal result](../evidence/gmu-rpmh-config/native11-result.json)
records 240.308332 seconds of guest observation, stopped at the configured
deadline. Exactly one `cont` was requested and acknowledged; the final quit was
acknowledged, QEMU exited 0 and was actually waited and reaped, without forced
cleanup. The four inputs retained their exact integer metadata identities.
Their content hashes came from the qualified media-construction receipt; this
observation did not recompute a four-GiB rootfs hash. The
[host execution receipt](../evidence/gmu-rpmh-config/native11-host-execution.json)
records all four orchestration phases exiting 0 and being reaped.

The [compact observation](../evidence/gmu-rpmh-config/native11-observation.json)
binds the complete serial/QMP log identities, exact relevant serial lines,
read-only counters and input checks. It does **not** establish that Linux passed
the native09 GMU fault:

| Observed item | Actual native11 result |
| --- | --- |
| New GMU configuration reference | Enabled; valid mask, accepted writes, rejected reads/writes and all 19 latches remained zero |
| QFPROM word | Zero accepted or rejected word accesses |
| DP reference | Zero accepted reads/writes or resets |
| Both KTZ endpoints | Zero transmitted payload bytes and register writes |
| Both DSI hosts | Zero transactions; PHY-ready remained false |
| Userspace | Reached multi-user target and the Fedora serial login prompt |
| Fatal-event handling | No fatal event detected; the eight-second grace was not activated |

The serial log records primary KTZ initialization failing with `-ENXIO` at
guest time 113.789642 s, its probe returning 6 at 114.084566 s, secondary
registration at 114.170290 s, and panel probe deferral (517) at 115.257356 s.
Terminal HWEN-high and I2C-ready values do not establish admission at the
earlier failed transfer. This run therefore leaves the native configuration
path unexercised; its absence of a GMU fault is not evidence that the original
fault was crossed. The separate HWEN consumer-enable/settle change and its new
kernel/media cohort require their own completed qualification before the next
native display observation.

The serial login and systemd `graphical.target` messages establish userspace
milestones only. No frame, PHY readiness, GMU acknowledgement, firmware
execution or GPU readiness is claimed from this run.
