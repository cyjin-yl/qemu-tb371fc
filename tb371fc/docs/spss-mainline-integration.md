# SPSS mainline integration

This change ports three bounded SPSS interfaces onto
[main at ceea05c4806fe2df34fdbbf89a0201894dd3903b](https://github.com/cyjin-yl/qemu-tb371fc/commit/ceea05c4806fe2df34fdbbf89a0201894dd3903b).
The default machine profile remains off for all three interfaces.

## Source provenance

| Feature | Original feature commit | Machine option |
| --- | --- | --- |
| Four absent-SPU input words | [000f08edbc0d2e9283ec985001650382f50ece2d](https://github.com/cyjin-yl/qemu-tb371fc/commit/000f08edbc0d2e9283ec985001650382f50ece2d) | `spss-emulation-reference=off|absent` |
| Guest-driven RMB mailbox | [22973a96e67b944b4dd622ec5eb610df86f0c28d](https://github.com/cyjin-yl/qemu-tb371fc/commit/22973a96e67b944b4dd622ec5eb610df86f0c28d) | `spcom-reference=off|on` |
| GLINK advertisement stores | [b2705408fdd5c67753b098fcbb1201a681d504b8](https://github.com/cyjin-yl/qemu-tb371fc/commit/b2705408fdd5c67753b098fcbb1201a681d504b8) | `spss-glink-reference=off|on` |

The final files were read from the pinned full19 snapshot
`b2705408fdd5c67753b098fcbb1201a681d504b8`. The four model C/header files,
two Python fixtures, eight AArch64 fixture files, three register contracts,
and existing mask documentation are byte-identical to that snapshot:
18 exact copies. The GLINK Python fixture differs only by removal of one
trailing blank line at EOF; its parsed Python AST is identical to the source. Their full source and imported SHA256 values and file modes
are recorded in [spss-mainline-provenance.json](spss-mainline-provenance.json).

The three feature Markdown documents retain their historical results with
an explicit historical banner and immutable links to the full19 evidence.
Their source and resulting hashes are also recorded. Historical full06,
full18 and full19 receipts are not new validation of this mainline port.
The existing `qce_bam_test_transport.py` is unchanged and was checked to
match the full19 helper exactly.

## Board and build integration

Only the following spans of `hw/arm/lenovo-tb371fc.c` change:

| Span | Added behavior |
| --- | --- |
| Includes and `TB371FCMachineState` | SPSS-utils include; absent/profile/mailbox/GLINK fields |
| SPSS block in `tb371fc_create_boot_resources` | Retain the mask owner; enable and map exact RMB leaves and SPI 352 for SPCOM; map exact GLINK stores independently |
| `vmstate_tb371fc_spss_config` and `tb371fc_create_spss_utils` | Equality-checked profile identity; four read-only words only for the absent profile |
| `tb371fc_init` | Invoke SPSS-utils creation after existing boot resources |
| SPSS option getters and setters | Validate `off|absent` and reject changes after creation |
| `tb371fc_instance_init` | Initialize all three options to off |
| `tb371fc_class_init` | Publish the three machine properties and bounded contracts |

The board's CPU, GIC, UFS, SDCC2 and SMMU implementation is not modified.
Only the SPSS-specific pieces of the original absent-SPU commit are ported.
The new utils source is selected in `hw/arm/Kconfig`, declared in
`hw/misc/Kconfig`, and wired into `hw/misc/meson.build`.
All existing workflow gates remain; three dedicated SPSS gates are added.

SPCOM and GLINK remain independently selectable. Their guest fixtures also
select `spss-emulation-reference=absent` and verify the input word at
`0x01fc8004`; that prerequisite and assertion are preserved.

## Defaults and migration compatibility

With all options off, the four utils words and eight additional RMB words
are unmapped, no mailbox IRQ is connected, and the three GLINK stores are
unmapped. The original one-word mask device keeps its disabled-by-default
access contract.

The original mask device's version-1 main payload remains 25 bytes.
SPCOM on appends its 12-byte mailbox subsection; GLINK on appends its
21-byte subsection. An off option emits neither of those subsections.
The separate utils child has the original 64-byte immutable profile payload
and exists only for `absent`.

The board now always registers
`tb371fc/spss-emulation-reference-config`, including when the option is off.
It serializes an equality-checked uint32 profile, 0 for off and 1 for absent.
This follows the existing always-registered USB configuration convention
and lets streams produced by this implementation reject off/absent
configuration mismatches.

Consequently, only the legacy device payload is described as unchanged:
the whole-machine stream gains a configuration section and its framing even
with the default profile. Cross-version migration to or from a build lacking
that section has not been validated or promised. The focused tests cover
configuration checks and restore within the implementation under test.

## Validation for this port

Local checks completed in CT102's `qemu-tb371fc-dev` container:

- Compared all 22 imported files against the pinned snapshot and verified
  the expected 18 exact copies, three historical-document edits and one
  trailing-blank-line cleanup with identical Python AST.
- Preserved source file modes and verified the unchanged transport helper.
- Compiled all three Python fixtures with `py_compile` and parsed all
  imported JSON contracts.
- Reviewed the board diff and checked changed lines for unrelated CPU,
  GIC, UFS, SDCC2 or SMMU edits.
- Ran `git diff --check`.

A second local QEMU build and guest run were deliberately not scheduled
while the shared container was building the independent RSC change.
No new runtime success is claimed here. The exact published commit must
pass the dedicated build and existing functional gates in
[the workflow](../../.github/workflows/tb371fc.yml), including these additions:

| Gate | Required result |
| --- | --- |
| `test_spss_utils_reference.py` | 28 passing checks |
| `test_spcom_mailbox.py` | 8 passing checks, 4 processes, one normal checkpoint |
| `test_spss_glink.py` | 8 passing checks, 4 processes, three read-only checks of unmodified QEMU-produced streams |

The SPCOM and GLINK gates require the guest-driven transport assertions:
no host peripheral writes, IRQ injection or model-state oracle. GLINK also
requires no QOM usage. Their AArch64 probes preserve the exact direction,
width, reset, migration, FIFO and pending-interrupt assertions from full19.

A local reproduction after a dedicated build is:

```sh
BUILD_DIR=/work/qemu-spss-build JOBS=2 sh tb371fc/scripts/build.sh
python3 tb371fc/tests/test_spss_utils_reference.py \
  --qemu /work/qemu-spss-build/qemu-system-aarch64 --out /work/spss-utils-results
python3 tb371fc/tests/test_spcom_mailbox.py \
  --qemu /work/qemu-spss-build/qemu-system-aarch64 --out /work/spcom-results
python3 tb371fc/tests/test_spss_glink.py \
  --qemu /work/qemu-spss-build/qemu-system-aarch64 --out /work/spss-glink-results
```

## Runtime boundary

SPCOM supplies local latches and their real GIC interrupt from guest writes.
GLINK accepts local advertisement and notification stores, while shared RAM
and FIFO ownership remain with the guest. There is no remote SPU/RPMSG peer,
secure firmware execution, VERSION acknowledgement or inbound reply.

These contracts make no claim about Android boot completion, QSEE secure
services, keymaster, keystore or storage-checkpoint readiness. Those require
their own unchanged-input runtime evidence and implementation work.
