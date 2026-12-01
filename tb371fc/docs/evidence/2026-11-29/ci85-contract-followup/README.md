# PR85 CI contract follow-up

The first GitHub component run on head
`044df4d40c243d44229ae8028570b300d1fb26e2` passed **103 of 111** public
component gates and then stopped. Its run is
[46228929386](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/46228929386).
The CPU functional job and independent six-LUN handoff workflow passed;
later integrated component/Linux steps in the failed board job were
skipped. The first failure remains a failure.

## What was corrected

| Gates | Observed cause | Correction |
| --- | --- | --- |
| GENI clock/reset; UFS register/DMA | Producers returned success with 9 and 65 distinct checks; CI still required 6 and 56 | Update these two exact counts |
| Camera, display, NPU, video GDSC | Fixtures expected a rejection for the now source-bound CBCR bit 12 | Exercise all supported retention combinations; retain exact rejection/state checks for real reserved bits 11 and 15 |
| RPM and DDR stats offsets | Their neighbors include separately modeled, disabled AOSS record windows | Keep exact null-region errors for real holes; require exact AOSS read `reference-disabled` and write `read-only-records` errors for modeled windows, with unchanged state |

The GDSC CI masks become `0x7001` (camera/display/video) and
`0x7003` (NPU). The plan changes exactly six fields: two counts and four
masks. All 116 plan entries, their ordering, the 111 component/5 Linux
partition, verdict logic, per-check requirements and uniqueness checks are
preserved. The dedicated standalone UFS GDSC retention test remains outside
this work and is not invoked or qualified.

The workflow's printed PCI UFS summary also stops hard-coding an obsolete
17-case label. The actual full test command remains unchanged; the first
run reported 41 PCI UFS checks.

## Actual local revalidation

The immutable coherent05 binary is
`aa38dd949c97e76a41bc84e70ba755283e723aced3163391bd801fe680ed7f7e`,
compiled from `6e9c2b87cdd81a85f15584c257230148c02f81b5`.

| Suite | Actual checks | Process |
| --- | ---: | --- |
| RPM stats offsets | 20/20 | exit 0 |
| DDR stats offsets | 20/20 | exit 0 |
| Camera GDSC | 29/29 | exit 0 |
| Display GDSC | 20/20 | exit 0 |
| NPU GDSC | 21/21 | exit 0 |
| Video GDSC | 22/22 | exit 0 |
| CI contract unit tests | 54/54 host-only | exit 0 |

The two aggregate receipts bind every executed test source, result SHA and
binary identity. Both report unchanged inputs and no remaining owned QEMU
process. The 132 device checks run the existing public regressions,
including their existing normal migration paths. They are not a substitute
for the new commit's full GitHub workflow.

`stats-import-failure.json` preserves an earlier local preparation failure:
the frozen helper closure omitted `rpmh-reference.json`, so neither test
reached a guest. The exact pinned fixture was then added, imports were
checked, and the two suites were rerun into a new output directory. The
failed receipt was not rewritten as a pass.

Every one of the 48 compiled-source hashes recorded by the coherent05 build
is checked again before this follow-up commit. No model C, header, compiled
configuration or binary is changed. The original Linux15 proof and the
captured Android failure retain their original qualification and limits.

## Original failure and offline contract replay

`first-ci-failure-summary.json` preserves the original failed workflow,
artifact digest, per-result/stdout identities and exact failure reasons.
It is not reclassified as a pass.

The unchanged strict CI judge was run offline against the six new
coherent05 reports and the earlier coherent03 GENI clock/reset (9 checks)
and UFS register/DMA (65 checks) reports. All eight contracts passed.
`eight-report-judge-result.json` binds their original hashes and the final
CI source. This validates the result-consumer contract; it does not imply a
new execution of the two earlier guest suites.
