# DP admission cleanup: preserve strict quit verification

PR 108 CI run [46371695796](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/46371695796) reached the DP fixture and then failed cleanup for `disabled-mdss-parent`. The child had correctly exited with code 1, emitted the MDSS provider rejection and been waited/reaped. However, `DpRig` still attempted a QMP handshake for an expected realize failure. Cleanup observed a live child and attempted `quit` while the failed startup was closing its QMP endpoint. The actual send raised `BrokenPipeError`, so the shared verifier correctly rejected the missing ACK. The receipt does not timestamp exact socket-close versus process-exit ordering; the deterministic test below separately forces the child-exit race.

[ci-failure.json](ci-failure.json) retains the exact failed cleanup, diagnostic and identities of the original result and artifact ZIP. The original failure remains recorded alongside this passing local run.

## Change

For `startup_failure=True`, the DP constructor waits up to 15 seconds for its own child immediately after spawning and returns before QMP/QTest connection. `startup_rejected()` then requires exit 1, the precise provider diagnostic, no connected peers and zero stimulus counters. Unexpected constructor failures, wrong exit, wrong diagnostic and timeouts propagate.

The shared `qce_bam_test_transport.py` is byte-identical (`a53f97b5…`). Its rule still requires an ACK whenever cleanup sends `quit`. Production QEMU sources, archived binaries and prior native qualification files were not changed.

## Actual validation

[deterministic.json](deterministic.json) records **8/8 tests** using owned Python child processes. A pipe barrier deterministically places the old cleanup after a real child exit while returning the cached live `poll()` result; a real closed socket causes `BrokenPipeError`. The unchanged verifier rejects that sequence for both expected exit 1 and normal exit 0. Other negative cases cover exit 0, wrong or missing stderr and a real wait timeout. The timeout control deliberately requires owned-child termination and verifies that this forced cleanup is rejected. These are process-control tests, with no QEMU or guest execution.

[compiled.json](compiled.json) records the full DP fixture on the existing `73476350` QEMU binary (`f2625fdf…`): **21/21 checks and 2 genuine pre-DP comparisons passed** in 20.430618 seconds. All **11 QEMU processes** had actual successful waits/reaps, their expected exit codes, no forced termination/kill and no signal to a preexisting process. Both startup rejection cases had no protocol connection and zero counters. All 11 pinned input hashes and metadata matched before and after execution.

The genuine old binary is `73ead413` (`adda7c30…`), verified against the previously successful DP receipt `7c006135…`. This run covers the existing no-peer controller behavior, migration guards and compatibility; it does not establish a native boot, physical HPD event or AUX completion.

## Reproduction

Use separate empty output directories:

```sh
python3 -B tb371fc/tests/test_dp_startup_cleanup.py --out /tmp/dp-startup-cleanup-new
python3 -B tb371fc/tests/test_dp_host_reference.py \
  --qemu /path/to/qemu-system-aarch64-73476350 \
  --qemu-img /usr/bin/qemu-img \
  --legacy-qemu /path/to/qemu-system-aarch64-73ead413 \
  --out /tmp/dp-startup-compiled-new
```

The workflow runs the deterministic process test immediately before its existing DP compiled fixture. The new test adds no guest images, migration streams or disk images to its output. `manifest.json` binds the public projections and exact changed test/CI bytes to the retained raw receipts.
