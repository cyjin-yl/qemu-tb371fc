# PSCI context-loss refusal and real wake regression

## Observed failure

Linux04 stopped with seven cores at __arm_smccc_smc+8, requesting
0x40000004. Its Linux GICv3 CPU-PM callback disables the Group 1 CPU
interface before a context-loss request. The previous development reference
handled that request with the ordinary retained-context WFI path.

A separate AArch64 probe reproduces the missing wake route on the exact
full03 binary. It disables Group 1, sets GICR_WAKER to ProcessorSleep,
waits for a real physical timer PPI to become pending, and executes SMC.
The extended reference remains halted for the bounded eight-second window.
The probe process is then terminated and reaped. The receipt identifies
this run as an expected failure reproduction.

## Scoped correction

The development reference now returns INVALID_PARAMETERS for unsupported
extended context-loss requests before entering WFI. The caller can unwind
its CPU-PM state and restore its GIC. Ordinary retention requests, the
non-reference original ABI, extended-format discovery, platform-coordinated
mode and SMCCC provider forwarding retain their existing paths.

Arm DEN0022D.b sections 5.4.5–5.4.6 define platform state validation
and coordination. DENIED applies only to OSI coordination failures.
This virtual reference has no power-collapse, lost-CPU-state restoration,
or restart-at-entry-point implementation.

## Executed proof

| Binary/profile | Observed outcome |
| --- | --- |
| full03, default profile | Rejects unsupported states; physical and HYP timer wake succeeds |
| full03, extended reference | Reproduces the GIC-sleep stall with a real pending timer |
| full04, default profile | Probe exits 0 |
| full04, extended reference | Probe exits 0 |
| full04, extended plus UFS SMCCC provider | Probe exits 0; raw-key service stays disabled |

Each successful run executes all four combinations of SMC32/SMC64 and the
two original DT context-loss values while the GIC is asleep. Each is rejected
without modifying the GIC sleep/group state or consuming its pending timer.
The probe then restores the GIC and demonstrates three real standby wakeups:
physical timer INTID30, HYP timer INTID26, and HYP timer through SMC32.

All guests use TCG, eight virtual CPUs and 128 MiB RAM, one guest at a time.
The probe explicitly binds hyp-timer-ppi=10, matching the Linux run.
Binary/source hashes are checked before and after; every child is reaped.

The complete commands and outcomes are retained in old-full03-reproducer/
and full04-verified/. The evidence-summary.json holds compact identities.
The fixed full04 SHA-256 is
7011ab956ff78e918077569cad09f6d339e13d374783cda463b22269c17b0e8b.

## Integration boundary

This patch was compiled with the legacy full03 ARMCPU layout. PR74's
canonical CPU-field layout requires its own coherent source build and
adapted patch. The earlier positive PSCI timer probe remains historical
evidence for its original binary. This corrected unsupported-state policy
uses the new sleep-contract regression.

These probes validate the explicit virtual policy and interrupt path.
Linux root mounting and system userspace need their own execution evidence.

References:
- https://documentation-service.arm.com/static/60feb9bf3d73a34b640e1b67
- https://documentation-service.arm.com/static/6703a8b8d7e4b739d817e10d
