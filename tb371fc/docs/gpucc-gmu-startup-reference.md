# GMU 200 MHz, CX/GX and CXO component reference

This adds a source-shaped composition test for the existing GPUCC, GDSC,
RPMh and GCC devices. It does not change a model, board connection, default property,
migration format, normal guest command or clock source. It does not execute
Linux CCF/genpd callbacks or GMU firmware.

The new test is authored source awaiting normal cloud component CI. The
existing 30-check vendor GPUCC test and 20-check Lucid STATUS test remain
byte-for-byte unchanged. Their results cannot be transferred to this new
composition, and this composition cannot qualify a native Linux GPU probe.

## Why a separate test is needed

The existing vendor helper gmu_configure() writes CFG bit 20 and normally
forces CMD_ROOT_EN. Its connected-GCC test demonstrates a 200 MHz numerical
path, but does not exercise the initial mainline RCG request with both bits
clear. The existing sparse-window ownership check leaves CX collapsed and
only verifies that GPUCC traffic does not overwrite the separate CX/GX owners.

The fixed mainline driver uses ordinary clk_rcg2_ops and has no hw_clk_ctrl
setting for the GMU source. It clears the configuration mask, writes source
selector 6 and HID divider 2, and requests only CMD_UPDATE. On an authored
300 MHz divided GCC parent, this selects 200 MHz. Branch demand must then
supply the existing modeled RCG request; the test must not force ROOT_EN to
make it work.

GX must not be invented as an ON prerequisite for that initial path.
a6xx_gmu_resume() runtime-gets the GMU/CX resources, runtime-gets GX for
reference counting, selects 200 MHz and enables its clock bulk before
starting firmware/HFI. The pinned GX power_on callback only enables an
optional regulator supply; it makes no GDSC MMIO write. Its comment expressly
leaves physical GX power-up to the GMU. The test therefore leaves the
reference GX GDSC collapsed, its clamp asserted and its GMU branch disabled.

Those source calls alone do not prove that a real runtime-PM request succeeded.
The native resume code does not check every preceding runtime-get/rate return.
This test executes neither that function nor the GX callback.

## Fixed source contract

All Linux links below are fixed to Linux 6.12.114, commit
85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e.

