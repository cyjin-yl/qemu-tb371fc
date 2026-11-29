# R7 PSCI CPU-idle reference policy

`-M tb371fc,psci-cpuidle-reference=on` selects a static virtual policy,
disabled by default and shared by all eight CPUs. It advertises the extended
StateID format so Linux can register the CPU power domains in the supplied DT.
The only supported `CPU_SUSPEND` state is `0`: standby with retained CPU and
interrupt-controller context. Every nonzero state returns
`INVALID_PARAMETERS`, including the DT's `0x40000004` CPU and `0x4100c244`
cluster context-loss requests. No unsupported request enters WFI or returns a
success that implies the requested context-loss path was implemented.

The original policy downgraded these context-loss requests to WFI. A real
Linux run demonstrated that this can hang after `CPU_PM_ENTER`: Linux has
already disabled Group 1 and marked the redistributor asleep, while this
QEMU GIC model has no separate redistributor wake-request path. Rejecting the
request lets Linux execute its CPU-PM exit path and restore the interrupt
interface. The before/after probe executes that exact sleeping-GIC condition;
an ordinary timer test with Group 1 still enabled is insufficient evidence.
See [the wake-path evidence and scope](psci-wake-reference.md).

The enabled policy reports `CPU_SUSPEND` feature flags `2`: extended StateID
with OS-initiated coordination unsupported. `SET_SUSPEND_MODE(0)` succeeds
because platform-coordinated mode is already active. Mode `1` returns
`NOT_SUPPORTED`; other modes return `INVALID_PARAMETERS`. State and mode
arguments are uint32 even in an SMC64 call. Legacy PSCI 0.1 `CPU_SUSPEND` is
not exposed by this fixed extended-format policy. The default profile keeps
its original ABI and behavior.

Accepted state-0 standby uses QEMU's existing WFI path. The core resumes
after the call on an interrupt and returns success; it does not jump to a
resume entry, power down a core, or implement physical idle residency or
system suspend. The error and coordination choices follow the PSCI
platform-coordinated contract described in Arm DEN0022D.b, sections 5.4
and 5.20:
https://documentation-service.arm.com/static/60feb9bf3d73a34b640e1b67

The machine freezes the selection before CPU realization and carries an
always-present migration profile identity, including the disabled selection.
Migration between different selections is rejected. Ordinary state-0 WFI
is migrated by the existing CPU machinery.

`test_psci_cpuidle.py` retains the eight-CPU mailbox checks for SMC32/SMC64,
feature and mode negotiation, uint32 arguments, state-0 timer wake, reset,
halted-standby continuation, and migration-profile mismatch. It explicitly
rejects the two DT context-loss values. `test_psci_wake_reference.py` adds
the actual Group-1-off/redistributor-sleep sequence, verifies rejection
without changing pending timer state, and then verifies physical and
hypervisor timer wakeups after restoring the interrupt interface. Both use
small public bare-metal probes; neither requires private Android media.
