# TB371FC coherent userspace integration, 2026-11-29

The latest frozen development QEMU boots the Linux development image from a
real UFS-backed root filesystem and produces three complete userspace responses
over **61.68 guest seconds**. This result uses coherent05, source commit
`6e9c2b87cdd81a85f15584c257230148c02f81b5`, binary SHA-256
`aa38dd949c97e76a41bc84e70ba755283e723aced3163391bd801fe680ed7f7e`.

The [exact coherent05 evidence](evidence/2026-11-29/coherent05/README.md) binds
the build, test closure, input identities, three responses and normal cleanup.
The full captured Android kernel and all six original LUNs are a separate
normal observation; that run still fails in vendor driver initialization.

## What is now executed

The development Linux boot traverses the modeled CPU/GIC/PSCI, clocks and
power domains, GENI serial console, SMMU, UFS PHY/controller and SCSI path,
mounts `/dev/sda` as an EXT4 read/write root, and switches to root systemd.
The read-only acceptance service verifies PID 1 in `init_t`, enforcing
SELinux, module signature enforcement, seven active service/target units,
177 runtime files and 80 module files. Its responses occur at guest uptimes
76.22, 107.09 and 137.90 seconds. The final collector preserves raw byte spans,
hashes and the small number of timestamped journal insertions it removes.

The final normal entry lets the early bootconsole hand off to `ttyMSM0`.
It removes only `keep_bootcon` from the preceding entry; the normal console,
kernel, initrd, root, module media, DT and strict parser remain unchanged.
The previous run's corrupted serial proofs remain rejected. No
`cpuidle.off` or `clk_ignore_unused` bypass is used. QEMU exits through normal
QMP cleanup, with its owned process reaped and inputs unchanged.

Reaching `graphical.target` qualifies a systemd target. It does not qualify
graphical output or a physical tablet. The Linux development profile uses its
explicit debug-UART DT and a Fedora root; it is not the original Android image.
The maintained proof source and Linux evidence are in
[TB371FC-6.12 PR37](https://github.com/cyjin-yl/TB371FC-6.12/pull/37).

## Source integration and device changes

The branch preserves real merge parents for upstream PSCI/GIC/GENI work and
the PMIC/GDSC/QUP changes through
`8d3db2a3845344155e9a576267a154469be1a90e`. The CPU and GIC layout received a
fresh complete build before subsequent single-device incremental builds.
Older binaries and receipts remain immutable.

The integrated devices include actual CoreSight funnel/ETM board mappings,
GDSC timing fields and status words, the QUP wrapper identity, correct
wrapper-1 UART clock/reset wiring, GENI's upstream ten-instance GI22 topology,
UFS reference-clock and firmware-handoff profiles, software ICE support,
USB/PMIC/EUD providers, explicit empty PCIe profiles and an empty-slot SDCC2
wrapper. These remain the individually documented digital reference
contracts; they do not invent attached PCIe/USB/storage peers or physical
analog behavior.

PSCI's reference profile preserves CPU context and uses the actual GIC wake
request path, including timer and SGI tests. It does not claim physical
power-collapse execution. The raw UFS SCM key ABI remains disabled in the
captured normal boot. New optional profiles remain explicit rather than
silently changing the default machine.

The final two small USB changes accept the source-bound primary GDSCR
register-retention bit and provide the primary PHY's two six-bit TX tuning
groups. Fixed source/header evidence and actual production instructions bind
the offsets and masks. Tuning cannot substitute for real reference-model PLL,
clock, reset, power or virtual-time requirements.

## Qualification is tied to each exact binary

These rows are separate executions, not a sum of unique tests or a claim that
every prior suite was repeated on the latest binary.

| Frozen build | Actual component execution | Normal userspace/boot outcome |
| --- | --- | --- |
| [Coherent02](evidence/2026-11-29/coherent02/README.md) | 426 checks plus 101 SDCC2 checks | Linux12 real-root proof over 64.85 guest seconds; captured six-LUN run stopped at UFS Hibern8 readiness |
| [Coherent03](evidence/2026-11-29/coherent03/README.md) | 620 checks; TCG cpuidle 12 checks and three wake/provider modes | Captured six-LUN run crossed the earlier Hibern8 failure and stopped at USB primary GDSCR |
| [Coherent04](evidence/2026-11-29/coherent04/README.md) | GCC 19, GCC migration 5, USB/PMIC 45 | Captured run reached primary PHY tuning; Linux14's damaged serial proof was rejected |
| [Coherent05](evidence/2026-11-29/coherent05/README.md) | USB/PMIC 46, including both primary TX lanes and their normal round trip | Linux15 complete proof over 61.68 guest seconds; captured run still has vendor initialization failures |

The current-version migration checks retain explicit profile equality and
invalid-state rejection. Older whole-machine streams are not qualified:
camera CFG_GDSCR mappings and GCC v4 intentionally change that compatibility
boundary. A component migration result is not a guest boot result.

## CI contract follow-up

The first PR85 component run passed 103 of 111 public gates. Its eight
failures separated into two stale result counts, four GDSC fixtures still
rejecting supported GCC CBCR retention bits, and two stats fixtures treating
an explicitly disabled AOSS window as an unmapped hole. The preserved
[CI follow-up evidence](evidence/2026-11-29/ci85-contract-followup/README.md)
records those failures and the narrow test/contract corrections.

On the unchanged coherent05 binary, the corrected stats suites passed
20 + 20 checks and the four GDSC suites passed 29 + 20 + 21 + 22 checks.
The CI contract unit suite passed 54 host-only tests. The six plan-field
changes preserve all verdict, identity, per-check and uniqueness validation.
These 132 device checks are additional exact-binary local executions, not a
claim that the full GitHub workflow has already passed on the new commit.

## Captured six-LUN boundary and remaining work

The original kernel, captured ramdisk, full DT and original arguments are
preserved. All six producer-verified raw LUNs enumerate in the normal boot;
the raw bases remain read-only behind new writable overlays. Producer hashes
are reused with current file-identity checks instead of repeatedly scanning
the 128 GB base image.

On coherent05 both primary USB lane diagnostics successfully read their
stored values, with no unsupported USB accesses. The old Hibern8 UIC and
primary GDSCR failures are absent. The first observed fatal in that run is
the battery consumer `hq_batt_id_get` calling the SMBus helper with a NULL
adapter. Nearby `i2c@894000` errors are not assigned to this failure: its DT
child is FSA4480, while the separate Mitsumi MM8013 node is on `i2c@98c000`.
The public pinned driver source does not establish the actual private HQ
client lifecycle, so no universal I2C ACK or synthetic battery identity is
introduced to hide it. A later independent SPSS read at `0x780234` is still
unmapped. Android userspace has not been verified.

The standalone UFS GDSC retention suite has not been executed. Its source and
test are present, but its corner-case runtime qualification remains pending
and is not claimed by the normal captured-kernel run. The captured ramdisk
already contained Magisk; none of these results qualifies Boot ROM, XBL, ABL,
AVB, pristine factory Android or complete physical-device equivalence.
