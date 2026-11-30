# R7 PSCI CPU-idle reference policy

`-M tb371fc,psci-cpuidle-reference=on` selects a static virtual policy for
the R7 DT's `0x40000004` CPU and `0x4100c244` cluster suspend requests.
It is disabled by default and applies identically to all eight CPUs.
It does not change the supplied DT, the generic machine, or physical firmware.

The enabled policy reports CPU_SUSPEND feature flags `2`: extended StateID
format, with OS-initiated coordination unsupported. Only the two complete
32-bit state values above are accepted. Unknown IDs, changed type bits, and
reserved bits return INVALID_PARAMETERS. The power-state and mode arguments
are uint32 even in an SMC64 call. Legacy PSCI 0.1 CPU_SUSPEND is not exposed
by this fixed extended-format policy.

SET_SUSPEND_MODE(0) succeeds because platform-coordinated mode is already
active. Mode 1 returns NOT_SUPPORTED; other modes return INVALID_PARAMETERS.
This is needed by Linux's PSCI domain provider, which requests PC mode even
when OSI is absent. No OSI transitions or coordination state are invented.

Accepted suspend requests use a retained standby wait. The core retains its
state and resumes after the call on a wakeup, returning SUCCESS. It never
jumps to the requested resume entry or powers down a CPU or cluster.
Arm DEN0022D.b sections 5.4.5 and 5.4.6 permit a platform-coordinated request
to be downgraded to standby; the requested state is the deepest tolerable
state, not a promise that context will be lost. Sections 5.4.2.2 and 5.20
define the format and mode negotiation:
https://documentation-service.arm.com/static/60feb9bf3d73a34b640e1b67

## Independent wake request

The first policy revision tested timer wake with the GIC CPU interface open.
A real R7 Linux run exposed its missing power-controller path: CPU_PM_ENTER
disabled ICC_IGRPEN1 and set GICR_WAKER.ProcessorSleep before CPU_SUSPEND.
Ordinary IRQ delivery then remained disabled, so the retained CPU could not
return from WFI to let Linux perform CPU_PM_EXIT. Earlier timer tests did
not cover this sequence.

The enabled board policy now connects a separate GIC WakeRequest output to
each CPU's retained-standby wake input. An enabled pending SGI/PPI, or a
directly routed SPI, can latch this request while ProcessorSleep is set.
The interrupt must be enabled individually and at the Distributor, and must
not already be active. Eligibility does not use ICC_IGRPEN, ICC_PMR, or the
highest-priority-pending cache. E1NWF remains RAZ/WI; 1-of-N SPIs are outside
this power-up path. This board has no LPIs.

WakeRequest remains asserted if the interrupt subsequently stops being
pending. Only clearing ProcessorSleep or resetting the GIC clears it.
The atomic CPU input and CPU kick wake the existing WFI path without
injecting an IRQ, changing the guest's GIC registers, or waking a PSCI_OFF
CPU. The guest still clears ProcessorSleep and restores its CPU interface.
The default-off machine leaves this output unconnected and retains its
previous interrupt behavior.

This follows the separate wake path described in the Arm GICv3/v4 Overview,
section 5, and the sticky WakeRequest semantics in the GIC-625 TRM, section 3.3:
https://documentation-service.arm.com/static/68077c770887e84c5ae973da
https://documentation-service.arm.com/static/61c0ad872183326f21772069

## Migration and measured scope

The machine freezes the selection before CPU realization and always carries
a migration profile identity: disabled is 0, the corrected enabled contract
is 3. Earlier enabled identities 1 and 2 are incompatible: the integrated
contract includes both the sticky GIC latch and the CPU retained-wait marker.
The GIC saves its
per-CPU sticky latch in an optional subsection, present only when the wake
output is connected. Incoming streams with a missing/unexpected subsection,
or a true latch with ProcessorSleep clear, are rejected. After load, route
caches are rebuilt before the GIC drives the CPU's derived input again.
A separate enabled-policy CPU subsection records whether the CPU is in
retained PSCI standby. Incoming retained-wait state must belong to an on,
halted CPU. The CPU's wake-input level is reconstructed from the GIC-owned
latch, and is never migrated as a second independent truth. Disabled policy
identity 0 adds no CPU or GIC wake subsection.

The R7 ARM64 `cpu_suspend()` finisher maps a direct SUCCESS return to
`-EOPNOTSUPP`. Consequently this profile can establish DT state parsing,
CPU PM domain registration and interrupt-driven retention wakeup, but it
does not establish successful Linux context-loss idle entry, physical
residency, power savings, system suspend, or Qualcomm firmware equivalence.
No unsupported states are silently accepted to obtain a boot verdict.

`test_psci_cpuidle.py` reuses the existing QMP/QTest transport and eight-CPU
bare-metal mailbox. It executes SMC32/64 feature, mode and error calls,
observes real timer/GIC wakes and retained X19/SP, and exercises the Linux
G1-disabled/ProcessorSleep sequence with PMR zero. It also executes a VHE
EL2 timer wake through HYP PPI 10, a guest-generated cross-CPU SGI, and
negative individual-enable, Distributor-enable and active-pending cases.
It checks default-off behavior, reset, sleeping and sticky-latch process
migration, both profile mismatch directions, and deliberately corrupted
wire-field fixtures for both older identities, a contradictory latch, and
a duplicated wake subsection. Duplicate sections are rejected even if both
serialized latch values agree.
No physical device or private Android input is used.
