# UFS external reference clock migration regression

The standalone test is `test_ufs_reference_migration.py`. It imports the existing
UFS QTest transport and migration helpers from the source directory passed to
`--source`. It never opens the project LUN images: each invocation creates a new
64 MiB file and uses one 128 MiB QTest guest at a time. Each source exits and is
reaped before its receiver starts.

## Completed legacy witness

The immutable full07 binary has SHA-256
`246dd021536f3543e42da78330b2b7dd82ace5c2887cc67af42878253e633769`.
Its `old001` run passed all 14 checks on 2026-11-29 at 01:37:38 UTC, and all six
guest processes exited with code 0 and were reaped. The controller also returned
0. The source inputs and binary remained unchanged during the run.

The positive cases cover PWM with qref never enabled, active HS with CFG1[26]
enabled and qref zero, and HS Hibern8 with the external reference gated. Each
case crosses a real QMP file migration. DMA checks use a nonidentity SID e0 SMMU
mapping, an actual NOP transfer and SCSI WRITE(10), READ(10), and SYNCHRONIZE CACHE,
followed by a comparison against bytes read directly from the fresh test disk.
The restored Hibern8 state rejects exit and a data doorbell until the reference
is restored, after which DMA succeeds.

The negative fixture is a real normal HS checkpoint with only CFG1[26] cleared.
The v1 vendor base is derived from the explicit VMState fields, and six wire
anchors are compared against live source registers before mutation. The entire
stream prefix and suffix are checked for byte equality. Exactly one bit of one
byte changes, at absolute offset 2174410; stream length is 2422990 bytes.

| Artifact | SHA-256 |
| --- | --- |
| Test script | `9c9103fbaec9013606e0e6a76c578a95d08815968c8627511931ab58308665dc` |
| Runtime `old001/result.json` | `118f0dbb3313c6500578f1e9a02924b1ee6c410d5ec4ff3fec26a408719721a8` |
| Normal HS stream | `8b87d92e588674bb5e83b097199df063077a87ff3afaa4ac59c8198e165586f7` |
| Bad HS stream | `710c21a90a23f8bd7c1f8c1c435d51590ff65de914b518eb9efe645cccd4d81e` |

The legacy binary **accepted** this invalid active HS state: QMP reported
`completed`, the receiver remained `paused`, CFG1 was zero, qref was zero, and HCS
was 271. Passing the legacy witness means the defect was reproduced; it is not
evidence that the legacy validator is correct.

Runtime artifacts are under
`/work/qemu-usb-npu-integration-1248/runtime-output/ufs-reference-migration-1248/old001`.
Host owner, tmux launch, controller receipt and a copy of the report are under
`/tank/shared/projects/qemu-tb371fc/.git/ufs-reference-migration-1248`.

## Canonical gate still required

Use a coherent binary containing the canonical UFS migration invariant. Full08
still uses the legacy UFS validator and is not an eligible fixed binary.

```sh
python3 -B test_ufs_reference_migration.py \
  --qemu <canonical-binary> --qemu-sha256 <canonical-sha256> \
  --source <matching-canonical-source> \
  --out <new-runtime-output-directory> \
  --expected-bad-state reject \
  --prior-result /work/qemu-usb-npu-integration-1248/runtime-output/ufs-reference-migration-1248/old001/result.json
```

This gate repeats the three normal migrations and DMA tests, then loads the
exact old normal HS stream as a compatibility control. It finally loads the
exact old bad stream and requires exit code 1 with
`SM8250 UFS migration: inconsistent link or timer state`. The receiver must have
connected to QMP before the load, must never emit RESUME, and must leave the test
disk hash unchanged. A generic launch or migration-format failure cannot satisfy
this gate. With the old-stream compatibility control there are 15 named checks.

Use the coordinated runtime window, the real `qemu-integration-1248` tmux
session, and host `agent-heavy --wait 600` admission. Runtime writes must stay
under its existing `runtime-output` mount. This suite attests device migration
and DMA; it does not claim native firmware, Android, or physical-board userspace.
