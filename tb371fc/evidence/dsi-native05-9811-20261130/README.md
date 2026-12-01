# Native05: PR97 Linux profile on integrated B14

## Result

**The serial boot regression check did not pass.** The single actual guest run,
`native05c`, completed its bounded observation (240.977 wall seconds after
`cont`) and exited normally, but did not emit either `multi-user.target` or a
serial login prompt. It reached the Linux banner, the early-suppliers COMPLETE
marker with enforcing=1, and systemd PID1 loading SELinux policy. The final serial
line is `[  159.903415] random: crng init done`.

The result is `observation_completed=true`, `serial_boot_success=false`, and
`passed=false`. There were no matching kernel panic/Oops/external-abort markers;
six WARNING lines remain in the source serial log. The 240-second bound was
reached; the log-size bound was not reached.

This is a serial observation using the exact PR97 Linux profile. The separate
80-module native verifier was **not requested, evaluated, or passed**. No native
display frame was verified. QEMU exiting with status 0 is cleanup evidence, not
evidence of guest boot success.

## Fixed production and reference

| Item | Identity |
| --- | --- |
| B14 source | `14c60678194de01cafa6a30575656f935bc8bea7` |
| B14 tree | `a2a77b04962b55f65f77d7081e4dacfa3ac8c46e` |
| B14 binary SHA-256 | `8581807bf459ecefcd832bec076f907bc6c265bb96b5b0db38597099bbf5f52c` |
| B14 binary size | 70,504,920 bytes |
| Build receipt SHA-256 | `8c9c15fcbb51d4fa6fee9dc40633b7e58cfe697b584e6c9fcde033f9201d82c2` |
| Frozen receipt SHA-256 | `91f5e3b1e4daa41e61cf7fb16addee8d3b9451d9864ace6b4e5b8e878323704a` |
| Public PR97 evidence commit | `80804ea5b979c6af7ac77c94dd65d0b90cf31816` |
| PR97 actually tested source | `97a1ee494e356b5f78284ab29cc2c46265a7a1a5` |
| PR97 original full result SHA-256 | `87c7c8ce4583ff0b651dfd2e9c65316cb008bfe0bffb0eadf956aad126652246` |

`pr97-native-linux.json` and `pr97-native-argv.json` are unchanged public evidence
bytes. `pr97-input-preflight.json` is the unchanged original shared preflight
file, with its exact integer metadata. The original shared result was checked
against the public source-result hash before using it to compare input identity.

The frozen B14 executable is
`/work/qemu-completeness-9811-r3/qemu-system-aarch64-build14`.
The launcher verified its exact production source/tree, receipt hashes, binary
hash, size, and read-only mode before and after the run. It did not rebuild or
alter the executable.

## Same Linux media and guest arguments

| Input | Bytes | SHA-256 | Verification in native05c |
| --- | ---: | --- | --- |
| Kernel Image | 41,103,368 | `e096d8b0f21e8f9644abe78df0eef8098b5a9baa03abfee7f28f5a1a71646965` | Fresh hash before and after; exact original stat identity |
| Linux initrd | 32,434,857 | `ddca5ac944634cebbdfb26e740893d8c6f52b5b2f332e5dd935b2f5576067ab5` | Fresh hash before and after; exact original stat identity |
| DTB | 126,965 | `e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1` | Fresh hash before and after; exact original stat identity |
| Root ext4 | 4,294,967,296 | `2332b3c0702c3c66fe01a4b5feb2fe31db2a3825e137697ae043b119c31b5a21` | Historical digest; exact size, inode, device, mtime_ns and ctime_ns before and after |

The rootfs digest is historical; this run did not compute a new full 4-GiB hash.
All four input files were individually mounted read-only. The ordinary Linux
initrd was used as an opaque input, without unpacking it. QEMU kept the original
`snapshot=on` root drive and a private temporary directory for its writes.

The actual guest argv differs from the pinned PR97 argv only at indices
`0, 18, 22, 38`: the QEMU executable, serial output, QMP socket, and MMIO log
paths. All machine options, globals, boot arguments, input aliases, 8-GiB guest
RAM and eight AP CPUs are unchanged. In particular, the original profile enables
the host with `qcom-sm8250-dsi-host.enabled-reference=on`; no additional machine
DSI opt-in or native-verifier argument was added.

The outer namespace is `tb371fc-r7-native-display-9811-05c` and
`/tank/hot/tb371fc-build-20261123/r7-native-display-9811-05c`. The preparation plan
retains its original outer metadata labels for native05; the actual namespace
is fixed in the v3 launcher/controller and explicitly recorded in
`preparation-manifest-v3.json`, `launch-plan.json`, and the final receipts.
In-container `/out` paths and guest argv are unchanged by that outer rename.

## Observed milestones and display boundary

Times below are **wall seconds since the observer's `cont` request**, not the
kernel timestamps printed inside serial lines.

| Milestone | PR97 published run | native05c / B14 |
| --- | ---: | ---: |
| Linux banner | 21.615 | 21.589 |
| Early suppliers COMPLETE | 22.169 | 22.663 |
| DSI driver seen | 22.675 | 23.169 |
| systemd policy loaded | 25.187 | 24.171 |
| Multi-user target | 129.674 | Not observed |
| Serial login | 132.684 | Not observed |
| Bounded observation | 240.822 | 240.977 |

