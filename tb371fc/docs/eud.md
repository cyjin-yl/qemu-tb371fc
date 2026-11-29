# Qualcomm EUD digital control reference

The `tb371fc` machine can instantiate the EUD digital control device with
`eud-reference=on`. The reference starts disabled and has no connected debug
host. It implements the downstream driver's control, notification and bounded
secure IO contract. USB enumeration, UART transport, debug authentication,
firmware services and hardware identity are outside this device's scope.

## Why the native probe failed

The unchanged `full01` binary with SHA-256
`879fd60839c316fd46613a667866792b2d1ff36dc4a96ec40231c654d2410824`
produced the following first failure in the `native-full002` diagnostic run:

- At guest time `5.858613`, secure IO read `0xc2000501` failed. The returned
  service registers were `0x1, 0x88e2000, 0x0`.
- At `5.864342`, `enable_eud+0x20` faulted on the first EUD enable store.
  QEMU recorded an unmapped 32-bit write at `0x088e1014`.
- The call stack was `enable_eud -> msm_eud_probe -> platform_drv_probe`.
  The exception was `synchronous external abort: 96000050`, followed by an
  attempted-to-kill-init panic. Android userspace was not observed.

The pinned downstream source explains the connection. `scm_io_read()` ignores
the status returned by `scm_call2_atomic()` and returns `desc.ret[0]`.
`check_eud_mode_mgr2()` then tests bit 0. In this failed run, the unsupported
call left `x1 = 1`, the original argument-info word. The probe consequently
interpreted the secure mode as enabled and invoked `enable_eud()`.

The reference service supplies an actual EUD control value: the initial read
returns `x0 = 0, x1 = 0, x2 = 0, x3 = 0`. Explicit secure writes change that
state, and the ordinary EUD enable store also has a mapped owner. The model
does not change the kernel, the input DT or the general handling of unknown
SMC services.

The private diagnostic receipt SHA-256 is
`d4a44a96ecd6b74a19fd8966e3dd910a19eec9ceaa2263c2b85c13c852e1c367`.
This description establishes the observed failure and source correlation;
it does not claim that a later native Android boot succeeded.

## Fixed sources

The driver, secure IO wrapper and original DT contract are from
`tem423/android_kernel_lenovo_tb371fc` at
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

| Source | Git blob SHA-1 | Contract used |
|---|---|---|
| [drivers/soc/qcom/eud.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/eud.c) | `dfd9b0a577c6bfafcbb938754ea72147e8cf1698` | Register offsets, bit masks, enable/disable, IRQ handling and UART subscription commands |
| [drivers/soc/qcom/scm.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/scm.c) | `9597def47ee8933b007f19a9f997bcd3d8bcef79` | Atomic IO functions, argument metadata and return-register contract |
| [include/soc/qcom/scm.h](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/soc/qcom/scm.h) | `8f1a419bf8a071f87bf5357de0fcfdf66b228f4a` | IO service 5 and SCM argument encoding |
| [arch/arm64/boot/dts/vendor/qcom/kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi) | `938d949ede903fc0bed8e1560d0c5c46c9145f97` | `eud_base`, `eud_mode_mgr2`, secure enable and PDC interrupt 11 |
| [drivers/usb/phy/phy-msm-snps-hs.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/phy/phy-msm-snps-hs.c) | `8e4ae16abf8c90b04eb0282c6d22fa2a7fb93533` | Non-secure reads of the shared EUD mode word in PHY init and DPDM control |
| [arch/arm64/boot/dts/vendor/qcom/kona-usb.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona-usb.dtsi) | `f03520ccc373317ed132db1c4e404c2db6341814` | Primary HS PHY's exact four-byte `eud_enable_reg` resource |

