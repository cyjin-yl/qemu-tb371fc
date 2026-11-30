# DSI host test integration: PR97 protocol vectors into the PR98 model

The canonical production provider remains the PR98 `qcom-sm8250-dsi-host`:
six supplier clocks, SMMU command DMA, an internal clocked serializer, finite
BTA timeout without a responder, and the existing enabled-profile migration
guards. Only one copy of the QOM type, model sources, physical host banks and
board clock/IRQ connections is registered.

The comparison used PR97 commit
`80804ea5b979c6af7ac77c94dd65d0b90cf31816` and the PR98/B12 host sources.
PR97's core and header expose a different synchronous packet-sink API; merely
renaming its Python script would still compile against incompatible C types
and functions. The useful vectors are therefore adapted into the canonical
`fixtures/dsi-host-core-test.c`, with source provenance and semantic differences
recorded below. No second production core or fake accepting packet sink is
compiled to preserve a test count.

## Coverage mapping

Numbers below identify the ordered `PASS` checks in the canonical C fixture.
Checks 1–19 retain the original B12 coverage. Checks 20–26 add the adapted
protocol and vendor-reset vectors. The result is **26 canonical checks**,
not a claim that PR97's fifteen original cases executed unchanged.

| PR97 case | Canonical coverage | Retained contract or explicit difference |
|---|---|---|
| `identity` | 1 | Version layout, scratch read/write, holes and read-only identity. Unlike PR97, the new PHY lifecycle can derive lane status; its old unsupported-lane-read assertion is not transplanted. |
| `one_packet` | 3, 4 | Real DMA callback, short header, pending/enable/W1C and packet count. Completion occurs at the serializer deadline, not synchronously in a sink callback. |
| `chained_packets` | 20 | Two-packet chain, VC1, arbitrary alignment padding, complete packet boundaries and no transmission before the deadline. |
| `absent_transport` | Explicit policy difference; related no-response check 11 | The canonical host has an internal serializer. Missing a panel endpoint does not negate a write-only transmission; BTA receives no response and times out. No fake sink is added to make this old assertion pass. |
| `refusing_transport` | Explicit policy difference | There is no external consuming-sink API or endpoint refusal producer in this profile. Whole-chain malformed data still produces no partial output (21), and supplier/control loss cancels the serializer (14–16). These are separately named contracts, not an equivalent run of the old test. |
| `malformed_packets` | 9, 21; valid BTA handled by 11 | Eleven original malformed vectors cover LAST placement, truncation, LONG/type mismatch, read-without-BTA, reserved flags, unknown types, empty DCS payload, huge count and a bad late header. The old write-with-BTA vector is legal under this profile and follows the finite timeout path. |
| `dma_bounds` | 10, 22 | Unaligned base, 32-bit overflow, zero/unaligned length and oversized transfers fail before DMA. The canonical limit is 65,540 bytes, so the old blanket rejection of 65,540 is not retained. |
| `maximum_buffer` | 22 | The original 65,536-byte buffer with 65,530 payload bytes remains valid. Also tests 65,535 DCS payload bytes in a 65,540-byte padded buffer and rejection above that bound. |
| `reset_boundary` | 12, 13, 16, 26 | Engine cancellation, retained configuration, invalid running/unclocked reset and the actual vendor `0x01000001` control word. Bit 24 is stored; bit 0 alone drives reset. |
| `lane_disable` | 15 | Preserves the original controller-disable, command-disable, clock-disable and zero-lane values, plus an active lane change. Explicit controller disable is normal cancellation and does not invent a PHY fault. |
| `irq_masks` | 7, 8 | Active-high error masks, pending-source unmask and W1C ordering. The canonical error summary is acknowledged separately after clearing its leaf; the source is never cleared by masking. |
| `ack_clear` | 23 | Unit-only pre-existing ACK error leaves verify selected-bits-then-zero clearing and survival of the other leaf. This does not introduce an endpoint or fabricate RX data. |
| `unsupported_mode` | 24 | Broadcast, nonembedded transfer, CPHY and nonsoftware trigger refuse DMA; absent MDP/BTA trigger registers do not manufacture completion. |
| `busy_configuration` | 5, 6 | Busy retrigger does not fetch or re-time another command. The canonical profile permits descriptor-register rewrites for later work, but an already captured packet is immutable; the old policy of rejecting every rewrite is not retained. |
| `short_header_bytes` | 25 | VC3 generic zero-parameter packet retains the original unused data bytes in its transmitted-header observation. |

