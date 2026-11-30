# GMU LM evidence, 2026-11-30

This directory preserves the actual build and process outputs for the bounded
six-word LM configuration change. Every artifact other than the hash manifest
itself has a SHA256 entry in `artifact-manifest.json`. The original result,
trace, stderr and QMP files have been copied byte-for-byte.

## Outcomes

- `lm-registers-004`: all 8 actual MMIO/reset checks passed.
- `lm-migration-001`: all 4 actual two-process migration cases passed,
  including default state in both directions with legacy native010 and stale
  destination validity clearing.
- `core-default-002`: 7 original firmware ACKs; no CORE_FW_START ACK;
  read fault at PC 0x79ee, GMU 0x1f966, CM3 VA 0x1807e598.
- `core-conditional-002`: 7 original firmware ACKs; no CORE_FW_START ACK;
  original firmware executes all six initialization stores; next read fault
  at PC 0x6b7a, GMU 0x1f8d0, CM3 VA 0x1807e340.

The last two are fault-frontier observations and intentionally have
`success: false`. They are not successful firmware-startup tests.

## Inputs and provenance

`fixture/lm-unconfigured-diagnostic.bin` is a generated 24-byte experiment
input, not a silicon register capture. Its six LE values are
`0, 0, 0, 0xffffffff, 0xffffffff, 0xffffffff`. The firmware recognizes these
sentinels; that does not establish them as hardware reset values.
`fixture/source.json` records this distinction, its generation recipe and
the other required input hashes.

Original firmware, reconstructed command-db and the pre-existing HFI command
file are not redistributed here. The original run manifests identify exact
input paths, lengths and hashes. The firmware hash is unchanged.
The command-db is a conditional reconstruction from the original AOP
allocator, not a live command-db RAM capture.

## Reproduction

The source root's tests directory contains:

- `test_gmu_lm_config.py`: actual QTest MMIO/reset behavior.
- `test_gmu_lm_migration.py`: actual QMP/Unix-socket migration.
- `test_gmu_core_fw_start.py`: real original Cortex-M3 firmware run and
  fault/ACK collection.

All runners take `--qemu` and `--qemu-sha256`, and refuse a binary hash
mismatch. The MMIO test also takes `--firmware`; the migration test takes
`--legacy-qemu` and `--legacy-qemu-sha256`.
The core runner takes `--firmware`, `--hfi`, `--cmd-db`, and optional
`--lm-config-initial-state` paired with
`--lm-config-initial-state-sha256`. Use a new `--out` directory.

Exact launch arguments are in each `result.json`; core runs also preserve
their initial `manifest.json`. Migration source and target arguments are
recorded per case. `build002/result.json` contains the compile and full link
argument arrays, source hashes and binary hash. It keeps the previous IR3,
raster, RPMh, board and SQE overrides and replaces only GMU/harness objects.
`build002/build002.py` reproduces that build in the original development
container with its existing dependencies.

QTest verification observes MMIO rejection through model logs; the real
firmware runs independently show architectural bus faults and CFSR/BFAR.
Migration is component scope with UFS disabled, not a complete Android
runtime migration.

The production source and detailed reasoning are in
`tb371fc/docs/gmu-lm-config-20261130.md`. This evidence adds no new power
status behavior, ACK or sensor sample.
