# Same-window ICC trace observation in the artifact runtime

This change connects the existing explicit Linux trace-window selector to the
artifact runtime's prepare, build, run, independent checks and final retention.
It runs the same full-DT N32 consumer against the same QEMU 39d9 executable.
Firmware inputs remain off. The added observation does not change the kernel
configuration, a QEMU model, a clock table, an ICC aggregate or a device link.
The follow-up adds an authenticated configuration diagnostic from the existing
bundle bytes, so a tracefs setup failure can be interpreted without guessing
which tracing options were built into the selected Image.

## Fixed sources

| Role | Identity |
| --- | --- |
| Selector integration parent | QEMU 3cb777bcb0d2ba3f2e341195548a3d84ffe35724 |
| Configuration diagnostic parent | QEMU 75b93d581908e8185cbcf965cb9c47869ec5c736 |
| Executed QEMU model | 39d9bd999c5f126e6cd4b30dad0ec7a556c32c69 |
| Executed QEMU tree | c3938c3b73080e52f644af818f2959f4a8b1da5a |
| Linux runtime | 352a1478c7d5c772cb9a1ffe4b738bbff9d8dd64 |
| Linux runtime tree | 5844a09f79730e5d9d70ac50b03a38d596cee906 |
| Consumer | 608960 bytes, a35fe3b1d229fabe47be06657fe150c5ab500ee57b75f4e183a6ce7ef893af70 |
| PID1 C | 190788 bytes, d7d609c3cc51ce9a9f34d953f74e9741f4c871293761aa477b1c9ac0caadcd9f |
| Decoder | 30624 bytes, ff6aed71334b7a474cf0633ab24ffb77266bdecfb72207e467e4ccc44cf784bc |

The outer fixed commit/tree and source map authenticate these actual files.
The ordinary inventory updates the changed consumer, C, workflow and old test
pins. The existing firmware inventory updates its helper, bridge and bridge
test pins, but is still read only with the firmware selector. The additional
trace inventory contains the decoder, its owned test and its short Linux
document, and is read only with the trace selector.

The old 72 outer methods do not call the historical C projection function.
Their Linux runtime fixture imports the Venus observer module and uses only
its transcript and old_receipts builders. The projection's import of
test_l3_icc_trace_window is inside the projection function. The old off fixture
therefore needs no additional copied source or widened runtime inventory.
The new trace fixture explicitly copies and authenticates its decoder.

Linux normal-push run 49074942068 separately completed 517 ordinary and
517 optimized host tests, including the new 28 trace methods, the corrected
historical mutation case and the full parent/default/off/on C compile checks.
That result establishes Linux host fixture and compile behavior. The first
outer normal-push run, 49077071615 at 75b93d, then passed its 191 host checks
(5 + 15 + 9 + 81 + 81). Its actual guest retained the original strict L3
failure: sequence 0, domain 0, expected index 1 and actual index 3. The complete
old validator reproduced that failure and final retention completed.

The new child retained an authentic unavailable observation: stage
mount-tracefs, rc -19, setup_done 0 and marker_writes 0. Its 31 empty role
placeholders retained rc -125; those placeholders are not 31 independent
failed reads. The raw capture and producer status remain unchanged. That
workflow did not report the selected CONFIG_TRACING or related values, so the
actual configuration remains unknown pending this diagnostic's normal run.
An ENODEV setup result alone does not establish a particular Kconfig value.

## One explicit selector

The wrapper accepts --l3-icc-trace-window for prepare, finish and stage-public.
The workflow passes the same choice to the original Linux build and run CLIs.
Selection requires the existing complete native Venus, VIDEOCC, MDSS and
memory-input/extraction chain. Off rejects orphan trace fields and adds no
decoder, trace-output or extra source-inventory reads.

The workflow sets L3_ICC_TRACE_WINDOW to true and
NATIVE_VENUS_FIRMWARE_INPUTS to false. Each phase parses the exact literal
true/false selector. It neither acquires firmware nor selects another QEMU
executable. The original full DT, N32/four headers, 184 checks, strict CPU/L3
rules, seven descriptor roles, 600-second timeout and 64 MiB observation
limits remain in place. Trace selection is not a QEMU command argument.

