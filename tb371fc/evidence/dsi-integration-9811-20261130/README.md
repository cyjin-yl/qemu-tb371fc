# B14 DSI integration qualification — 2026-11-30

The fixed B14 binary passed all four component suites on 2026-11-30. The qualification driver finished at **03:05:31 UTC**, and its host controller returned exit status 0. The [aggregate result](run/result.json), [host controller result](controller/host-result.json), and [controller output](controller/controller.stdout) are original, unedited files.

This directory preserves **22 original files** and this explanatory README. [manifest.json](manifest.json) records each file's original location, byte length, and SHA-256. Original JSON formatting and recorded paths are retained. Binaries, migration streams, large protocol logs, and operating-system images are not included.

## Build identity

| Item | Exact identity |
| --- | --- |
| B14 source commit | `14c60678194de01cafa6a30575656f935bc8bea7` |
| B14 source tree | `a2a77b04962b55f65f77d7081e4dacfa3ac8c46e` |
| B14 binary SHA-256 | `8581807bf459ecefcd832bec076f907bc6c265bb96b5b0db38597099bbf5f52c` |
| B14 binary size | 70,504,920 bytes |
| B14 build receipt SHA-256 | `8c9c15fcbb51d4fa6fee9dc40633b7e58cfe697b584e6c9fcde033f9201d82c2` |
| Frozen B14 receipt SHA-256 | `91f5e3b1e4daa41e61cf7fb16addee8d3b9451d9864ace6b4e5b8e878323704a` |
| Qualification driver SHA-256 | `6efa71ce444b5f5b34a9b72963a330ba59b817b20d844e14244b0ffc613ba89c` |
| Genuine B10 comparison binary SHA-256 | `e6e8b44fcb2b926df7ccf7b801dbe3187ccc06ec2bb413dcc67e60dc80d99729` |

[build/build14-result.json](build/build14-result.json) and [build/frozen-build14.json](build/frozen-build14.json) bind the binary to the source. The aggregate's before/after input records are identical, including both binaries, the build receipt, source commit/tree, and 35 recorded source-file hashes. [run/fixture-manifest.json](run/fixture-manifest.json) binds the 25 exported fixture files to the same commit.

[build/build13-result.json](build/build13-result.json) is retained as **build history**. B13 commit `543a85dbbdaf090f4b6178f7f1867be0dc1fb198` merged the two DSI development lines and preserved the SPSS providers. B14 is its single-parent child and removes the duplicate DSI host source registration in `hw/display/meson.build`. The recorded source hashes change only for that Meson file; the device implementation and fixture hashes are unchanged. B14 was built separately and has its own binary hash. The qualification results below belong to B14.

The historical `source_commit` inside the PLL fixture result identifies its hardware-reference source, **not the QEMU build**. The aggregate, B14 build receipt, and before/after binary hashes establish the tested QEMU identity.

## Actual results

| Suite | Passed checks | Evidence and scope |
| --- | ---: | --- |
| DSI host core | 26 | [Core compile](suites/host/core-compile.json) and [core result](suites/host/core-result.json): ASan + UBSan, `-Werror`, and `-fno-sanitize-recover=all`; compile and execution returned 0 with empty stderr. |
| DSI host in QEMU | 27 | [Host result](suites/host/result.json): MMIO, packet boundaries, DMA, timing, reset, IRQ, unsupported operations, migration guards, and an executed TCG command fixture. |
| Genuine pre-host comparison | 1 | The host suite also generated an unmodified stream with the frozen B10 binary and verified rejection by the enabled new profile before device loading. This is separate from the 27 current-candidate checks. |
| Host-to-PHY reset wiring | 3 | [Reset result](suites/reset/result.json): compiled GPIO behavior and host MMIO wiring. This suite did not execute a guest CPU. |
| Existing dual-bank PLL contract | 36 | [PLL result](suites/pll/result.json): digital programming, clock propagation, reset and migration. Includes 3 completed migrations, 2 profile rejections, and 4 single-bit stream rejections; 8 stream-file hashes are retained in the receipt. |
| SPSS GLINK provider preservation | 9 | [GLINK result](suites/glink/result.json): executed guest operations and provider/serialization behavior, including 3 normal streams. Remote-peer acceptance and firmware readiness remain unverified. |

The corresponding [host](run/host-runner.json), [reset](run/reset-runner.json), [PLL](run/pll-runner.json), and [GLINK](run/glink-runner.json) runner receipts all report exit status 0. Every suite's result hash matches the aggregate.

The core ran with `ASAN_OPTIONS`, `LSAN_OPTIONS`, and `UBSAN_OPTIONS` **unset**. This qualification did not use the earlier local LSan workaround. The compile command and all 26 individual core PASS lines are preserved.

The host suite's TCG case executed the authored guest command code. Its receipt records zero host command-MMIO writes, zero host packet-memory writes, no host IRQ injection, and no PHY-ready injection for that case. It records the guest mailbox, packet hash, guest-source hash, and executable hash; [guest-compile.json](suites/host/guest-compile.json) preserves the build command. The separate component fixtures do program reference MMIO and packet RAM from the test harness. Their activity is not attributed to the guest.

## Process observation and cleanup

The driver ran inside the container at nice 10 and best-effort I/O priority 7. Read-only descendant sampling observed **55 QEMU processes**: host 9, reset 2, PLL 39, and GLINK 5. Every observed QEMU process had the required priority. No observed process with the same identity remained at the final checks.

This sampling is not a complete process-event trace. In particular, the PLL fixture recorded 40 QEMU command instances but the sampler observed 39; it does not establish the priority history of that short-lived unobserved instance.

The host and GLINK receipts supply **14 individual wait/reap records**:

- 12 normal processes received QMP quit and were reaped with exit status 0.
- 2 host incoming-migration rejection processes were reaped with the expected exit status 1, without QMP quit because they had already exited.
- These 14 records report no forced terminate or kill.

The inherited reset and PLL fixtures use `CameraRig.close()`, whose cleanup is `terminate()/wait()` with an optional kill fallback. They do not provide equivalent per-child cleanup receipts. Their success and empty final observed-process lists do not establish that every child used QMP quit or that the fallback was never used.

## Evidence boundary

This run qualifies the fixed component implementations and their integration. The DSI host receipt explicitly reports **zero attested frames**, no panel attestation, no OS-boot attestation, and no measurement of the physical host revision. Digital reference delays do not establish analog PLL behavior. The GLINK receipt does not attest a real remote processor or secure-service backend.

The separate native Linux 05 run uses its own inputs, observer, stopping rules, and receipts. Its boot or display outcome is not part of these four component suites. This bundle supplies no new Android, physical-panel, DSC/DSI end-to-end display, original-firmware, or disk-snapshot execution claim.

The [qualification driver](driver/qualify_dsi_integration.py) is included byte for byte for review. The small GLINK [guest compile command](suites/glink/guest-compile.json), [resolved contract](suites/glink/contract.json), and [source identities](suites/glink/sources.json) are retained alongside the result. The manifest binds the archived files; it does not replace the omitted binaries or streams.
