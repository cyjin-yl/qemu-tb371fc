# DISPCC to MDSS: mainline control prerequisites

## Scope and immutable sources

This is a source-only implementation audit, not a runtime receipt. No source,
test, compiler, guest or device operation was executed for this document.

- QEMU baseline: `172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9`.
- Linux primary source: v6.12.114, `85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e`.
- Linux recipe inspected: `9c145a77284cfc26575cdfbe2a0c7a241e0aa83d`,
  `scripts/research/build/icc_kernel_bundle.json`, ingredient
  `920e1db2525283d98831803c4be2ee217c396aa6`.
- Full-DT consumer source: `fc6b455bed6688ad3e8ce66b75d486f51b3bf107`.

The 43-operation recipe does not patch `msm_mdss.c`, DISPCC, generic GDSC,
or the relevant alpha-PLL/RCG/branch helpers. Operation 6 changes only the SDCC2
frequency table in `gcc-sm8250.c`; its two display AXI branch definitions are
unchanged. Operations 6 and 15 do change unrelated parts of `msm_drv.c`;
the registration sequence cited below is unchanged. This does not claim that
all of those files are byte-identical after source assembly.

The original full DT, strict CPU-to-L3 acceptance and the existing initcall
blacklist remain untouched. The actual installed MSM module dependency and
signature closure is not established by this audit.

## Immediate conclusion

There is no demonstrated missing offset in the bounded DISPCC initialization
or three MDSS UBWC writes below. The existing explicit Lucid-status capability
is needed for this Linux version.

The concrete unresolved dependency is the transition from software GDSC power
control to a hardware request. Linux sets HW_CONTROL after confirming software
power-on. The current MDSS model then requires a known hardware request; none
exists in the default profile. Its existing RSC producer supplies that input
only after a real modeled manual wake sequence or an explicit declared
boot-handoff input. Neither default-off initialization nor the fixed mainline
DT proves that handoff.

A genuine parent-driver bind is not itself proof that this transition produced
an accessible MDSS block. In particular, Linux does not poll GDSCR after the
final HW_CONTROL write in `gdsc_enable()`.

## Entry-by-entry map

All offsets in this table are relative to the specified physical base.
Values are source-derived, not observations from the board.

| Linux entry / source lines | Required operation | Existing QEMU support | Boundary |
|---|---|---|---|
| `disp_cc_sm8250_probe()`, dispcc-sm8250.c 1255-1268 | runtime-PM resume of the DISPCC device before register mapping | RPMh MMCX provider and board clock topology are separate modeled suppliers | supplier availability must be observed; restoring an initcall alone is insufficient |
| dispcc-sm8250.c 1363-1369; clk-alpha-pll.h 210-211; clk-alpha-pll.c 1649-1694 | configure PLL0/1 at 0x0af00000 + 0x0000 / 0x1000 | all programmed MODE/L/CAL_L/USER/CONFIG/TEST/OPMODE/ALPHA offsets have strict register entries | mainline CONFIG_CTL_U1 is 0x329a699c, accepted only with the existing Lucid-status capability |
| clk-alpha-pll.c 1701-1727 | read each PLL STATUS at +0x30; calibrate through RUN/LOCK then standby if necessary | `lucid-status-reference` maps two read-only status words and derives PCAL_DONE from model state | enabling ordinary DISPCC alone does not add these words |
| dispcc-sm8250.c 1371-1375 | set bit 4 at +0x8000 and bit 0 at +0x605c | both entries exist with exact writable masks 0x10 and 0x1 | enabling the XO gate does not prove a numeric frequency for its unconnected external carrier |
| common.c 286-350 | register reset controller, initialize GDSC, register clocks, then publish provider | sparse DISPCC and independent MDSS-GDSC windows do not overlap | the GDSCR at +0x3000 is owned by qcom-mdss-gdsc, not by DISPCC |
| gdsc.c 410-445; dispcc-sm8250.c 1146-1155 | clear HW_CONTROL/SW_OVERRIDE; program wait fields 2/2/15; read power | GDSCR at 0x0af03000 accepts the source-used wait/retain/control fields and read-only power feedback carried in RMW | reset starts collapsed; parent input remains external |
| clk-rcg2.c 1241-1291, 1332-1358 | shared-RCG safe parking, force enable, UPDATE completion, clear force enable | existing RCG update timer and child-demand propagation | preserve ROOT_OFF and real parent-rate dependence; do not set a constant ready result |
| msm_mdss.c 430-482, 525-552 | optional reset, map resource, acquire two ICC paths/four clocks, install IRQ domain/chained handler, enable PM, populate children | parent resource and IRQ summary are represented | parent probe does not wait for a frame; it may return before later functional accesses |
| gdsc.c 266-321 | power on in software, retain FF, then set HW_CONTROL | software stage is represented; hardware stage requires known request | this is the unresolved handoff described below |
| msm_mdss.c 279-343 | ICC minimum votes, bulk clock enable, UBWC setup | MUB1 stores the three exact writes while both DISPCC clocks and MDSS power are known/on | digital configuration only, not a decoder, DMA or display completion |
| msm_mdss.c 78-169 | parent IRQ reads +0x10 and dispatches actual child bits; mask/unmask bookkeeping is software | MUB1 has child status bits 0/4/5/12 and parent SPI83 wiring | probe does not require a fabricated interrupt; real child work must produce any later IRQ |

