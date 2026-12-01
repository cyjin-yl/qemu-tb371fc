# Coherent05: real UFS-root userspace and bounded original-kernel progress

The frozen binary SHA-256 is `aa38dd949c97e76a41bc84e70ba755283e723aced3163391bd801fe680ed7f7e`, size 69,115,600 bytes. Its build
source is commit `6e9c2b87cdd81a85f15584c257230148c02f81b5`. The only compiled
implementation delta from coherent04 is the primary USB TX tuning-register
contract. CPU/GIC, GCC, UFS, SMMU, PCIe and SDCC2 implementation bytes retain
their preceding identities; frozen older binaries were not overwritten.

## Actual USB qualification

The exact binary passed all **46 USB/PMIC checks**. This includes independent
values in both primary TX lanes, six-bit write rejection without mutation,
unknown adjacent-register rejection, real PLL/clock/reset constraints, and
normal save/load of all six primary tuning words. Existing DMA, IRQ, endpoint,
secondary PHY and PMIC checks remain in the same executed suite. Source and
binary hashes stayed unchanged and no owned QEMU process remained.

The independent source review binds all six offsets to the fixed Lenovo
header and six actual `AND #0x3f` instructions in the supplied production
Image. The new words store declared digital reference values; they do not
represent measured analog settings or independently create PHY readiness.

## Real root userspace

Linux15 produced three complete responses at guest uptimes **76.22, 107.09, 137.9**,
covering **61.68 guest seconds**. Each checked the UFS
`/dev/sda` EXT4 read/write root, systemd PID 1 in `init_t`, SELinux enforcement,
module-signature enforcement and the seven required service/target units.
The proof checked 177 runtime files including 80 module files. The strict
collector accepted all three responses and the final record; no proof bytes
were synthesized. The original serial, byte spans and hashes remain bound by
the exact receipt.

The normal boot used the same kernel, initrd, root, module media, derived
debug-UART DT and proof parser as the preceding runs. Its only boot-argument
change removed `keep_bootcon`: `ttyMSM0` became active and the early bootconsole
then disabled. The earlier simultaneous-console run's damaged proof records
remain rejected in `../coherent04`. No cpuidle or clock-disable bypass was used.

The launcher and QEMU stopped normally, the child was reaped, no terminate or
kill was used, and inputs stayed unchanged. A reached graphical target does
not qualify graphical output or physical tablet behavior.

The unchanged collector logic retains an older display-only scope label that
says `coherent02`. The actual input manifest, expected QEMU hash and recorded
QEMU input identity bind the above coherent05 binary. The original receipt is
preserved byte-for-byte; this clarification does not rewrite that stale label
or transfer a result from an older binary.

Linux probe, unit, root derivation, runner and collector source are maintained
in [TB371FC-6.12 PR37](https://github.com/cyjin-yl/TB371FC-6.12/pull/37).
This QEMU repository keeps the exact executed summary and identity bindings.

## Captured original kernel and six LUNs

The unchanged captured kernel, ramdisk, full DT and boot arguments enumerated
all six producer-verified raw LUN bases behind fresh writable overlays. Both
primary USB lane diagnostics now executed and read `0x3f`, `0`, `0x37` from
the six modeled words. No unsupported USB access was logged. The earlier
Hibern8 readiness and primary GDSCR failures were absent in this observation.

This run's first fatal at guest 8.674763 seconds was a NULL adapter dereference
in `hq_batt_id_get -> i2c_smbus_write_word_data`, reached from a battery
power-supply notification. Its root cause is not inferred from nearby I2C
errors: the captured `i2c@894000` child is an FSA4480 device, not a gauge. A
later independent SPSS read at physical `0x780234` remained unmapped. These
failures are preserved, and Android userspace is not claimed.

The captured ramdisk already contained Magisk before this work. This normal
QEMU kernel-entry observation is not Boot ROM, XBL, ABL or pristine Android
verified-boot qualification. The dedicated UFS GDSC retention suite was not
executed; its corner cases are not labelled passed by this normal boot.

## Exact identities of prior qualification

Coherent03 passed 620 component checks plus its real TCG cpuidle and wake
probes; coherent04 passed 69 targeted GCC/USB checks. Their exact receipts are
kept separately. They support the unchanged source scope, but are not counted
as new full coherent05 runs or added together as distinct tests.
