# B16 fixed-PS integration: retained 16a failure and completed 16b qualification

The canonical [raw aggregate](runtime/result.json) records **8/8 expected
verdicts passed** on frozen B16 in 494.999899 seconds. The source is
`dc52cafc008eeba1d3e1389970a3f7b6e8529d02`, tree
`bc64f4d0e363bed62c74bc55d0261dfb2a9758a1`; the 70,595,672-byte executable has
SHA-256 `d402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd`.
Its fixed PS merge and subsequent CI wiring are separate from the unmerged DIO
work. Build and freeze originals are in [production/](production/).

## Actual component results

| Invocation | Actual result and limit |
| --- | --- |
| Legacy software reset, B16 | Both explicit profiles passed initial and post-system-reset rounds. |
| Genuine B14 negative control | Script exit 1 at the exact RESET readback `AssertionError: (0, True)`; [raw result](runtime/legacy-reset-b14/result.json) remains `passed=false`. Only its expected-negative wrapper passes. |
| Canonical DSI host | 26 core checks with ASan+UBSan, 27 actual QEMU checks and one genuine B10 incoming-stream comparison passed. The small AArch64 TCG guest authored its own packet and host programming; host MMIO/packet/IRQ injection was zero for that proof. |
| Retained reset | All 3 original checks passed. |
| Retained PLL | All 36 checks, 3 completed migrations, 2 exact profile rejections and 4 corrupted-stream rejections passed; 8 stream digests are retained in the raw result. |
| SPSS GLINK | All 9 original checks passed; three serialized stream records do not establish a remote secure peer or firmware readiness. |
| KTZ8866 | All 20 original checks passed, including its real translated GENI transfers and existing migration cases; no analog display output is claimed. |
| PS5169 | All 11 original checks passed, including terminal-prefix recovery and matching-profile idle migration. The handoff is synthetic, revision `0xbeef`; no physical USB/DP/AUX function is claimed. |

The original driver SHA-256 is
`9e30cbe0ce53d1974dfe614134c4070d5d7e905787a7410ea62847c15e9da7db`.
Its 32 fixture inputs and all 49 recorded build-source hashes were unchanged
before and after execution. The fixture manifest and driver are byte-identical
to failed 16a. `ASAN_OPTIONS`, `LSAN_OPTIONS` and `UBSAN_OPTIONS` were unset;
only the host suite receives `DSI_HOST_SANITIZERS=address,undefined`. No original
assertion, expected-negative predicate or fixture lifecycle was changed.

## The failed attempt is preserved

[attempt16a/](attempt16a/README.md) contains all **154 original files**, including
its original manifest
`f1111981e3a512a79713a1827544c7e1f8d1b5e23b7ab00c9176102c43fb7d3a`.
It remains failed: PLL reached 30/36 checks, then the `-incoming defer` target
for `reject-profile-on_to_off` reported `qemu_thread_create: Resource temporarily
unavailable` before its QMP greeting or a `migrate-incoming` command. The prior
development container had reached its 768-PID cap; its retained observations
also record many unrelated zombie processes. The PID peak and limit-event
readings were cumulative observations collected after the failure. There was
no pre-failure event sample, so their full counts are not attributed to this
run. No unrelated process was signaled,
no existing container was restarted, and no resource limit was raised.

16b ran the same frozen executable and fixtures in a new init-managed container
at the same 4 CPU / 4 GiB memory / 6 GiB total memory+swap / 768 PID limits.
The [original environment preparation](environment/README.md) pins the existing
SSD image and two read-only SONAME libraries from a fresh clean provider image.
The source tree, executables and root filesystem were read-only; only the owned
`/work/c16b` parent and the configured temporary filesystems were writable.
The read-only library closure differs from the old development container, so
this is a controlled clean-environment qualification, not proof that every
environment variable or installed package was identical. The environmental
failure is not relabeled as a production model fix.

The actual PID peak was **100/768**, with PID-limit event delta zero. Memory
peaked at **2,765,516,800/4,294,967,296 bytes**, with zero memory-limit or OOM-event
deltas. `memory.swap.current` was zero in both endpoint samples; peak swap
use was not recorded. These values come from [the container receipt](container/container-result.json).

## Lifecycle evidence

[independent-cleanup.json](independent-cleanup.json) indexes the original
receipts. There are 27 explicit QEMU cleanup receipts: 25 acknowledged QMP
quit/reap exit-0 paths and two expected incoming-rejection exit-1 paths, all
actually waited and reaped without forced cleanup in those receipts. The
retained reset/PLL fixtures still use their original `CameraRig.close`
terminate/wait behavior; their 2/40 command records are not relabeled as
per-process QMP-only cleanup.

Read-only sampling observed 64 QEMU identities, all at nice 10 / IO best-effort
priority 7. Sampling is not a complete event trace. After the driver returned,
a separate namespace scan found none of the 96 known observed process
identities and no processes other than container init and its wrapper.
The driver, Docker attach client and host PCT client each actually waited and
reaped exit 0. The container then exited naturally with code 0, was removed by
normal non-force Docker removal after owner/token checks, and exact inspection
confirmed absence. The host-owned PCT PID and visible tmux window were also
absent. The wrapper layers sent no signals.

The original lifecycle receipts are [container result](container/container-result.json),
[Docker launcher result](container/container-launcher-result.json),
[host controller result](host/controller-result.json), and
[host independent absence](host/independent-cleanup.json).

## Reproducibility and boundaries

[scripts/](scripts/) contains the exact reviewed driver, three wrappers and
final plan, with their original script manifest. They use fixed PVE/CT paths,
explicit source/binary/build/freeze pins, an exclusive output namespace and
the existing agent-heavy admission. They are historical execution artifacts,
not additional CI entry points. The environment package preserves its earlier
`qualification_executed=false` and absent-output observations as historical
preflight facts; they are not rewritten after this run.

All collected raw JSON and small runner stdout/stderr files retain their
original bytes. Migration files, QEMU executables, library binaries and generated
guest executables are omitted; their original recorded hashes remain in the
receipts. No native Linux or Android OS, physical board, original secure
firmware, or new disk A/B snapshot experiment was run by this qualifier.
Native09 serial acceptance and any strict 80-module verifier have separate
evidence. Component success does not establish PHY lock in a native boot,
panel packets, a visible frame, or USB/DP link operation.
