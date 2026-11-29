# PSCI reference idle and actual interrupt wake

The enabled policy now follows upstream PR77 and the full contract in
`psci-cpuidle.md`: profile 2 accepts the exact R7 states `0x40000004` and
`0x4100c244`, downgrading them to retained standby. An independent sticky
GIC WakeRequest wakes WFI while Group 1 is disabled and the redistributor
is sleeping. The guest retains context, returns after SMC, and restores
its own GIC interface. It does not restart at the supplied entry address
or model physical power collapse. Default PSCI behavior is unchanged.

`tests/test_psci_cpuidle.py` is the upstream comprehensive acceptance for
timer/SGI wake, negative eligibility, reset, retained state, migration and
profile/latch corruption. `tests/test_psci_wake_reference.py` adds the
existing integration with the narrow SMCCC provider. It builds a small
freestanding AArch64 guest and runs default, reference, and reference plus
provider cases with one 128 MiB process at a time. The default rejects
the extended requests; the reference resumes through its independent
wake input without altering the sleeping GIC or pending timer. Subsequent
physical and HYP timer calls exercise actual retained standby wake.

The old temporary state-zero-only rejection policy is superseded. Its
full03/full04 and coherent01/coherent02 receipts remain tied to those
historical development binaries and CPU layouts; they do not establish
correctness of this merged implementation. The optional old-stall mode
is a reproduction classification, never a fixed-binary pass. A current
result must use all three positive cases without that mode and bind the
fresh binary and guest probe source hashes.
