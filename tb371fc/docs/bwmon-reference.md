# SM8250 BWMON BR01 reference and passive control plane

This is an explicit, default-off digital reference for the CPU v4 and LLCC v5
register layouts. It is not a silicon bandwidth monitor qualification. No CPU
load/store, cache, LLCC, memory-controller or SMMU-translation traffic feeds it.
The board rejects `bwmon-reference=on` outside QTest. Normal Linux DTs and
consumer scripts are unchanged; this device cannot release their ICC sync
barrier by pretending to bind or measure idle traffic.

The source candidate adds the model, board wiring, build registration and a
standalone QTest regression suite. The suite is authored source. No build,
QTest, guest or device result is asserted by this document.

## Fixed primary contract

- [Linux v6.12.114 icc-bwmon.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/soc/qcom/icc-bwmon.c),
  29,794 bytes, SHA256
  `407095c3eec735375e273c4f42cadab23cf5026a609a3efb86e66bd20e610488`,
  Git blob `3dfa448bf8cf9860b6f630a3b6273128ef8ffa25`.
  The two match data entries are `sdm845_cpu_bwmon_data` and
  `sc7280_llcc_bwmon_data`. The latter has the force-clear quirk.
- [Linux v6.12.114 sm8250.dtsi](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi),
  177,179 bytes, SHA256
  `e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af`.
  Layout selection is from fallback compatibles, not a measured hardware version.
- QEMU base: `6153d4a8f70ba14487db898c2777ed62bf8e99fd`.
  The existing LLCC model is a register-control model without a cache/data path.
  SMMU translation does not supply transfer size or a callback for each access.
  Neither is counted as bandwidth.

| Instance / QOM child | MMIO base / size | DT SPI / INTID | Layout |
|---|---|---|---|
| CPU / `/machine/bwmon-cpu` | 0x090b6400 / 0x600 | 581 / 613 | unified v4 global/local |
| LLCC / `/machine/bwmon-llcc` | 0x09091000 / 0x1000 | 81 / 113 | v5 force-clear |

Both configuration identities exist even with the board flag off, but the
apertures are mapped only when explicitly enabled. This binds off/on identity
during migration. No new registers are placed in the hardware apertures for a
test injector. The child devices are not user-creatable.

## Register surface

All accesses are aligned little-endian DWORDs. Other widths, holes, unsupported
bits, status/MAX writes and clear-register reads fail with a diagnostic and
`MEMTX_ERROR`; a QTest command's transport OK is not that status.

| Meaning | CPU v4 | LLCC v5 | Supported field |
|---|---|---|---|
| global IRQ clear / enable | 0x008 / 0x00c | absent | bit 0 |
| local IRQ status / clear / enable | 0x100 / 0x108 / 0x10c | 0 / 8 / 0xc | logical zones 1 and 3; shifted by 4 on v4 |
| monitor enable | 0x2a0 | 0x10 | bit 0 only |
| counter clear | 0x2a4 | 0x14 | accepted commands 0, 1, 3 |
| sample-window ticks | 0x2a8 | 0x20 | 24 bits / 20 bits |
| high / medium / low | 0x2ac / 0x2b0 / 0x2b4 | 0x24 / 0x28 / 0x2c | 12 bits each |
| zone actions | 0x2b8 | 0x30 | staged DWORD; enabled mode requires 0x95250901 |
| zone count thresholds | 0x2bc | 0x34 | zones 0/2 = 255; zones 1/3 = 1..254 |
| zone MAX 0..3 | 0x2e0 + 4*z | 0x44 + 4*z | 12 bits, read-only |

Configuration writes can stage the driver's real read/modify/write sequence
while disabled. Starting requires a nonzero window, LOW <= MEDIUM <= HIGH,
the source-defined action word and supported count thresholds. In particular
HIGH=MEDIUM=50, LOW=0 is accepted; strictly unequal *configuration* is not
required. The driver sets 0x01ff10ff initially, so zone1 needs 16 qualifying
windows and zone3 needs one.

The nominal reference timer is 19.2 MHz, the same literal used by the fixed
driver. Deadline duration is ceil(ticks * 1e9 / 19200000) nanoseconds.
0x12c00 ticks therefore gives 4 ms, but other nonzero programmed windows
really change the deadline. This is not a measured oscillator frequency.

