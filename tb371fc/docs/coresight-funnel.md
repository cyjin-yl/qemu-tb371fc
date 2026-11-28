# CoreSight funnel control reference

Linux 6.12.114 reached `amba_read_periphid+0x168` while registering an AMBA
driver on the TB371FC model. The faulting instruction is the first PIDR0 read
for `/soc@0/funnel@6005000`: physical address `0x06005fe0`. The saved
`x2=0x06006000` is the physical end left by the completed ioremap path,
not another component's base. The final DTB gives a single 4-KiB resource;
the QEMU board had no funnel mapped there. Registering PL031 triggered AMBA
bus matching, but the failing resource is not the RTC.

This change supplies a fixed CSTF digital control reference at the twenty
independent funnel apertures in the original full DT. Each node has one
4-KiB `funnel-base` resource, no `qcom,duplicate-funnel` property and
an AMBA part override of `0x000bb908`. The preserved full DT is
`5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`.
Read-only observations of the running stock kernel on 2026-11-28 agree with
those twenty addresses and show no duplicate property. Its cached AMBA IDs
equal its DT overrides, so they are **not independent PIDR measurements**.

No guest DT, driver or kernel input is changed. The model does not implement
ATB data, arbitration, trace delivery, integration tests, DMA or interrupts.
A successful control transaction or component test does not establish any of
those capabilities or a physical-board pass.

## Register contract

The reference follows [Arm DDI 0314H, chapter 7](
https://documentation-service.arm.com/static/6101719d9ebe3a7dbd3a81ad).
Eight input slots, IDs, reset values and priority scheme are a **virtual
configuration**, not measured SM8250 port counts or register values.

| Offset | Reference behavior |
| --- | --- |
| `0x000` CTRL | Reset `0x300`; eight enable bits and four hold-time bits. Upper bits are ignored. Reserved hold value `0xf` is rejected without mutation. |
| `0x004` PRIORITY | Reset `0xfac688`; eight three-bit priorities, upper bits ignored. |
| `0xfa0 / 0xfa4` CLAIMSET / CLAIMCLR | Four tags; SET reads `0xf` and performs W1S, CLR reads current tags and performs W1C. |
| `0xfb0 / 0xfb4` LAR / LSR | Key `0xc5acce55` unlocks; other values lock. LSR is 3 after reset and 1 unlocked. |
| `0xfb8` AUTHSTATUS | Zero: CSTF has no local authentication interface. |
| `0xfc8 / 0xfcc` DEVID / DEVTYPE | `0x28 / 0x12`: eight-input static-priority funnel reference. |
| PIDR / CIDR | Arm r1p0 part `0x908`, aggregate PIDR `0x001bb908`; class-9 CIDR `0xb105900d`. |
| Other management words | RAZ/WI, including absent ITCTRL and DEVARCH. No integration mode is enabled by a write. |

The software lock suppresses writes to the controls and claims, including the
recognized integration offsets. LAR remains usable. All accesses require aligned 32-bit APB transactions;
invalid widths and alignment are rejected whole. Reads and unlocked writes at
unsupported functional and ATB integration offsets below `0xf00` remain errors.

The management RAZ/WI behavior, including RO writes and WO reads, follows
[Arm IHI 0029D B2.2/B2.5](
https://documentation-service.arm.com/static/63a039b41d698c4dc521ca6f).
It does not turn the component's functional aperture into a generic zero stub.

Each instance has its own control, priority, lock and claim state. Ordinary
migration preserves those fields and checks the fixed reference profile.
Post-load validation rejects out-of-range masks and reserved hold-time state.

## Validation

Run the existing QMP/QTest transport with:

```sh
python3 tb371fc/tests/test_coresight_funnel.py \
  --qemu /path/to/qemu-system-aarch64 --out /new/output/directory
```

The ten scenarios cover actual flat-map geometry and AMBA reads at all twenty
addresses, reset and lock behavior, independent masks, Linux's first-enable /
last-disable claim sequence, an external owner, management RAZ/WI, malformed
and unsupported accesses, system reset, and an ordinary process checkpoint
followed by identical control continuation and destination reset. Both created
processes must be waited and reaped. The checkpoint stream is unmodified;
malformed-stream rejection is not claimed by this test.

The Linux sequence is reproduced as MMIO operations, not execution of a guest
driver. The report explicitly records that no guest CPU, original Android or
ATB trace traffic was exercised. The normal workflow runs this component test
beside the existing CoreSight tests and retains its result and protocol logs.