The explicit separation between a host's VBUS/charger state and its interrupt
request also appears in Qualcomm's host library at
[`quic/eud@693741a3b0448690402539ed0e6af067510e386f`](https://github.com/quic/eud/tree/693741a3b0448690402539ed0e6af067510e386f),
`src/ctl_api.cpp` (blob `4a8e6a92d034e706596a43322e049bf6bbb4c277`) and
`inc/ctl_eud.h` (blob `108f489cf81a4c3bd69e21b8a542c32d27bda152`). The host
library's whole-word bit positions are not substituted for the downstream
driver's `CTL_OUT_1` byte-window bit positions.

The actual input DT used for `native-full002` was also checked read-only. Its
EUD resources and interrupt match the table below. The optional TCSR-check
property is absent, so this model does not invent a TCSR secure IO service.

## Board and register contract

The board creates `/machine/eud` only when `eud-reference=on`. It connects one
0x2000-byte MMIO window at `0x088e0000` and IRQ output 0 to PDC input 11. The
pinned PDC mapping is pin 0 to parent SPI 480, making EUD's parent SPI 491.
Only the first four-byte word of the mode-manager resource at `0x088e2000` is
mapped as a **read-only status view** for the primary HS PHY. The pinned PHY
driver directly reads this word in its init and DPDM paths. The status view
reads the same mode state owned by the EUD SMCCC provider; every MMIO write is
rejected. It is not an independent writable alias. The rest of the 0x1000-byte
mode-manager resource is unmapped. When EUD owns this view the board skips the
USB reference's old disabled-status view, so the two cannot disagree.
With EUD disabled and the USB reference enabled, that compatibility view
continues to read zero and rejects writes; it cannot enable EUD independently.

The driver's `eud_ahb2phy_clk` DT consumer alias resolves to vendor clock
ID 42, named `GCC_NPU_BWMON_CFG_AHB_CLK` in the pinned Kona binding.
Its actual CBCR is GCC offset `0x73004`; the mainline-derived QEMU descriptor
for that same name has index 41. Reset ID 42 is a separate AHB2PHY reset and
does not identify this clock. The reference board connects the named GCC
output `gcc_npu_bwmon_cfg_ahb_clk` to EUD's `ahb-clk` input. Only with
`eud-reference=on` does it connect the existing explicit bootstrap fabric
carrier to that named branch's parent. The default 100 MHz carrier is a
virtual reference input, not a measured EUD silicon frequency; the pinned
driver votes the clock without requesting a rate. The exact
[`gcc-kona.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/clk/qcom/gcc-kona.c)
declaration and
[`qcom,gcc-kona.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/dt-bindings/clock/qcom,gcc-kona.h)
binding supply that mapping; the consumer alias alone does not establish a
different physical clock.

Control MMIO requires the propagated nonzero clock. Stopping the gate
rejects control accesses and retracts IRQ without clearing pending requests
or local programming; restoring it reasserts any still-qualified pending
level. The narrow SCM mode manager and its shared read-only PHY status view
remain accessible independently of that control clock. This digital policy
does not implement the EUD PHY, electrical behavior or USB bus timing.

All implemented MMIO transactions are aligned, little-endian 32-bit accesses.
Unsupported offsets, access widths, writes to read-only state and reserved
control bits return a transaction error without altering device state.

| Offset | Register | Reference behavior |
|---|---|---|
| `0x0024` | `INT1_EN_MASK` | Read/write mask for the five documented interrupt classes |
| `0x0044` | `INT_STATUS_1` | Read pending notifications; accept the driver's exact legacy UART enable/disable command patterns without creating UART events |
| `0x0074` | `CTL_OUT_1` | Read external VBUS-attach bit 4 and charger-enable bit 6 |
| `0x0080` | `VBUS_INT_CLR` | Bit-0 clear pulse for the VBUS notification; held clear suppresses relatching |
| `0x0084` | `CHGR_INT_CLR` | Bit-0 clear pulse for the charger notification; held clear suppresses relatching |
| `0x1014` | `CSR_EUD_EN` | Local bit-0 enable state |
| `0x1018` | `SW_ATTACH_DET` | Bit-0 software attach state; a new attach edge acknowledges a safe-mode notification |

The UART command values at `INT_STATUS_1` are `1`, `2`, `~1`, `~2` and
`0xffffffff`, matching the source callbacks. Their subscription state is
retained. They never make `INT_RX` or `INT_TX` pending. COM data registers are
explicitly unsupported until a real transport implementation supplies their
protocol; data, transmit readiness and completions are not fabricated.

## Explicit notifications and IRQ behavior

An unconnected device has all external inputs low. Merely enabling EUD does
not create a cable event or a USB host.

The optional `host-signal` GPIO inputs are VBUS attach (index 0) and charger
enable (index 1). They update the readable control state independently of
notifications. The optional `host-event` inputs are rising-edge notification
requests: VBUS (index 0), charger (index 1), and safe mode (index 2). They latch
the corresponding documented pending bits. These GPIOs are an explicit
reference boundary for an external source and for controlled tests, not an
implementation of USB control transfers.

IRQ is level asserted when the control clock is present, both enable controls
are set and at least one
pending bit is unmasked. Masking or disabling the reference suppresses the
output without discarding pending state. A VBUS or charger clear pulse removes
only its own pending bit. The safe-mode pet follows the driver's attach-edge
sequence; repeating an already-set attach value is not a new pet. The model
has no invented safe-mode timer or autonomous events.

## Bounded secure IO and routing

Supported functions are exactly:

| Function ID | Operation | `x1` argument metadata | Inputs |
|---|---|---|---|
| `0x82000501`, `0xc2000501` | Atomic IO read, 32/64 convention | `1` | `x2 = 0x088e2000` |
| `0x82000502`, `0xc2000502` | Atomic IO write, 32/64 convention | `2` | `x2 = 0x088e2000`, `x3 = 0` or `1` |

Success returns status 0 in `x0`. Reads return the actual bit-0 mode state in
`x1`; writes return zero there. Both clear `x2` and `x3`. Invalid argument
metadata, offsets within the owned mode-manager resource or write values
return `x0 = -2` and zero result registers, preserving the previous state.
High address bits and wide write values are not silently truncated into a
valid control operation.

Unknown functions and addresses outside the owned resource return unhandled
without modifying registers, allowing another board-owned provider to decide.
There is no generic secure-address read/write passthrough. SMC64 functions are
not handled for an AArch32 caller.

The INFO provider recognizes its four bootstrap forms and advertises only
those INFO forms plus the implemented atomic IO function IDs. Other INFO
queries are left to the board router. The router tries EUD and then the UFS
provider, preserving the separate raw-key opt-in and existing PSCI handling.

## Reset, migration and verification

Reset clears both enables, masks, pending state, pulse controls, software
attach and UART subscription state. External GPIO levels remain owned by
their source. VMState retains all control and external input state and
the propagated control clock, and recomputes IRQ after loading. EUD VMState
version 2 rejects version 1 streams, which lacked the clock contract. The
board creates GCC before EUD so provider state is restored before the
consumer. Reserved bits, invalid input levels and pending
bits inconsistent with held clear controls are rejected on load. The board's
always-present `tb371fc/eud-reference-config` VMState rejects migration between
different `eud-reference` profiles.

Run the focused controlled test with:

```sh
python3 tb371fc/tests/test_eud_reference.py --qemu /path/to/qemu-system-aarch64 --out /path/to/new-output
```

The test executes actual SMC instructions in a synthetic AArch64 mailbox,
checks the fault-causing initial read contract, enable/disable and strict
argument handling, checks UFS coexistence, drives explicit notification inputs,
and migrates a device with a pending IRQ. It checks gate stop, rejected
clockless control writes, restored pending IRQ and the independent mode view.
It also verifies reset and rejection
of an incoming stream with EUD disabled. The result file records the actual
candidate, test, payload and trace hashes and completed checks. Source presence
or compilation alone is not a claim of runtime success.

### Recorded controlled result

The frozen `full03` candidate completed **80 of 80 recorded checks** and
**38 actual EL2 SMC calls** in 6.376 seconds. Its hash was unchanged after the
run. All four processes that made calls had the SMC instruction recorded at
the mailbox's actual address, `0x80200020`.

The fault-causing initial `0xc2000501` read returned zero in `x0..x3`.
The run verified UFS INFO routing, PSCI behavior, strict rejected arguments,
the shared read-only PHY mode view, explicit notification inputs and IRQ
gating. It saved and restored a pending IRQ with secure mode enabled, then
acknowledged and reset that state. An EUD-disabled receiver rejected the
stream at `tb371fc/eud-reference-config` with `0 != 1`, before any RESUME
event. The USB-only compatibility view remained zero and rejected writes.

Reproducible identifiers for this controlled run:

- QEMU SHA-256: `8b7e2fdfcbad3f27b8c473db2e73e3b2b5e42bdf3c5141998e7e05d64f1f5789`.
- EUD model source SHA-256: `c97a2d7d3229a76f32f7018e88684472068508bac3a9f52ae7d35af136244b2f`.
- Test source SHA-256: `5ccf39b638c7e1f061c7bf5e29c42ce5a29bdcaf15b928bbc4052c300d2d259e`.
- Runtime result SHA-256: `e6649371da87f3041f8f0dbeb3f927902af3f63583a2803df9c118a478a9d51a`.

This result covers the synthetic control test described above. Native Android
startup is assessed in the separate boot run.
