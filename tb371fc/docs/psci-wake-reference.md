# PSCI reference idle and actual interrupt wake

The default PSCI ABI is unchanged. With `psci-cpuidle-reference=on`, the
board advertises the extended power-state format and platform-coordinated
mode. State zero retains the running CPU context and uses the existing WFI
path. Other power-state requests return `INVALID_PARAMETERS`: this profile
does not implement power collapse, restore lost CPU context, or restart at
the supplied entry point. OSI remains unsupported.

Linux disables its GIC Group 1 interface and puts the redistributor to sleep
before a context-loss request. Treating that request as an in-place WFI left
no implemented wake path. The reference refuses it so Linux can unwind its
CPU-PM sequence and restore its GIC. The caller's pending timer is preserved.

`tests/test_psci_wake_reference.py` builds a small freestanding AArch64
guest, then runs default, reference, and reference-plus-SMCCC-provider cases.
Each uses 128 MiB, eight CPUs and one TCG process at a time. It tests actual
SMC32/SMC64 calls with sleeping GIC and pending IRQ, followed by real physical
and HYP timer standby wake. A cross GCC/linker is required.

The historical full03 stall and full04 correction reports are under
`docs/evidence/2026-11-29/psci-context-loss`. They bind the older development
binary and CPU layout. A new coherent canonical build must run its own gate;
these older results do not substitute for that run.

Arm's state validation and coordination rules are described in DEN0022D.b,
sections 5.4.5–5.4.6. DENIED is reserved for OSI coordination failures.

- https://documentation-service.arm.com/static/60feb9bf3d73a34b640e1b67
- https://documentation-service.arm.com/static/6703a8b8d7e4b739d817e10d