This run did not reproduce PR97's later serial milestones within the same
240-second bound. The observation does not identify the cause of that difference
or prove that the guest could never make further progress. The late `random:
crng init done` line also rules out interpreting the earlier quiet serial period
as proof that all guest execution had stopped.

The current source serial log reports `ae94000.dsi` and `ae96000.dsi` probes
returning **517**, not 0. The two PHY probes (`ae94400.phy`, `ae96400.phy`) and the
MDSS display-subsystem probe returned 0. The earlier native03 assertion that both
DSI hosts probed successfully must not be reused for native05c.

The log includes zero-divider warnings, `DSI PLL(0) lock failed, status=0`, and
the simple-framebuffer clock 7 failure with `-110`. Both initial and final QOM
collections contain exactly all **48 expected fields**, with zero read errors.
The final collection was made after the observer's normal stop request. They
are sequential, non-atomic reads; missing fields were not substituted with zero.

At the final read:

- Both DSI hosts had power-known=1 and power-on=1, but phase=0 and phy-ready=0.
  Completed transfers, successful DMA bytes, packets, wire bytes, DMA faults,
  and BTA timeouts were all zero; `last-error` was empty.
- Both PLL banks reported configuration-complete=false, recipe-valid=false,
  digital-ready=false and pll-locked=false, with configured and active VCO=0.
  Whole-device power was known/on and the XO period was nonzero.
- MDSS GDSC parent/domain were known and powered. UBWC registers were accessible
  and its SM8250 configuration matched, with no child IRQ bits asserted.

These final samples do not establish that a clock restore or configuration
write never ran. They provide no native-frame proof and no basis to force a
synthetic lock or readiness indication.

## Scheduling, isolation and cleanup

The actual QEMU PID 8 in the isolated container was observed with nice 10 and
`ionice` reporting `best-effort: prio 7`. Actual cgroup values were
`memory.max=10737418240`, `memory.swap.max=0`, `cpu.max=200000 100000`, and
`pids.max=128`. The launcher retained the two-CPU / 10-GiB container limit,
network=none, read-only container root, read-only input/binary/library mounts,
and private writable output.

There was one `cont`, one `stop`, and one `quit`, and 96 read-only `qom-get`
commands across the two collections. No host MMIO write, IRQ injection or
`qom-set` was performed. QEMU acknowledged quit, was actually waited for and
reaped with exit code 0, and no terminate/kill fallback was used. The launcher
recorded the exact temporary container absent after cleanup and reaped its
Docker client; the controller reaped its own pct client without sending signals.

The observer, Docker wrapper and outer controller returned failure because the
serial boot success condition was not met. Their exit code 1 is not a cleanup
failure. All production and input identity checks before/after remained equal.

## Preserved preflight failures

Only native05c started a guest. The preceding attempts remain unchanged under
`preflight-failures/`:

1. **native05:** Docker returned a lowercase `no such object` absence diagnostic.
   The launcher recognized only the uppercase spelling and stopped before its
   container-launch call. Both `container_launch_attempted` and
   `guest_started_by_this_launcher` are false. Its absence flag is false because
   the parser failed; that flag does not indicate an existing guest.
2. **native05b:** The corrected absence check passed, but strict input identity
   checks rejected the kernel. The prepared plan had rounded nanosecond integers
   through JavaScript Number. Direct Python comparison of current files against
   original PR97 preflight and original result pre/post identities showed all
   five stat fields equal for all four inputs. Only the plan's eight expected
   and eight copied-preflight timestamp fields were wrong. No container/guest
   was launched, and the exact container was absent.

The v2-to-v3 correction restores those 16 fields from original bytes using
Python integers, keeps all checks intact, and changes only the outer namespace
to 05c. Decimal strings in the precision readback preserve the exact values.
Both minimal patches and all raw failure receipts are retained. Neither failed
preflight is counted as a Linux boot attempt or a production-model failure.

## Evidence and reproduction scope

`result.json`, `launcher-result.json`, `controller-result.json`, `launch-plan.json`,
`sealed-plan.json`, and `controller.stdout` are unchanged recorded bytes.
`serial-excerpt.log` contains selected original serial-line bytes. Its selection
index, byte offsets, full source-log sizes/hashes, fatal-marker count, and QMP
command/event counts are in `source-log-statistics.json`. The complete serial,
MMIO and QMP logs remain in the remote runtime directory; no screenshots,
complete system inputs, or QEMU binary are included here.

`scripts/` contains the actual v3 launcher, observer and controller bytes.
They have fixed PVE CT102 paths and pinned runtime dependencies; they are
operator evidence, **not CI entry points**. They do not import an external
observer helper. Their runtime uses Python stdlib, Docker, nice and ionice,
image `sha256:fb12f4c02e029303b49c18dd617ee965b9506ec85a0da93f023fe0ee97970f0f`,
and the pinned libpixman file with SHA-256
`806ef6cd6ff8dace4332b8d611afe2f1c5ec0c1b743ea7ed0ebd48ed307618cd`.
The controller was launched by the root owner under the shared agent-heavy
admission in a visible tmux window; the scripts do not acquire another lease.

`summary.json` is a derived index, not a substitute for the raw receipts.
`manifest.json` gives every payload file's byte size and SHA-256; its own hash
is reported separately to avoid a circular self-hash. This evidence changes no
production code and includes no additional guest run or physical-device test.
