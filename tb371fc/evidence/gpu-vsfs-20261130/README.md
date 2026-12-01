# Integrated captured-program VS/FS evidence — 2026-11-30

Final QEMU SHA256: `2f43824ed7861b5553883b52ecbdb8d1c22a60c3b13fd8ae0ff53c49a73ed8ba`. The binary is an incremental development-container rebuild/relink, not a clean full build. Build002 recompiles all five actual linked IR3-header consumers. Build003 recompiles the final A650/raster corrections and preserves those prior objects. Build004 recompiles all five consumers after removing extra EOF blank lines. Every rebuilt object and the complete QEMU binary are byte-identical to the tested build; `final-build-identity.json` records that check. All receipts include the full compile/link commands and source/header hashes.

`captured-driver-runtime.json` records 19/19 device scenarios: nine successful execution cases and ten expected fault cases. `physical26-summary.json` records 26/26 preserved physical pixel comparisons through the original DRAW handler, including the strict historical-to-current template derivation. `targeted-regression.json` records original CP_EXEC_CS, LABEL double draw and authored read-only target checks.

`device-runtime.tar.gz` contains only whitelisted result/fixture/target/log evidence. It includes the before-fix constant-port failure and all final device runs. `runtime-archive-manifest.json` records every member and hash. It contains no OEM firmware image and no QEMU/disk binary. Firmware is supplied separately to the test runner and verified by hash.

The same physical VS512/FS32 programs execute in QEMU, but no new physical device run occurred. The new six-case transform/varying/conditional/perspective/MRT/binary-reload probe has only offline validation. General physical VS/FS acceptance, full GPU startup and Android display remain incomplete.

See [the integrated report](../../tests/results/gpu-vsfs-progress-20261130.json) and [the detailed findings](../../docs/gpu-vsfs-progress-20261130.md). Independent IR3, stage-input, ABI/clipping and template integrity records are in the adjacent evidence directories.

The source whitespace gate excludes immutable raw evidence, whose historical patch records intentionally retain context-line whitespace. Those files remain hash-checked and byte-exact.
