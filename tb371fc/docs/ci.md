# Public CI acceptance gates

The workflow in [tb371fc.yml](../../.github/workflows/tb371fc.yml) builds the
dedicated AArch64 machine on Ubuntu 24.04 and runs public tests in sequence.
The separate CPU job builds the `a77-test` configuration, which adds the
generic loader needed by its isolated `-M none` instruction probes.
The `linux-user-el0` job builds `qemu-aarch64`. It compares the A55 and A77
EL0 views with the [tablet's EL0 receipt](cpu.md#linux-user-mode-el0-view),
including the 19.2 MHz counter.
Neither job depends on a production tablet Image or AOP firmware.

The `live-machine-profile` case compares paused QEMU's DT/QOM configuration
with a previously captured device profile. Its 20 required checks include
machine state and version reporting; they are not 20 physical-device tests.
That case is one entry in the component suite. Neither these checks nor the
aggregate CI case count is a percentage of real hardware behavior covered.

The workflow is an executable acceptance plan. Its presence does not mean a
particular commit has passed. Each run publishes the actual per-gate verdict,
command, stdout, stderr, input hashes and relevant fixture files. A missing
test binary, failed check, skipped C QTest, timeout or changed QEMU executable
fails the aggregate result and exits nonzero. Later component gates still run
after an earlier component failure so their independent results remain visible.

## Integrated storage, power and TBU contracts

The `tbu-reference-ecats` gate now requires 17 checks: its previous 16-check
contract plus startup rejection when both MMIO providers are explicitly enabled.
The ten-TBU `smmuv500-reference` gate keeps its distinct architectural-bypass,
external-cache invalidation and 36-check contract. The obsolete combined
`gpu-gdsc` gate is replaced by the separate wholeboard CX/GX gates.

RPMh uses main VMState v3 (minimum v2), including four retained sleep-request
bytes, and the independent v1 WAIT-policy subsection. The WAIT and camera tests
compare the complete 19424-byte main payload to fixed source scenarios; the
WAIT subsection remains 24 bytes. The power-checkpoint gate retains malformed
pending-request rejection and the optional actual-v2 compatibility transfer.

The fifth Linux gate requires 40 ordered runtime-PM guest checks, real suspended
host/LUN/device-WLUN state, ordinary block-I/O wake, read-only host observations
and full 64 MiB media comparison. Only this gate accepts status/name/errno
triples; all other guest receipt formats and unique-check requirements remain
strict. The separate Linux checkpoint runs require 39 active-state or 61
runtime-suspended checks; public PCI UFS retains all 17 cases.

## GPUCC increment

The `gpucc-sm8250` gate runs `test_gpucc_sm8250.py` against the compiled binary. It requires 30 unique successful checks, two completed process migrations, two explicit profile rejections, VMState 1, 36 registers, seven sparse windows, 15 branches, five reset outputs and 15 input Clocks. The binary must remain unchanged. Its paused TCG check verifies that QTest fixture setters are absent; its original-kernel/GPU-execution/Android claims remain false. [The model contract](gpucc-sm8250.md) distinguishes the explicit reference profile from tablet handoff and analog timing. Commit `df667a3e8dbb31368ebbd6af1a7569a2b4c785d0` has now actually passed the complete 62 + 4 plan and the independent A77/UFS job; [its receipt](../evidence/wholeboard-20261123-a47/public-ci-df667.json) records its own source and binary. The earlier a813 result below remains frozen separately.

## NPUCC increment

The `npucc-sm8250` gate adds 37 unique checks against the compiled three-bank digital reference model, with two completed migrations and two profile rejections. It requires VMState 1, 95 registers in 26 sparse windows, three PLLs, six RCGs, 33 branches, seven resets, 12 input Clocks and 45 output Clocks. Shared ARES/CBCR words, the exact Q16 upper endpoint, unknown inputs and restored pending deadlines are included. [The contract](npucc-sm8250.md) does not claim NPU/DSP command execution or an implemented NPU GDSC. Commit `d79052f306ec37a797d05c9e4b2f8f7ea69c0675` actually passed this gate (37/37, two completed transfers, two real profile rejections), all 63 component gates, four Linux boots and the independent A77/UFS job. [The receipt](../evidence/wholeboard-20261123-a47/public-ci-d790.json) binds the inspected artifact and exact source; the older df667 receipt remains a separate 66-gate result.

## MPM counter and concurrent SMMUv2 increments

The `mpm2-sleep-counter` gate requires 17 actual compiled-device checks, two completed process migrations and one explicitly modified-stream rejection. It verifies a single four-byte read-only register at 32768 Hz, exact fractional boundaries, wrap, different destination time origins, reset continuity and paused host-time behavior. Its modified-frequency stream is a corruption test, not a migration between two supported configurations. [The contract](mpm2-sleep-counter.md) distinguishes cold/reset reference policies from measured hardware.

The `smmuv2-migration` gate preserves the default branch's 18-check test and version-2 geometry contract. It requires four recorded attempts: two successful transfers and two incompatible SMR-capacity rejections. The default branch and its original evidence remain intact; this combined source must pass its own 65 + 4 plan; previous successes do not attest the new combination. See [SMMUv2 migration](smmuv2-migration.md).

## NoC QoS increment

The `noc-qos` gate exercises the [four-word configuration contract](noc-qos-reference.md) on 47 actual-DT physical ports. The plan requires 20 successful checks, two completed same-profile transfers, two explicit profile mismatch rejections and two deliberately modified-stream rejections. The latter are corruption tests, not alternate supported board geometries. The gate checks 188 sparse four-byte windows, literal vendor RMW behavior, nonzero complete-word patterns, forbidden accesses, reset and raw destination observations before device MMIO. It does not establish NoC arbitration, bandwidth enforcement, SBM completion or native-driver progress. The complete 70-gate plan has now actually passed on 99ef; its original NoC receipt and matching native run are frozen below.

## Apps SMMUv500 increment

The new `smmuv500-reference` gate requires 36 successful checks, two completed migrations, two profile mismatch rejections and two single-field corrupted-stream rejections. It checks companion VMState 1 with architectural SMMUv2 VMState 3, one TCU, ten TBUs, 71 sparse windows and 484 mapped bytes. It targets the [apps-only TCU/TBU companion](smmuv500-reference.md), using the existing SMMUv2 stage-1 walker and an actual external IOMMU cache client. HALT, semaphore arbitration, captured ECATS requests, translation permissions/faults, reset and process migration are exercised against a compiled binary. The explicit non-v1 version and virtual delays are reference policies, not tablet measurements. Ordinary synchronous DMA denial is not a hardware stall queue. Native SMMU DMA and Android remain outside this component verdict. Commit `3ef98a8afb49a873d677288693d6491c50fd75e1` has now actually passed this complete 71-gate plan; its separate receipt below binds this new combination. The older 70-gate result remains tied to 99ef.

## TSENS24xx increment

The `tsens24xx-reference` gate runs `test_tsens24xx.py` and requires 34 unique successful checks, two completed process migrations, two profile mismatch rejections and two single-field corrupted-stream rejections. The [digital-reference contract](tsens24xx-reference.md) covers two controllers with 16 channels each: 114 words in six sparse windows, 456 mapped bytes, four IRQ outputs and a declared 1000000-ns sampling period. Each VMState-1 controller payload is 375 bytes and binds immutable profile, physical identity, sampling period and boot configuration.

The gate distinguishes live host temperature inputs from the captured in-flight round, checks VALID bit 21 and vendor TRDY bit 3 at actual timer boundaries, exercises signed thresholds, held-clear behavior, reset cancellation and late-callback policy, and checks all four actual GIC routes without output interception. Normal TCG retains the intended host environment input properties; they are not QTest-only fixtures. Migration verdicts require unmodified real source streams and raw restored state before TSENS MMIO. The default profile remains unknown. Temperature, boot sensor mask and timing are explicit reference choices; native probe progress, analog calibration, firmware equivalence and Android are not implied.

The first `298f21c` run [failed one of 68 component gates](../evidence/wholeboard-20261123-a47/public-ci-298f21-failure.json), after TSENS passed 17 checks. The narrow-access test expected the accepts-callback diagnostic `rejected`, but MemoryRegion correctly emitted `invalid size (min:4 max:4)`. The exact width diagnostic is now required without changing device code, the 34-check count or any migration requirements. The four Linux gates were skipped, and native execution was blocked by the failed aggregate receipt. The fixed source `52492a797d2acd9c918a8639564e8ff3e7beab3f` has now actually passed all 68 component and four Linux gates, plus the separate A77/UFS job. [Its receipt](../evidence/wholeboard-20261123-a47/public-ci-52492a.json) records the exact binary, eleven inspected component reports and seventeen actual migration files. [The original TSENS report](../evidence/wholeboard-20261123-a47/tsens24xx-52492a.json) passes 34 checks, two completed migrations, two profile rejections and two corruptions. Independent verification reads all five TSENS files, decodes six complete 375-byte controller sections, checks actual stopped source observations and verifies real receiver rejection diagnostics. The unknown-profile source stream is not counted as a third successful roundtrip. The same-binary [native run](../evidence/wholeboard-20261123-a47/native-52492a.json) completes TSENS reference sampling and next faults in CPUFreq at physical address `0x18591100`; native userspace and Android are still unpassed. The frozen 71-gate result below remains tied to `3ef98`.

## CPUFreq hardware EPSS increment

The `cpufreq-hw-reference` gate requires 30 unique successful checks, two
completed process roundtrips, two profile mismatches and two single-bit
corrupt-stream rejections. The [source-bounded reference](cpufreq-hw-reference.md)
has three actual-DT domains, eight per-core counter addresses, 263 words in
24 sparse windows, three IRQs and 84-byte per-domain VMState v1. Four explicit
all-XO synthetic LUT states preserve the real driver's duplicate-row sentinel,
voltage units and max_cores=4 in every domain.

PERF and host limit changes update real Clock outputs and exact fractional
virtual-cycle accounting. Tests cover actual GIC routes, strict access errors,
reset and raw restored QOM/Clock/IRQ state before the first target EPSS MMIO.
Source snapshots prove that pure QOM projection does not settle stored counter
anchors; `pre_save` must perform that settlement. Targets use different virtual
origins, then continue for one nanosecond before device MMIO. Physical LUTs,
analog voltage, TCG speed, native policy registration and Android are outside
the component verdict. This combined 70+4 plan actually passed on source
`1fe4e1a8d3e4d1f1d64e800aa10bd355a007eac5`; [the source-bound receipt](../evidence/wholeboard-20261123-a47/public-ci-1fe4e1.json)
records all 74 gates and the exact artifact. The older 52492a 68+4 pass remains
separate.

## Config NoC SBM accepted component checkpoint

The `noc-sbm-reference` gate is inserted immediately after `noc-qos` without
changing any prior gate contract or relative order. It requires 28 unique
successful checks, two completed file migrations, two bidirectional profile
rejections and two single-field corruptions. Its [source-bounded contract](noc-sbm-reference.md)
has one device, eight ports, three sparse words, 12 mapped bytes and a 152-byte
VMState v1. The fixed 1000-ns latency and connected reset state are explicit
reference choices. Eight logical port deadlines share one QEMU virtual timer.

The tests require independent delayed SET/CLR responses, duplicate and reverse
requests, stalls including zero remaining time, pure reads, reset cancellation,
strict access rejection and migration rebasing onto a different virtual epoch.
First restored observations must precede device MMIO. An unknown-profile source
is saved for reverse rejection, not counted as a third completed roundtrip.
The exact-artifact guard actually inspected fifteen component reports and
thirty-two migration files, including five SBM files, before native execution.

The exact [3b31e8 run](../evidence/wholeboard-20261123-a47/public-ci-3b31e8.json)
passed 72/72 components in 324.502 seconds and 4/4 Linux gates in 7.934 seconds.
Both source-clean aggregates bind the same unchanged binary. The independent
CPU job passed 852 guest checks, two configuration rejections and fifteen PCI
UFS cases. The [raw SBM report](../evidence/wholeboard-20261123-a47/noc-sbm-3b31e8.json)
passed all 28/2/2/2 cases in 10.484 seconds; the actual independent ZIP verifier
checked all five 152-byte sections, QMP/QTest observations and rejection logs.

The [same-binary native run](../evidence/wholeboard-20261123-a47/native-3b31e8.json)
encountered an earlier DRV2 TCS0 WAIT write rejection and PID1 panic. Both SBM
accepted-write counters were zero, so its cold coherent observer is not native
driver coverage. The previous b95f97 L3 registration and later SBM worker
exception remain separate evidence. Full original-DT userspace and Android
are unpassed; no repeated native run was used to select a more favorable trace.

## Explicit RPMh WAIT policy accepted component checkpoint

The new `rpmh-wait-mask-reference` gate follows the four unchanged RPMh gates.
It requires 17 unique checks, one completed transfer, two opposite-policy
rejections and two deliberate single-bit corrupted-subsection rejections.
The main v2 wire fields are unchanged; enabled profiles additionally carry
the 24-byte v1 policy/diagnostic subsection, including a cold zero-count source.
The new test verifies the original two RPMh test blobs remain byte-identical.
Non-response commands, bit0/bit15 waits, busy and stalled rejection, original
deadlines, IRQ independence, reset and normal paused TCG observation are part
of this gate. A completed transfer is counted once, although both restoration
and continued timing produce checks.

The [09c638 formal result](../evidence/wholeboard-20261123-a47/public-ci-09c638.json)
actually passed 73/73 components in 176.172 seconds and 4/4 Linux gates in
5.499 seconds, with clean source and the same unchanged board binary. The
independent CPU job passed 852 guest checks, two rejected configurations and
15 PCI UFS cases. Complete job logs and the ordered 77-gate audit are retained.

The exact artifact guard actually inspected sixteen component reports and
thirty-seven migration files, including the five WAIT files. The [original
WAIT report](../evidence/wholeboard-20261123-a47/rpmh-wait-09c638.json) passed
17 checks, one completed transfer, two policy rejections and two single-bit
corruption rejections. The decoder checked every 19420-byte main field,
the optional 24-byte subsection, raw QMP/QTest transcripts and destination
errors, including the aligned target clock and original deadline continuation.
The strict and cold-masked main payloads were byte-identical. Five files
include three unmodified sources and two corrupted copies; they are not five
completed roundtrips.

The complete 1,353,997-byte guard audit is retained as a deterministic gzip
with mtime zero. Its [compact index](../evidence/wholeboard-20261123-a47/ci-artifact-audit-index-09c638.json)
is explicitly derived, links compressed and original SHA256 identities and
lists all sixteen report hashes and thirty-seven stream identities. It is
not substituted for an original component result.json or the complete audit.
The old four RPMh gates and all prior relative gate ordering remain verified.

## Complete original-DT userspace fixture build

After the four existing Linux gates, CI builds a separate validation PID1
using `build_actual_dt_fixture.py`. Its only guest/validator semantic change
is the exact root-model predicate established by the hash-bound complete DT.
The build records actual ELF symbols/sections, toolchain commands and hashes,
the fixed native-tested arch probe, exact initrd entries and source identity.
It does not execute that ELF and is not a fifth Linux gate.

The [ZIP-stage helper](../evidence/wholeboard-20261123-a47/stage-actual-dt-fixture.py)
validates the actual eight fixed members, manifest, raw ELF-to-PT_LOAD mapping
and CPIO bytes before creating a fresh stage. It runs no toolchain or guest.
The separate [native consumer](../evidence/wholeboard-20261123-a47/native-userspace8-actual-dt-draft.py)
requires that same accepted binary and a same-source primary diagnostic with
a complete fatal-free kernel log. Its exact original Image, complete DT, 8 GiB,
eight CPUs and ordered reference options remain bound to the primary command.
EL0/result and actual shutdown have separate receipts. In the exact 09c638
run the fixture build completed, and the [actual stage audit](../evidence/wholeboard-20261123-a47/full-dtb-fixture-stage-audit-09c638.json)
validated eight ZIP members, ELF symbols/PT_LOAD mapping and the CPIO. The
[original build manifest](../evidence/wholeboard-20261123-a47/actual-dt-fixture-manifest-09c638.json)
is preserved byte-for-byte. No guest was executed by building or staging it.

The subsequent primary diagnostic contained a BPS GDSC worker Oops, so the
full-DT eight-check consumer was not run. Its EL0, results and shutdown remain
unaccepted. A zero collector exit, timeout or fixture build is not substituted
for userspace success. The eighteen reference globals and same-binary binding
still apply to any future authorized consumer execution.

## Gates

The current integration plan registers **100 gates: 95 component/parser gates
and five Linux integration gates**, plus separate active and runtime-suspended
real-Linux UFS checkpoints and the A77/PCI UFS compatibility job. This union
preserves the wholeboard reference peripherals and default-branch storage,
power and timer regressions. Each new source revision needs its own receipts.
The [MDSS reference gate](mdss-gdsc-reference.md) adds 20 required checks,
three completed process migrations, two profile rejections and two single-bit
corruption rejections. Its 64-byte section is independent of the unchanged
194-byte camera section. Shared mmcx and unknown-clock behavior are tested
through the real board wiring; the added gate is not native Android evidence.
The independent [NPU GDSC gate](npu-gdsc-reference.md) adds 21 required checks,
three completed migrations, two profile rejections and two single-bit stream
rejections. Its separate 64-byte section binds a no-declared-parent sentinel;
the board leaves both parent inputs unconnected. Actual RPMh mmcx votes must
not resolve NPU power, and NPU_CFG_AHB retention requests must not invent a
clock rate. NPUCC's 26 sparse windows and all earlier migration formats remain.
The [VIDEO GDSC gate](video-gdsc-reference.md) adds 22 checks and a separate
142-byte v1 section for four exact words. It requires three completed
migrations, two profile rejections and two single-bit corruption rejections;
the real mmcx fanout must preserve camera/MDSS while serving VIDEO and still
leave NPU unconnected. Only the two VIDEO_AHB retention requests are added.
The [CAMCC protocol gate](camcc-sm8250.md) adds 41 required checks and an
independent 2579-byte v1 section, with three completed transfers, two profile
rejections and two single-bit corrupted streams. Its four Lucid PLLs and one
Zonda PLL retain different protocols; 74 precise leaf windows exclude all
camera GDSCs and unmodeled words. A separate two-check generation gate verifies
eight fixed primary inputs and reproduces both register tables byte for byte.
The [VIDEOCC protocol gate](videocc-sm8250.md) now requires 41 compiled
groups, three completed transfers, two profile rejections and two single-bit
corrupted streams. Its full 474-byte v1 payload and the independent 142-byte
VIDEO GDSC section are checked together. The separate
[source-generation gate](../scripts/verify_videocc_generation.py) verifies ten
pinned primary inputs and reproduces both VIDEOCC data outputs byte for byte.
The original VIDEOCC 36-group/87+5 combination passed at c232d14e. The
expanded 41-group VIDEOCC suite and DSI addition passed their own exact
89+5 CI at 8e8e19a; three independent actual-artifact audits and the
original-input diagnostic are linked below. DP subsequently passed its own
91+5 at `ed43749`, four independent artifact audits and original-kernel
continuation to the LLCC frontier. The LLCC source `c02f3d7` then passed
93+5, five independent artifact audits and one unchanged-original-input
diagnostic to the SPSS mask store; it is merged in `7372681f`. The new
SPSS addition requires its own 95+5 receipt; registration in this plan
is not a completed result.
The preceding 4cc source passed 81+5, but this new combination still needs its
own actual compiled receipt and native original-input run.
The archived
[47-gate isolated run](../evidence/verified-20261123-0820/public-47/result.json)
actually passed all gates in 73.261 seconds on board binary `87f52240ff55e0b60a87e9a0dc57b76dff75e653f3dbe1d5dbdc64b2b7d9ac89`.
The [same-boundary A77 and PCI results](../evidence/verified-20261123-0820/final-verification.json)
also passed 852 + 2 and 15 checks respectively. The older
[42-gate integrated run](../evidence/resume-20261123/result.json) retains its own frozen-binary scope. A subsequent
[45-gate run using that older binary](../evidence/public-ci-20261123/attempt-45-old-binary/result.json)
failed and is retained: shared plan and PDC/IPCC inputs changed before launch.
New entries require matching builds and an actual complete run; an earlier
pass does not attest newly added devices.


| Area | Required checks |
| --- | --- |
| Capture and result parsers | Strict CI verdict/plan checks, SMEM observer, AOP observer, board profile, machine validator, DT inventory, sysfs collector, guest-result ABI and TLMM map unit tests |
| Live board configuration | QMP CPU information and generated DT compared with the public tablet capture |
| GENI UART | 14 register/FIFO/IRQ/reset groups and 6 actual migration checks |
| GCC and GENI wiring | 19 GCC groups, 5 GCC migration checks, 6 clock/reset groups and 4 wired migration checks |
| Pinned Kona GCC supplements | Exact three-source regeneration of both generated files; CPUSS 11 checks and USB PIPE mux 15 checks, including real v3 transfers and explicit old-version rejection; no USB PHY execution claim |
| MPM sleep counter | 17 checks; exact 32768 Hz, one read-only word, reset continuity, two actual migrations and one deliberately modified-stream rejection |
| SMMUv2 migration | 18 checks; geometry-bound VMState 3 with default granule mask 1, two completed process migrations and two incompatible SMR capacity rejections |
| Apps SMMUv500 | 36 checks; one TCU / ten TBUs, HALT/cache invalidation and captured ECATS through the core SMMUv2 walker, two completed transfers, two profile mismatches and two corrupted-field rejections |
| TSENS24xx | 34 checks; two controllers / 32 channels, captured sampling, signed thresholds, four real GIC routes, two completed transfers, two profile mismatches and two corrupted-field rejections |
| CPUFreq EPSS | 30 checks; three domains / eight per-core counters, four synthetic all-XO states, actual Clock and IRQ behavior, two completed transfers, two profile mismatches and two single-bit corruptions |
| L3 firmware devfreq | 20 checks; one parent, 42 words in three exact DT windows, four nominal request indices, two completed transfers, two profile mismatches and two single-field corruptions; no actual Clock, IRQ, timer or firmware execution | 
| SMMUv2 explicit granules | 26 checks; opt-in 16/64 KiB ATS/DMA, permissions and faults, matching profile and two profile mismatches; no historical binary is fetched by this CI invocation |
| NoC QoS | 20 checks; 47 independent ports / 188 words, two completed transfers, two profile mismatches and two deliberately corrupted-stream rejections; no traffic or SBM synthesis |
| Config NoC SBM reference | 28 checks; eight independent logical deadlines, three words, pure stopped state, two completed transfers, two profile mismatches and two corrupted-field rejections; no real traffic drain |
| NPUCC | 37 checks across three physical banks, actual Clock outputs, source-bound CRC/dividers, two completed migrations and two profile rejections; full NPU/DSP execution remains outside scope |
| CAMCC | 41 checks; four Lucid/one Zonda PLL, 111 actual Clock outputs, 236 words/74 windows, full 2579-byte migration oracle, three completed transfers and 2/2 profile/corruption rejections; separate eight-source regeneration of both data files |
| DISPCC | 42 checks; two Lucid PLLs, 8/16-bit MND, two explicit remote votes, five dividers, 61 actual Clock outputs, 130 words/39 windows, full 1676-byte migration oracle plus MDSS64, two 64-bit DSI pixel inputs through 5 GHz, three completed transfers / two profile / three single-bit corruption rejections; separate nine-source regeneration |
| [VIDEOCC](videocc-sm8250.md) | [41 required compiled groups](../tests/test_videocc_sm8250.py); two Lucid PLLs with the base-then-v2 fixup, five zero-MND RCGs, four read-only dividers, four remote votes, 19 Clock outputs, 55 words/26 windows, full 474-byte migration oracle plus independent VIDEO GDSC142; three completed transfers and 2/2 profile/corruption rejections; separate ten-source/two-output regeneration |
| NPU GDSC | 21 checks; independent 4-byte word and 64-byte v1 state, unknown parent preserved, hardware mode rejected, NPU_CFG_AHB retention only, three completed transfers, two profile and two corruption rejections |
| VIDEO GDSC | 22 checks; four sparse words and 142-byte v1 state, HW mode only on two DT-declared domains, real three-consumer mmcx fanout, VIDEO_AHB retention, three completed transfers and 2/2 profile/corruption rejections |
| GPUCC | 30 actual digital PLL/RCG/branch/reset checks, two completed migrations and two profile rejections; actual Clock providers and sparse ownership boundaries |
| GPU CX and GX power domains | CX 26 checks with 9 migration attempts (6 completed, 3 rejected); GX 37 checks with 12 attempts (8 completed, 4 rejected); explicit digital reference states only |
| SMEM reference handoff | 22 checks and 4 real migration cases; the separate stopped-production-kernel observer never substitutes for a native run |
| AOP SRAM and reference peer | Raw SRAM 10 checks retained; explicit reference peer 30 groups, 6 completed migrations and 2 same-binary profile rejections; actual IPCC/GIC routing, supported vote state and no fabricated unknown-service ACK |
| TCSR and REFGEN | TCSR 24 checks and REFGEN 16 checks, including actual state transfer and rejected reference mismatches |
| Counter arithmetic | 1,848 independent arbitrary-precision floor/ceiling/overflow reference cases |
| MMIO Generic Timer | 10 exact and 10 legacy groups; exact and legacy four-check migrations; both incompatible-mode rejection directions |
| CPU counters and timers | Independent icount rate measurement in both modes; physical/virtual CVAL, signed TVAL, mask and wrap behavior |
| CPU timer migration | Two real QEMU processes, guest RAM checkpoints, counter/compare/offset continuity and actual guest expiry; an uninstrumented control reuses the same ELF bytes |
| CPU timer output wires | 16 GIC input-line observations in each of real-time exact, icount exact and icount legacy mode |
| SMMUv2 | 23 C QTests with no skips |
| RPMh | 22 reference-profile tests, including the synthetic command-db parser cases, and 5 migration checks |
| Combined power checkpoint | 7 groups covering retained sleep/wake levels, pending PDC/GIC interrupts, remaining deadlines and a rejected invalid state; optional old-binary v2 transfer adds an eighth group |
| Display RSC | 11 shared-service and real SPI 129 checks, plus 6 actual component migration checks |
| UFS | 56 MMIO/PHY/clock/DMA/SCSI/WriteBooster/hibernation checks against a synthetic disk, including absent-LUN responses and DMA bounds |
| UFS ICE and crypto rejection | 14 board checks; the separate shared PCI suite requires 17 unskipped legacy/MCQ cases |
| UFS Auto-Hibern8 | 18 groups, two actual process transfers and three rejected capability/state mismatches |
| Reference ANOC1/ANOC2 TBU | 16 groups with real nonidentity DMA/walker checks, one actual process transfer and six rejections; default profile off |
| Watchdog | 16 register/timing/action/negative groups and actual pending-bite migration |
| IMEM and PS_HOLD | 7 groups covering SRAM boundaries, byte order, guest-owned handoff fields, reset retention, digital output, invalid widths and an actual two-process migration |
| TLMM | 25 C QTests, including the explicit UFS reset boot handoff, and 15 checks across four actual migrations |
| PDC | 18 C QTests and 10 migration checks in the expanded plan; earlier 17/9 results retain their original scope |
| IPCC | 16 message, real GIC SPI229, mask, clear, negative and migration checks; no fabricated remote firmware reply |
| DCC | 17 original checks plus 16 ordered WRITE/LOOP/RMW, bounds, side-effect and pending-operation migration checks |
| QSEE notification | 12 state/real SPI348/349/invalid-access checks and 6 actual migration checks; no secure-service replies |
| SPMI arbiter | 25 checks against explicit reference fixtures; missing physical PMIC behavior is not inferred from a passing arbiter test |
| SPMI → PDC → GIC | 8 checks with the real parent IRQ wiring preserved and exactly one actual migration, including the remaining transaction deadline |
| Clean Linux user space | 8 PID 1 checks with 8 CPUs, 8 GiB RAM, normal GENI console handoff and a native AArch64 counter probe; a newly created synthetic UFS disk is attached |
| Clean Linux empty UFS bus | The same 8 PID 1 checks and shutdown with UFS enabled and no logical unit attached; missing-LUN recovery is an independent required gate |
| Clean Linux UFS and SMMU | 19 guest checks plus a host check of the bytes written to the synthetic disk |
| Clean Linux UFS, SMMU and RPMh | 23 guest checks, three host RPMh observations and the host disk payload comparison; real RSC/clock drivers and completion interrupt with an explicit synthetic reference command database |
| Clean Linux UFS runtime PM | 40 ordered guest checks; host, LUN and device-WLUN suspend; core/iface/unipro clocks gated; same-fd direct read wakes the host; complete 64 MiB media comparison and unchanged input hashes |
| Isolated Cortex-A77 | 852 guest checks across 9 feature/cache-ID configurations, plus 2 invalid-configuration rejections |

Component tests generally use 128 MiB to keep their fixtures small. The five
Linux integration gates explicitly use 8 GiB and eight CPUs. Timer and other
unrelated-device component tests disable UFS; the UFS and Linux I/O gates
exercise the implemented controller and its GCC/SMMU connections.

The Linux input comes from the pinned, unpatched source archive verified by
[build_smoke_kernel.sh](../scripts/build_smoke_kernel.sh). Its companion
`build.json` must identify that archive, contain no applied patches, and match
the Image hash before the CI runner accepts it. The kernel recipe also checks
the effective Kconfig requirements before compilation.

## Reproduction

Build QEMU and the C tests, then run the component suite:

```sh
BUILD_DIR=/work/ci-build JOBS=2 sh tb371fc/scripts/build.sh
ninja -C /work/ci-build -j2 \
  tests/qtest/tb371fc-smmuv2-test tests/qtest/tb371fc-tlmm-test \
  tests/qtest/tb371fc-pdc-test
python3 tb371fc/scripts/ci_device_tests.py \
  --qemu /work/ci-build/qemu-system-aarch64 --build-dir /work/ci-build \
  --suite components --out /work/ci-components
```

Build the public kernel independently and run all five Linux gates:

```sh
SMOKE_JOBS=2 bash tb371fc/scripts/build_smoke_kernel.sh /work/ci-linux
python3 tb371fc/scripts/ci_device_tests.py \
  --qemu /work/ci-build/qemu-system-aarch64 --build-dir /work/ci-build \
  --kernel /work/ci-linux/artifacts/Image \
  --suite linux --out /work/ci-linux-results
```

Output directories must be new. `--suite all` runs both suites in order;
`--list` prints the commands without executing them. The runner creates short
temporary fixture paths to avoid the Linux Unix-socket pathname limit, retains
those paths for diagnosis, and copies regular artifacts into the requested
output directory. It never follows a fixture symlink or copies a socket.

The aggregate `result.json` records every return code and verdict, the QEMU
hash before and after the run, source commit and dirty status. `sha256.json`
covers the retained files. No private device asset is uploaded by this plan.

The verdict reader requires a true boolean aggregate, the exact check count,
no contradictory individual verdict, and strictly typed required metadata.
C TAP output must contain exactly one matching plan and unique consecutive
test numbers; SKIP and TODO do not satisfy a gate. The verdict and plan unit suite covers these rejection paths and the registered plan contracts.

## What a pass means

The large-core model is an architectural Cortex-A77 implementation. The
small cores remain A55 substitutes for the measured Qualcomm identities.
The timer rate is checked against controlled QEMU virtual time, including an
instruction-count reference. These results do not measure emulator wall-clock
speed or prove cycle-accurate silicon timing.

RPMh tests use the explicitly synthetic reference command database. Digital
clock, reset, GPIO, DMA, timer and power-vote behavior does not establish
analog PMIC behavior, firmware equivalence or every peripheral mode.

The clean kernel boots with the machine-generated device tree and an
instrumented test initramfs. The UFS I/O gates finish with host QMP quit after
checking its guest verdict and disk contents; it does not claim a guest
shutdown. The two console/user-space gates require a real QMP SHUTDOWN event with guest=true and reason=guest-shutdown, in addition to exact guest checks and exit zero. Production GDB validation has its own stopped-checkpoint and guest-shutdown contract.

A passing public job does not establish stock Android boot, complete native
device-tree boot, Adreno graphics, modem, camera, audio, sensors, or full-tablet
equivalence. Those claims require their own implemented devices and actual
end-to-end evidence.

The route receipt must contain literal true aggregate verdicts, eight checks, an explicit false output-interception flag, and exactly one migration record. Missing or incorrectly typed secondary evidence lists are rejected. The verdict and plan tests include these failure cases.

## Display RSC integration

The expanded [49-gate run](../evidence/display-rsc-20261123/public-49/result.json) passed all gates on the matching frozen binary. The preceding 47-gate receipt remains an immutable baseline. [53 additional RPMh checks](../evidence/display-rsc-20261123/tests-final.json) include the private partial-file clock suite; those six checks are not public CI inputs. That full-DT run failed at qsee_irq_probe; the subsequent QSEE/DCC run below advances past that write and remains a failed native boot.

## QSEE and DCC integration

The [52-gate run](../evidence/qsee-dcc-20261123/public-52/result.json) passed on binary SHA256 51fe61d35213a6602a8eaa865faba04bc85f88df341947ca8a2e6300a8ab5be6. Its [51 targeted checks](../evidence/qsee-dcc-20261123/workflow.json) also passed. The initial QSEE migration harness attempted a non-increasing QTest clock before transfer; that failed receipt and the one-nanosecond harness correction remain archived. Device C and the binary were unchanged. The native diagnostic still fails in AOP mailbox and REFGEN accesses; observer exit 0 is not a guest boot verdict.

## TCSR mutex, AOP SRAM and REFGEN integration

The [55-gate frozen run](../evidence/boot-resources-20261123-1005/public-55/result.json) passed on binary SHA256 2173fa4da68f8f769c53942b056124c5621e4714652c7f572deacc9440ec09cf.
The [targeted run](../evidence/boot-resources-20261123-1005/workflow.json) passed all 50 checks:

| Suite | Checks | Actual migration attempts |
| --- | --- | --- |
| TCSR mutex | 24 | 2 success; 1 expected profile mismatch rejection |
| AOP message SRAM | 10 | 1 success |
| REFGEN request | 16 | 4 success; 2 expected profile mismatch rejections |

All 22 CI-plan unit tests also passed. This validates the documented component protocols and storage.
The production kernel/full DT panics in both unknown and explicit-reference REFGEN configurations; observer exit 0 is not boot success.

## Frozen unified a813 result

Commit `a8136d1b1871d5a90aced67cc269dfb312be5c65` actually passed 61 component/parser gates and 4 clean-Linux boots, plus the independent A77/shared-UFS job. [The receipt](../evidence/wholeboard-20261123-a47/public-ci-a813.json) binds the actual ZIP member SHA256, both clean-source aggregate receipts, exact gate order and selected component details. The two observer unit suites ran 17 and 14 mock-monitor tests; [the separate production-kernel run](../evidence/wholeboard-20261123-a47/native-a813.json) records their real stopped-QEMU observation. That native run registered GCC clocks and then panicked at GPUCC `0x03d90100`; full native-DT userspace and Android remain unpassed.

## Frozen GPUCC-inclusive df667 result

[The 66-gate receipt](../evidence/wholeboard-20261123-a47/public-ci-df667.json) records 62/62 component gates, 4/4 Linux boots and the separate A77/UFS success. Actual ZIP member SHA256 is `654d2eed0cd057028b68f1dba87e4bde49d6e60431538ed991f624de9dba08a0`. The first db3 GPUCC test failed because core invalid-access diagnostics were not enabled; [that failure and the unchanged-binary corrected test](../evidence/wholeboard-20261123-a47/gpucc-fixture-fix.json) remain distinct from this later complete run. [The matching production-kernel/full-DT run](../evidence/wholeboard-20261123-a47/native-df667.json) registers GCC and GPUCC, keeps SMEM 23/23 and the AOP reference exchange, then panics at NPUCC `0x09980000`. GPU command execution, full native-DT userspace and Android remain unpassed.

## Frozen NPUCC-inclusive d790 result

[The 67-gate receipt](../evidence/wholeboard-20261123-a47/public-ci-d790.json) records 63/63 component gates, 4/4 Linux boots and independent A77/UFS success. Actual board ZIP member SHA256 is `5e508e06b6ed66b264c1559a3e29a7ea9e9d6574950db5a81e5cf022252b29ba`. Both aggregate source-clean receipts and six selected component receipts were read from that ZIP. [The matching production-Image/full-DT run](../evidence/wholeboard-20261123-a47/native-d790.json) registers GCC, GPUCC and NPUCC, retains SMEM 23/23 and the AOP reference exchange, then faults in `boot_stats_init+0x14c`. Pinned public source and the actual DT identify the MPM counter candidate at `0x0c221000`, 32768 Hz; the recorded fault VA was not independently translated. VIDEOCC was deferred for an unavailable bandwidth-voting bus driver. Full native-DT userspace, Android and GPU/NPU command execution remain unpassed.

Both runners use `ufs-enabled=off` for their component migrations. The five
public Linux gates retain their own recorded configurations; their success
does not automatically exercise the optional SMEM reference profile. The
[SMEM driver observation](smem-driver-observer.md) is a separate native-kernel
diagnostic requiring exact-image symbol and instruction verification, bounded
live-state checks, explicit profiles and its own outcome. The
[408d82a native result](../evidence/gdsc-smem-20261123/native-ci-408.json)
now records that successful probe and 23 consistency checks, followed by a
GCC external abort. Firmware-populated items, later guest allocations,
remote services and full Android operation still require their own evidence.

## Frozen MPM/SMMU-inclusive 0508 result

[The 69-gate receipt](../evidence/wholeboard-20261123-a47/public-ci-0508.json) records 65/65 component gates, 4/4 Linux boots and independent A77/UFS success for `0508fe9d5382b3e94ee0664012ff1e6f0457e5b7`. The actual board ZIP binary hashes to `f3582740b3ccbe3689181f796412d8d28cdfc92ad0ea48e639334dd464c6548b`. Both clean-source aggregate receipts, eight selected component receipts and all three MPM migration files were read from the downloaded artifact. The MPM [original JSON](../evidence/wholeboard-20261123-a47/mpm2-0508.json) records 17/17 checks, two completed transfers and one deliberately corrupted-frequency rejection. SMMUv2 records 18/18 checks, two completed transfers and two incompatible-SMR-capacity rejections; rejection senders report failed, not completed. The actual CI unit suites passed 29, 17 and 14 tests. The earlier [local preflight](../evidence/wholeboard-20261123-a47/development-validation-0508.json) preserves its one environment-denied AF_UNIX test; it is not substituted for formal CI.

[The matching production-Image/full-DT run](../evidence/wholeboard-20261123-a47/native-0508.json) retained GCC/GPUCC/NPUCC registration, SMEM 23/23 and the supported AOP reference exchange, then actually printed the MPM timestamp and 32768-Hz frequency. Its next fatal is `msm_bus_noc_qos_init+0x48`; logging directly identifies the rejected physical read at `0x016e9008`. The exact Image's embedded configuration and [actual DT layout](../evidence/wholeboard-20261123-a47/noc-layout-0508.json) select RPMh NoC QoS Aggre1 port 7. Full native-DT userspace and Android still did not pass. The diagnostic's exit zero is observer completion, not a successful guest boot.

## Frozen NoC-inclusive 99ef result

[The 70-gate receipt](../evidence/wholeboard-20261123-a47/public-ci-99ef.json) binds `99ef6052e3e10e84c67f3482471f4bde12ab295a` to actual 66/66 component passes, 4/4 Linux boots and the separate A77/UFS success. QEMU SHA256 is `226f826f02a97978f9f0afbcc1241dbcd6c25faca4840f8e1f72cee22f3d0000`; the downloaded ZIP hash, unique binary member, clean-source aggregate receipts and nine selected component reports were checked. All 65 previous component names remain in their original order. The CI unit suites actually ran 29, 17 and 14 successful tests.

The [original NoC JSON](../evidence/wholeboard-20261123-a47/noc-qos-99ef.json) passed 20 checks in 5.372 seconds, two completed transfers, two real profile mismatch rejections and two single-field corruption rejections. The four actual stream files were read from the ZIP and independently hashed; both complete transfers contain all 47 physical device sections and 188 stored words. The original report bytes are preserved without text normalization. Three MPM stream files were also rechecked for this binary. The separate A77 job passed 852 guest checks over nine variants, two rejected configurations and 15 shared PCI UFS cases.

[The matching production-Image/full-DT run](../evidence/wholeboard-20261123-a47/native-99ef.json) retained the earlier clock, MPM, SMEM and AOP milestones. A [strictly stopped observer](../evidence/wholeboard-20261123-a47/native-noc-observer-99ef.py) found 47/47 NoC addresses and 46/46 nondeferred DT configurations matching; deferred IPA remained zero. This is configuration evidence, not bandwidth or SBM execution. The next actual fatal is the directly logged read at `0x15182018` in `qsmmuv500_arch_init+0x88`. The [bounded DT slice](../evidence/wholeboard-20261123-a47/smmuv500-dt-evidence-99ef.json) identifies apps TCU VERSION; full native-DT userspace, Android and native SMMU DMA remain unpassed.

## Frozen SMMUv500-inclusive 3ef98 result

[The 71-gate receipt](../evidence/wholeboard-20261123-a47/public-ci-3ef98.json) binds `3ef98a8afb49a873d677288693d6491c50fd75e1` to actual 67/67 component gates, four Linux boots and the separate A77/UFS success. QEMU SHA256 is `703af9a899455c1c32636a9e3535294031c93cd9624fdc193177c61cb8ff7600`. Both aggregate receipts attest clean source and an unchanged executable. All 66 previous component names retain their order. The 29/17/14 unit suites and architectural SMMUv2's 23 C cases/18 migration checks remain successful.

The [byte-preserved SMMUv500 report](../evidence/wholeboard-20261123-a47/smmuv500-3ef98.json) passed 36 checks in 10.862 seconds: two completed migration targets, two profile rejections and two deliberately corrupted-field rejections. All five actual stream files were read and hashed from the ZIP; the two complete 744-byte device sections were independently decoded, including all ten pending TBU states. The third unmodified stream exists for reverse-profile rejection and is not counted as a third completed roundtrip. Seven MPM/NoC streams and ten selected component reports were also checked. The independent CPU job passed 852 guest checks, two invalid configurations and 15 PCI UFS regressions.

[The same-binary native run](../evidence/wholeboard-20261123-a47/native-3ef98.json) passed the former VERSION abort, registered TBU resource clients and continued into SCSI/USB initialization. Its 10/10 stopped TBU geometry observations and cold request state are distinct from native DMA execution. The next directly logged abort is TSENS SROT +4 at `0x0c222004`; full native-DT userspace and Android remain unpassed.

## Concurrent default-branch granule integration

The merged `smmuv2-granules` gate retains the original 26-check invocation and three migration attempts. Its report must explicitly state `legacy_v2_transfer_tested=false`; the public gate does not fetch a historical binary. Default-branch b5f4415 and 69ca28 records are preserved byte for byte, including the failed missing-library attempt and later actual v2-to-v3 extended run. Their successes apply to their own source/binaries. This branch's default 4 KiB SMMUv500 companion gate keeps 36 checks and now verifies the actual core v3 headers/profile in its source streams, while companion VMState remains v1. The fresh unified 1fe4e1 run passed all 70 component and four Linux gates, including the 26-check granule gate and unchanged 36-check companion contract; the actual companion streams contain core v3 headers.

## First integrated EPSS build failure

Run [45237654368](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/45237654368), source `530909a61f59ac6bf4a644ac0d13f4d1fc9c95ea`, failed while compiling the board translation unit: the new descriptor member `first_cpu` expanded the existing CPU-list macro from `hw/core/cpu.h`. No component or Linux gate ran. The failed board artifact contains only `qemu-build.log`; the exact-artifact guard stopped before installation or native execution. The separate CPU job actually passed 852 guest checks, two rejected configurations and 15 UFS regressions. [The failure receipt and full official board log](../evidence/wholeboard-20261123-a47/public-ci-530909-build-failure.json) are retained.

The reviewed fix `4dbcb3e07a3c844e75043c4589a63125906174ae` changes only that member's name to `first_cpu_index`. Its type and position, all model C, VMState, acceptance scripts and the 70 + 4 plan are unchanged. The subsequent source `1fe4e1a8d3e4d1f1d64e800aa10bd355a007eac5` actually passed formal run 45240510512. The original failure remains preserved and was never used for native execution.

## Actual 74-gate checkpoint

The [1fe4e1 receipt](../evidence/wholeboard-20261123-a47/public-ci-1fe4e1.json) binds source `1fe4e1a8d3e4d1f1d64e800aa10bd355a007eac5` to board binary `4edcf24e59963b2e33942c042cdd04f8a96c2d6faf6891dfd372b8eb219f5b95`: 70/70 components in 164.14 seconds and 4/4 Linux gates in 5.609 seconds. Both aggregates report clean source and unchanged QEMU. The raw ZIP, binary, thirteen selected reports and twenty-two migration files were directly read. The separate CPU job passed 852 guest checks, two invalid configurations and fifteen UFS regressions with its own binary.

CPUFreq actually passed 30 checks and 2/2/2 completed/profile/corrupt cases. Its independent verifier decoded all fifteen 84-byte domain sections across five files, checked actual QMP state and unchanged source anchors, and verified restored state before first target MMIO. The unknown source is not a third roundtrip. The [same-binary native run](../evidence/wholeboard-20261123-a47/native-1fe4e1.json) reports CPUFreq registered, then aborts in L3 devfreq at 0x18590000; this is not native userspace or Android success.

## Actual 75-gate L3 devfreq checkpoint

The [b95f97 receipt](../evidence/wholeboard-20261123-a47/public-ci-b95f97.json) binds source `b95f973f9b20d53e3a0b8843c919156e3acb58d9` to board binary `0f6ebed05f414484f1ef04196457c314bbd635245683c547c40d0a601065c88e`. Formal run 45247295321 passed 71/71 components in 222.198 seconds and 4/4 Linux gates in 7.325 seconds; all 75 actual names and order match the locked plan. Both aggregate receipts have clean source and unchanged QEMU. The separate A77/UFS binary passed 852 guest checks, two invalid configurations and fifteen PCI UFS cases.

The [raw Devfreq report](../evidence/wholeboard-20261123-a47/devfreq-qcom-fw-b95f97.json) actually passes twenty checks and 2/2/2 completed/profile/corruption cases. The exact ZIP supplies fourteen selected reports and twenty-seven actual migration files. The [independent Devfreq verifier](../evidence/wholeboard-20261123-a47/devfreq-artifact-verifier.py) decoded all five 72-byte sections, checked 68 immutable configuration bytes and actual source PERF, verified raw QMP completion and restored QOM before first MMIO, and checked both receiver errors and complete one-bit file differences. Its [independent review](../evidence/wholeboard-20261123-a47/devfreq-artifact-verifier-independent-review.json) remains distinct from this actual execution result. QMP and QTest have no shared timestamps: cross-channel ordering is tied to the fixed harness and its receipt, with each channel independently checked.

The [same-binary full-DT diagnostic](../evidence/wholeboard-20261123-a47/native-b95f97.json) explicitly registers all four L3 voters and initializes the parent. The stopped request is index 3, consistent with the synthetic nominal table; that is not a physical cache rate. The next external abort writes 0x01506080 in msm_bus_noc_sbm_config from a deferred-probe worker. No PID1 panic was observed in this run; userspace and Android remain unaccepted. The earlier 74-gate result and its prior failure remain preserved.

The [plan-only preflight](../evidence/wholeboard-20261123-a47/development-validation-devfreq75.json) confirmed the 71+4 plan without executing public tests or QEMU. The [model/test review](../evidence/wholeboard-20261123-a47/devfreq-model-test-review.json) preserves the pre-execution isolated-machine fix; no check, count or rejection condition was relaxed.

## Next 78-gate camera candidate

The new `camera-gdsc-reference` gate follows `gpu-cx-gdsc` and leaves all
previous gate contracts and their relative order intact. The candidate has
74 component gates and the same four Linux gates. It requires 29 checks,
two completed transfers, two opposite-profile rejections and two single-bit
corruption rejections. Three actual unmodified sources plus two corrupted
copies are five files, not five successful migrations.

The exact-artifact guard for the candidate requires seventeen selected
component receipts and forty-two actual migration files. Its new independent
decoder must inspect the complete 194-byte camera payload, real QMP/QTest
transcripts, first target observations before MMIO, GCC v3 retention state,
and the complete RPMh v2 state carrying the pending parent command and original
deadline. A GPIO group is intercepted in each scenario; no test claims that
QTest intercepts both named camera output groups in one process.

The existing GCC source-generation gate still compares exactly two generated
files. It additionally downloads and hashes the fixed vendor branch driver,
so four pinned public inputs now support those two outputs. The old GCC and
GPU runtime test scripts are unchanged. The separate full-DT fixture remains
a build-only step outside the four Linux gates until a same-binary primary
run is fatal-free and the explicit userspace consumer is actually invoked.
This section records planned acceptance, not completed CI or native results.

### CAMCC and DISPCC qualification

Exact source `8798465b1b70f9c86f5cd5e1e38ce595bd6088ce` passed
[run45426713919](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/45426713919):
83/83 components and5/5 Linux integrations, the two real UFS checkpoint modes
and separate A77/PCI UFS execution. Its [actual ZIP audit](../evidence/camcc-20261124-e1a9/ci-artifact-audit-8798465.json)
checks binary `026f93a8c26950dd66cdb5c44eaf5e1575db638e59b69cbf025591d810be5594`,
CAMCC41/3/2/2 and six actual streams, complete2579-byte CAMCC/194-byte camera
payloads, all111 output rates/periods and first-target pure QOM. Original run005
then registered CAMCC and faulted at DISPCC0x0af00000; its
[receipt](../evidence/camcc-20261124-e1a9/native-frontier-after-camcc.json)
retains the original-input hashes and normal QMP cleanup, with no LUN/Android
userspace success.

The `dispcc-source-generation` gate requires nine exact primary-source
digests and two byte-identical generated files. `dispcc-sm8250-reference`
requires41 compiled groups,3 completed transfers,2 profile and2 single-bit
stream rejections,4 originals and6 total files. It verifies the complete1676-byte
DISPCC payload and independent MDSS64-byte section, actual simultaneous owners,
unknown input behavior, deadline continuation and first destination observation
without device-MMIO repair. All83 preceding component contracts retain their
order and counts. Exact source `f209f658316ada5ddd5c245f0be6c2c0eca271bd`
subsequently completed [push run 45434451557](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/45434451557)
with successful `board-components-and-linux` and `cortex-a77-architecture`
jobs. These results belong to that 85+5 source revision and do not qualify
the later VIDEOCC increment.

### VIDEOCC gates after the observed run006 frontier

The [actual run006 receipt](../evidence/videocc-20261124-6a5/native-frontier-after-dispcc.json)
records Display CC registration at guest 3.503753 s and the next first
synchronous external abort at 3.508680 s. QEMU independently records a
four-byte read at physical `0x0abf042c`; the guest call trace contains
`video_cc_kona_probe` and `clk_lucid_pll_configure`. The binary SHA-256 is
`0738a1910ef86c8ccc403ba100ae2094de573d4f0c11fdff9877e1b9fa798d6c`.
The original kernel, ramdisk, full DT, boot arguments and QEMU hashes were
unchanged, with zero original LUNs attached. Normal QMP cleanup after
16.449 seconds did not change the `kernel-failure` verdict. VIDEOCC
registration, Android userspace, boot completion and an interactive display
were not observed.

The new `videocc-source-generation` gate requires ten matching input hashes
and two byte-identical generated outputs. `videocc-sm8250-reference` runs
the [independent literal fixture](../tests/test_videocc_sm8250.py) against the
compiled model and now requires 41 unique successful groups. Its three completed
migrations, two opposite-profile rejections and two single-bit corruptions
produce four original streams and six files overall; file count is not a
successful-transfer count.

The gate verifies the entire 474-byte VIDEOCC payload and independent
142-byte VIDEO GDSC state, including all four GDSC siblings, the two shared
ARES/branch words, fixed-source PLL1 v2 sequencing, unavailable carriers,
four read-only divider encodings and all four remote votes. Destination
observations and remaining virtual deadlines must be checked before a
device MMIO read or `cont` can alter the restored state. The original
36-group VIDEOCC addition passed its exact c232d14e 87+5 run. Five added
compiled groups cover cold AHB enable order, shared divider child demand,
all integer HID encodings, all seven v2 rate points and already-running
configuration preservation. The DSI combination below needs a new exact
compiled receipt; source reproducibility and earlier failed native runs
are not substitutes for original Android acceptance.


### DSI 7 nm v4.1 and 64-bit pixel carriers

The `dsi-pll-source-generation` gate checks all thirteen complete fixed inputs
and reproduces both the C table and JSON manifest byte for byte. The separate
`dsi-pll-7nm-reference` gate exercises the compiled bounded model against
literal source scenarios: 36 required groups, three completed migrations,
two profile rejections and four single-bit rejected streams. Four original
streams and four changed copies give eight retained files. Its explicit
profile, identity DSI4, two physical
banks, 308 exact words, 16 leaves, 52 clock views and 2926-byte v1 state are
fixed acceptance properties. The full contract is [documented separately](dsi-pll-7nm.md).

The board connects the existing known XO and MDSS power outputs, and only
when DSI is explicitly enabled connects its four final taps to DISPCC before
DISPCC realization. No second GDSCR, broad RAM aperture, synthetic carrier,
REFGEN-ready ACK or dynamic-refresh implementation is added. Power, reference,
full source recipe, finite bias/LOCK timing, post-LOCK pulse, divider/mux state
and final gates jointly determine whether an actual Clock runs. The real
RPMh XO vote test revokes one running and one pending bank while retaining
MDSS supply, then requires fresh start edges after source restoration.

The related DISPCC gate increases from 41 to 42 checks. Both pixel inputs
cover 2^32, 4.5 GHz and 5 GHz through exact Clock periods, M/N/D bypass and
branch demand. Its 1676-byte payload is unchanged; the steady migration now
carries two real high-frequency periods, and a third single-bit mutation
rejects a period just beyond the 5 GHz boundary. Three completed transfers,
two profile rejections, three corruption rejections, four original streams
and seven files are distinct counts. Other fifteen input bounds remain
unchanged; this is not a mixed-version whole-machine compatibility claim.

The CI plan preserves all existing component names and relative order,
changes only the explicitly documented DISPCC/VIDEOCC contracts, and adds
these two DSI gates for 89 components plus five Linux gates. Every component
result still requires the unchanged binary and exact expected receipt fields.
First destination observations must precede device MMIO and `cont`, with
saved deadlines still pending; metadata alone is not an accepted migration.
Exact runtime 8e8e19a passed its 89+5 CI and three independent artifact
audits. Its actual unchanged-original-input diagnostic registered both DSI
PLLs, then first faulted in DP PLL +0x158 at guest 6.260019 s. The corrected
runner completed normal QMP cleanup. [CI qualification](https://github.com/cyjin-yl/qemu-tb371fc/tree/558159ad6be720090706a33fe2fc16cf36879802/tb371fc/evidence/dsi-pll-20261124-6a5/ci-8e8e19a)
and [native evidence](https://github.com/cyjin-yl/qemu-tb371fc/tree/ab88bc65d1dba621ca6291aea717fd461a64a0a9/tb371fc/evidence/dsi-pll-20261124-6a5/native-8e8e19a)
are separately bound. Zero original LUNs were attached; Android userspace,
boot-complete and display acceptance remain unobserved. Historical run007
is retained as its own earlier kernel failure.

### DP 7 nm PLL increment

The `dp-pll-source-generation` gate verifies seventeen complete pinned inputs
and regenerates the C table and JSON register manifest byte for byte.
Separate rate/helper source evidence records the driver-facing kHz units.
The compiled `dp-pll-7nm-reference` gate is added beside the existing DSI
gate; all 94 previous acceptance contracts and their relative order remain
unchanged. This produces 91 components plus five Linux gates. The exact
component protocol is specified in [the DP model contract](dp-pll-7nm.md).

The DP gate requires 36 groups: 24 ordinary cases, two special profiles,
four completed migrations, two profile rejections and four single-bit stream
rejections. Five original streams plus four changed copies are retained. Every
complete 791-byte DP state and 64-byte MDSS state is compared with the stopped
source. Each successful destination begins with 304 pure QOM observations,
before device MMIO or continuation, including the two real DISPCC input
periods. Pending PLL, pending PHY and the source-required 2 ms late PHY wait
retain their deadlines across migration.

The actual production Image and DT identify the cold read at PLL +0x158
and subsequent PHY +0x28; that evidence does not imply LOCK or a known
clock carrier. Component execution, original-kernel execution and Android
userspace/UI/boot completion keep separate verdicts.


Exact DP revision `ed43749ccea68fb082db3470f75c061b04ca09c0` passed
[run 45487380226](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/45487380226)
and its separate PR lane. All 91+5 gates, 31 harness units, A77 852+2 and
17 PCI UFS cases passed. Four independent read-only artifact audits verified
actual ZIP/ELF bytes, all gate contracts, DP/DSI/VIDEOCC source regeneration,
and complete DP/DSI/DISPCC/VIDEOCC streams. The supplemental real Linux UFS
checkpoint observations verify 39 and 61 actual guest checks; the workflow
excludes the large disk and checkpoint files, so the supplemental audit does
not claim an independent full disk or checkpoint-wire rehash. The first DP
compiled width-test failure and first aggregate selector-auditor failure
remain recorded separately from the final pass.

The same binary continued the original kernel beyond DP to network setup and
original initramfs unpacking, then faulted in `qcom_llcc_probe` reading
`0x0923000c`. All original input hashes remained unchanged, zero LUNs were
attached, and acknowledged QMP cleanup was normal. Android userspace, UI and
boot completion remain unobserved. See [qualified artifact and bounded native
records](https://github.com/cyjin-yl/qemu-tb371fc/tree/f70826e788da7114d4c48fa4990a5c7276013715/tb371fc/evidence/dp-pll-ed43749-ci-20261124-6a5).

### LLCC SM8250 slice-control increment

The `llcc-source-generation` gate pins eight complete source files at two
immutable revisions and regenerates the C descriptor table and JSON manifest.
The `llcc-sm8250-reference` gate adds 32 groups: 20 ordinary groups, two
special profile/TCG groups, four completed migrations, two profile rejections
and four one-bit corrupt-stream rejections. All 96 previous contracts and
their relative order are preserved, making 93 component gates plus five Linux
gates. The [LLCC model contract](llcc-sm8250.md) defines the bounded behavior.

The source table contains 16 slices and is independently matched against all
640 bytes of the production table. Four bank bases are explicit in the pinned
upstream SM8250 DTS. They define reference geometry, not a physical bank-count
measurement. Two transparent containers expose only 139 leaves / 349 words /
1396 bytes. Hardware-version and memory-controller-count knowledge remain
false; no cache data, performance, error injection or external clock/power
provider is modeled.

Each successful migration must compare all 783 serialized bytes and begin with
313 pure QOM observations before MMIO or continuation. Five original streams
and four one-bit mutations are retained. Steady, armed, activation-pending and
deactivation-pending state are separate completed transfers; both profile
directions and each specific corrupted field must produce actual receiver
failure diagnostics. The finite 1000 ns transition delay is a reference policy
within the driver's 100 us polling budget, not measured silicon timing.

The exact LLCC source `c02f3d7` passed push run 45501927279 and PR run
45501932082 attempt 2, both at 93+5. The push artifact 14973051830 was
independently reviewed by the aggregate, LLCC, DP, DSI and DISPCC auditors.
Initial path-join and transient HTTP 429 failures remain in the evidence;
only the failed PR board job was rerun on unchanged source. Its successful
A77 execution was carried forward, not executed a second time.

That exact push binary completed one zero-LUN original-input diagnostic.
The previous LLCC rejected read was absent; the next and only rejected
access was a 32-bit SPSS mask store at `0x01881028`. No explicit LLCC
probe-completion message, Android userspace, UI or boot completion was
observed. The [qualified artifact and native evidence](https://github.com/cyjin-yl/qemu-tb371fc/tree/253e3b630bc7a4d2250dec6efcb36f764a605446/tb371fc/evidence/llcc-c02f3d7-ci-20261124-6a5)
records those separate outcomes.


## SPSS interrupt-mask control

The `spss-irq-mask-sm8250-reference` gate registers 21 check groups, three
completed migrations (unknown, driver-programmed `0xfcffffff`, and programmed
zero), two directional profile rejections, and six single-bit corrupted-stream
rejections. Four original streams and six mutated copies preserve the complete
25-byte `SPM1` / version-1 state. The corruptions cover identity, physical base,
window size, noncanonical programmed flag, nonzero unknown state, and a
programmed disabled state. The model is default-off and has only one mapped
4-byte word at `0x01881028`.

The first post-load observation uses 18 pure QOM getters before further device
MMIO or `cont`. A real pre-incoming device write and a RAM witness distinguish
restored state from an untouched destination; getters add zero MMIO operations
and zero execution commands. Explicitly programmed zero remains distinct from
unknown zero. All reads are rejected. No IRQ, clock, timer, READY, firmware or
PAS behavior is implied by the mask word.

The `spss-irq-mask-source-generation` gate verifies the complete size, SHA-256
and Git blob identity of two fixed public inputs and byte-compares the generated
C include and JSON manifest. Its bounded fetch retry applies only to HTTP 429,
HTTP 5xx and transport timeouts, at most three attempts with 1 s and 2 s delays.
Source identity failures are final; there is no alternate URL or substituted
cache. Prior source-generation gate contracts are unchanged; the shared
shared downloader integrations are described below.

These two registrations extended the public plan to 95 component plus 5 Linux
cases. Exact source `54ec744` passed its push and PR board/A77 jobs, all six
actual-artifact audits and a guarded original-input diagnostic. The
[immutable CI and native evidence](https://github.com/cyjin-yl/qemu-tb371fc/tree/310fa06c7031bdbda063b3fe4e4f8689e37dde98/tb371fc/evidence/spss-54ec744-ci-20261125-6a5)
records preserved inputs, absence of the prior SPSS invalid write, and the new
RPM statistics read abort at `0x0c3f0004`. It does not establish an explicit
SPSS probe-completion message or Android boot. The
[before-SPSS native observation](../evidence/spss-irq-mask-20261124-6a5/native-frontier-before-spss.json)
comes from the preceding qualified LLCC binary and is not evidence that this
SPSS model had executed at that earlier point. Android acceptance remains unpassed.

## Public source download retries

The GCC, CAMCC, DISPCC, VIDEOCC, DSI PLL, DP PLL, LLCC, RPM statistics offset and DDR statistics offset source-generation
gates use the shared downloader for each immutable public input, with at most
three requests. Only temporary HTTP 408/429/500/502/503/504 and selected transport
failures are retried. Retry delays share a 30-second allowance per input; a
server `Retry-After` exceeding the remaining allowance fails without an early
retry. Certificate failures and permanent HTTP errors fail immediately.

Each retry starts a complete new request within the verifier's input size bound.
The shared default is 512 KiB; the RPM and DDR offset gates each set 256 KiB.
Source SHA-256, Git blob and exact-size checks retain each verifier's existing
contract outside the retry loop; identity mismatches are never retried. The
existing 180-second source-generation process timeout and 60-second generator
timeout are unchanged. Socket timeouts do not establish a whole-response
wall-clock deadline.

Host validation runs `test_source_download.py` against a local HTTP server,
including an eighth-source LLCC rate-limit recovery and identity-rejection
cases. These admission tests use synthetic source pins and stub generation;
the normal source-generation gates still verify the actual pinned upstream
inputs and reproduce the committed tables. The host step also runs
`test_ci_device_tests.py`, so changes to the acceptance harness are exercised
before the QEMU build.

## RPM statistics offset reference

The `rpm-stats-offset-source-generation` gate verifies all four complete,
pinned public sources before parsing. Vendor consumer and resource geometry
are checked against the compatible-specific upstream SM8250 stats node and
its driver data. The relative word is calculated as
`0x0c3f0000 + 0x48 - 0x0c300000 = 0x000f0048`; both generated outputs must match
committed bytes. Shared bounded source-download retries preserve whole-file
size, SHA-256 and Git blob checks. Private original firmware is not a CI input.

The `rpm-stats-offset-sm8250-reference` compiled gate requires 20 unique groups,
two completed migrations, both directional profile rejections and six
single-bit corrupted-stream rejections. It retains two original and six
mutated streams, checking every byte of the 24-byte `RSO1` / version-1 payload.
The fields are profile, identity, physical base, window size and offset word.
All writes and invalid delivered reads fail; the enabled legal read is stable
across reset and migration. The disabled profile returns errors and exposes
an explicitly unknown placeholder through QOM.

All 17 first-target observations are pure QOM getters before device MMIO or
CPU continuation. The destination RAM witness is deliberately different before
incoming and must restore from the source. The device itself has immutable
configured state: neither the test nor its receipt claims to dirty nonexistent
mutable firmware data. Adjacent offset words and the stats payload remain
unmapped. No READY, IRQ, clock, timer, firmware execution or successful Android
outcome is inferred from this reference interface.

These additions extend the plan to 97 component plus five Linux gates. A
normalized fingerprint separately preserves every field and the relative order
of the preceding 100 gate contracts; the earlier 98-case preservation check
also remains enforced. The new combined source still needs its own compiled
CI receipts, actual-artifact audits and original-input diagnostic.

The later exact RPM source `66d9e20` passed both public board/A77 runs and all
seven actual-artifact audits, with its extra UFS observation. Its one guarded
original-input diagnostic retained the original inputs and advanced to the
DDR offset read at `0x0c3f001c`, where the kernel failed. Normal QMP cleanup
was verified; Android userspace, UI and boot completion were not observed.
The [immutable native append and earlier CI snapshot](https://github.com/cyjin-yl/qemu-tb371fc/tree/ec36e1d92d28da62882d3ad915e04c13738a7935/tb371fc/evidence/rpm-stats-offset-66d9e20-ci-20261125-6a5)
retain those separate outcomes. Merge `420819d` has the same tree as that
qualified RPM source and is the source parent for the following increment.

## DDR statistics offset reference

The `ddr-stats-offset-source-generation` gate verifies four complete public
inputs and reproduces two complete outputs. The vendor revision remains
`98719830b0de5584f5588bbe9f4c8304d97a64c6`; the independently pinned DDR
upstream reference is `75f2c0b3690702c90863c2e138cb5520670845ea`. The existing
RPM generation inputs and outputs remain unchanged. Matching the SM8250
resource to `rpmh_data.ddr_stats_offset` derives
`0x0c3f0000 + 0xb8 - 0x0c300000 = 0x000f00b8`. The source's 328-byte maximum
DDR ABI span is a consistency check, not an actual record count or modeled
payload. Whole-file identity failures remain final without retry or fallback.

The `ddr-stats-offset-sm8250-reference` compiled gate requires 20 groups,
two completed migrations, two profile rejections and six one-bit corruption
rejections. It retains two original streams and six mutated copies, checking
the complete 24-byte `DSO1` / version-1 state. There are five serialized fields:
profile, identity, physical base, configured window size and offset word.
Each successful destination must supply 17 first and 17 repeated pure QOM
observations, with no device MMIO or continuation before those snapshots.
The RAM witness is changed before incoming; immutable device state is not.

The DDR default/off profile leaves its four-byte address **unmapped**. QOM
identity and migration state still exist, while the active DDR leaf count is
zero. This preserves the unchanged RPM test's generic-hole checks at
`0x0c3f001c`. The enabled profile alone maps exactly four bytes there. The
gate and its contract require `reference_window_mapped_only_when_enabled=true`
and `default_off_mapped_bytes=0`, checking active mapping after migration and
reset as well as actual disabled-access rejection. Post-load never enables or
repairs a region. Invalid enabled transactions retain the strict device
callback checks, separately from unassigned dispatch and its size splitting.

These two registrations make 99 component plus five Linux gates. All 102
preceding normalized contracts and their order are preserved, and the harness
has 36 host unit methods. [The DDR contract](ddr-stats-offset-sm8250.md) and
[local source-only verification](../evidence/ddr-stats-offset-20261125-6a5/source-validation.json)
do not establish a compiled artifact or a new native result. This combined
source requires its own public CI and exact-artifact qualification before any
subsequent original-input diagnostic.
