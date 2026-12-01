# B16 component qualification: retained failed attempt 16a

This attempt **failed**. All eight component invocations ran; seven met their
expected verdicts, while the PLL fixture exited before completing its 36 checks.
The raw failure remains unchanged. This package is the evidence for that
attempt, not a replacement successful result or native Linux acceptance.

The original [aggregate](runtime/result.json), [controller result](host/controller-result.json)
and [derived summary](summary.json) retain the distinction between a failed
fixture and an intentionally failing old-binary control.

## Production identity

| Item | Exact identity |
| --- | --- |
| Source | `dc52cafc008eeba1d3e1389970a3f7b6e8529d02` |
| Tree | `bc64f4d0e363bed62c74bc55d0261dfb2a9758a1` |
| Frozen binary SHA256 | `d402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd` |
| Frozen binary size | 70,595,672 bytes |
| Build receipt SHA256 | `a96f799d31b313422559e9098c0b71d62ce1ad4832b1e22ee046fd1e1a0a86a7` |
| Freeze receipt SHA256 | `a8b40c17b44710d37483837b2f56598e60efbb31f90b557bf1e321edfad10aad` |
| Driver SHA256 | `9e30cbe0ce53d1974dfe614134c4070d5d7e905787a7410ea62847c15e9da7db` |
| Final plan SHA256 | `326881786eb5bc6be92a3b47fb3095088ce8a4e8745aa4ff6e439e530ac60712` |

The [build receipt](production/build16-result.json) records the real merge of
the prior DSI integration with fixed PS baseline
`efbd6e1a5b1064568b001e89df6e36ee6529bc4b`, followed by the PS CI gate commit.
DIO was not integrated. The 49 recorded source hashes and all qualifier input
bindings remained unchanged. The original B15 production files were preserved.

## Actual invocation results

| Invocation | Actual result and boundary |
| --- | --- |
| New legacy reset | Pass: two profiles, each tested initially and after system reset |
| Genuine B14 control | Expected behavioral failure verified; raw script exit 1 and `passed=false` are retained |
| DSI host | Pass: 26 core checks with address/undefined sanitizers, 27 QEMU checks and one genuine old-binary comparison |
| Retained reset fixture | Pass: all 3 original cases |
| PLL | **Fail**: 30 of 36 checks completed; 3 same-profile migrations passed before the next target failed during startup |
| SPSS GLINK | Pass: 9 checks and the original 3 streams |
| KTZ8866 | Pass: 20 checks and the original 2 streams |
| PS5169 | Pass: 11 checks, 5 normal cleanup receipts and the original matching-profile idle stream |

The aggregate ran for 188.519 seconds. Its original implementation continues
independent invocations after a fixture failure when no owned processes remain;
there was no retry of PLL or of the overall run. A passed component does not
override the aggregate failure.

## PLL failure and resource evidence

The [PLL result](runtime/pll/result.json) records a connection reset while the
`reject-profile-on_to_off` target was reading its initial QMP greeting. Its
[exact command](runtime/pll/reject-profile-on_to_off/command.json) already used
`-incoming defer`. The target's [entire stderr](runtime/pll/reject-profile-on_to_off/qemu.stderr)
is:

```text
qemu: qemu_thread_create: Resource temporarily unavailable
```

Both target protocol logs are empty. The fixture had not submitted an incoming
stream or reached the profile-mismatch assertion. This failed attempt therefore
does not demonstrate a PLL profile-validation regression, and the six remaining
checks are not counted as passing.

The subsequent [container observation](resource-observation.json) and
[parent hierarchy observation](resource-hierarchy-observation.json) found
`pids.current` at 676/677, `pids.max=768`, `pids.peak=768`, and `pids.events`
reporting three maximum-limit events. None of the 90 known identities from this
qualification remained. There were 591 `git` zombies outside those known
identities, plus other existing processes. These observations support PID
exhaustion as the startup failure mechanism. There is no pre-failure counter
sample, so the package does not date every cumulative PID or memory event to
this attempt. Current memory use was low; historical OOM counters are retained
without assigning them to this failure.

The existing container and its limits were not changed, and no unrelated
process was signaled. Any subsequent isolation attempt must have a new identity
and retain this failed result.

## Scheduling and cleanup

The sampler observed 64 QEMU identities, all at nice 10. Of their IO observations,
63 reported best-effort priority 7; one reported `none: prio 0`. That one is
the target which failed to create a thread. Its recorded process-state sample
was `R`; the state read and IO query were not atomic. The
[exact anomalous sample](io-observation-note.json) is retained, with no claim
that it was a zombie or that all 64 samples proved IO 2:7.

There are 27 original per-process cleanup receipts: 25 record normal QMP quit
and exit 0, and two record expected incoming-load rejection and exit 1. The
retained reset and PLL fixtures have their original CameraRig terminate/wait
behavior and 2/35 recorded commands respectively; they do not supply equivalent
per-child QMP cleanup receipts. The failed PLL constructor is not relabeled as
a normal QMP shutdown.

The [independent final observation](independent-cleanup.json) found no remaining
PID with any of the 90 recorded PID/start-time identities, and no QEMU matching
the exact candidate binary and this private output path. The host controller
waited and reaped its PCT client with exit 1; the client and admission process
were absent, and the qualification tmux window had ended. The controller sent
no signals. These are bounded observations of this run, not a full system-wide
process event trace.

## Evidence and model boundaries

`runtime/` contains original aggregate and fixture results, runner stdout/stderr,
cleanup receipts, command records, and the failed target's small error/protocol
files. `production/` contains original build/freeze and source-map receipts.
`host/` and `scripts/` preserve the actual controller, driver, plan and launch
records. Original file bytes were transferred and checked by SHA256.

`summary.json`, the independent observations, this README and the manifest are
derived evidence. Binaries, disks, migration entities, screenshots and large
device protocol logs are not included. The original results retain the stream
hashes rather than replacing streams with fabricated data.

The PS handoff is a generated 256-byte input with revision `0xbeef`, not a
physical capture. Its original idle migration scenario does not establish
active-transfer, cross-profile or corrupt-stream migration behavior. The
digital register and GENI transport checks do not establish USB/DP/AUX electrical
operation, a partner, or a display frame. No native OS boot is part of this
component qualification.
