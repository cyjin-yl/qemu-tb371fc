# SM8250 USB and PM8150 digital reference

This optional board profile supplies the register, clock, IRQ and DMA contracts
which the original kernel uses to build the USB dependency chain. The guest's
existing drivers create the RTC, IIO devices, SMB5 power supplies, PD policy
engine and extcon provider. QEMU does not register these Linux objects or edit
the production device tree.

Enable it with:

~~~sh
-machine tb371fc,spmi-profile=reference,usb-reference=on
~~~

The profile instantiates both enabled USB instances and enables the separately
documented GCC parentless gate reference. It requires the reference SPMI map.
The default board profile remains unchanged. Machine, SPMI, PMIC and controller
configuration identities are checked during migration.

## Emulated USB keyboard, mouse and hub

The minimal board build includes usb-kbd, usb-mouse, usb-hub and
usb-storage. It still
starts with no USB devices attached. Run from the repository root with
an empty build directory and the usual board build dependencies:

~~~sh
export BUILD_DIR="$PWD/build-tb371fc"
JOBS=2 sh tb371fc/scripts/build.sh
python3 -B tb371fc/tests/test_usb_hid.py --qemu "$BUILD_DIR/qemu-system-aarch64"
~~~

The test powers the primary controller and USB2 PHY, then hotplugs one
emulated peripheral at a time on usb-bus.0 connector 1 (USB2 root port 2).
It checks the hub interface and enumerates each HID twice on the same
running controller. F8 and left-button press and release must each yield
the expected interrupt IN data, a matching transfer event and an IRQ that
clears on acknowledgement. Each unplug must report a port status change.
The guarded launcher validates a diskless TCG command with model_only.py.
The CPU runs a WFI loop. QTest observes MMIO and IRQs while the QMP policy
permits only the three emulated USB models on the fixed connector for hotplug.
No host USB forwarding, firmware or guest OS is needed.
It does not exercise a downstream hub path or Windows driver binding.

Three things were needed before macOS 27's own xHCI driver took the host
and the devices behind the emulated hub (Linux accepts all three cases):

- The host has more than one interrupter. The board's Android device tree
  gives interrupter 2 to the audio DSP (qcom,usb-audio-intr-num). Only the
  line of interrupter 0 is wired, because nothing is known about the others.
- Configure Endpoint stores the hub flag, the number of ports and the TT
  think time in the output slot context (xHCI 6.2.2.2). macOS reads the
  flag back and refuses to address a device whose parent isn't a hub.
- The hub no longer sets C_PORT_ENABLE when a port reset ends or a device
  leaves. USB 2.0 11.24.2.7.2.2 reserves that bit for a port error; macOS
  reset and enumerated the device again each time.

The USB input test checks the last two.

## PR86 donor integration on the public R7 baseline

The USB/PMIC controller implementations, PHY table and existing tests are
imported from PR76 full12, compiled source tree
b7e1535c874e840fd409a76cede9aeee9d017a89. Their donor binary is
8cc79de0a5fc2e2271098a0a240f9d7e1ba4bbe690dd50158abd8430e34f6410;
its old component receipts do not qualify this combined binary.

This integration retains main's PSCI WakeRequest, WRAP1 UART, ten-controller
I2C profile and GCC v4 migration boundary. It imports the existing parentless
gate category and bounded clock-feedback settling, plus primary USB RETAIN_FF.
It does not import PR76's UFS/ICE, PCIe, SDHCI, NPU, SPI or EUD execution.
The USB profile uses the explicit absent-EUD read-only view. No test host,
test pins, ADC samples or simulated partner are enabled by default.

A parentless branch can acknowledge a digital gate request with an unknown
zero numeric rate. A named PHY parent or a connected stopped source remains
unavailable. This is an explicit reference policy, not a measured TB371FC clock.

The preceding subsection records the PR86 donor scope. The integrated userspace
branch also retains its separately selected UFS/ICE, PCIe, SDCC2, NPU and EUD
profiles. Their configuration identities and runtime qualification are independent.
The EUD ownership rules below select a single owner of the mode word.

## Source binding

The main register and sequencing contract is the public Lenovo kernel mirror
at commit **9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1**. This mirror is a fixed
reference; it is not asserted to be byte-identical to a production kernel.