The empty-DCS correction is grounded in
[`mipi_dsi_dcs_write_buffer()` at Linux v6.12.114](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/drm_mipi_dsi.c),
blob `2bc3973d35a19fc7dff7d578636821a1059bb7f9`, which rejects a zero-byte DCS
command. The vendor reset word comes from
[`dsi_ctrl_hw_cmn_phy_sw_reset()`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/techpack/display/msm/dsi/dsi_ctrl_hw_cmn.c),
blob `e3e715c2f41c46fb0bfdeef0bfd009be49fb7648`.

## Sanitizer and QEMU entry points

`test_dsi_host.py` continues to run the 27 real QEMU checks, and now compiles
and runs the 26-check canonical C fixture. `DSI_HOST_SANITIZERS` accepts only
`undefined` (default) or `address,undefined` (CI). The compiler command and
return code are saved in the ordinary core receipt. The test does not set or
override `ASAN_OPTIONS`; CI retains the sanitizer runtimes' normal leak-check
behavior.

The old PR97 standalone `test_dsi_host.py` invocation without `--qemu` is
replaced by this one canonical entry. The AArch64 packet-author proof, SMMU
fault checks, IRQ path and process cleanup remain intact. The real host/PHY
reset check now writes and verifies `0x01000001`.

## Retained three-case legacy reset fixture

`test_dsi_host_reset.py` is retained byte-for-byte from PR97, Git blob
`8295389d6209cd625cc0e0b28d5d3e8e27f0449b`. It depends on the PR97 addition of
the optional `host` parameter to `test_dsi_pll_7nm.DsiRig`.

The first two cases keep both hosts off and inject only the disconnected
canonical PLL `host-reset` input. They test retained raw words with revoked
write qualification, programming while held, fresh-recipe recovery, a reset
one nanosecond before lock, no late callback, and preservation of the other
bank. The third case uses the real host PHY_RESET register and board wire;
it does not inject the PLL line.

The third case enables the host through its existing `enabled-reference`
global while keeping the legacy PLL profile. It must not silently add the
machine property that enables the mainline PHY profile: legacy raw retention
and mainline PHY reset/reconfiguration are intentionally distinct contracts.
The 27-case host entry exercises the mainline profile separately.

The PLL has one canonical `host-reset` input. Its existing `phy_reset` level
storage backs both `bankN-host-reset-asserted` and `bankN-phy-reset`
observations. No duplicate host provider or second independent reset source
is introduced, and the default VMState layout is unchanged.

## Validation boundary

Local isolated-core runs may be recorded separately from integrated runtime
results. The local execution environment rejected LeakSanitizer under ptrace;
that failed run is preserved. A separate local run with
`ASAN_OPTIONS=detect_leaks=0` checked ASan/UBSan with all 26 checks and empty
stderr, without claiming leak detection. That local option is not set by the
test or carried into CI.

The integrated B14 build now has its own completed
[qualification receipts](../evidence/dsi-integration-9811-20261130/README.md).
Production commit `14c60678194de01cafa6a30575656f935bc8bea7` passed the
26-check core with ASan and UBSan, the 27 QEMU checks, one genuine B10 stream
comparison, all three legacy reset checks, all 36 legacy PLL checks, and all
nine SPSS GLINK checks. The actual CT run left `ASAN_OPTIONS`, `LSAN_OPTIONS`
and `UBSAN_OPTIONS` unset; compiler and core stderr were empty. Build, binary,
fixture and freeze identities were unchanged across the complete run.

The host and GLINK entries provide explicit QMP quit/reap receipts. The
retained reset and PLL fixtures use their original `CameraRig.close`
terminate/wait behavior; their success is not described as QMP-only cleanup.
Process-priority sampling observed 55 QEMU instances at nice 10 / IO 2:7,
with no remaining observed identity. It is not a complete event trace: the
PLL fixture recorded 40 command instances, of which 39 were sampled.

## B15 combined-production qualification

The [B15 evidence](../evidence/dsi-qualification15-9811-20261130/README.md)
binds the same four suites to production commit
`5aed42114869f2fc63906529ad12ba9572e37ba2`, after preserving the KTZ8866
integration and adding the explicit legacy software-reset policy. Two new
invocations exercise that policy on B15 and the genuine B14 control; the
seventh invocation runs the original 20-check KTZ8866 fixture. The B14 control
fails on the intended RESET readback assertion, retains its raw failed result,
and is accepted only by the negative-control wrapper.

