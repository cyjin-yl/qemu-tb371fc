# MDSS UBWC component and native observations

The fresh QEMU build passed its recorded **102 component groups: 92 groups from
five complete suites and 10 ordinary provider subset cases**. The subsequent
PMIC/AOP native diagnostic completed its scoped observation. The separate MDSS
native diagnostic **panicked on its first UBWC configuration write** because the
existing GDSC could not establish a known hardware power request. The original
master result remains `completed_with_runtime_failures`.

## Exact build and component scope

The compiled source is `3d0d50201f2e84f3e94c0badeec2afa0d1cd3bb9`, tree
`34b20a263098adc183259de0ff734b749b793d02`. The tested binary is 67,190,912 bytes,
SHA-256 `8f6a4cde346e9c58a4ce329ee0bd412c048c0877d03fd2f31d6e27c32cc3f384`.
This identifies the locally built candidate; it is not a claim about a later
main-branch integration or a public-CI binary.

| Component result | Groups | Scope |
| --- | ---: | --- |
| PM8150 digital I/O | 11 | Complete suite, including the no-drive strength fix |
| AOP image load-state | 13 | Complete suite |
| Existing AOP reference | 30 | Complete suite |
| Existing SPMI arbiter | 26 | Complete suite |
| MDSS UBWC | 12 | Complete suite, including rejected wide-access non-mutation |
| GDSC / DISPCC / DSI / DP | 10 | Ordinary subset: 2 + 2 + 3 + 3 original cases |

The [component packet](components/README.md) retains the original build receipt,
six test reports, logs and two controllers. Its manifest summary references the
builder's complete before/after source checks. Export did not repeat a source
tree walk or rehash the large binary. The provider subset retains its original
harness's normal **SIGTERM and owned-child wait/reap** behavior. It is separate
from the native observations' normal QMP quit, and does not qualify the full
provider suites or their migration tests.

## Two separate native observations

Both observations used the existing **84-module Linux 6.12.114 diagnostic
kernel/media chain**. They do not inherit the earlier 80-module native-console
qualification. The kernel, configuration, derived debug-UART/GPU-parent DT and
root image were shared; the initramfs and explicitly enabled services differ as
shown below. The original result files record the complete recipe and hashes.

| Observation | Enabled new services | Initramfs | Recorded result |
| --- | --- | --- | --- |
| [PMIC/AOP](native/pmic-aop/result.json) | PMIC digital I/O and AOP image load-state; MDSS UBWC off | Original 84-module initramfs | `diagnostic_observation_completed=true`, no captured panic, `boot_acceptance_passed=false` |
| [MDSS](native/mdss/result.json) | MDSS UBWC; PMIC digital I/O and AOP image load-state off | Early-supplier diagnostic 005 | `diagnostic_observation_completed=false`, panic observed, `boot_acceptance_passed=false`, `display_scanout_observed=false` |

The PMIC/AOP run used a 360-second observation limit. Its raw serial records
successful digital GPIO, PON/power/reset-key and thermal-alarm driver probes.
Analog temperature acquisition remains unsupported: ADC reads report invalid
data and the thermal zones are subsequently disabled. The AOP snapshot records
six accepted image load-state messages and no rejected requests. All three DSPs
advance to firmware initialization and fail with `-5`; the captured run does
not establish DSP firmware authentication or DSP execution.

The MDSS run had a 240-second upper limit and stopped early on the captured
panic; it is not a completed 240-second observation. At guest time `9.169292`,
the early loader reports `COMPLETE`, `kmod_exit=0`, and `enforcing=1`. At
`10.993382`, the first write in `mdss_runtime_resume` causes an external abort.
The [original MMIO log](native/mdss/mmio.log) identifies the transaction:

```text
offset=0x144 size=4 value=0x103e reason=power-unknown
```

The stopped QOM snapshot directly records `power-known=false`, `power-on=false`,
`register-accessible=false`, zero in all three configuration latches, and
nonzero iface/core clock periods (`223696213333` in QEMU Clock units). It records
`configuration-matches-sm8250=false`. The new mapping therefore **did not carry
the guest past the first UBWC write**, and no DPU revision access or display
output is established. The earlier failed display002
[result](baseline-display002/result.json) and
[serial](baseline-display002/serial.log) remain unmodified comparators.

## Source-constrained explanation, separate from direct observations

The exact Linux `dispcc-sm8250.c` declares `HW_CTRL | RETAIN_FF_ENABLE` for MDSS.
Its `gdsc_enable()` first completes software power-on and then sets
`HW_CONTROL` without another power-status poll. In compiled QEMU source
`hw/misc/qcom-mdss-gdsc.c`, hardware mode requires a known external request;
the board has no MDSS `hw-request-known` or `hw-request` producer.

For this recorded `rpmh-profile=reference` recipe, the fixed internal command
DB contains MMCX. The board seeds `parent-known=true` from its presence and
normal reset preserves that input. This is independent of guest RAM injection;
ordinary votes change `parent-on`, not presence. With the GDSC reference enabled
and that known parent, the source relation is:

```text
state_known = !parent_on || request_known
request_known = !HW_CONTROL || hw_request_known
```

The observed unknown state consequently implies an enabled parent and an
unknown hardware request: `parent_on=true`, `HW_CONTROL=1`, and
`hw_request_known=false`. **These fields were not directly sampled by this
runner. They are an inference constrained by the recorded recipe and compiled
source, not additional QOM observations.** The [derived summary](summary.json)
labels them accordingly. The source establishes the missing request producer;
it does not establish which physical signal should produce that request.
Neither unknown/off gating nor the recorded result was relaxed to hide it.

## Input identity, cleanup and preservation

Both native receipts record all **six** input identities unchanged after their
run: QEMU, kernel, configuration, initramfs, DT and root image. Each guest used
normal QMP quit, exited zero and was reaped, with `terminate_sent=false`,
`kill_sent=false` and no cleanup errors. The outer controller also records the
two controller children reaped, no fallback and no remaining children. A
normally cleaned-up VM can still contain a guest panic; the MDSS step correctly
returns 1 and keeps the master's failure status.

[The original master receipt](controllers/native001-result.json), the three
actual runner files and [candidate identity](controllers/qemu-candidate.json)
are included. `summary.json` and this README are derived descriptions; original
receipts retain their false flags, raw logs, ordering and byte content.
`artifact-index.json` lists every other dossier file with its exact size and
SHA-256 and excludes itself. Package-local Git attributes preserve raw log
bytes, including CRLF and whitespace.

No QEMU/kernel/root/firmware binary, guest-memory dump or migration-stream
archive is included. These observations do not qualify physical hardware,
analog behavior, graphical output, network data transfer, complete peripherals
or a successful MDSS boot. The next implementation step requires a justified
hardware-request producer while preserving the current strict power gate.
