# SM8250 mainline DSI PHY and command-host reference

`-M tb371fc,dsi-host-reference=on` enables two command hosts and the separately
qualified Linux 7nm v4.1 DPHY lifecycle. The default machine keeps these hosts
disabled and retains the original PLL programming and migration format.

## Source and wiring

The register layout, Linux programming sequence and board clock/interrupt
relationships are taken from Linux `v6.12.114`:

- [`dsi_phy_7nm.c`](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/phy/dsi_phy_7nm.c)
- [`dsi_phy_7nm.xml`](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/registers/display/dsi_phy_7nm.xml)
- [`sm8250.dtsi`](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi)

| Bank | Host | Common PHY | Lane resource | PLL | MDSS child IRQ |
| --- | --- | --- | --- | --- | --- |
| 0 | `0x0ae94000` | `0x0ae94400` | `0x0ae94600` | `0x0ae94900` | 4 |
| 1 | `0x0ae96000` | `0x0ae96400` | `0x0ae96600` | `0x0ae96900` | 5 |

Each host receives its bank's DISPCC byte, byte-interface, pixel and escape
clock, the common DISPCC AHB clock, and GCC's display HF AXI clock. The machine
option connects the existing configurable `bootstrap-fabric-hz` source to the
GCC HF AXI parent. Its default 100 MHz value is an explicit reference input;
it is not a measured SM8250 fabric rate. The real GCC branch gate still controls
delivery, and a zero parent rate remains stopped.

Both command DMA engines use apps-SMMU address spaces with reference SID
`0x820`, within the MDSS stream group. This is an explicit test/profile choice;
the exact physical SID of each DSI command master has not been measured. DMA
does not read guest RAM through a direct system-memory shortcut. Host reset
outputs and PHY-ready inputs connect separately for each bank. MDSS combines
child 4/5 with its other producers and drives its existing GIC parent SPI 83.

The host hardware-version word is the explicit supported 6G v2.4.0 reference
value. The PHY revision property is independently selectable as `0x10` or
`0x20`; neither property is evidence of a physical tablet silicon revision.

## PHY and PLL behavior

The optional `qcom-sm8250-dsi-pll.mainline-phy-reference` property adds 62 exact
four-byte leaves per bank. Unknown holes remain unmapped. The existing 154 PLL
words, their order, and the original VMState fields remain unchanged.

REFGEN requires known live MDSS supply, uninterrupted 19.2 MHz XO and a released
PHY reset. It qualifies after 64 virtual XO cycles. This delay is a stated
digital reference policy, not a measured analog settling time. Dropping a
supplier or asserting reset clears qualification and cancels the deadline.

The PHY-ready output requires the v4.1 DPHY lane map, LDO/strength values, all
14 programmed timing words, five programmed lanes and current-cycle CTRL0/2
writes. Revision `0x20` additionally requires CTRL4=4. Guest-computed timing
values are retained; the model does not substitute panel-specific values or
claim analog compliance. PHY readiness is distinct from a locked PLL and from
the host's active clocks.

The PLL accepts the 30 registers actually written by the mainline v4.1 rate
sequence rather than requiring all registers from the older vendor sequence.
Every required field must have been programmed while powered. DEC/FRAC,
rate-dependent settings and SSC retain their existing validation. Other fixed
PLL words permit only the model's zero reset value or the already supported,
source-defined vendor initialization value, allowing a known early U1 handoff
without treating arbitrary bytes as a working configuration.

PLL lock still requires its existing bias interval, source qualification and
finite lock interval. Digital reset/global clock gating follows lock. No
external PLL tap is guessed for bonded-slave selection: that route remains
unknown until its carrier relationship is qualified. This extension does not
provide a DSI panel, an RX/ACK endpoint, DPU-to-DSI video input, DSC decoding or
an analog DPHY waveform.

## State transfer

Enabling either new command host or the new PHY lifecycle registers an
unmigratable VMState guard and an outgoing blocker. The original default/PLL
profile retains its established state format. The shared snapshot entry point
now checks the existing VMState refusal before disk rollback or machine reset;
the later incoming check remains in place. This ordering change has static and
build review in this round; no new disk rollback reproduction is claimed.

## Focused validation

`tb371fc/tests/dsi_phy_reference_test_helpers.py` reproduces the public mainline
MMIO sequence using ordinary reads/writes and virtual time. It never assigns
PHY-ready, PLL lock, an output clock or an interrupt. The host tests combine
these suppliers with real SMMU translation and an authored TCG command sender.
Runtime results and the exact built source/binary identities belong in the
associated verification receipt; this document does not turn a fixture or
source inspection into an original-OS boot result.

The first qualified binary, B12, is recorded in the
[component qualification receipt](../evidence/dsi-host-mainline-9811-20261130/qualification.json).
It passed 27 QEMU checks, 19 core checks and one comparison against an unmodified
genuine B10 migration stream. The receipt binds the production commit and
binary separately from the test source hashes. It also preserves the failed
B11 GPIO-index integration run and the B12 fixture run that omitted the real
MDP core clock, together with the corrected run and all child cleanup records.

## Integrated control and reset profiles

The board uses one DSI host implementation and one `host-reset` input per PLL
bank. The host `phy-reset` output drives that input. Both
`bankN-host-reset-asserted` and `bankN-phy-reset` observe the same provider-owned
level. An asserted reset always withdraws current programming qualification,
captured lock state and deadlines. The legacy PLL profile retains raw register
words; the mainline PHY profile additionally clears its PLL/PHY digital banks.
Release can resume bias qualification, but cannot restore a canceled lock.

An enabled host requires the existing MDSS GDSC reference provider, including
its unique-bank incoming-state guard. The profile still requires the normal
DISPCC/MDSS clocks and power programming; enabling the machine option does not
supply a panel or assign output clock rates. The canonical sanitizer/legacy
reset coverage is described in [the integration contract](dsi-host-test-integration.md).

The paired original R7 observations are retained in the
[native evidence](../evidence/dsi-native-9811-20261130/README.md). Their B12
binary and inputs are pinned separately from later integration builds. They
record successful host probes and simpledrm registration, but no complete
native userspace verifier or DPU/DSI frame. The two read-only PLL observations
record the prepare request without an effective qualified rate configuration;
they do not prove that restore was never called earlier.
