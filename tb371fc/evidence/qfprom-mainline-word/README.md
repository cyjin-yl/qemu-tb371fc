# Mainline QFPROM word evidence

These are compact projections of actual completed local executions. Every raw
receipt is identified by size and SHA256. Large migration streams, snapshot
images, QOM trees, protocol drains and full CPU dumps are not copied here.

## Executed scope

| Evidence | Result and boundary |
|---|---|
| [build.json](build.json) | Complete `qemu-system-aarch64` target built from production `7347635032bdffeea0dbb203276657e116440005`, tree `94a85da434d075588636e4137a3b859f86dc0673` |
| [word-component.json](word-component.json) | 35 checks, 16 malformed/mixed admissions, 76 rejected access shapes, and two real pre-word binary comparisons passed |
| [legacy-regression.json](legacy-regression.json) | Unmodified legacy fixture passed all 39 checks, including 177 rejected accesses and legacy v1 migration controls |
| [native06-offline-diagnosis.json](native06-offline-diagnosis.json) | Earlier Linux failure matched against its exact frozen ELF, source and DT; this predates word mode |

The tested current binary is 70,644,344 bytes with SHA256
`f2625fdfbca1b3262c800191420610fdfd79712779c46f48d9e1308f60dfa903`.
The real pre-word binary is 70,632,760 bytes with SHA256
`1b12c5b0490d68abaee34d2aba4f3ea9adc3f79298bdbf09cebdc9385345d5bb`.

The word fixture was executed at test commit
`f840c7da356ce36b6bd2e994e86651fb0122ebbc`; that commit changed no production
source after the build. Its SHA256 is
`a32386b518a6813638d7c2064209b20bb01817d30eb8d1a5825a49b66d823ce2`.
Both retained fixture and transport hashes were verified unchanged.

## What the results establish

The new fixture read exact complete synthetic values, including explicit zero
and all ones. It rejected wrong widths, unaligned/shifted offsets and writes
using model diagnostics plus counter deltas. Its first `0x89abcdef` read
returned that entire word. The 76 negative accesses left the identity intact;
system reset cleared diagnostics and preserved the configured read.

Device and machine properties rejected post-realization changes. New word
properties also could not be enabled after realization in either default-off
or byte mode. Word mode rejected `-only-migratable`, outgoing migration,
`savevm`, `loadvm` and default/byte incoming streams. The `loadvm` receipt
contains the existing v1 section's explicit pre-load-hook error.

For both default-off and enabled-byte profiles, the current binary exported
state to the real old binary, which imported and re-exported it. The current
binary then restored that old-produced stream successfully. A word-configured
destination rejected it. The old binary lacked the new word QOM properties.
Both writers emitted identical nine-byte v1 payloads. These checks concern
that section and those tested whole-machine routes; a failed incoming attempt
does not prove that unrelated RAM was untouched.

All 34 QEMU children in the word test were actually waited for and reaped:
13 expected exit 0, and 21 expected rejection exit 1. The retained fixture
similarly accounted for all 39 children: 10 expected exit 0 and 29 expected
rejection exit 1. There was no forced cleanup, guest `cont`, RAM QTest access
or observed IRQ event. The word execution took 31.092195 seconds. Its wrapper
verified all nine input hash/stat identities unchanged; the retained fixture's
wrapper verified five.

The word fixture uses complete synthetic values. It reads no model source as
its oracle, executes no native kernel, and makes no physical fuse, GPU,
calibration, PHY or rendering claim. Its two real old-binary comparisons were
an explicit local gate; the public CI step has no bundled old binary and
reports that optional gate separately.

## Reproduction and projection limits

The [model document](../../docs/qfprom-gpu-mainline-word.md) gives the fixture
command and access contract. Use a newly built binary, an independently
identified pre-word binary and a fresh output directory. The fixture itself
enforces the unchanged helper/legacy source hashes and actual child cleanup.

The projections were produced only after checking the raw receipt SHA256s,
expected check/process inventories, actual wait records, expected exit codes,
no forced cleanup, complete v1 payload equality, and before/after input
identities. [manifest.json](manifest.json) pins this small public set.

The CI artifact rule excludes `qfprom-gpu-word/**/*.mig` and
`qfprom-gpu-word/**/*.qcow2`; JSON receipts and ordinary logs remain available.

The [conditional reference policy](../../docs/qfprom-gpu-mainline-word-reference-policy.json)
is separate from these component results. The complete candidate
`0x40000000` carries observed bin bits under mask `0xe0000000` and
explicit experimental synthetic zero for the unknown low 29 bits. This
component evidence does not select or attest a later native run.