## Exact relevant clocks and register values

### PLL / RCG / branch control

The SM8250 table configures PLL0 L=0x47/ALPHA=0xe000 and PLL1
L=0x1f/ALPHA=0x4000, with CAL_L=0x44, CONFIG=0x20485699,
CONFIG_U=0x2261, CONFIG_U1=0x329a699c and USER_U=0x805.
The Lucid source aliases the Trion configure routine; the status prepare
operation differs and uses STATUS.PCAL_DONE bit 27.

The native MDSS AHB clock is a shared RCG at +0x22bc followed by branch
+0x2080. The MDP clock uses shared RCG +0x20c8 and branch +0x200c.
The board DT's 460 MHz MDP assignment selects the source table's PLL0 / 3
entry; it is not an observed rate. Existing reference state computes clock
outputs from input periods, PLL state, RCG configuration and branch demand.

The required explicit QEMU capabilities are currently separate:
`qcom-sm8250-dispcc.enabled-reference=on`,
`qcom-sm8250-dispcc.lucid-status-reference=on`,
`qcom-mdss-gdsc.enabled-reference=on`, and
`qcom-sm8250-mdss-ubwc.enabled-reference=on`.
They are not enabled by the current native QCE/BWMON flags.

### GCC bus clocks: a distinct policy boundary

The two other MDSS clocks are:
- `gcc_disp_hf_axi_clk`: GCC +0xb034, enable bit 0.
- `gcc_disp_sf_axi_clk`: GCC +0xb038, enable bit 0.

Both fixed Linux branches use BRANCH_HALT_VOTED; enabling polls status.
Both MMIO definitions already exist in QEMU. The board wires the HF numeric
carrier to its configurable bootstrap fabric only with `dsi-host-reference`;
it does not wire the SF numeric carrier.

This does **not** prove an unavoidable halt timeout: the existing
`parentless-gate-reference` policy, enabled by the current USB reference,
can report an unconnected parentless digital gate open when requested.
`gcc_branch_off()` explicitly separates that status from numeric rate and
fabric traffic. Therefore neither a successful clock API return nor the
lack of a Clock carrier should be misreported as observed AXI activity.
This audit proposes no change to that existing policy.

### MDSS UBWC and IRQ

The fixed SM8250 match data and `msm_mdss_setup_ubwc_dec_40()` derive:
- physical 0x0ae00144: 0x103e;
- physical 0x0ae00150: 2;
- physical 0x0ae00154: 1.