- [SMB5 probe and power supplies](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/power/supply/qcom/qpnp-smb5.c)
- [SMB5 register definitions](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/power/supply/qcom/smb5-reg.h)
- [SMB5 runtime register operations](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/power/supply/qcom/smb5-lib.c)
- [PMIC revid](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/platform/msm/qpnp-revid.c)
- [SPMI arbiter and peripheral IRQ protocol](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/spmi/spmi-pmic-arb.c)
- [PM8941-compatible RTC](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/rtc/rtc-pm8xxx.c)
- [ADC5 request and data validity](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/iio/adc/qcom-spmi-adc5.c)
- [PD PHY packet ownership and IRQs](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/pd/qpnp-pdphy.c)
- [PD policy and extcon registration](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/pd/policy_engine.c)
- [SNPS HS PHY](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/phy/phy-msm-snps-hs.c)
- [QMP SS PHY](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/phy/phy-msm-ssusb-qmp.c)
- [Public Kona USB recipes](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona-usb.dtsi)
- [Kona QMP register names](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/dt-bindings/phy/qcom,kona-qmp-usb3.h)
- [DWC3 core definitions](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/dwc3/core.h)
- [Qualcomm DWC3 and QSCRATCH](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/dwc3/dwc3-msm.c)

The seven SMB5 child peripherals expose read-only type **2**, the declared
Qualcomm charger module class. The value comes from
[Qualcomm PmicLib's module enumeration](https://github.com/Rivko/android-firmware-qti-sdm670/blob/20bb8ae36c93fc16bbadda0e0a83f930c0c8a271/boot_images/QcomPkg/Library/PmicLib/pmic_devices/common/src/hw_module_type.h)
and its
[charger dispatch](https://github.com/Rivko/android-firmware-qti-sdm670/blob/20bb8ae36c93fc16bbadda0e0a83f930c0c8a271/boot_images/QcomPkg/Library/PmicLib/framework/src/pm_resource_manager.c).
This supplies the scan performed by smb5_parse_sdam for every charger child,
even when no SDAM child exists. It is not a captured PM8150B revision or subtype.

## The kernel dependency chain

SMB5 first obtains revid and IIO providers, parses its children, and requires a
registered alarm-capable RTC. The pinned probe silently defers if
alarmtimer_get_rtcdev returns no device. Its later power-supply registration
includes the name "usb". The pinned PD policy engine looks up this supply before
registering its extcon provider. Both PHY and DWC3 drivers then resolve their
existing phandles to these guest providers.

The board does not change the SS PHY extcon phandle. A valid phandle alone does
not imply its provider has registered. Conversely, the source chain above does
not uniquely identify the cause of every production -EPROBE_DEFER; transitive
errors and other providers remain possible. Native evidence must report which
driver stage was actually observed.

## SPMI and PMIC

The existing APIDs 0–5 retain their previous meanings. New APIDs are present
only in the USB reference profile.

| APID | PPID | Endpoint | IRQ mask |
|---:|---:|---|---:|
| 6 | 0x060 | PM8150 RTC counter | none |
| 7 | 0x061 | RTC alarm | 0x02 |
| 8 | 0x210 | SMB5 charger | 0xdf |
| 9 | 0x211 | DCDC | 0xf7 |
| 10 | 0x212 | BATIF | 0xfd |
| 11 | 0x213 | USB input | 0xff |
| 12 | 0x214 | DC input | 0xfe |
| 13 | 0x215 | Type-C | 0xff |
| 14 | 0x216 | Charger miscellaneous | 0xdf |
| 15 | 0x217 | PD PHY | 0xff |
| 16 | 0x231 | PM8150B ADC5 | 0x01 |
| 17 | 0x237 | ADC USB calibration control | none |
| 18 | 0x031 | PM8150 ADC5 | 0x01 |
| 19 | 0x431 | PM8150L ADC5 | 0x01 |
| 20 | 0x275 | MISC PBS pulse-skip status | 0x10 |

All seven IRQs requested by qpnp-pdphy at SID2,
peripheral 0x17, now have actual edge/level configuration, enable aliases,
peripheral latches, independent arbiter latches and W1C acknowledgement.
MISC PBS models only its documented IRQ status; no PBS firmware is executed.

SPMI transactions keep finite virtual-time completion and command-time data.
Unsupported registers, malformed spans and read-only writes fail. A multi-byte
write is checked before any byte is changed. The revid endpoints add the bounded
revision/options reads required by the driver while retaining the pre-existing
reference identities. PM8150B v0.0 is a reference identity, not a tablet reading.

### RTC

The counter uses QEMU virtual time, not host wall time. Its default epoch is
zero; rtc-epoch may select another explicit initial 32-bit value. A QEMU device
reset returns it to that configured epoch. This is a declared emulator policy,
not a battery-backed calibration claim.

The model implements enable at 0x6046, staged counter writes at 0x6040–43,
counter reads at 0x6048–4b, alarm at 0x6140–43, alarm enable at 0x6146 and
source clear at 0x6148. Programming commits on the documented final low-byte
write while disabled. Alarm comparison handles 32-bit rollover. IRQ bit 1
remains asserted until the alarm source is cleared; peripheral and arbiter
latches still require their own acknowledgement.

### ADC5

A conversion captures its channel when requested, finishes after adc-delay-ns
(default 100,000 virtual ns), publishes EOC and raises the real peripheral IRQ.
Disabling the ADC cancels the request. Each SID has independent state.

adc-samples accepts comma-separated hexadecimal SID:channel:code entries for
SID 0, 2 or 4. Missing entries produce **0x8000**, the pinned driver's invalid
data marker. No temperature, voltage or current is invented to obtain a
successful conversion. A frozen observation may be supplied explicitly, but it
does not represent a continuous sensor or an atomic snapshot of the board.

For example, a synthetic test input is:

~~~sh
-global qcom-pm8150-usb.adc-samples=2:1e:1101,2:7:1102
~~~

The committed acceptance suite labels all of its samples synthetic. Private
tablet logs and device-tree bytes are not required by that suite.

### SMB5 and PD

Configuration registers are retained within source-defined sparse ranges.
USB input, Type-C and battery-presence status derives from explicit digital
pins. Charge states represent disabled, paused or inhibited operation; there
is no electrochemistry, measured charge current or fabricated charge completion.

With `-global qcom-pm8150-usb.test-pins=on`, QTest can explicitly deliver
`set_irq_in /machine/spmi/usb charge-terminated 0 1` (0 to revoke). Only a
present battery with VBUS and enabled, unpaused charging on an unsuspended
USB input accepts this event. STATUS1 then reads 5 until revoked, reset or
any prerequisite goes away. Restoring power requires a fresh event. This
test stimulus is independent of gauge samples and does not imply a full cell.
Each change of STATUS1 pulses CHGR interrupt bit 1 (`chg-state-change`),
including revocation and loss of a prerequisite. Repeating an event without
a state change does not pulse the interrupt again.

APSD produces a result only when an explicit bc12-result fixture is enabled
with test-pins. AICL without an analog input reports its defined failure event.
The charge current and float voltage registers of the charger start at 0. The
`charge-current` and `float-voltage` properties give them the raw values that a
boot loader leaves; the tablet's own reads 0x50 (4.40 V) for the voltage.
The watchdog uses virtual-time snarl/bark/bite deadlines and its enable controls.

PD transmit snapshots bytes and control fields. There is no default partner:
a message times out with TX-failed unless an explicit GoodCRC event arrives.
Signal transmission, cancellation, PHY disable, RX ownership, filters,
discard events and software acknowledgement have distinct paths. Receiving a
packet while TX is pending cancels TX with a discard event. Pending command
mode, size, PHY enable and timers are checked during migration.

With test-pins enabled, PMIC pins 0–7 are VBUS, CC attachment, peer source,
orientation, battery presence, DC presence, GoodCRC event and hard-reset event.
The separate pulse-skip input supplies the documented MISC PBS status.
rx-packet is an explicit QOM input of the form frame:hexbytes. It requires the
test profile and cannot overwrite a software-owned receive buffer.

### External VBUS detection in the Type-C status byte

The read-only Type-C `TYPEC_MISC_STATUS` byte at peripheral offset `0x0b`
exposes `TYPEC_VBUS_DETECT` in bit 5. The additional primary source is
[Linux v6.12.114 `qcom_pmic_typec_port.c`](https://github.com/gregkh/linux/blob/v6.12.114/drivers/usb/typec/tcpm/qcom/qcom_pmic_typec_port.c):
21,471 bytes, SHA-256
`c87da132ed87188e21faa2dfed8b489d918bb2eb0abff7a37abb507415af1184`.
Its `qcom_pmic_typec_port_vbus_detect()` reads this bit; `get_vbus()` also
accounts for the driver's separate software-owned `vbus_enabled` state.
The older fixed Lenovo `smb5-reg.h` names the surrounding status bits but
does not name bit 5. This addition follows the mainline driver contract,
without claiming a measured PM8150B voltage threshold or silicon reset value.

Bit 5 follows the already explicit PMIC pin 0. CC attachment, peer role,
orientation, and the CC disable register cannot create or remove that external
input. Deasserting pin 0 clears the bit. The existing VBUS-change IRQ and
`usb-state[0]` output remain driven by the same input. A reset retains the
external pins and derives the status again. Without `test-pins=on`, the
test input interface remains absent and no external VBUS is invented.

The existing V1 migration layout, fields, and identity checks are unchanged.
It already carries both pins and cached registers. On incoming load, only this
derived bit is refreshed from the migrated pin, so an older V1 stream that
omitted bit 5 regains the same observable input. This refresh creates no new
IRQ edge and changes no other saved status. The compatibility test derives
such a stream by clearing exactly that cached bit in a stream from the new
binary; it is explicitly not a recording generated by an old executable.

The normal USB/PMIC suite retains its original 46 checks and adds one ordinary
VBUS/CC/read-only/IRQ check and one derived-V1 migration check, for 48.
Existing status and reset assertions include the input's newly exposed bit;
reset after VBUS deassertion is also checked. The ordinary workflow already
runs this suite and relies on its exact expected count and exit status.
These are authored component regressions until executed with the new binary.
They do not establish native Linux USB probe, PD policy, source-regulator
behavior, `TYPEC_SM_STATUS` vSafe0V/vSafe5V, or physical USB qualification.

## Two USB instances

| Resource | Primary | Secondary |
|---|---:|---:|
| Controller / QSCRATCH aperture | 0x0a600000 | 0x0a800000 |
| HS PHY | 0x088e3000 | 0x088e4000 |
| SS PHY | 0x088e8000 | 0x088eb000 |
| APPS SMMU stream | 0x0000 | 0x0020 |
| Core SPI | 133 | 138 |
| Power-event SPI | 130 | 135 |
| GCC power domain | 5 | 6 |

Each instance uses the same parameterized device model, separate state and
separate existing SMMUv2 DMA stream. The primary SS mapping ends before the
existing DP PHY/PLL windows, preserving that provider's ownership. PDC wake
inputs, GPIO resets, GCC core/auxiliary clocks and the PHY PIPE output are
connected to their existing board providers.

The two PHY reference inputs come from `gcc_usb3_sec_clkref_en`, whose source
is the board XO. The pinned `kona-usb.dtsi` assigns this shared gate to the
primary wrapper as `xo` and to the secondary PHY as `ref_clk`; both PHYs also
name the RPMh CXO source. Closing the shared gate removes readiness and PIPE
from both instances. Tests cover this independently of the auxiliary gate.

HS initialization observes reset, SLEEPM and POR controls. SS readiness is a
finite digital transition qualified by power/reset/start controls, 19.2 MHz
reference clock, a running auxiliary clock and the complete public PLL recipe.
Primary and secondary tables contain 144 and 98 source-defined writes. Lane
tuning bytes are retained; they do not claim analog lock quality. Removing a
required clock or reset qualification cancels readiness and stops the PIPE
output. A ready reference supplies the declared 125 MHz PIPE carrier.

DWC3 exposes an explicit virtual capability profile: revision 3.00a, USB3 Gen1,
32 physical endpoints, four event buffers, no hibernation and no autonomous OTG
state machine. These capability values are emulator declarations, not register
measurements from a TB371FC.

The host engine is QEMU's existing system-bus xHCI implementation. Its DMA is
also qualified by controller power, core clock and role before entering SMMUv2,
using a permission-only IOMMU gate which preserves xHCI RAM-only transaction
attributes. New asynchronous transactions are denied after the gate closes;
external SMMU faults are reported through the existing xHCI error path. Device mode
adds finite core/generic/endpoint commands, captured parameters, endpoint
resource IDs, stall state, four bounded event rings, interrupt masking and
acknowledgement. Event and TRB buffers are accessed through the real SMMUv2
address space. Unowned TRBs, invalid resource IDs, inaccessible memory and
address wrap cannot complete successfully.

A default controller has no external host. With test-host enabled,
host-packet accepts explicit OUT payloads or IN lengths. It accesses actual
guest buffers, updates residual length and HWO ownership, follows bounded LINK
TRBs, and emits the configured endpoint events. Control/normal TRBs, partial
transfers, short OUT packets and chained buffers are represented. Isochronous
scheduling, streams, USB signal training and an automatic external partner are
outside this bounded device-side implementation. The reused xHCI engine retains
its own supported host functionality.

QSCRATCH retains the driver configuration fields, records suspend transition
events and implements their masks/W1C clear. GSI address/configuration fields
can be programmed, but no GSI packet engine or autonomous traffic is claimed.

## A computer at the other end of the cable

`-device qcom-sm8250-usb-computer,chardev=ID,netdev=ID` plugs a model of a USB
host into the tablet's port (`usb-reference=on`). It resets the bus, reads the
descriptors, chooses the configuration and then uses two functions, if the
guest offers them, the way Linux's `cdc_acm` and `cdc_ether` do: a CDC-ACM
serial port goes to the character device and a CDC-ECM network card to the
network backend. It only sends tokens. Each byte needs a transfer that the
guest's driver started, so a driver that does nothing gets nothing.

With the computer plugged in, the high-speed PHY and the port's power and clock
are on from the start, as the tablet's boot loader leaves them: XNU's console
runs on the tablet without setting them up. The PHY's state ends when the guest
resets or programs it, the power's when the guest turns the GDSC on. With
`-global qcom-pm8150-usb.test-pins=on` the charger sees VBUS and the cable too.

Not modeled: SuperSpeed, other functions (NCM, RNDIS, mass storage), interrupt
endpoints, bus timing, signal errors, suspend and migration. The device uses
no USB hardware of the host. `model_only.py` does not accept it, because a
network backend reaches outside; board acceptance runs stay without it.

## Verification

Run the actual compiled-device suite with:

~~~sh
python3 tb371fc/tests/test_usb_reference.py \
  --qemu build/qemu-system-aarch64 --out /tmp/tb371fc-usb
python3 tb371fc/tests/test_usb_computer.py \
  --qemu build/qemu-system-aarch64 --out /tmp/tb371fc-usb-computer
python3 tb371fc/tests/test_spmi_pmic_arb.py \
  --qemu build/qemu-system-aarch64 --out /tmp/tb371fc-spmi-regression
~~~

The normal board workflow invokes the USB suite directly. It opens real QTest
and QMP sockets, drives actual MMIO/IRQ inputs, checks RAM DMA and transfers
actual migration streams. Corrupted pending PD states, inconsistent PHY recipe
state, changed ADC fixtures and profile mismatches must be rejected. The
ordinary legacy SPMI suite remains a separate regression check.

Runtime receipts record the exact tested executable and script hashes. The
incremental development link additionally records every replaced or added
object and checks all link-input file identities before and after linking.
Its build is an explicitly documented integration of the frozen baseline,
GPU/LLCC overlays, merged CoreSight fixes and the new GCC dependency. A normal
CI build compiles the published source tree independently.

These device tests execute no guest CPU instructions. Native kernel provider
registration, successful USB enumeration and Android userspace require their
own observed evidence; they are never inferred merely from a passing QTest.

### Observed local validation

The frozen candidate with SHA-256
`8e93afba6bf638cfa2c0e9ed8eba64fdc9537b378486ee852ac4e89ebe1ce132`
passed all 40 USB/PMIC checks (31 ordinary and nine migration checks) in
35.667 seconds. The same executable passed all 25 existing SPMI checks in
19.965 seconds. The input executable was unchanged and all test processes
closed. These are compiled-device QTest results; the flags above remain false
for native provider observation, physical USB attestation and Android boot.

The sanitized machine-readable record is
[usb-pmic-reference-runtime.json](../evidence/usb-pmic-reference-runtime.json).
The GCC dependency supplies the opt-in `parentless-gate-reference` property
and extended state header; it must accompany this board integration. The
local link receipt records that header and object identity explicitly.

## EUD mode ownership

The fixed downstream primary HS PHY reads the four-byte mode word at
`0x088e2000`; it does not write it through that non-secure mapping.
With `eud-reference=on`, the EUD device owns the word and supplies a read-only
view of the same mode bit controlled by its narrow SCM IO service.
The USB device's old window is not mapped in this profile.

With the EUD profile off, the USB reference profile retains an explicitly
absent-EUD zero view and rejects MMIO writes. Its existing migration slot is
retained but must be zero; a stream containing a nonzero value from the earlier
writable placeholder is rejected. This avoids a second independent mode owner.

Source: [fixed Lenovo HS PHY consumer](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/phy/phy-msm-snps-hs.c)
and [fixed Kona USB resources](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/qcom/kona-usb.dtsi).