| Phase | Trace fields and work |
| --- | --- |
| Prepare | Fixed trace configuration and bounded authenticated kernel-config projection; no compiled init, capture or producer result |
| Build | Configuration and actual compiled init identity |
| Launch | Those two fields plus the initial five-role input capture |
| Run | The same fields plus the bounded retention/observation result |
| Seven existing children | Propagate the selector through their real initial and final payload checks |
| Independent trace child | Re-decode the original normal serial and compare the already retained outputs |
| Whole finish | Recheck trace originals inside the original protected final-retention block |

The five captured roles are the actual C, decoder, init, original build.json
and selected inputs/initramfs.cpio.gz. Firmware off and on use the same selected
archive role. The trace binder calls the production Linux compile/input binder
and capture verifier, checks the phase shapes and fixed source map, and compares
each original launch/run capture with the current named-file observation.
Each capture has identity plus seven exact stat fields: device, inode, mode,
link count, size, mtime and ctime. Direct regular files must have one link.

## Authenticated configuration diagnostic

Only the selected trace path adds
l3_icc_trace_window_kernel_configuration. Its schema is
tb371fc-l3-icc-trace-kernel-configuration-v1. Prepare derives it from the same
raw["config"] returned by the existing complete bundle reader after the Image
IKCONFIG binding. The independent trace child derives it again from that same
payload path and compares it with prepare. Whole finish repeats the comparison
inside the protected final block after reproducing the original strict error.
The projection never opens another config pathname or substitutes a new reader.

The retained public config is pinned to 297210 bytes and SHA256
f183bc48637d4263b74f0fe05abd6ba757f4f120b02e4d5552442f03f1a23bc3.
The result carries that original config_identity and exactly 42 named fields.
Each field records present, value and explicit_disabled. A missing declaration
is {present:false,value:null,explicit_disabled:false}. Both a canonical
"# CONFIG_X is not set" line and CONFIG_X=n record an explicit disabled value:
{present:true,value:"n",explicit_disabled:true}. Values y and m are recorded
without inferring availability. The existing bounded ASCII configuration
parser rejects duplicate recognized keys and incomplete input; the projection
accepts only absent or literal n/m/y for this bool/tristate inventory.

| Fixed CONFIG_ names, with the prefix omitted here | Purpose of the diagnostic |
| --- | --- |
| TRACING, FTRACE, ENABLE_DEFAULT_TRACERS, GENERIC_TRACER, EVENT_TRACING, TRACEPOINTS, NOP_TRACER, RING_BUFFER, TRACE_CLOCK, CONTEXT_SWITCH_TRACER | Trace and event selection |
| TRACING_SUPPORT, TRACE_IRQFLAGS_SUPPORT, STACKTRACE_SUPPORT, STACKTRACE, IRQ_WORK, BINARY_PRINTF, GLOB | Fixed tracing support dependencies |
| NEED_TASKS_RCU, TASKS_RCU, TASKS_RCU_GENERIC, PREEMPTION, PREEMPT_AUTO | Conditional RCU selection context |
| INTERCONNECT, INTERCONNECT_QCOM, INTERCONNECT_QCOM_OSM_L3, ARM_QCOM_CPUFREQ_HW | The selected ICC and CPUFreq path |
| FUNCTION_TRACER, FUNCTION_GRAPH_TRACER, DYNAMIC_FTRACE, FTRACE_MCOUNT_RECORD, STACK_TRACER, FTRACE_SYSCALLS | Function and syscall instrumentation context |
| KPROBE_EVENTS, UPROBE_EVENTS, BPF_EVENTS, KPROBES, HAVE_REGS_AND_STACK_ACCESS_API, PERF_EVENTS, MMU, ARCH_SUPPORTS_UPROBES, BPF_SYSCALL, UPROBES | Probe and event dependencies |