## BR01 policy: explicit reference choices

The immutable policy identity is ASCII BR01, 0x42523031. The following choices
are finite reference semantics; the cited driver is not a complete hardware
datasheet for these boundaries.

### Input and window commitment

`reference-add-count` is a write-only QOM property, available only for an
enabled QTest monitor with an active window before its deadline. Each accepted
value is 1..4095, and the sum in that window must remain <=4095. Values are
**authored raw-counter increments**. They are not bytes, transactions, IOMMU
translations, measured 64-kB units or a directly injected zone/IRQ. A rejected
addition leaves the prior window and all counters unchanged.

Only the timer commits the accumulated raw sum. Before the deadline there is
no new MAX, zone count or IRQ. Classification and MAX both use that same sum.
If a future Linux test consumes a MAX, its own unchanged arithmetic adds one;
BR01 does not reverse-engineer a physical encoding from that addition.

Only positive, non-boundary inputs in zones 1 and 3 are in scope. At a deadline:

- No input increments `unaccounted-windows`, publishes no sample and changes no
  MAX, zone count or pending IRQ. It is not evidence of zero traffic.
- An exact threshold equality stops the reference engine with fault 1.
- A zone0/zone2 sample stops it with fault 2. Those unused driver zones and
  undocumented spurious IRQ behaviour are not simulated as success.
- Incrementing an already-255 zone counter stops it with fault 3. There is no
  invented saturation or wrap. Input sum overflow is rejected at the QOM
  boundary rather than accepted as a sample.
- Exhausted time/diagnostic counters stop it with fault 4.

Faults are QOM observations, not fabricated hardware status bits; system reset
is required to clear them. A fault does not erase already committed MAX or an
already pending IRQ. At an accepted window the action byte clears the lower
zone counters and increments the selected zone counter. Maxima retain the
largest committed value for each zone until counter clear; clearing a lower
zone *counter* through an action does not implicitly erase its MAX.

Zone counts persist across windows, allowing the real 16-window zone1
threshold. When the selected count reaches its programmed threshold the
corresponding local bit becomes pending. Input absence never automatically
reduces a counter or requests a lower OPP.

A delayed timer callback commits at most one supplied window and starts the
next window at its actual callback time. It never backfills missed windows
with a reused value or fabricated traffic.

### Disable, clear and rearm

Disabling cancels the current timer and discards its incomplete raw sum.
It preserves committed MAX, zone counters and both local/global pending
states, because Linux disables the engine *before* reading MAX. Reprogramming
window/threshold/action/count fields and asserting counter/local clears
require the monitor disabled. Masks and the v4 global gate are independent.

Commands CLEAR=1 and CLEAR|CLEAR_ALL=3 have the same projection on this finite
implemented counter set: active sum, all four zone counters and maxima clear.
They never clear local/global pending IRQs or diagnostic totals. This does not
claim that physical CLEAR_ALL has no additional effect on other counters.
Command 2 alone is outside the driver sequence and fails.

v4 clear writes are pulses; no explicit zero is required. Local clear removes
the selected pending bits, while global clear acknowledges a separate latch.
If a masked-in local source remains high, global clear immediately re-latches.
Masking or disabling the global output does not itself acknowledge the latch.

v5 counter-clear and local-clear retain their asserted command independently.
Both require explicit zero before re-enabling; releasing one is insufficient.
The local pending bits are cleared on assertion. This models the selected
driver's force-clear sequence without claiming all physical latch details.

### Reset and migration

The reference cold state is all programmed/state fields zero, no pending timer
or IRQ, no input, last-sample time -1 and zero diagnostic totals. It is not a
measurement of silicon reset values. Reset clears faults and programming,
cancels the deadline and deasserts output in the reset hold phase; immutable
layout/profile/region/clock identities remain fixed.

VMState v1 compares profile, BR01, instance, layout, base, size and nominal
clock before loading runtime state. It saves programming, counter/MAX arrays,
masks/pending, both v5 clear holds, partial sum, fault, pending timer/deadline,
last sample time and diagnostic totals. Post-load validates the state, restores
the saved output and rearms the *saved* deadline; it does not recapture input,
commit a sample, clear pending state or restart the window. A different
enabled identity cannot silently accept this stream.

## Observability and remaining work