MUB1 maps only those words and the child interrupt status at 0x0ae00010.
It rejects accesses when power is unknown/off or either DISPCC iface/core
clock is off. Parent IRQ is SPI83; this does not assert that an interrupt
has been delivered to a running Linux handler.

## GDSC hardware-request handoff: concrete missing input

The fixed Linux GDSC has HW_CTRL | RETAIN_FF_ENABLE and OFF/ON power states.
For a cold collapsed model, with a known active parent, its software sequence
can be described by the stored control fields:

1. init retains SW_COLLAPSE=1 and sets waits: 0x22f001;
2. power-on clears collapse: 0x22f000, then polls POWER_ON;
3. retain-FF makes the stored control 0x22f800;
4. HW_CONTROL changes it to 0x22f802.

These are conditional source-derived stored values. The actual RMW may carry
the read-only bit31, which the model accepts and does not store.

At step 4, `requested()` in qcom-mdss-gdsc.c 90-116 switches from
!SW_COLLAPSE to `hw_request_known && hw_request`. The default request
inputs are unknown. Consequently, even with parent-on=true, `state-known`
and `powered` no longer indicate an accessible block. A subsequent MUB1
access fails instead of fabricating a response.

The existing board connects both hardware-request GPIOs only when
`qcom-sm8250-mdss-rsc.enabled-reference` is enabled (board 1982-2023).
That model resets to RSC_UNKNOWN. It reaches a known request through its
modeled ordered manual wake, or through the separate explicit
`boot-handoff-awake` input. The latter is an authored handoff policy;
it is not proof of this board's boot state. Block reset loses the handoff.
The fixed mainline DT / board overlay chain contains no MDSS-RSC device
resource or driver binding that establishes that initial request.

Do not repair this by prioritizing SW_COLLAPSE over HW_CONTROL, permanently
asserting the request, ignoring unknown power, or making an unconditional
ready/status return. A future native mode needs an authenticated input
contract or an implemented source-supported producer for this edge.

## Existing coverage and the smallest useful next source slice

Read-only comparison of the existing tests found:
- `test_dispcc_lucid_status.py` already authors the exact STATUS prepare,
  mainline CONFIG_U1, cold/warm calibration and strict access tests.
- `test_mdss_rsc.py` explicitly distinguishes unknown/no-handoff,
  ordered manual wake and declared handoff, including reset loss.
- `test_mdss_ubwc.py` supplies disconnected QTest parent GPIOs and software
  power control. It is not a native Linux HW_CONTROL handoff witness.

The new source test, `tb371fc/tests/test_dispcc_mdss_mainline.py`,
covers the missing cross-device composition. It has two QTest children and
three checks; all existing component tests and production files remain intact.

1. Both children use the same explicit disconnected MMCX parent fixture,
   existing Lucid-status/MDSS/RSC capabilities and board Clock connections.
   Only `qcom-sm8250-mdss-rsc.boot-handoff-awake` differs.
2. Both configure both PLLs with the fixed mainline recipe, apply the
   DISPCC probe's +0x8000/+0x605c writes, initialize cold GDSC wait fields,
   and park both shared RCGs. They run the STATUS-based prepare sequence,
   then the GDSC software-on poll, retain-FF and HW_CONTROL steps.
3. Both enable AHB from the supported 19.2 MHz XO entry and MDP from the
   fixed DT's PLL0 / 3, 460 MHz entry. The actual numeric output periods
   must equal the MDSS connected iface/core periods. The ordinary XO gate's
   absent numeric carrier is explicitly observed as zero.
4. With no handoff, the test first proves software-on and retain succeeded,
   then proves HW_CONTROL makes power unknown. It requires the real GDSCR
   read rejection, all three UBWC write rejections, three UBWC read rejections
   and the IRQ-status read rejection, with exact retained diagnostic lines
   and unchanged UBWC storage.
5. With the separately authored handoff, the test requires known/on power
   after HW_CONTROL and real MMIO readback of all three UBWC words. No manual
   RSC register wake or hardware-request GPIO injection is performed.
