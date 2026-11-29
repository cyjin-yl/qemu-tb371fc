# Pinned upstream reconciliation review

This review reconciles the measured canonical source snapshot
`d6a17e19c900e52a364f68e7f59fb6096bc867bc` with merged upstream
`a26b2dcf06edb01eb78cfedeb9ecd764d504c02b`. The common public base is
`464bd35a046e77af57403561d9e9eaf2cddd8e90`. Preparation touched only
`/work/qemu-upstream-reconcile-1248`; the integration owner performed the
subsequent real two-parent Git merge. This review did not start a guest.

## Upstream scope

| PR | Pinned source | Status in retrieved metadata | Scope |
| --- | --- | --- | --- |
| [77](https://github.com/cyjin-yl/qemu-tb371fc/pull/77) | `e2d335f9e75b2460db0cc1c44252379e97135b98`, merged as `a26b2dc…` | Merged, 2026-11-29 02:29:29 UTC | All 32 changed files considered in the three-way merge |
| [75](https://github.com/cyjin-yl/qemu-tb371fc/pull/75) | `1793e504fbe5333f88204bd570cc4a442d705cc8` | Open draft | Preserve reviewed frozen PMIC/GDSC work already in canonical; the 40-file comparison is against its older `8b442600…` base |
| [76](https://github.com/cyjin-yl/qemu-tb371fc/pull/76) | `8ad6a981c8b38b22a2b5abd037bb28e535ede25f` | Open draft | Inventory all 182 paths; preserve reviewed frozen bundles rather than replace canonical with the whole draft |

The two draft PRs are not part of the `464bd35… → a26b2dc…` upstream
history. Their runtime claims do not qualify this merged binary. The exact
pinned per-file inventories and retrieved metadata are in
[merge-review.json](merge-review.json).

## Resolved contracts

- Eight CPU/GIC files match upstream byte for byte. The separate sticky
  WakeRequest respects pending/enabled/nonactive interrupt eligibility,
  preserves CPU_OFF, clears through the guest's WAKER handshake or reset,
  and is redriven after incoming migration. The corrected enabled machine
  profile is 2. The new ARMCPU field requires a full fresh object build.
- PSCI accepts the two exact upstream R7 state values and retains context
  through standby. The temporary state-zero-only rejection is superseded.
  The canonical narrow SMCCC provider remains in the default dispatch path;
  ordinary PSCI dispatch remains authoritative.
- Enabled I2C uses ten controllers and GI22; disabled I2C keeps the original
  nine devices and GI21. The old `geni-i2c-native-se4=on` argument remains an
  immutable compatibility alias requiring I2C enabled. It does not select a
  separate topology or migration identity. The old GI41 identity is rejected.
- GCC uses version 4 with minimum version 4 and the corrected WRAP1 console
  seed. Canonical qref, PCIe selection and SDCC guards remain present, as do
  the source-qualified CBCR fields and the other reviewed device models.

The important semantic conflict was textually clean: the canonical
`target/arm/tcg/psci.c` still rejected both R7 states. Merely accepting its
automatic merge would have disabled PR77's intended behavior despite
importing all the new CPU/GIC files.

## Draft replacement hazards verified at the pinned head

Pinned PR76's UFS `qcom_ufs_phy_can_start` still requires `qref_clk` for PCS
readiness. Its GCC reset still seeds WRAP2 at `0x1e4d4` / RCG 128 / vote
`0x52010`, and its GCC pre-load guard lacks canonical PCIe/SDCC profile
binding. Copying those entire files would regress the reviewed separation
between PCS/PWM and the external HS device reference, the UART correction,
and migration guards. The retrieved Git blob identities and bounded source
excerpts are preserved in the JSON receipt.

Newer draft-only SPI, DWC3 observation, UFS configuration-descriptor and
UTRLCLR work remains outside this reconciliation's blanket approval. Those
features need their own source and binary qualification if integrated later.

## Validation completed before final binary execution

The original and merged CI orchestrator each passed all 54 host tests.
An independent normalized plan comparison retained all 116 cases in the
same order and allowed exactly 13 declared field changes: six GCC version
expectations and seven I2C topology/profile fields. It preserved SPMI's
26-check requirement and the camera's paired control/CFG windows. Literal
fingerprints were updated only after that content comparison.

All 16 changed Python files parsed successfully. The three variants of the
PSCI/SMCCC guest probe assembled, compiled and linked through seven actual
cross-toolchain commands. Both fixture-only and complete patches passed
`git apply --check` against the frozen canonical inputs. The 14 frozen core
file hashes remained unchanged throughout fixture preparation.

| Artifact | SHA-256 |
| --- | --- |
| Core patch, 14 files | `5ea38e537f390c1decb46bdfef018ecffd3b7a6aa682067e2ff72c09c30b367b` |
| Fixture/docs patch, 23 files | `62ff3f1ba4d642c2c5be5228a57537b22711789497e84a24bf27094f12cc173f` |
| Complete patch, 37 files | `158a71666f31addf50c50c469b08139786d92767cd8e3b722ba96cc5ec701b40` |
| Complete manifest | `5f3424e6eb747250b4afb2f2bd10bf0c76e704f69d2c992a2112a763ea7fefaf` |

The manifest binds every before/after file hash, compiler invocation and
host-test log. None of these source checks substitute for final-binary TCG,
device migration, Linux userspace heartbeat or captured six-LUN execution.
Old GCC v3 whole-machine streams, enabled PSCI profile 1 and native GI41 are
not claimed compatible with the merged contract.

## Separate UFS retention review

The proposed retention patch correctly publishes actual GDSCR bit 11 before
the power transition and limits context retention to an idle Hibern8 link
without an in-flight UIC operation. Review found that incoming UFS
`power_on` could overwrite GCC's real power input: a collapsed Hibern8 state
with PHY_POWER clear could survive a single wire power-flag change. This
was a static finding; no executed bad-stream result was claimed.

Additive patch
`bd7cf54fea607d049eab2c93f1fbd484bc362e69254f8289e5476ad9197eb096`
adds a nonmigrated `provider_power_on`, written only by the power GPIO, and
compares the incoming flag with it before the retention checks. Independent
static re-review confirmed that fix and the unchanged main wire layout.
The retention owner is responsible for the real positive collapsed stream
and precise single-flag rejection on the final binary.
