# Matched native Linux observations: original PR97 and B14

Both complete 240-second observations failed to reproduce the earlier public
multi-user/login milestones. This is a failed serial acceptance comparison,
not evidence that B14 alone caused the missing progress.

| Run | Executable source | Actual wall seconds | Multi-user / login | Cleanup |
| --- | --- | ---: | --- | --- |
| native06-reference | `97a1ee494e356b5f78284ab29cc2c46265a7a1a5` | 240.206 | Neither observed | QMP quit acknowledged, exit 0, reaped |
| native07-b14 | `14c60678194de01cafa6a30575656f935bc8bea7` | 240.563 | Neither observed | QMP quit acknowledged, exit 0, reaped |

The original archived binary has SHA256
`2ee5ec214b6011fed2c42db12041b9af8feaf129317cee02d04123297d42f5db`;
B14 has SHA256
`8581807bf459ecefcd832bec076f907bc6c265bb96b5b0db38597099bbf5f52c`.
Both identities were checked before and after execution. The mutable old build
directory was not used in place of the separately archived original executable.

## Controlled inputs and retained failures

Both used the original PR97 Image, paired initrd, DTB and root partition, the
same guest options, and identical observer bytes. Each snapshot overlay was
actually recorded inside its private directory on the 512 MiB `/tmp` tmpfs.
The two-CPU/10-GiB container limits and nice 10 / IO 2:7 were retained. The four
input identities, including exact integer nanoseconds, remained unchanged.
The 4-GiB root hash remains a historical digest; the smaller three inputs were
freshly hashed before and after both runs.

Both logs reached the Linux banner, early supplier completion with enforcing=1,
and systemd policy loading. Both DSI hosts returned probe 517; both PHYs and MDSS
returned 0. No fatal-pattern match occurred. The last serial lines report CRNG
initialization at guest 220.568799 and 213.665162 seconds; these guest timestamps
are distinct from observer wall time. There were no forced exits, and both exact
temporary containers were independently confirmed absent after normal cleanup.

Aligning temporary storage did not reproduce the previous successful run.
Consequently, neither a B14-specific regression nor overlay placement as the
sole explanation is established. The separate software-reset compatibility
change addresses a statically demonstrated interface difference; this comparison
does not show execution of that reset rejection or establish it as the cause.

The original host lacks seven requested new QOM properties on each bank. Its
14 errors per collection remain explicit; missing values were not filled with
zero. B14 completed all 48 reads in each collection. Both serial verdicts remain
false. Neither run requested the separate 80-module verifier or attested a frame.

## Bounded register observation and matched symbols

After the original deadline, stop acknowledgement, paused state, final QOM reads
and serial drain, each observer read CPU0 once. Both recorded the same PC, LR,
SP and PSTATE. The pre-existing EL0/EL1 guard stopped further reads on EL2h;
the error remains in each raw result. No additional AP, GMU, RAM or stack was read.

| Field | Recorded value | Offline interpretation |
| --- | --- | --- |
| PC | `0xffff80008002bf48` | `__arm_smccc_smc+0x8` |
| LR | `0xffff800080e505c8` | `__invoke_psci_fn_smc+0x40` |
| SP | `0xffff8000824e3b70` | Recorded only; no stack access |
| PSTATE | `0x00000000804003c9` | EL2h |

The [kernel identity](symbols/kernel-identity.json) binds the Image, System.map,
configuration and vmlinux to one passed build receipt and fresh file hashes.
The matching configuration disables kernel-address randomization. The
[symbolization receipt](symbols/native06-ap0-symbols.json) resolves only the two
already recorded addresses, using the existing LLVM symbolizer. Its LR source
line is explicitly unavailable; the symbol range is independently established.
The [two-run symbol comparison](symbols/native06-native07-symbol-comparison.json)
confirms native07 uses the same Image and recorded the same PC, LR and PSTATE;
it requests no additional addresses and does not equate unobserved CPU state.

Existing serial lines detect Virtualization Host Extensions and report all CPUs
started at EL2. The matched public Linux VHE path explains that execution level.
This single CPU0 PSCI/SMCCC observation does not identify a simpledrm/CCF wait,
prove a dead CPU, or provide a stack trace. It adds no firmware or EL3 diagnosis.

## Archive layout

The [original comparison](runs/comparison.json) and
[original manifest](runs/manifest.json) retain the producer's complete frozen
staging package unchanged. `runs/` includes both full serial logs, raw results,
scripts, launch plans, input checks and independent cleanup readbacks. The
original manifest's staging wording describes its creation state; the archive
does not reinterpret either failed verdict. Large executables and media are
not included. Original QMP/MMIO log hashes and counts remain in the per-run
source-log statistics.

The outer manifest binds all copied original files and the three explanatory
symbol records, plus this derived README. No guest was rerun during archiving.
