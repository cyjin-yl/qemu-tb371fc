# PMIC / AOP / MDSS component evidence

This packet contains the successful fresh-build receipt and component results for
commit `3d0d50201f2e84f3e94c0badeec2afa0d1cd3bb9`, tree `34b20a263098adc183259de0ff734b749b793d02`.
The recorded QEMU binary is **67,190,912 bytes**, SHA-256
`8f6a4cde346e9c58a4ce329ee0bd412c048c0877d03fd2f31d6e27c32cc3f384`. The binary itself is not included or executed by this export.

## Recorded result and scope

**102 passing recorded groups = 92 groups from five complete component suites +
10 cases from an ordinary provider subset.**

| Result directory | Passing groups | Scope |
| --- | ---: | --- |
| `pmic` | 11 | Complete PM8150 I/O component suite |
| `aop-image` | 13 | Complete AOP load-state component suite |
| `aop-old` | 30 | Complete existing AOP reference component suite |
| `spmi-old` | 26 | Complete existing SPMI PMIC arbiter component suite |
| `mdss-ubwc` | 12 | Complete new MDSS UBWC component suite |
| `display-provider-regression` | 10 | Selected ordinary GDSC / DISPCC / DSI / DP cases |

The provider subset calls the original two GDSC, two DISPCC, three DSI, and three
DP test functions with their original main-loop constructor options. It does not
run the complete provider suites, their migration tests, or malformed-stream
tests, and it does not change their `EXPECTED_CHECKS`. Provider cleanup retains
the original harness's normal **SIGTERM** behavior and records owned-child
`Popen.wait()` / reaping; it is not QMP-quit cleanup. The provider result embeds
the per-fixture cleanup receipts and before/after input identities.

No native Linux boot result is represented here. The build controller records
`full_linux_guest_started: false`; the MDSS result records no Linux boot or
rendering test. Its child IRQ levels are QTest fixtures with zero production
child producers. Component success does not establish native display output.

## Original artifacts and derived metadata

The twelve original artifacts preserve their exact bytes: `attempt001/result.json`,
the six `attempt001/t/*/result.json` files, successful `build.log`, `version.log`
and `machines.log`, plus `controller001.py` and `provider-regression001.py`.
All twelve source files were checked by SHA-256 and file metadata before and
after copying; every staged copy was read back and matched its source bytes.

`source-manifest-summary.json` is derived metadata. It records the original
manifest's SHA-256 and its 14,729 blobs plus 15 gitlinks. The builder verified
every copied blob, checked the full blob manifest before building and after
testing, and recorded `source_blobs_unchanged: true`. Export verifies the
manifest identity/counts and immutable Git tree metadata; it does not repeat the
source-file walk. The complete manifest is omitted because the Git tree already
identifies its blobs. QEMU/kernel binaries, firmware, memory and migration-stream
archives are not part of this packet.

`artifact-index.json` records SHA-256 and byte counts for every other packet file.
The index excludes itself to avoid a circular hash; its identity and the packet's
complete file count and byte count are reported by the export receipt outside
this staging directory. This README and the manifest summary are derived text,
not replacements for the original receipts.