The helper uses the existing parser and already authenticated bytes.
A private default-false projection request is used only by the trace child's
initial/final checks and whole finish's protected final check. The seven older
children keep their existing proof shape and do not depend on this new field.
Build, launch, run and the Linux producer observation do not receive the
projection. Missing or inconsistent claims fail the selected diagnostic;
a late config mutation still fails the original complete-bundle retention gate.
Neither failure can replace an already reproduced strict L3 error.

The projection's actual pretty JSON field envelope, including its newline, is
limited to 16 KiB. It also counts toward the existing child's final 128 KiB
limit after completed_utc is added. configuration_changed,
kernel_event_availability_proven, runtime_qualified, strict_l3_qualified and
qualified remain false. No y value is required for success of this descriptive
check; absent or explicitly disabled entries are useful diagnostic evidence.
Actual tracefs mounting, event files and capture status remain separate runtime
observations. No kernel config, producer profile, model or source pin changes.

## Original normal serial and existing outputs

The independent child requires the original normal QEMU exit, the original
observation_snapshot_identities serial entry and the producer's
l3_icc_trace_window_result.serial_capture. That last field is the receipt from
the FD that produced the normal snapshot. A fresh read must match its bytes
and all seven stat fields. A capture_error is a failed deferred lifetime check,
not permission to capture a replacement identity.

Timeout, nonzero exit, a missing normal tuple, a failure-only serial file or a
same-byte inode replacement cannot supply this observation. The child retains
runtime_fd_inode_independently_reverified=false: comparing a retained original
FD declaration does not reopen the producer's closed runtime descriptor.

The fixed decoder runs on those authenticated serial bytes. The child compares
both decoded outputs with the existing l3-icc-trace-window.wire and
l3-icc-trace-window.txt, then reconstructs and compares the complete expected
producer result, including its original output_capture. It never calls the
Linux retainer that creates outputs with O_EXCL and never rewrites those files.

The child rechecks the original JSON receipts, full selected payload and
headers, source inventory, selected archive, original serial capture and both
outputs before completion. Whole finish repeats the final five-role,
serial and output check after the old independent children, complete strict
validator and remaining payload verifiers. A late failure is retained as
finish_verification_error while the original reproduced strict error is raised.

## Observation scope and budgets

The Linux capture surrounds three preparation windows and six transition
windows with eighteen markers. ICC work may execute on a worker TID and
continue across a marker; a frequency getter is not an ICC completion barrier.
The decoder pairs the complete instance stream before classifying windows.
A window may contain zero, one or multiple calls. It preserves pending,
ambiguous and crossing groups, signed return values and other-path competition.

Timestamps are rounded microseconds from the selected guest global trace clock.
They are not reconstructed nanoseconds or aligned with QEMU MMIO timestamps.
Cross-CPU equal displayed timestamps cannot establish ordering, including at
the outside of either window boundary. No observation grants ICC causality,
global synchronization, provider synchronization, strict L3 success, firmware
loading, native probe completion, physical behavior or a complete guest pass.

Unavailable tracefs/events, loss, missing returns and incomplete correlation
remain finite diagnostic results. A complete transport may have
diagnostic_available=true and observation_complete=false. The old strict
failure remains a failure with its original message; an otherwise successful
whole run must also complete the newly selected observation.

| Item | Limit |
| --- | --- |
| Shared trace input proof | 16 KiB pretty JSON |
| Authenticated kernel-config projection | 16 KiB actual pretty JSON field envelope plus newline |
| Independent trace child | 128 KiB actual pretty JSON envelope plus newline |
| Wire / trace text | 128 KiB / 16 KiB |
| Selected gzip / normal serial | Existing 128 MiB / 64 MiB |
| Public staging aggregate | Existing 160 MiB |

The independent report holds no raw wire or trace text. The complete parsed
observation appears only in its own child; old children retain the bounded
input proof. The report budget is checked again after main adds completed_utc,
using the actual final envelope. An oversized result becomes a finite failure
record and does not overwrite the original strict error.

