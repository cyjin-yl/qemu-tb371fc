# PMIC / AOP local qualification evidence

This package records one fresh QEMU build and **80 passing local model test groups**. It does not claim public CI acceptance, a Linux boot, DSP firmware execution, analog measurements, physical hardware validation, or visible backlight output. Native Linux evidence is maintained separately.

## Source and binary identity

- Compiled source: `fa91c24b84947179a114abc7921f969011fe90bd`, tree `b4507932aff69027c1323ae9e49660f3632ddd7c`.
- Final test source: `1fa7d8f86a3da9ec1dfd87e8097d9899e25d3fbb`, tree `37a36f6e4c3a868c34432c954581ab50acd86ae2`.
- The only difference is `tb371fc/tests/test_pm8150_io.py`. Model sources were unchanged; the successful binary was reused without recompilation.
- Binary: 67,151,064 bytes; SHA-256 `9a5a5985965835dfbf47481426dc813596d964c54a7da95e7e6fa4e13f369ea5`. The binary itself is excluded from this package.
- Final local qualification: [qualification-result.json](qualification-result.json), SHA-256 `b9978792a918ac56fa4db8610b61ad5e50cb231d3da8fee0273b3e40e6e3838f`.

## Actual model tests

| Suite | Passing groups | Original result |
| --- | ---: | --- |
| PM8150 digital I/O | 11 | [pmic-result.json](pmic-result.json) |
| AOP image load-state | 13 | [aop-load-state-result.json](aop-load-state-result.json) |
| Existing AOP reference | 30 | [aop-reference-result.json](aop-reference-result.json) |
| Existing SPMI arbiter | 26 | [spmi-reference-result.json](spmi-reference-result.json) |

All four results bind the same binary SHA-256. Qualification 003 ran the corrected PMIC suite and revalidated the **unchanged original receipts** for the 69 AOP/SPMI groups already executed in attempt 002. It did not rerun those groups or inherit results from another binary.

The 11 PMIC groups include both real mismatched-profile migration directions. Enabled to disabled fails on missing `qcom-pm8150-io-reference` instance 0; disabled to enabled fails on the arbiter's exact `50010400 != 50010000` profile marker. Both destinations exited 1; both sources reported failed migration in this run. The final qualification records zero remaining owned QEMU processes and unchanged protected inputs/binary.

## Preserved failures and build evidence

Attempt 001 stopped before compilation because Python `ensurepip` was unavailable. [attempt001-result.json](attempt001-result.json) and [attempt001-build.log](attempt001-build.log) retain that failure. Necessary Debian build dependencies were then installed; the source was not changed to evade configuration checks.

Attempt 002 compiled QEMU successfully, loaded that exact binary with `--version`, and enumerated `tb371fc` with `-machine help`. Its **overall receipt remains failed** because two PMIC test checks failed. [attempt002-result.json](attempt002-result.json), [attempt002-pmic-result.json](attempt002-pmic-result.json), and the complete [build.log](build.log) preserve the original outcomes. [build-scope-summary.json](build-scope-summary.json) is explicitly a derived summary of the successful build steps, not a replacement success receipt.

The test-only follow-up enables USB through the actual machine property (board initialization overwrites the child global), binds both resulting QOM properties, updates the precise rejection diagnostic, and adds reverse-direction migration rejection. The 62-entry coexistence expectation and model defaults were retained.

## Package integrity and scope

[compiled-source.json](compiled-source.json) and [qualification-source.json](qualification-source.json) separate compiled and test source identities. [artifact-index.json](artifact-index.json) records every packaged file's byte count and SHA-256 and distinguishes unchanged originals from derived text. Original receipt/log bytes were copied without rewriting; container paths inside them describe their execution environment. The export rechecked the source files after reading them.

No kernel, firmware, guest memory dump, large source archive, or executable binary is included. This package contains local model qualification only. Public CI must independently validate the published source head.
