# Optional UFS device-reference handoff

`tb371fc,ufs-qref-handoff=on` is an explicit reference boot policy, default off.
At GCC reset it seeds only offset 0x8c000 bit 0. Ordinary GCC propagation, the
connected source clock and subsequent guest writes remain authoritative. It
does not set PHY-ready, HCE, link, UIC completion or LUN state.

The canonical UFS model distinguishes internal PCS reference/AUX inputs from
the external device reference. PCS and PWM do not require this gate. Active HS
requires the reference oscillator and either the GCC qref gate or UFS_CFG1[26].
Hibern8 may gate the external reference, but HS exit needs it restored. Clearing
qref therefore does not itself remove internal PCS readiness. It removes an
active HS link only when no CFG1 alternative supplies the external reference.

The selected policy is immutable after machine construction. A system reset
reapplies it. Migration restores the actual source register value, including a
software-disabled gate; it does not reapply the reset seed. The GCC pre-load
path defaults the incoming profile to off before reading the optional on
subsection, and post-load rejects either mismatch direction.

The calibrated-policy test retains the pinned vendor PHY tables and checks
reset, clocks, coverage, timing, actual migration, software gateability and
both policy mismatch directions. Its expectations were adapted to the canonical
PCS/device-reference separation. The old external 47-check report used different
UFS semantics and does not certify this version. A newly compiled binary needs
its own report. The separate UFS reference-migration suite also tests real DMA,
CFG1-only HS, Hibern8 and rejection of an active HS stream lacking device ref.

This is not a measured hardware reset value or a claim about a physical
bootloader. The source policy adds no endpoint, payload or userspace claim.