6. Both require no spurious MDSS IRQ / GIC pending bit. This is an absence
   check, not evidence of interrupt delivery to a CPU.
7. The existing owned-child transport retains QMP/QTest, stderr and cleanup
   files. Each child must actually exit 0 and be reaped after an acknowledged
   QMP quit, without forced termination or unexpected drain data.

The fixture composes bounded register paths from fixed source. It deliberately
prepares both configured PLLs and selects a supported AHB rate; it does not
claim to execute CCF or reconstruct a particular native boot's dynamic call
order. It does not model ICC requests, GCC AXI carriers, frame completion,
firmware or installed MSM module delivery.

### Ordinary cloud gate interface

Use the existing QTest component interface with the actual QEMU ELF:

```text
python3 tb371fc/tests/test_dispcc_mdss_mainline.py \
  --qemu /path/to/qemu-system-aarch64 \
  --out /path/to/artifacts/dispcc-mdss-mainline
```

The existing `UbwcRig` starts that ELF directly with `-accel qtest`; this is
an isolated component gate with no guest CPU execution. The production
TCG/full-DT `model_only.py` guard is unchanged and is not invoked here: its
existing accelerator contract accepts TCG, not QTest. No host-device
passthrough is used.

The test refuses Python `-O`. It writes `result.json` with schema
`tb371fc-dispcc-mdss-mainline-sequence-v1`, and only sets `passed=true`
after these exact ordered check names and both child cleanup records:

- `no_handoff_hw_unknown`;
- `authored_handoff_ubwc`;
- `owned_children_reaped`.

The report binds `qemu_elf` and `qemu_elf_after` bytes/SHA to that same
`--qemu` ELF, the three executed Python source files before/after, and fixed
primary-source hashes. It does not declare a separate guarded launcher.
The primary-source hashes are source anchors, not a claim that Linux ran.
The workflow must retain both child directories, protocol/stdout/stderr and
the final report, and preserve its existing independent gates.

All eight qualification fields remain false: `physical_hardware_tested`,
`physical_handoff_observed`, `native_linux_probe_tested`,
`guest_cpu_executed`, `whole_board_qualified`,
`icc_sync_verified`, `rendering_tested` and
`gcc_axi_carrier_qualified`. This source checkpoint has not run the test.
No normal full-DT mode, initcall blacklist, production state or migration
format changes are included.

Before a native MDSS attempt, separately establish the installed MSM module
closure/signatures, actual DISPCC provider and supplier links, the declared
hardware-request input, and the relevant MMIO feedback from the same run.
Loading msm.ko registers DPU/DSI/HDMI/DP/Adreno drivers as well
(msm_drv.c 1126-1140), so all resulting errors remain material. Parent binding
does not qualify DPU rendering, firmware, scanout or global ICC sync.

## Source identities

All hashes below are full-file SHA256 for the immutable sources read.
Line references above are for those files. This table is not a build manifest.


