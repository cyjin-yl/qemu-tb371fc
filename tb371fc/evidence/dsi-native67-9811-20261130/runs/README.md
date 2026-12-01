# Native06 / native07 bounded Linux comparison

Both authorized runs were staged from the frozen preparation manifest, checked
by reading back all staged bytes, and executed sequentially in visible tmux
under the existing `agent-heavy --wait 600` admission. Native06's normal cleanup
and an independent exact-container absence check completed before native07 was
staged and submitted. No third guest, retry, changed assertion or production
modification was made.

## Actual result

| Observation | native06-reference | native07-b14 |
| --- | --- | --- |
| Source | `97a1ee494e356b5f78284ab29cc2c46265a7a1a5` | `14c60678194de01cafa6a30575656f935bc8bea7` |
| Binary SHA-256 | `2ee5ec214b6011fed2c42db12041b9af8feaf129317cee02d04123297d42f5db` | `8581807bf459ecefcd832bec076f907bc6c265bb96b5b0db38597099bbf5f52c` |
| tmux pane | `%2011` | `%2015` |
| Observation wall seconds | 240.206 | 240.563 |
| Observation completed | true | true |
| Serial multi-user / login | Neither observed | Neither observed |
| Serial boot / overall passed | false / false | false / false |
| Matching fatal kernel marker | None | None |
| Initial and final QOM | 34 successful reads, 14 explicit unsupported-property errors each | 48 successful reads, no errors each |
| QEMU cleanup | acknowledged quit, exit0, actually waited and reaped | acknowledged quit, exit0, actually waited and reaped |
| Container absent | launcher receipt and independent inspection | launcher receipt and independent inspection |

Both logs contain the Linux banner, early suppliers COMPLETE with enforcing=1,
and systemd PID1 loading SELinux policy. Both DSI host probes returned 517; both
PHY probes and MDSS returned 0. The logs still contain the PLL/simple-framebuffer
limitations. Their final serial lines are `random: crng init done` at guest
220.568799s and 213.665162s respectively. Kernel timestamps and observer wall
times are different quantities.

The original PR97 public run reported multi-user/login, but this controlled pair
did not reproduce those markers within the same 240-second bound. The result
does not establish a B14-only failure or prove why the older public run advanced
further. No result was changed to passed because a process exited normally.

## Inputs and environment

The four Linux media match the fixed PR97 evidence: Image `e096d8b0…`, initrd
`ddca5ac9…`, DTB `e3e23375…`, and historical root digest `2332b3c0…`.
Kernel/initrd/DTB hashes were freshly checked before and after each run. Every
input's exact size, inode, device, mtime_ns and ctime_ns match the original PR97
preflight and each run's pre/post observations. Integer nanoseconds were copied
as original bytes or handled with Python integers, never JavaScript Number.
The rootfs was not rehashed in full; its digest remains explicitly historical.

All media and binaries were mounted read-only. Each QEMU retained snapshot=on
for root writes and the original guest machine/global options, bootargs,
eight AP CPUs and 8 GiB. The two actual guest argv arrays differ only in the
independent QMP socket path at index22. Container limits remained two CPUs,
10 GiB, no swap allocation, pids128, network none and a read-only root. Both
actual QEMU processes were observed with nice10 and IO best-effort7.

Temporary snapshot placement was aligned with the original PR97 `/tmp` tmpfs,
limited to 512 MiB. Initial query-block records prove the actual qcow2 overlays:

- native06: `/tmp/qemu-native-9811-06/vl.E9J6Y3`
- native07: `/tmp/qemu-native-9811-07/vl.53PBZ3`

This pair therefore removes the previously identified native05c overlay-media
difference. Both runs still lacked the later serial milestones. That observation
does not prove ZFS performance was irrelevant to every earlier run; it prevents
claiming that the native05c failure was explained by overlay placement alone.

## Bounded diagnostic and QOM limitations

Both runs used exactly the same observer bytes, SHA-256
`bac537089d1134113ba4d276d0890942bbdfcaea702720d66865cfab1620d052`.
The optional diagnostic ran only after the existing stop, paused status, final
QOM reads and final serial drain, because the 240-second deadline was reached
without either serial success marker. It allowed only `info registers` for
identified public-Linux AP0..7 under one shared 15-second deadline.

In each run the first CPU reported:

| Field | Both runs |
| --- | --- |
| PC | `0xffff80008002bf48` |
| LR | `0xffff800080e505c8` |
| SP | `0xffff8000824e3b70` |
| PSTATE | `0x00000000804003c9` / EL2h |

The observer immediately stopped further reads and recorded its existing
unexpected-EL diagnostic error. Only CPU0 was sampled. The guard was not changed,
and no other AP, auxiliary core, guest RAM or stack was read. These addresses
alone are not a causal diagnosis; any symbolization must use the independently
verified matching public Linux ELF.

The old PR97 host predates seven requested integrated properties on each bank.
Those 14 errors per QOM collection were preserved as explicit not-found errors;
they were not silently filled with zero. Both collections on B14 returned all
48 fields. QOM diagnostics are separate from the unchanged serial boot verdict.
No native display frame or 80-module verifier success was established by either
run; the verifier was not requested.

## Cleanup and files

Both observers requested and received QMP quit, reaped QEMU exit0, and used no
terminate/kill fallback. Both launchers reaped Docker and confirmed their exact
temporary container absent. Both controllers reaped their own pct client.
The outer exit code1 preserves the unmet serial success condition and is not a
cleanup failure. All input and binary checks remained unchanged.

Each run directory contains the frozen scripts/plans and unchanged raw runtime,
launcher, controller, stage and launch JSON bytes, plus the complete serial log
and its SHA-256. Large media, executables and screenshots are not included.
The complete remote QMP/MMIO logs remain remote; their sizes, hashes and command
counts are retained in `source-log-statistics.json`. The native06 cleanup
readback was copied as raw bytes; native07's supplemental cleanup JSON preserves
the producer serialization from the exact inspection command's returned values.

`comparison.json`, `normal-cleanup-check.json` and this README are derived
indexes. They do not replace the raw receipts. The manifest lists every payload
file's byte size and SHA; its own hash is reported separately. This is local
evidence staging, not an added public CI gate or permission to run the scripts
again.
