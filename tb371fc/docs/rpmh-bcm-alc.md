# RPMh ALC requests during late bus handoff

The supplied command database already contains the ALC BCM resource used by
the original APPS and display bus consumers. The earlier model recognized 28
BCM names; the fixed downstream `kona-bus.dtsi` declares those names plus ALC.
This change binds ALC to the existing typed BCM service when the supplied
database contains it. It does not accept arbitrary resource names or addresses.

## Observed failure and source contract

The unchanged captured-device boot on full08 reached
`msm_bus_device_late_init`, which removes the boot-time bandwidth handoff.
At guest time 21.238365 it entered the downstream RPMh timeout diagnostic and
panicked. The QEMU log contains the exact rejected request:

```text
qcom-sm8250-rpmh: DRV2 TCS1 CMD6 unsupported msg=00010108 addr=00050080 data=40000000; no completion
```

The driver printed this eight-command sequence, ordered by virtual clock
domain (VCD). The response column is the header's response-request bit.

| Slot | Resource | Address | VCD | Data | Response | Observed status |
| --- | --- | --- | ---: | --- | --- | --- |
| 0 | CN0 | `0x50074` | 5 | `0x60000034` | yes | `0x10100` |
| 1 | CE0 | `0x5006c` | 6 | `0x40000000` | yes | `0x10100` |
| 2 | IP0 | `0x50070` | 7 | `0x40000000` | yes | `0x10100` |
| 3 | QUP0 | `0x50078` | 8 | `0x61e03fff` | yes | `0x10100` |
| 4 | CO2 | `0x50060` | 9 | `0x20002d9e` | no | `0x100` |
| 5 | CO0 | `0x50058` | 9 | `0x60002d9e` | yes | `0x10100` |
| 6 | ALC | `0x50080` | 10 | `0x40000000` | yes | `0x100` |
| 7 | ACV | `0x5007c` | 11 | `0x60000008` | yes | `0` |

CO2's issued-only status is normal for the non-response command; CO0 commits
the two VCD 9 votes. ALC's issued-only status, together with the exact QEMU
rejection, identifies the stalled command. ACV has not been issued. The
diagnostic reporting no GIC-pending interrupt does not establish an interrupt
routing defect: this TCS has not completed.

The fixed downstream bus driver marks the last command of each VCD with
COMMIT and a response request. It can merge several such groups into one TCS.
`rpmh_write_batch` submits these requests and waits for their completions; its
top-level `wait_for_compl` flag is separate from individual command response
bits. No batch, WAIT-mask, timer or interrupt algorithm needs to be bypassed
to recognize the missing resource.

Primary and predecessor evidence:

