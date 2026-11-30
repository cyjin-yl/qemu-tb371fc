# B15 DSI integration component qualification

All seven component invocations passed their qualification criteria in one
serial run on 2026-11-30. The aggregate is `runtime/result.json`, SHA-256
`15bf83eb75bee3b51623244b2b17e07c7e79c464cf2b3daf98db829e9ff2b07f`.
No invocation was skipped or retried. Runtime took 215.23 seconds.

This package preserves the raw results, runner receipts, stdout/stderr,
available per-process cleanup records, original reset/PLL command records,
build/freeze receipts and controller records. It contains no QEMU binary,
operating system input, migration stream payload, screenshot or full protocol
log. Original stream hashes remain in their raw results and the summary.

## Candidate identity

| Item | Exact value |
|---|---|
| Production source | `5aed42114869f2fc63906529ad12ba9572e37ba2` |
| Production tree | `c78eefc42b027bf80697524f07f309de89df3388` |
| Frozen executable | `/work/qemu-completeness-9811-r3/qemu-system-aarch64-build15` |
| Executable SHA-256 | `e9193a31b5722ac392327697a5629ec11e1cb54dce8e79aabe42ad27e051c106` |
| Executable bytes | `70560592` |
| Build receipt SHA-256 | `e2acf8ff0800d8c0df367ecf1843fea4d5a4a15054037e5590ad276ae69c1595` |
| Frozen receipt SHA-256 | `584e6c8fa8db54a28a421965a05e6bbf2530e9f727052d6fb25bac5a1308dc5d` |
| Qualification driver SHA-256 | `5b3061ccdf4502347e999ba045843c03926f99407a67ab05a67ecef626a7a89e` |

The driver checked the actual Git tree, build receipt, watched source files,
read-only executable, original B10 executable and frozen B14 control before and
after execution. These identities remained unchanged.

## Results

| Invocation | Actual result |
|---|---|
| Candidate legacy reset | Two profiles passed, each before and after `system_reset`; two normal QMP exits |
| Genuine B14 legacy reset | Expected first RESET readback assertion failure; one normal QMP exit |
| Original DSI host | Core26 under ASan/UBSan, QEMU27 and genuine B10 comparison passed |
| Original DSI reset | All three original checks passed |
| Original DSI PLL | All36 checks, three completed migrations, two profile rejections and four corrupted-stream rejections passed |
| Original SPSS GLINK | All nine checks, three normal streams and five process cleanups passed |
| Original PR99 KTZ8866 | All20 checks on SE5/SE11, two real migration streams and five process cleanups passed |

The B14 comparison uses the real frozen executable with SHA-256
`8581807bf459ecefcd832bec076f907bc6c265bb96b5b0db38597099bbf5f52c`.
Its raw `runtime/legacy-reset-b14/result.json` deliberately remains
`passed=false`, with an empty profile list and terminal
`AssertionError: (0, True)` at `reset_attempt`'s first RESET readback. Its script
exited1. The qualifier accepts that exact behavioral failure only after checking
normal QMP quit, QEMU exit0, reap and EOF. The raw failure was not rewritten.

The candidate's corresponding fixture completed both the legacy-global and
strict-machine profiles. This demonstrates the intended reset-policy
difference while retaining strict-profile checks and enabled migration guards.
It does not establish the cause or resolution of a native Linux display stall.

The four original suite verdicts were retained. The host/core/header pins were
updated to the reviewed legacy-reset patch. KTZ uses the original PR99 fixture
from `f74b890fc5f95198f5d10be6a07c2d9b47ee2111`, Git blob
`a06955efe256934c8f72eeb4631ef7e055df0203`, without reduced assertions. The runtime
source closure is recorded in `runtime/fixture-manifest.json`: 22 Python modules
and nine data/production files from the exact candidate commit.

## Resources, instrumentation and cleanup

The job ran in the existing `qemu-tb371fc-dev` container without changing its
4CPU/4GiB limits, under the existing `agent-heavy --wait 600` admission mechanism
and visible tmux window `qualification15a`, initially pane `%2032`. The actual
container command applied nice10 and best-effort IO priority7. All64 sampled
QEMU processes had those priorities. Sampling is not claimed to be a complete
process event trace.

`ASAN_OPTIONS`, `LSAN_OPTIONS` and `UBSAN_OPTIONS` were absent. The host child
received `DSI_HOST_SANITIZERS=address,undefined`; the actual compile command,
successful26-check core output and empty sanitizer stderr are preserved in
`runtime/host/core-compile.json` and `runtime/host/core-result.json`.

The legacy, host, GLINK and KTZ fixtures provide22 raw cleanup records:20 normal
QMP-quit exits and two expected incoming-load exits1. They have no forced
termination. The original reset and PLL fixtures retain `CameraRig.close`,
which uses terminate/wait with an optional kill fallback; they do not supply
equivalent per-child QMP cleanup receipts. Their42 original command records
are included, and this package does not describe those suites as QMP-only.

The qualification driver used no fallback cleanup action. Independent read-only
inspection found none of its89 observed PID/start-time identities still alive,
and no QEMU matching both a qualified binary and this job's output path. The
host controller returned0 and reaped its `pct` client. The client PID and tmux
window were absent at final inspection. `independent-cleanup.json` records those
separate observations; no signal was sent by the inspector or controller.

## Scope and reproduction

This was component qualification. Some existing host/GLINK TCG probes execute
guest instructions; this run did not boot a native operating system or original
firmware. KTZ verifies digital I2C/latch state and does not model or attest analog
backlight output. GLINK does not attest a real remote firmware peer. No physical
panel, native userspace or secure-runtime success is inferred from these passes.

The original driver and controller bytes are in `scripts/`. They use fixed PVE,
container and repository paths and are operator-run records, not CI entry
points. The controller's one-use output namespace must not be replayed. Any
future invocation needs a separately reviewed new output path and actual build
pins. The original source tree and B14/v1 receipts were not modified.

`summary.json` is a derived index. Raw files under `runtime/`, `production/` and
`host/` retain their original bytes. The independent cleanup record is a local
serialization of explicit read-only observations. `manifest.json` lists every
other package file with its byte count and SHA-256; it excludes its own hash.