| Immutable source | Bytes | SHA256 |
|---|---:|---|
| [drivers/clk/qcom/dispcc-sm8250.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/dispcc-sm8250.c) | 39428 | `3ca29a9e75955aa707d820f5e67a1b94c34b69f901f4b275d45bab07e8538c56` |
| [drivers/clk/qcom/gdsc.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gdsc.c) | 15565 | `8446bd9f49c4e2f1b49dd614b399e25fe0eec532bb92cc0b5fd039041542dee5` |
| [drivers/clk/qcom/common.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/common.c) | 9096 | `78f0adc150c4767377dc400714aa9b8e527ec8df58f4734a2f01a644ad2c6ccf` |
| [drivers/clk/qcom/clk-alpha-pll.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-alpha-pll.c) | 79949 | `d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c` |
| [drivers/clk/qcom/clk-alpha-pll.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-alpha-pll.h) | 7317 | `573fd082007cacc8008b6a8a11d41441a61d5fb66a98afff8e80d15dc9f285c0` |
| [drivers/clk/qcom/clk-rcg2.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-rcg2.c) | 42041 | `fe59dad0a2b5b15503e86e0ea4939258b1969a9da7643f6bf6230be331f9d596` |
| [drivers/clk/qcom/clk-branch.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/clk-branch.c) | 4932 | `a0840dff3927c93b5ece621cd799415d3827428fdb8c67e3ac682561d30efc72` |
| [drivers/clk/qcom/gcc-sm8250.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gcc-sm8250.c) | 96749 | `b3b3865de3a297f906d5562a720d8d304538cef3c8d3703dee026cfd6dba06c8` |
| [drivers/gpu/drm/msm/msm_mdss.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/msm_mdss.c) | 18963 | `7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9` |
| [arch/arm64/boot/dts/qcom/sm8250.dtsi](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/arch/arm64/boot/dts/qcom/sm8250.dtsi) | 177179 | `e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af` |
| [hw/misc/qcom-sm8250-dispcc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-sm8250-dispcc.c) | 45195 | `9c8939d5683b61f5a6d04bcfeceb826065c8aa7a40c37e20bbf22b84f9fa20f8` |
| [include/hw/misc/qcom-sm8250-dispcc.h](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/include/hw/misc/qcom-sm8250-dispcc.h) | 2532 | `b1fc7fa54a38afa5851860c44938be5e283505328160f74feb5fec836fc53261` |
| [hw/misc/qcom-sm8250-dispcc-data.inc](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-sm8250-dispcc-data.inc) | 17534 | `a910182ea5c2957e918b02764f910ca61ac58aa8c24b3b259606192e9bac8732` |
| [hw/misc/qcom-mdss-gdsc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-mdss-gdsc.c) | 21081 | `4bd839251e7a5368e07c32e81a03cb3f6a6d807d8e3035409a610426d38af671` |
| [include/hw/misc/qcom-mdss-gdsc.h](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/include/hw/misc/qcom-mdss-gdsc.h) | 2284 | `945d4a2b5ed79fc1f00fe0068f09a3344a6b1637057d77ed001a507e6bce7421` |
| [hw/misc/qcom-sm8250-mdss-rsc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-sm8250-mdss-rsc.c) | 23526 | `4142e605a3a4b96a34a7b1d092ca813c3b11b3c4e10c59cfe55be1603bb080fa` |
| [hw/misc/qcom-sm8250-mdss-ubwc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-sm8250-mdss-ubwc.c) | 16541 | `c3acd9b5fc42acb9f46caac07f7f0b644dbed639b42ca056e60980768c007736` |
| [hw/misc/qcom-sm8250-gcc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-sm8250-gcc.c) | 36304 | `2df91eb9c822475005b3520fdd48c29db3bfe692132764041d6ca1385c32d17b` |
| [hw/misc/qcom-sm8250-gcc-data.inc](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/misc/qcom-sm8250-gcc-data.inc) | 68294 | `2bb0b1acd5801aeb4e4bda93db92420e15640e8ec9e2da77127de1a5c2482946` |
| [hw/arm/lenovo-tb371fc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/hw/arm/lenovo-tb371fc.c) | 274032 | `791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495` |
| [tb371fc/tests/test_dispcc_lucid_status.py](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/tb371fc/tests/test_dispcc_lucid_status.py) | 20581 | `113cb1b6688a1f90abcb4f7cb369c54d72004e050e0b5e725b22e45e54d07a04` |
| [tb371fc/tests/test_mdss_rsc.py](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/tb371fc/tests/test_mdss_rsc.py) | 27354 | `d5c56a0cf3b70512df8fa645f9e4ef5fa3c2af3c04337ccc73e82730e2399aeb` |
| [tb371fc/tests/test_mdss_ubwc.py](https://github.com/cyjin-yl/qemu-tb371fc/blob/172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9/tb371fc/tests/test_mdss_ubwc.py) | 21009 | `f3fae924bc80cf5ac95097ea72a464d5f82fe222fa2e547b99bfaa076509cb8a` |
