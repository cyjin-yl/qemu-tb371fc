# GMU 200 MHz, CX/GX and CXO component reference

This adds a source-shaped composition test for the existing GPUCC and GDSC
devices. It does not change a model, board connection, default property,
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

The fixture intentionally uses RPMh off. The board's connected RPMh CX/GFX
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
and a clock carrier is inferred. Both processes retain GX OFF throughout.

## Test inventory and execution interface

New entry point:

    python3 tb371fc/tests/test_gpucc_gmu_startup.py \
      --qemu /path/to/the/actual/qemu-system-aarch64 \
      --out /path/to/new/gpucc-gmu-startup-result

Use the actual ELF on the existing component-QTest path. This is not a
model_only.py TCG launcher. Python -O is rejected because the imported
component helpers use assertions.

The new inventory is exactly four named checks and two fresh QTest processes:

| Check | Required observation |
| --- | --- |
| mainline_gdsc_init_and_cx_on_leave_gx_off | Wait-field RMW on both separate GDSC owners, explicit CX supply and software ON feedback, unchanged collapsed/clamped GX. |
| gmu_200mhz_uses_branch_demand_without_root_force | Observable bit-20 clear, CFG 0x602, CMD_UPDATE-only completion, branch-off root OFF, branch-on digital 200 MHz, PLL1 remaining in standby. |
| unknown_cxo_parent_keeps_mainline_halt_condition_unsatisfied | All 200 polls remain OFF while CX/GMU state stays valid and GX stays OFF. |
| authored_cxo_carrier_obeys_local_gate_and_withdrawal | Authored-carrier gating and withdrawal in a separate fresh process, without upgrading parent identity. |

Both children must exit 0 through the existing owned-process cleanup.
There are zero completed migrations, zero rejected migrations and no
migration-format change. Existing migration suites retain their own coverage;
this test does not repeat them or borrow their result.

result.json uses schema tb371fc-gpucc-gmu-startup-v1. It includes the four
ordered checks, finite register/Clock/poll observations, two actual process
exits, ELF/script identities before and after, fixed imported-helper hashes,
and identities of each child's command.json, qemu.stderr, qtest.log and
qmp.log after close. All eight retained files are rehashed before passed
can become true. Cleanup or final-source/retention failure keeps passed false.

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

A future normal CI integration should invoke this one new entry point and
retain its entire output directory. It must keep the original 30-check and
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
