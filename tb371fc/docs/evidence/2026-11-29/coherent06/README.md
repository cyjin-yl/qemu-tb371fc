# Coherent06: upstream deadline synchronization and real UFS-root revalidation

The exact binary is `b9a67d8be85aaac728a6dccccd67ed36b4cea419783e45282ceb1530141816b3` (69,125,088 bytes), built from the real
two-parent merge `38d75bb99e1be8f2a7f0c809881dfc67c0eb933d`. It merges the tested local CI corrections
with upstream `6af27223cc5c7b2d5595c443702405bf2d26bff9`. Every compiler input
listed by the build receipt is checked against this source before archiving.
Earlier binaries, receipts and failures remain unchanged.

## Implementation delta

Only four compiled implementation files differ from coherent05: LLCC, GPU CX
GDSC and SPMI settle already-due operations through their existing validation
and completion paths; USB incorporates the upstream debug/FIFO/LTSSM/port-map
and Gen1 configuration rules while retaining the pinned six-bit TX tuning
contract. The changes do not advance the guest clock or force readiness.
CPU/GIC, board, GCC, UFS, SMMU, PCIe and SDCC2 implementation bytes retain their
preceding identities. The coherent CPU/GIC object layout was not mixed with
the older legacy build.

## Exact-binary component execution

| Suite | Passed checks |
| --- | ---: |
| Real CPU deadline polling | 7 |
| LLCC | 32 |
| GPU CX GDSC | 26 |
| SPMI | 26 |
| USB/PMIC | 46 |
| USB debug registers | 48 |
| Total in this run | 185 |

The CPU payload executed 1,795 real guest operations, including two expected
timeout controls. It did not use host `clock_step` or forced completion.
The other suites retained their normal functional, access-boundary and
applicable migration checks. All six suite controllers returned zero; the aggregate
controller found no remaining owned QEMU process after any suite. Source and
binary identities were unchanged. This is the actual `c6g1` execution, not a
transfer of an earlier binary's qualification.

The merged host CI contract suite separately passed all 54 unit tests. The
first PR85 workflow's eight failures and the subsequent 132 exact-coherent05
correction checks remain in `../ci85-contract-followup`; they are not relabeled
as coherent06 executions or a successful new GitHub workflow.

## Normal Linux16 userspace

The unchanged strict acceptance logic accepted complete responses at guest
uptimes **133.17, 163.94, 194.76**, spanning **61.59 guest seconds**.
Each verified the native UFS `/dev/sda` EXT4 read/write root, systemd PID 1 in
`init_t`, enforcing SELinux and module signatures, and seven required active
services/targets. It verified 177 runtime files including 80 module files.
The kernel, initrd, root, module media, derived debug-UART DT and normal
arguments are the same as Linux15; neither `cpuidle.off` nor
`clk_ignore_unused` is present. The early console hands off to `ttyMSM0`.

Linux16 ran in an independent 8 GiB, two-CPU, network-disabled runtime with
the shared input tree mounted read-only and only its new output directory
writable. Its one normal root-input hash check was retained. The existing
foreign guest was not stopped or modified. Normal stop/capture/QMP quit
completed, QEMU returned zero, the child was reaped, no terminate or kill was
used and the inputs remained unchanged.

The original receipt binds the exact binary and raw serial byte spans. A
reached graphical target does not qualify graphical output. The Fedora
development root and explicit debug-UART DT do not qualify captured Android.
Linux proof source remains maintained in the Linux repository; this directory
keeps its exact executed summary and identity bindings.

## Captured original kernel and six LUNs

The separate normal run preserved the original kernel, captured ramdisk,
full DT and arguments. Six producer-verified read-only raw bases backed new
writable overlays. All six LUNs enumerated at guest 7.815287–8.098417 seconds,
and all six partition tables were observed. Both primary USB TX groups read
`0x3f`, `0`, `0x37`; no unsupported USB access or preceding Hibern8 UIC
readiness failure was logged.

Android userspace still did not run. The first fatal at 10.819163 seconds is
`hq_batt_id_get -> i2c_smbus_write_word_data+0x28`, with the invalid client
pointer `0x00afa658c1ffffff`. This differs from coherent05's NULL-adapter
snapshot and is recorded separately; neither observation establishes the
private client's complete lifecycle or a causal model diagnosis. No universal
I2C ACK or invented battery identity masks it. The later independent SPSS
read at physical `0x780234` remains unmapped and init panics.

The normal failure observer preserved both faults, stopped the owned guest,
captured its state, and completed normal QMP quit with QEMU return code zero.
The observer correctly returns a failed Android verdict. Input digests and
sealed raw-file identities remain unchanged; already-completed producer
hashes were reused rather than rescanning the 128 GB base image.

The captured ramdisk already contained Magisk. These results do not qualify
Boot ROM/XBL/ABL execution, AVB, pristine factory Android, physical power
collapse or analog behavior. The standalone UFS GDSC retention suite remains
unexecuted and excluded from this PR's runtime qualification. Older whole-
machine camera/GCC migration compatibility is not claimed.

## Exact printk representation

The native-kernel-printk.json file stores the complete captured UTF-8 log as
a JSON string. Decoding its text field reproduces all 171,280 source bytes
and the recorded SHA-256, including the kernel's original trailing spaces.
This representation preserves the raw evidence while keeping source
whitespace checks enabled. The original unmodified log remains at the
recorded runtime path; the initial archive/commit attempt's whitespace
failure receipt is preserved outside the source tree.
