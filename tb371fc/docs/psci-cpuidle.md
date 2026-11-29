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

The R7 ARM64 `cpu_suspend()` finisher maps a direct SUCCESS return to
`-EOPNOTSUPP`. Consequently this profile can establish DT state parsing,
CPU PM domain registration and interrupt-driven retention wakeup, but it
does not establish successful Linux context-loss idle entry, physical
residency, power savings, system suspend, or Qualcomm firmware equivalence.
No unsupported states are silently accepted to obtain a boot verdict.

The machine freezes the selection before CPU realization and carries an
always-present migration profile identity, including when disabled.
Migration between different selections is rejected. Enabled policy identity
2 includes the independent GIC WakeRequest path described in
[psci-wakeup.md](psci-wakeup.md); it rejects streams from the earlier enabled
policy identity 1. The disabled policy remains identity 0 and adds no CPU or
GIC migration subsection. A new enabled-policy CPU subsection saves whether
the CPU is in retained PSCI standby; the wake-input level is reconstructed
from the migrated GIC pending and WAKER state.

`test_psci_cpuidle.py` reuses the QMP/QTest transport and the existing
eight-CPU bare-metal mailbox pattern. It executes SMC32 and SMC64 calls,
checks feature/mode/error responses and uint32 arguments, observes actual
architectural timer/GIC wakeups and retained caller state, and checks
default behavior, reset, continuation and profile mismatch. No physical
device or private Android input is used.
