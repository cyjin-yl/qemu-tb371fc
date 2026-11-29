# Direct-kernel UFS SMMU handoff reference

`ufs-boot-handoff-reference=on` requires `ufs-enabled=on`. It defaults off.
The captured vendor device tree has no `iommus` property on the UFS node,
while the apps SMMU carries `qcom,skip-init`. Its driver preserves existing
TRANS stream entries and context banks, then enables faulting for unmatched
streams. Starting with an entirely empty SMMU therefore rejected UFS SID e0.

At reset this explicit profile seeds the last SMR with exact SID e0, selects
the last context bank with S2CR TRANS, and describes an AArch64 stage-1
context with translation disabled (`SCTLR.M=0`). On this board those are
SMR127 and CB95. All accesses still use the normal SMMUv2 matching and
translation code. No permanent SID exception or global fault-disable path
is added. The guest may invalidate the SMR, change the S2CR, or program an
actual translation table. Other stream IDs retain their prior semantics.

These are declared virtual firmware-handoff values, not sampled silicon
registers. The standard default v2/v3 migration fields stay unchanged. The
optional profile subsection binds both its presence and the SID, so source
and destination must agree on the reference configuration.

The full08 captured boot actually enumerated all six supplied LUNs as
sda–sdf and read partition tables, resolving the prior unmatched-stream
fault. Its next recorded failure was SDHC2's unrelated vendor register.
The compact evidence is `docs/evidence/2026-11-29/full08/captured-boot-progress.json`.
This is direct-kernel boot evidence; it does not claim boot-ROM execution,
Android userspace, or that standalone handoff migration tests have run.