With firmware off, the workflow uploads the two exact new output paths.
With firmware and trace both on, stage-public adds only the named result JSON
and two bounded text files to the existing typed list. Off leaves the original
sixteen-name list unchanged. The original archive/firmware exclusions, stable
single-link reads, total budget, final complete directory/copy checks and
successful-staging-only upload remain required.

## Owned validation

Nine new methods compose the existing full N32 fixture, taking the suite from
72 to 81 methods in both ordinary and optimized mode. They run the real
production input binders, decoder, retainers, command/descriptor guard, old
strict validator and staging functions on explicitly owned data. They cover
all eight independent children, phase mismatch, off reads, the original FD
receipt, failure-only serial, unavailable/loss/nonzero-return/crossing
observations, zero/multiple calls, late bytes/inode/link changes, final UTC
budgeting, strict-error priority and post-copy staging mutation.

An existing-output positive forbids a Linux output-retainer call. Late whole
finish cases first let the trace child complete, then use the real old strict
validator before replacing the selected gzip or an output inode; the protected
final gate must reject the changed original without replacing the strict error.
Firmware combination uses the existing conspicuously synthetic private
acquisition continuation; the fixed public admission table is unchanged.

The 81 methods above passed in ordinary and optimized mode in the fixed parent
run. This configuration follow-up preserves all 81 method bodies byte for byte
and appends six independent owned methods, making 87 per mode. The new cases
exercise literal missing/n/y/m values and exact budgets, a coherent Image
identity with a real IKCONFIG mismatch, prepare/child comparison, untouched
unavailable producer status, malformed or missing claims, config mutations
after the real strict validator, and the off path's absence of new projection
or capture calls. The existing final completed_utc budget gate remains active.

The configuration follow-up's 87 methods passed in both modes in the fixed
parent run. These fixtures do not run QEMU, compile the C fixture again, access
live tracefs or devices, read actual firmware, or establish that the selected
kernel supports the events.

## Finite memory extractor errors

The memory child independently decodes the same original normal serial bytes.
The fixed Linux decoder can reject an explicit extractor error with the code
`extractor-reported-error`. Previously, outer finish retained only the exception
type and that code as its message. It discarded the decoder's finite stage,
return code and physical-line identity. The parent failure's stage and return
code remain unknown; this change does not reconstruct that historical record.

Only an exception of the exact `TransportError` class from the decoder loaded
after its fixed source identity check can add `error.transport`. Its exact
five-key object is `code`, `physical_lf`, `record_identity`, `stage` and `rc`.
The stage is restricted to `mount`, `read_all` or `empty`; rc is an actual
signed-64-bit integer. The physical line number and two-field bytes/SHA256
identity are bounded. The identity includes the original LF, any preceding CR
and any accepted printk prefix. The original line, path, address and hex
payload are not included. The actual pretty JSON field envelope plus newline
must fit in 1 KiB.

The `read_all` stage still combines open/retry-sleep/read/limit/close failures
from the existing C helper. Its rc alone does not identify a particular syscall.
Other decoder errors keep their original type/message without a new projection.
Malformed details, an unrelated exception with a details attribute, or a
subclass cannot acquire this additional diagnostic or replace the original
failure.

The memory child's verification and diagnostic-availability flags remain
false on this path. No snapshot is manufactured, no serial is reacquired as a
substitute, and no final-retention, runtime or causal qualification is granted.
The selected memory completion gate and the reproduced strict L3 error retain
their original order and failure behavior.

This follow-up preserves the prior 87 method bodies and order, and appends
four owned methods for 91 per mode. They exercise the real decoder's three
extractor stages and finite integer/line identities, its other rejection
categories, forged or malformed details after a real decoder exception, and
the real whole-finish strict validator followed by the unchanged selected
memory failure gate. The new methods are authored and unexecuted until their
normal CI runs. The existing workflow, Linux source pins, C, decoder, runtime
selectors and all acceptance predicates are unchanged.