All seven invocations satisfied their expected verdicts in 215.230 seconds.
The 31 fixture inputs, 45 recorded build-source hashes, build/freeze receipts
and executables remained unchanged across the run. Sanitizer environment
variables remained unset. The positive reset profiles each quit and reap
normally; the old control also cleans up normally after its assertion. Host,
GLINK and KTZ provide their existing explicit process receipts, while reset
and PLL retain the cleanup limitations described above.

Read-only process sampling observed 64 QEMU identities at nice 10 / IO 2:7.
A separate final inspection found none of the 89 observed process identities
remaining and no QEMU matching the exact candidate binary and private output.
This is an observed-identity check, not a complete event trace or a claim about
unrelated jobs. Native serial acceptance and displayed frames require separate
observations; component success does not substitute for them.

## B16 qualification with the fixed PS merge

[The canonical 16b aggregate](../evidence/dsi-qualification16-9811-20261130/runtime/result.json)
has SHA-256 `556f463c72f4aa587fe1f6f839f253e33c3ebf95371ee8b2de1bc7627d564abf`.
All eight invocations satisfied their original expected verdicts in 495.000
seconds on source `dc52cafc008eeba1d3e1389970a3f7b6e8529d02`, binary
`d402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd`.

| Invocation | Actual qualification |
| --- | --- |
| Explicit legacy/strict reset profiles | Two profiles, each initial and post-system-reset rounds passed. |
| Genuine B14 negative control | Exact RESET readback assertion, script exit 1; raw `passed=false` retained. |
| Canonical DSI host | 26 ASan/UBSan core checks, 27 QEMU checks and one genuine B10 comparison passed. |
| Retained reset | 3 original checks passed. |
| Retained PLL | 36 checks, 3 completed migrations, 2 profile rejections and 4 corrupted-stream rejections passed. |
| SPSS GLINK | 9 original checks passed. |
| KTZ8866 | 20 original checks passed. |
| PS5169 | 11 original checks passed, including the existing terminal-prefix recovery and matching-profile idle migration. |

The driver remains SHA-256
`9e30cbe0ce53d1974dfe614134c4070d5d7e905787a7410ea62847c15e9da7db`.
All 32 fixture inputs, 49 recorded build-source hashes, executables and
build/freeze bindings remained unchanged. The driver and fixture manifest are
also byte-identical to the retained failed 16a run. Sanitizer options remained
unset; the host child alone receives `DSI_HOST_SANITIZERS=address,undefined`.

In [16a](../evidence/dsi-qualification16-9811-20261130/attempt16a/README.md),
PLL reached 30/36 before a new incoming target failed to create a thread,
before its initial QMP greeting and before submission of a migration stream.
That development container had reached its PID limit. The PID peak and
limit-event readings were collected after the failure and were cumulative;
without a pre-failure baseline, their full counts are not assigned to this
run. Its failed aggregate, stderr, resource observations and cleanup records
are preserved. 16b uses a
fresh init-managed container at the same 4 CPU / 4 GiB memory / 6 GiB total
memory+swap / 768 PID caps, with the fixed read-only dependency closure in its
environment receipt. No existing development process or container was killed,
restarted or given a larger limit, and no fixture assertion was weakened.

The clean run's actual PID peak was 100 and memory peak was 2,765,516,800 bytes;
PID-limit and all recorded memory-event deltas were zero. Sampling observed
64 QEMU identities at nice 10 / IO 2:7. Before natural container exit, an
independent namespace check found none of the 96 known observed process
identities and only init plus its wrapper. The driver, Docker attach client and
host PCT client each actually waited and reaped exit 0; owner-checked normal
container removal and subsequent absence are recorded.

The 27 explicit QEMU cleanup receipts comprise 25 QMP quit/reap exit-0 paths
and two expected incoming-rejection exit-1 paths without forced cleanup in
those receipts. Reset and PLL retain their original `CameraRig.close`
terminate/wait contract and their 2/40 command records; they are not described
as QMP-only cleanup. Sampling is not a complete process event trace.

The workflow now runs the original PS11 entry immediately after KTZ and keeps
the previous steps. Its result/log artifacts exclude migration payloads while
preserving their recorded digests. This local qualification does not assert a
new public CI result, native OS boot, strict 80-module verification, displayed
frame or physical USB/DP link.
