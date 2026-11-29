# PMIC digital I/O and AOP image load-state continuation

This packet binds the new opt-in models to an actual compiled QEMU, 80 passing
local component groups, and a controlled native Linux observation. It is not a
complete-device, DSP firmware-execution, graphics or physical-tablet acceptance.

## Source and binary identity

Compiled source: `fa91c24b84947179a114abc7921f969011fe90bd` (tree
`b4507932aff69027c1323ae9e49660f3632ddd7c`). Final test source:
`1fa7d8f86a3da9ec1dfd87e8097d9899e25d3fbb` (tree
`37a36f6e4c3a868c34432c954581ab50acd86ae2`). Only the PMIC test changed
between these commits; the models and compiled binary did not.

Binary: 67,151,064 bytes, SHA-256
`9a5a5985965835dfbf47481426dc813596d964c54a7da95e7e6fa4e13f369ea5`.
The local binary is not represented as a GitHub Actions artifact.

The [component packet](components/README.md) preserves all four actual results:
PMIC 11, new AOP 13, original AOP 30 and original SPMI 26. Its final qualifier
binds 69 already-completed same-binary groups and the corrected 11-group PMIC
run. The earlier environment failure and two test failures remain unmodified.
Both directions of the PMIC profile mismatch were actually rejected by the
destination; they are subcases of one group, not extra group counts.

## Controlled native observation

[native/result.json](native/result.json), [serial.log](native/serial.log) and
[command.json](native/command.json) are raw results. The baseline receipt and
serial log are also retained. The same 84-module kernel/configuration, supplied
DT, original initrd and original root bytes are used. The controlled changes
are the candidate QEMU and these two explicit options:

- `qcom-spmi-pmic-arb.io-reference=on`
- `qcom-aop-qmp-reference.image-load-state-reference=on`

The original initrd is used here. This experiment does not enable the separate
early-display-supplier candidate or inherit its results.

All four PMIC GPIO controllers, all three thermal alarm interfaces and both
primary power/reset-key children actually return probe zero. RTC and ADC
registration already passed in the baseline and are not newly attributed to
this change. Temperature measurement remains unavailable: the raw log retains
ADC `Invalid data:0x8000` and later thermal-zone disable messages.

A stopped QOM snapshot records six accepted image commands, zero rejected
requests, a connected peer with no pending work/notification, and all three
final image votes off. The kernel reaches firmware initialization for SLPI,
CDSP and ADSP instead of the former load-state mailbox timeout. Each then
fails with `-5`; no successful PAS authentication, DSP reset completion or
remote ready event is asserted. The native kernel's `mdt_loader.c` associates
the recorded initialization error with `qcom_scm_pas_init_image`.

No kernel panic was found in serial or the captured bounded printk buffer.
All six runtime inputs were rehashed unchanged after execution. Normal QMP quit
returned zero and the owned process was reaped without terminate/kill.

The raw receipt intentionally retains `boot_acceptance_passed=false` and
does not inherit generic-VM acceptance. This diagnostic establishes the
specific driver/transport observations above; it does not requalify the
separate 80-module formal root or a full userspace collector. The native runner
and its candidate binding are retained, but private kernel/root/firmware images
and raw memory dumps are not distributed in this packet.

The [derived observation summary](native-observation-summary.json) is explicitly
separate from all raw receipts. [artifact-index.json](artifact-index.json)
records the final packet's exact file identities.