QOM exposes the immutable layout/address/clock/SPI, pending output/latch,
clear holds, current raw sum, fault, deadline, last sample time, input-event
count, accepted/unaccounted window totals and all four zone counters.
These fields describe this model, not normal guest or physical qualification.

No Linux profile, DT status, initcall blacklist, module cohort, ICC provider
sync policy, L3 expected index or CPUFreq/USB acceptance condition is changed.
The existing component registry/workflows are unchanged in this source slice.
The standalone QTest suite is `tb371fc/tests/test_bwmon_reference.py`.
An authorized normal cloud job can invoke it with:

```sh
python3 tb371fc/tests/test_bwmon_reference.py --qemu /path/to/qemu-system-aarch64 --out /path/to/new-bwmon-results
```

The output directory must not already exist. Python assertions are mandatory;
the suite refuses `-O`. It creates only local QMP/QTest sockets and starts no
kernel, firmware or guest payload. It uses `-accel qtest`, `-S`, `ufs-enabled=off`
and explicit `bwmon-reference=on`. The ordinary TCG refusal check expects
admission to fail before reference device creation.

There are 32 planned checks: 12 checks for each layout (24), actual un-intercepted
GIC routing and independent deassertion of INTIDs 613/113 (1), default-off
admission (1), normal-TCG refusal (1), successful partial-window, pending-mask
and fault/held-clear migrations (3), and both directions of off/on identity
mismatch (2). The two layout suites exercise initial HIGH=MEDIUM programming,
a programmed deadline, additive input, retained MAX and the 16-window action,
independent masks/clears, partial disable, unaccounted windows, explicit
unsupported-boundary/counter-exhaustion faults, rejected writes leaving the
snapshot unchanged, reset and rearm. QTest's output interception in those
cases observes the real model IRQ; the separate GIC case leaves both board
connections un-intercepted and reads the actual distributor pending/clear
registers instead of claiming a QOM output is proof of routing.

Each check uses a distinct process/directory. Construction failures and every
test body reach cleanup. Cleanup first requests QMP quit; the existing rig
then has bounded terminate/wait/kill cleanup for a broken or incomplete
connection. Successful ordinary/source/restore processes must exit 0;
identity mismatch destinations must exit 1 with the native savevm diagnostic
for a `qcom-sm8250-bwmon` section, not just a generic migration error. The
UINT32_EQUAL error prints destination then stream: off-to-on must say
`1 != 0`, and on-to-off `0 != 1`. The test captures the native section and
instance; it does not assume the error prints a C field name.
Migration uses streams produced by the same candidate binary, with a RAM
witness, unchanged stream SHA256 and complete model snapshots. This is not a
claim of compatibility with streams from binaries predating this device.

Stdout contains 32 per-check JSON lines followed by one complete report.
`result.json` uses schema `tb371fc-bwmon-br01-component-v1`, expected_checks=32,
a named check array, binary bytes/SHA256 and unchanged flag, test SHA256, fixed
primary-source SHA256, elapsed seconds and overall pass. Guest CPU execution,
Linux probe qualification, real CPU/LLCC accounting, physical bandwidth and
ICC/L3-floor qualification are all explicitly false. A future run qualifies
only these 32 reference checks if its count, every result and unchanged binary
all pass; the candidate has not executed them.

A later normal consumer needs separately qualified driver delivery, genuine
path-specific CPU/LLCC accounting and its own full MMIO/IRQ/ICC observations.
Those are not supplied by the QTest input and cannot be replaced by
force-sync, a cleared initial floor, a removed dependency or a fake bind.

## Separate normal-TCG control-plane mode

`bwmon-control-plane=on` is a second, default-off software mode.
It is mutually exclusive with `bwmon-reference=on`.
The old BR01 option and `reference-add-count` remain QTest-only;
a QTest connection does not enable that setter in control-plane mode. No
normal guest, module profile, DT, launch script or ICC acceptance is changed
by adding this model option.

This mode maps the existing CPU and LLCC apertures and accepts the same
source-backed register protocol. Linux v6.12.114 `bwmon_probe()`
at `drivers/soc/qcom/icc-bwmon.c:750–804` maps the registers, gets
the real IRQ, discovers the OPP table and its ICC path, disables the monitor,
requests a threaded interrupt, programs a window and enables the monitor.
It returns without waiting for a sample or IRQ. The source defines the
4 ms window, 19.2 MHz internal sampling clock, 64 kB count unit, initial
HIGH/MEDIUM=50, LOW=0, action word 0x95250901 and count word 0x01ff10ff.
The LLCC force-clear pulses and CPU global IRQ gate remain separate.

