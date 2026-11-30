# Mainline core integration acceptance (2026-11-30)

This receipt set tests the whole CI-built QEMU executable, SHA-256
db898f9bd12cc49e1767c5bb28871f9b2103630f7acdcc42e38f2a95dd6741d7.
The GitHub Actions checkout is 0edc2b0a1e9a04450b36589ba4d9ec2937681901;
its tree is identical to PR #105 head
1b1100449a5d44bf2ea97b21d8a2d05904d7e56a.
The archive digest, embedded source-commit, binary manifest and two already
passed CI component receipts were checked before local execution. Dynamic
libraries and --version were also checked in the execution container.
See ci-source-binding.json for the exact artifact and binary identities.

All six component suites passed against that same executable:

| Suite | Measured result |
|---|---|
| PSCI cpuidle | 12 checks; 10 processes; sleeping/sticky migration, old identities 1 and 2, contradictory and duplicate subsections |
| Mainline wake reference | all 3 cases: original, extended, extended with SCM |
| Branch SGI wake | positive and feature-off control; 2 processes |
| PMIC and USB | 46 checks |
| SDHCI | 101 checks; 16 processes; no legacy binary supplied |
| EUD | 83 checks; 5 processes |

The mainline wake-reference receipt retains its existing script's legacy
reference_profile=2 metadata label. The integrated board migration identity
is 3; PSCI CPU_SUSPEND feature bits remain 2. The actual wire identity is
covered independently by the cpuidle stream checks, which reject both older
board identities 1 and 2. The original receipt has not been rewritten.

The original aggregate wrapper then rejected the board-profile negative
check because it expected the phrase “mutually exclusive”, while the board
correctly exited 1 with “select only one UFS SMMU handoff profile”.
The original initial-wrapper.json is retained unchanged. Only the two
profile rejection invocations were repeated with their exact expected
diagnostics. Both board-level and device-level conflicts exited 1 before
continuation. No component suite, production source or binary was changed
for this correction. qualified.json binds both stages and records the
final passing qualification.

Every acceptance subprocess was waited and reaped; no invocation timed out
or needed forced cleanup. Binary and six suite script hashes were unchanged.
Execution used one host heavy-work admission and the existing developer
container limits (4 CPUs, 4 GiB memory, 6 GiB memory-plus-swap), with low CPU
and I/O priority. Each suite ran sequentially.

These are executed emulated-component results. They do not establish native
Linux login, Android boot completion, physical display transport or physical
power residency. Those have separate run-specific receipts.
