# Integrated native GPU verification — 2026-11-30

Final binary SHA256: `435ec988e62aab84144b4119a188dd678bd04156fc47ab859122370b56bd7ae9`.

All 12 component/frontier suites in `runtime-summary.json` completed and met their respective assertions. `original26-summary.json` and `authored26-summary.json` each record 26 passed comparisons with no failures or timeouts. They use the preserved physical corpus and compare every visible byte and native padding.

`double/` and `label-double/` retain actual result JSON and render-target bytes for successful and read-only-target cases. The original handler's diagnostic bootstrap words and resulting patched image hash are recorded; the handler body itself is unchanged. LABEL tracking is an explicit scratch-control initialization, not default secure startup.

`lm-mmio-result.json`, `lm-migration-result.json`, and `gpu-rsc-result.json` record 8, 4 and 13 real QEMU checks, respectively. `gmu-default/` and `gmu-conditional/` both record actual original-firmware bus faults and seven preceding ACKs. Their runner exit status is 1 and their `success` is false. The enclosing regression verifies these specific boundaries; it does not convert them into CORE_FW_START or Android GPU success.

The conditional LM file and its provenance are under `../../tests/results/gmu-lm-config-20261130/fixture/`. The GMU branch also contains a separate original-firmware experiment proving preservation of non-sentinel overrides. That experiment identifies its own binary hash; it is not presented as a run of this final integrated binary.

`build001.json` and `build002.json` retain complete incremental compiler and linker commands, object and source hashes, inherited binary identities and unchanged-baseline checks. This was an incremental integration, not a clean full build. `incremental-build.py` and `integrated-runtime.py` preserve the actual environment-specific invocations. Tests themselves live in `../../tests/` and accept explicit binaries/firmware/output paths.

`source-sha256.json` records all six changed production files and external unchanged test-helper dependencies. `gmu-independent-review.json` is a separate read-only review, not another execution of the tests.

`raw-runtime-evidence.tar.gz` contains the selected unmodified runtime outputs for all final suites, including all case fixtures, physical/native RGBA8 bytes, native result JSON, complete render targets, QMP records and logs. `raw-runtime-manifest.json` lists every uncompressed member and SHA256. The archive was reopened and every member verified against that manifest. No OEM firmware image, QEMU binary, object file or migration RAM payload is redistributed here.

The directory manifest hashes every artifact except itself. The central report is `../../tests/results/gpu-native-progress-20261130.json`; the technical explanation is `../../docs/gpu-native-progress-20261130.md`.