The DT's two nodes do not declare a clock, reset or power-domain handle, and
this driver does not request one. The fixed binding
[Linux v6.12.114 qcom,msm8998-bwmon.yaml](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/Documentation/devicetree/bindings/interconnect/qcom,msm8998-bwmon.yaml)
requires MMIO, IRQ, OPP and interconnect properties. There is no source basis
for adding an invented GCC clock or resetting an unrelated hardware block.
The existing zeroed reset projection remains authored model policy, not a
measurement of the tablet's power-on values.

| Native consumer path | Required control-plane observation |
|---|---|
| CPU `/soc@0/pmu@90b6400` | v4 MMIO 0x090b6400/0x600; SPI 581/INTID 613; `gem_noc` AMPSS→LLCC ICC path with DT tag 3 |
| LLCC `/soc@0/pmu@9091000` | v5 MMIO 0x09091000/0x1000; SPI 81/INTID 113; `mc_virt` LLCC→EBI ICC path with DT tag 3 |
| Both | Real `qcom-bwmon` driver binding, OPP path acquisition, initial register programming and active window |

OPP table allocation calls `dev_pm_opp_of_find_icc_paths()` and
`of_icc_get_by_index()`; an unavailable provider can defer probe.
The ICC core creates a real consumer request when it finds the path.
This is distinct from a measured-bandwidth vote: the BWMON driver's
`dev_pm_opp_set_opp()` call is in its IRQ thread, after a genuine
sample, and eventually calls `icc_set_bw()`. The new mode does not
call either function, generate an interrupt to reach them, or force a supplier
into sync state.

### Unknown traffic stays unknown

There is still no CPU/cache/LLCC traffic accounting source. Consequently every
enabled control-plane window is `unaccounted`, rather than an observed
zero-bandwidth sample. Register reset values and cleared MAX values are not
measurements. Timers can advance and registers can be programmed, but input
events, committed samples, zone counts, MAX, pending IRQ and output IRQ remain
zero. No elapsed-time, CPU-frequency, MMIO-access or SMMU-translation heuristic
is converted into traffic. Future accounting must identify a real, correctly
attributed modeled transaction source before it can publish samples.

The existing migration field order, widths, version and BR01/off identities
remain unchanged. The same `profile_marker` field uses 0 for off,
1 for BR01 and 2 for the separate control plane. Cross-mode loads fail at
the immutable identity check. A mode-2 load also rejects reference input,
samples, MAX, zone counts and pending IRQ state. Active register configuration,
unaccounted windows and the original deadline can migrate without committing
a sample. Time faults remain explicit; reset and migration do not silently
complete an unknown window.

### Separate component and future native evidence

`tb371fc/tests/test_bwmon_control_plane.py` exercises eleven named
checks against the compiled QEMU. QTest performs real register accesses,
clock advancement, input refusal, reset and native migration; it does not
supply traffic. Four restore destinations reject exact mode-identity changes.
A separate `-accel tcg -S` process has no QTest server and checks
paused admission only. That is not CPU execution or Linux probe evidence.
The unchanged 32-check BR01 suite remains an independent CI gate. These are
authored tests until a normal CI run reports their actual results.

A later native consumer must deliver the actual built-in driver or its
same-Image signed module and observe both bindings, their exact DT/ICC
ownership, real MMIO programming and window state. Binding alone is
insufficient: the driver's register programming helpers do not propagate
every regmap error to `probe()`. Existing ICC summary request rows
can distinguish path acquisition from an absent path. The current 15/USB21
module lists do not include `icc-bwmon.ko`, and this source slice
does not change their exact-set contracts.

Only after such a normal guest observation may its control-plane result be
reported. CPU/LLCC traffic, interrupt-driven bandwidth governance, physical
bandwidth and the global ICC/L3 floor remain separate, unqualified results.
Any reduction in pending consumers must come from the unchanged driver's
actual successful probe, not from deleted nodes, forced sync or a fabricated
sample.