- Downstream kernel commit
  `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`, `kona-bus.dtsi`,
  [blob a7306484d3c74cc590524f47241f1f05a526ed99](https://api.github.com/repos/tem423/android_kernel_lenovo_tb371fc/git/blobs/a7306484d3c74cc590524f47241f1f05a526ed99):
  ALC is declared for both `rsc-apps` and `rsc-disp` and is referenced by the
  ALC master. The 29 unique BCM names differ from the previous model only by
  ALC.
- The same commit's `drivers/soc/qcom/rpmh.c`, blob
  `141ecd121440337ecaffb1828fc7071e0c464310`, and
  `drivers/soc/qcom/rpmh-rsc.c`, blob
  `52e07f8745597fd3e598320dd0454487df1962d8`, establish batch submission,
  per-command response handling, completion and the timeout diagnostic.
- Existing [AOP static metadata](../evidence/expansion-20261123/aop-command-db-static.json),
  Git blob `164b7c32e5026abcd9a97e2eddf86d7b985f51c8`, records ALC at
  `0x50080`, slave 5, with auxiliary bytes `0100000000000a00`: unit 1,
  width 0, VCD 10. This is a predecessor reconstruction from the authorized
  AOP partition backup, not a live command-database capture or a complete
  reconstruction of dynamically registered resources.
- Failed full08 binary SHA-256:
  `e52e6c33e00ae983b9471e9e21d4d3735545c7cd1ef05e038acc1cf03ba1b315`.
  Native receipt SHA-256:
  `3c1baf0381e626db2d8f5a010795064760068de3362d1af72e9ee1ebab011487`.
  Kernel log SHA-256:
  `57456698334fbc76c4db43d4431516bac18dc4ddccefd2c6c4ac74cfd201d303`.
  QEMU log SHA-256:
  `bb5abe7a89fc60f86cdbd790c5f6d2737f30bc74d9d228f405517d710768a0d2`.

## Implemented behavior

ALC is a file-backed, named BCM descriptor. Its address, unit, width and VCD
come from the supplied database through the existing strict parser. The
zero-width enable-mask metadata is already valid for BCM resources and does
not require weakening that parser. No ALC address is added to the built-in
synthetic reference database.

The existing service decodes VALID, COMMIT and the 14-bit X/Y votes. An
uncommitted command stages a request for its voter. COMMIT applies staged
requests in that voter's VCD. ALC's `0x40000000` is a valid commit with VALID
clear, so it removes that voter's request. APPS and display keep separate
votes and aggregate through the same existing maximum-request policy.
Other voters' requests survive a single voter's withdrawal.

Commands still execute through the normal virtual-time schedule. Their
issued/completed status, masked interrupt latch, W1C handling, reset and
cancellation behavior are unchanged. Invalid messages, reserved BCM bits,
absent named resources and unknown addresses still stall without a completion.
ALC exposes the same read-only `res.ALC.*` request observations as other
resources. It supplies no physical clock, throughput or latency measurement.

## Migration compatibility

The first 98 resource indices and the main version-3/minimum-version-2 wire
payload retain their original order and size. The generated synthetic
reference table and its byte-for-byte database fixture remain unchanged.
ALC occupies one appended in-memory slot and has a separate optional
`qcom-sm8250-rpmh/bcm-alc` version-1 subsection.

The subsection is present whenever the configured file contains ALC, even
with all votes zero. It contains a 32-bit policy identifier equal to 1 and
the existing 84-byte mutable resource layout: four voters' votes, staged
commands and dirty bits. The full command-database digest continues to bind
the immutable resource configuration. No live address, unit, width or VCD is
loaded from the migration stream.

Before load, output publication and timers are disabled, incoming subsection
tracking is reset, and ALC's mutable state is cleared without changing its
parsed configuration. Duplicate subsections and invalid policy identifiers
reject. Parent validation requires the subsection's presence to match the
configured ALC presence, validates every resource's votes and staging, and
only then restores outputs and pending execution.

Thus old streams without ALC continue to use their unchanged main layout.
A pre-support stream made with an ALC-containing file lacks the required
subsection and rejects before resume instead of inheriting target state or
silently changing the meaning of a stalled request.

## Validation

The full09 binary with SHA-256
`c6089c9858a84e602c5d790daf2e20791034a8fb7886595a8aa01e30f2ee0d8e`
passed **61/61 actual QTest checks** in 22.364 seconds. The independent test
overlay is `tb371fc/tests/test_rpmh_bcm_alc.py`, SHA-256
`bfe463ef4a60f75ec6fe49e88bad888a508112cc1d729b91ebf1a45ed2597be9`.
The binary and test were unchanged during execution. The sanitized
[runtime evidence](../evidence/rpmh-bcm-alc-runtime.json) records the build,
source/test hashes, individual checks, actual stream identities and rejection
diagnostics.

A separate controlled run on the unmodified full08 binary used the same
99-row synthetic file database and the exact eight-slot batch above. It
reproduced the ALC CMD6 stall, left ACV unissued, and produced no completion
interrupt. On full09, ALC's VALID-clear commit completed normally, ACV was
then issued, and the whole batch finished. Tests also covered command
deadlines, masked IRQ/W1C behavior, both 14-bit vote limits, reserved-bit and
unknown-field rejection, same-VCD staging, APPS/display vote isolation,
maximum aggregation, withdrawal and reset. SH0 is deliberately assigned VCD
10 in this synthetic fixture to test a second resource sharing ALC's domain;
this is not a statement about captured SH0 metadata.

Actual file migrations preserved a pending batch at ALC and independent
APPS/display staged votes. The main version-3 payload remained 19,424 bytes
with 98 legacy rows; the optional ALC subsection was exactly 88 bytes,
including its 4-byte policy and 84-byte mutable resource. All subsection
bytes in the staged scenario matched the independently specified voter
state. Thirteen incoming negative controls exited with the expected failure
diagnostic and did not resume: both profile directions, missing and duplicate
subsections, two invalid policy identifiers, and seven vote/staging
violations. The missing-subsection case used the unchanged source database
digest, so a database mismatch did not stand in for the presence check.

A genuine pending no-ALC stream exported by full08 also loaded into full09.
The outstanding IP0 request remained zero at virtual time 999 ns and became
13 at 1,000 ns, preserving the original 600 ns remaining delay. This separate
compatibility result uses the old binary's real stream; it is not inferred
from a new-to-new round trip.

Run the normal 61 checks with:

```sh
python3 tb371fc/tests/test_rpmh_bcm_alc.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --out /absolute/path/to/new-result-directory
```

The optional `--legacy-stream` argument accepts an actual older reference
stream plus its adjacent `.json` export receipt. It adds a separately
reported compatibility result without changing the normal 61-check count.
Component migration uses `ufs-enabled=off`; it does not establish whole-board
migration, passage through the native ALC late-init batch, Android userspace,
or AOP firmware execution.