| Primary source | Relevant contract |
| --- | --- |
| [gpucc-sm8250.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gpucc-sm8250.c#L67-L101) | GMU selector 6, divide by 1.5 and the 200 MHz entry; ordinary clk_rcg2_ops without hw_clk_ctrl. The 500 MHz entry uses PLL1 instead. |
| [clk-rcg2.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-rcg2.c#L396-L465) | Clear HID/source/mode/HW-control mask and configure CFG. update_config at lines 111–134 RMWs only CMD_UPDATE, with up to 500 polls. |
| [gpucc-sm8250.c, branches and domains](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gpucc-sm8250.c#L142-L249) | CX_GMU at +0x1098; CXO at +0x109c, BRANCH_HALT, bit 0; CX GDSCR +0x106c/HW status +0x1540; GX GDSCR +0x100c and no-op power_on callback. |
| [gdsc.c, initialization](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gdsc.c#L410-L506) | Clear HW_CONTROL/SW_OVERRIDE, retain collapse and set default wait fields 2/8/2, yielding 0x00282001 from the explicit cold collapsed fixture. |
| [gdsc.c, enable](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gdsc.c#L146-L193) | Clear software collapse, delay before HW status polling; gdsc_enable at lines 266–321 adds the post-power-up delay. VOTABLE disable must not be read as an unconditional physical OFF assertion. |
| [gdsc.c, GX no-op](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gdsc.c#L627-L649) | Optional regulator_enable only; no write to the GX GDSC itself. |
| [clk-branch.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-branch.c#L43-L109) and [clk-branch.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-branch.h#L59-L67) | Non-inverted BRANCH_HALT enable succeeds when CLOCK_OFF bit 31 is clear or NOC FSM bits 30:28 equal 2; the bound is 200 polls with a 1 us delay. A failed condition is not a rejected MMIO transaction. |
| [a6xx_gmu.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gmu.c#L1041-L1092) | Initial resources/GX bookkeeping/200 MHz/clock-bulk sequence precedes firmware and HFI. CX device-link creation is at lines 1807–1817. |
| [sm8250.dtsi](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/arch/arm64/boot/dts/qcom/sm8250.dtsi#L2996-L3048) | GMU clock names ahb/gmu/cxo/axi/memnoc and CX/GX domain names. A five-clock bulk is broader than the two branches exercised here. |

The exact primary-source hashes are recorded in the test. It does not download
or execute those sources. The existing configure_mainline() helper supplies
the separately pinned Lucid configure sequence; the test does not select
PLL1 or claim the 500 MHz path has run.

The QEMU reference is fixed at
[2af1ff34b7898e4849bcfe3591f5fceff978926a](https://github.com/cyjin-yl/qemu-tb371fc/commit/2af1ff34b7898e4849bcfe3591f5fceff978926a):

| Existing source | Reused behavior |
| --- | --- |
| [qcom-sm8250-gpucc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/misc/qcom-sm8250-gpucc.c#L195-L237) | Local/remote branch demand, unforced RCG requests, source 6, HID divider and digital rate publication. CLOCK_OFF is derived from the modeled output rate. |
| [board wiring](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/arm/lenovo-tb371fc.c#L1610-L1630) | XO and both GCC parents are wired; the separate CXO branch parent stays unwired. |
| [CX GDSC](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/misc/qcom-gpu-cx-gdsc.c) | Existing three-valued supply/request state, explicit boot-collapsed reference and timed software transition. Unknown input must not become a fabricated ready state. |
| [GX GDSC](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/misc/qcom-gdsc.c) | Explicit reference OFF, collapsed control, POWER_DOWN_COMPLETE, clamp/reset feedback; no ON request is added. |
| [existing QTest transport](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/tb371fc/tests/test_gpucc_sm8250.py) and [owned-process wrapper](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/tb371fc/tests/test_gpucc_lucid_mainline.py) | Actual ELF, MMIO/Clock/QMP observations, retained command, stderr and QTest/QMP transcripts, bounded quit/wait/terminate/kill/reap and exact expected exits. |

## Authored inputs and precise boundary

The original two children intentionally use RPMh off. The board's connected RPMh CX/GFX
availability outputs are therefore not overridden. It opts into the existing
cold CX and reference-OFF GX models, then drives the existing unconnected CX
parent-known/parent-on GPIO inputs explicitly. This isolates the documented
GDSC state-machine contract. It does not prove ARC votes, RPMh delivery, a
measured rail, or the native parent-supply path.

The real GCC device and existing board Clock connections are exercised.
A six-write authored GPLL0 reference seed, already used by the vendor suite,
provides 600 MHz main / 300 MHz divide-parent inputs. The test does not claim
that gpu_cc_sm8250_probe() or a6xx_gmu_resume() performs that seed.

A stale CFG bit 20 is deliberately written before the source-shaped RMW so
that clearing it is observable rather than vacuously true at reset. The
subsequent request is exactly CFG 0x602 with bit 20 clear and CMD_UPDATE
without CMD_ROOT_EN. The test disables and re-enables CX_GMU to prove that
branch demand, rather than a forced root, supplies the digital 200 MHz output.

CXO has two separate cases:

- Without a parent carrier, setting +0x109c bit 0 leaves CLOCK_OFF asserted
  through all 200 source-shaped polls, even with CX ON and GMU at 200 MHz.
  The register access itself is supported. The report states that the halt
  condition did not match; it does not invent a native Linux error or callback.
- A second fresh child injects 12 MHz only through the already-existing
  QTest-only CXO-parent fixture. It verifies a disabled gate stays OFF, local
  enable publishes that authored digital rate, local disable gates it, and
  withdrawal of the carrier leaves OFF asserted despite an unchanged local
  request. The chosen rate is deliberately not 19.2 MHz and is not a claim
  about this board's physical source.

The model's reference delays and digital Clock periods are not measured
silicon timing or waveforms. No new relationship between CX/GX power outputs
and a clock carrier is inferred. Those two processes retain GX OFF throughout. The additional RPMh child
does not access GDSC MMIO or request either domain; it observes their existing
connected ARC availability inputs without replacing them.

## Test inventory and execution interface

New entry point:

    python3 tb371fc/tests/test_gpucc_gmu_startup.py \
      --qemu /path/to/the/actual/qemu-system-aarch64 \
      --out /path/to/new/gpucc-gmu-startup-result

Use the actual ELF on the existing component-QTest path. This is not a
model_only.py TCG launcher. Python -O is rejected because the imported
component helpers use assertions.

The extended inventory is exactly seven named checks and three fresh QTest
processes. The original four callbacks and their first two child sequences
are preserved; the third child supplies the following three added checks:

| Check | Required observation |
| --- | --- |
| mainline_gdsc_init_and_cx_on_leave_gx_off | Wait-field RMW on both separate GDSC owners, explicit CX supply and software ON feedback, unchanged collapsed/clamped GX. |
| gmu_200mhz_uses_branch_demand_without_root_force | Observable bit-20 clear, CFG 0x602, CMD_UPDATE-only completion, branch-off root OFF, branch-on digital 200 MHz, PLL1 remaining in standby. |
| unknown_cxo_parent_keeps_mainline_halt_condition_unsatisfied | All 200 polls remain OFF while CX/GMU state stays valid and GX stays OFF. |
| authored_cxo_carrier_obeys_local_gate_and_withdrawal | Authored-carrier gating and withdrawal in a separate fresh process, without upgrading parent identity. |
| rpmh_second_voter_preserves_gcc_and_gmu_carriers | Actual reference TCS votes from DRV2 and DRV0; releasing DRV2 leaves the second vote and the connected 600/300/200 MHz outputs intact. |
| rpmh_last_vote_withdrawal_stops_gcc_and_gmu_carriers | Final DRV0 release has no effect at 999 ns, then withdraws XO, GPLL0 main/div and GMU when the existing 1 us command deadline completes. Branch requests and programmed registers remain unchanged. |
| rpmh_reacquire_obeys_gcc_pll_deadline_with_cxo_unknown | Re-vote completes at the existing TCS deadline; XO returns before PLL lock, downstream outputs remain zero through 4,999 ns and recover at 5,000 ns. Unwired CXO stays OFF through the entire sequence and its final 200 polls. |

All three children must exit 0 through the existing owned-process cleanup.
There are zero completed migrations, zero rejected migrations and no
migration-format change. Existing migration suites retain their own coverage;
this test does not repeat them or borrow their result.

result.json retains schema tb371fc-gpucc-gmu-startup-v1. Its explicit expected
inventory is now seven ordered checks, three owned children and three exit-0
results. It includes finite register/Clock/poll observations, actual process
exits, ELF/script identities before and after, fixed imported-helper hashes,
and identities of each child's command.json, qemu.stderr, qtest.log and
qmp.log after close. All twelve retained files, including the original eight,
are rehashed before passed can become true. Cleanup or final-source/retention failure keeps passed false.

These nine scope fields stay literal false:

- guest_cpu_executed
- native_kernel_probe_observed
- physical_hardware_tested
- analog_clock_behavior_modeled
- gmu_firmware_executed
- gpu_execution_observed
- android_boot_passed
- clock_parent_closure_qualified
- rpmh_supply_closure_qualified

The successor normal CI integration must use the new seven-check/three-child
inventory and source identity, and retain the entire output directory. It must keep the original 30-check and
20-check steps, all other component and Linux gates, and their existing
result identities. This source change intentionally adds no workflow.

## What remains before a native startup claim

The explicit GPIO/carrier inputs are evidence of a bounded digital reference
contract only. A native path still needs an independently justified CXO
carrier/provider route and its availability/acknowledgement relationship,
the normal CX supply/handoff inputs, the other GMU bulk clocks and the
firmware/HFI path. Neither successful PLL STATUS preparation nor this
200 MHz branch test supplies those facts.

In particular, do not add GX-ON as an initial GMU prerequisite, turn unknown
CXO into a constant-ready clock, seed a normal guest from this fixture, or
treat the GMU 500 MHz PLL1 path as exercised by the 200 MHz source selection.

## Upstream vote withdrawal: source contract and added child

The source parent of this test-only extension is
[57ec9c5b00cac4a8c6d950b3176d79ac19ccf927](https://github.com/cyjin-yl/qemu-tb371fc/commit/57ec9c5b00cac4a8c6d950b3176d79ac19ccf927).
It adds no production clock source, power request, ACK policy or migration
field. The original two children remain on their original RPMh-off machine
and keep their original functions and MMIO/Clock assertions. The third child
uses the existing MainlineRig(rpmh=True) switch, which changes only
rpmh-profile=off to rpmh-profile=reference. Both rpmh-boot-configured and
gcc-boot-configured stay off.

### What the fixed source establishes

The initial GMU 200 MHz path has an explicit CCF parent chain:

GPUCC CX_GMU branch → GMU RCG selector 6 → GCC GPU GPLL0 divided branch →
GPLL0 / 2 → GPLL0 → bi_tcxo → RPMh xo.lvl / board XO.

The separate CXO branch at 0x03d9109c has no CCF parent in the fixed driver.
Those are different facts: the whole GMU clock bulk can prepare an XO vote
through the first chain, while preparing CXO by itself cannot invent a
missing CCF parent. Controller DT input names do not automatically attach a
parent to every branch. An available bi_tcxo carrier also does not prove the
unmodeled internal route into the separate CXO branch.

| Fixed primary | Exact relationship |
| --- | --- |
| [gcc-sm8250.c, GPLL0](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gcc-sm8250.c#L35-L72) | GPLL0 has the explicit bi_tcxo parent. The documented even post-divider field 1 divides by two. |
| [gcc-sm8250.c, GPU outputs](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gcc-sm8250.c#L1387-L1419) | Main/div branch requests are bits 15/16 at +0x52000; the divided branch has GPLL0_OUT_EVEN as its explicit parent. |
| [clk-rpmh.c, prepare and rate](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-rpmh.c#L190-L248) | Prepare/unprepare aggregate real software votes; recalc_rate reports the fixed parent/divider rate, not a physical waveform measurement. |
| [clk-rpmh.c, SM8250](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-rpmh.c#L539-L558) | RPMH_CXO_CLK and its active-only peer use bi_tcxo_div2. The resource definitions at lines 344–346 identify xo.lvl and on-value 3. |
| [clk.c, parent preparation](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/clk.c#L1112-L1158) | A zero-count prepare first prepares the registered parent and propagates errors. The parent lookup at lines 541–550 returns NULL for num_parents=0. |
| [board XO wiring](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/arm/lenovo-tb371fc.c#L1305-L1335) | Explicit RPMh profile connects board XO to RPMh and bi_tcxo to s->xo. GCC and GPUCC consume that same connected source; the distinct CXO-parent input remains unwired. |
| [RPMh aggregate/output](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/misc/qcom-sm8250-rpmh.c#L148-L203) | The existing model takes the maximum vote across modeled voters; enabled xo.lvl publishes the board Clock divided by two. Zero aggregate withdraws that Clock. |
| [RPMh reset](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/misc/qcom-sm8250-rpmh.c#L908-L951) | Reset clears all votes, TCS execution and pending IRQs. Only an explicit boot-configured profile restores AP DRV2's vote of 3. This new child starts with that profile off and checks zero aggregate before voting. |
| [GCC input reaction](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/hw/misc/qcom-sm8250-gcc.c#L295-L343) | XO loss clears PLL lock and its pending deadline. On return, a still-requested valid PLL follows the existing 5,000 ns reference lock delay. Clock publication at lines 396–401 and ClockUpdate at lines 595–598 propagate actual downstream changes. |
| [existing TCS fixture](https://github.com/cyjin-yl/qemu-tb371fc/blob/2af1ff34b7898e4849bcfe3591f5fceff978926a/tb371fc/tests/test_rpmh_sm8250.py#L55-L91) | The new child reuses this TCS0/slot0 register protocol with the existing raw-MMIO transport. It does not mutate resource votes through QOM. |

The new primary hashes in the script cover gcc-sm8250.c, clk-rpmh.c and
clk.c in addition to the original nine sources. They are fixed source
identities, not downloaded or executed by the test.

### Reference TCS and reset boundary

The third child's command-db is explicitly synthetic. Its xo.lvl address
0x3e000 is the existing reference entry, not a measured resource address.
The test checks res.xo.lvl.present/address and the explicit profile before
using it. It issues only TCS0 slot0 writes on APPS DRV2 and DRV0:

1. Clear the previous control/enable and W1C its completion latch. Confirm
   this housekeeping did not change the aggregate vote.
2. Program message 0x10108, reference address and requested value. Program
   wait=0 and one enabled command, then perform the existing 0x10000 →
   0x1010000 control trigger.
3. Read ISSUED=0x100. Only after the existing 1,000 ns command delay may
   status become 0x10100 and the TCS completion latch be set.

The test asserts the command-latency-ns property is 1,000. It does not
reinterpret the completion latch as GIC or guest interrupt delivery. It
does not exercise sleep/wake TCS or the GMU's GPU voter, and it does not
identify the second authored voter as a physical firmware owner.

DRV2 first requests 3; DRV0 then requests the valid reference value 1.
The aggregate stays 3 until DRV2 submits a real zero command, when the
remaining DRV0 vote keeps it at 1. Cancelling or acknowledging a TCS is
not treated as vote release. The final DRV0 zero command reduces the
aggregate to zero at completion. Reacquisition by DRV2 restores XO at
the TCS deadline, but the GPLL0 outputs must still wait for their separate
5,000 ns reference lock deadline.

The reference GPLL0 600 MHz seed and its 300 MHz post-divider are the same
six authored writes used by the original children. They are not attributed
to a6xx_gmu_resume(). The new child uses CFG 0x602/CMD_UPDATE without
CMD_ROOT_EN, leaves its local CX_GMU request asserted, and checks both the
GCC producer Clocks and the connected GPUCC inputs. It does not replace
the board connection with a directly injected carrier.

### Deliberate limits

CX/GFX ARC votes stay zero; their connected parent-known/on inputs are only
observed, never overwritten. No GDSC MMIO is attempted in the new child
without an enabled GDSC reference capability. Clock propagation in these
existing separate models is not proof of a powered physical GPU domain.

The CXO-parent Clock stays zero and the local CXO request stays set through
all stages. Its CLOCK_OFF bit must remain asserted even while the independent
GMU path recovers. The final 200-poll halt condition must still fail. No
19.2 MHz, 12 MHz or constant-ready source is connected to that branch.

This extension closes a source-defined upstream Clock propagation coverage
gap. It cannot identify the physical CXO branch carrier or its request/ACK
dependencies, prove a Linux CCF callback executed, or qualify native GMU,
firmware, GPU, Android or hardware behavior. The original nine false scope
fields remain false. There are still zero migrations and no production or
VMState changes.
