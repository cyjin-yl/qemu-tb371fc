# DWC3 digital debug observations

The two USB reference instances now expose the source-defined FIFO selector,
LTSSM link-state field and the SS/HS/FS port-to-bus mapping registers. These
observations use the existing controller, PHY, endpoint and xHCI state. They
do not establish a USB cable connection or complete a transfer.

## Sources and boundary

The register addresses, FIFO selector format, link-state enumeration and
downstream consumers are pinned to Lenovo kernel commit
[`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/dwc3).
`core.c:dwc3_core_fifo_space()` writes a physical endpoint and queue type, then
reads the upper sixteen bits. `dwc3-msm.c:dwc3_pwr_event_handler()` reads
`GDBGLTSSM[25:22]` when both P3 event directions have accumulated.
`debugfs.c` names the SS, HS and FS mapping register pairs. The accompanying
JSON records the seven exact source-file hashes.

AMD's public [UG1087 link-state register description](https://docs.amd.com/r/en-US/ug1087-zynq-ultrascale-registers/GDBGLTSSM-USB3_XHCI-Register?contentId=ZcjcIs40slwMAx7kTzn9sA)
documents the common Synopsys field position and the FIFO selector's port
selection role. Its [global register table](https://docs.amd.com/r/en-US/ug1087-zynq-ultrascale-registers/USB3_XHCI-Module)
and [port-map description](https://docs.amd.com/r/en-US/am052-versal-aie-prime-pcm-gen2-register-reference/GPRTBIMAPLO-MMI_USB_CSR-Register?contentId=c9H0x~SbHVAmWdOKMX1J6g)
explain the map's bus-instance fields. Those documents describe other SoCs;
their reset words, electrical PIPE fields and opaque internal trace values
are **not** used as Qualcomm observations.

| Register | Address | Digital behavior |
| --- | --- | --- |
| GDBGFIFOSPACE | `0xc160` | Selector bits 8:0; queue space in read-only bits 31:16. |
| GDBGLTSSM | `0xc164` | Derived link state in bits 25:22; read-only. |
| GPRTBIMAP0/1 | `0xc138` / `0xc13c` | One SS port connected to bus instance zero. |
| GPRTBIMAP_HS0/1 | `0xc180` / `0xc184` | One HS port connected to bus instance zero. |
| GPRTBIMAP_FS0/1 | `0xc188` / `0xc18c` | One FS/LS port connected to bus instance zero. |

The low map words accept the only supported assignment, zero. The high words
are read-only. A nonexistent bus or port assignment is rejected atomically.
All accesses are aligned 32-bit operations. `0xc168`, internal
`GDBGBMU/GDBGLSPMUX/GDBGLSP/GDBGEPINFO0/1`, and the different DWC_usb31
`0xd050` layout remain unsupported. Naming a register in a dump list does not
provide its opaque trace encoding.

## Link state

The default, reset and missing-clock/PHY conditions report `SS.Disabled` (4).
After the existing finite PHY initialization completes, a controller waiting
for a SuperSpeed peer reports `Rx.Detect` (5). Device-mode `U0` (0) requires
the existing explicit attached-peer inputs, RUN, a ready PHY and a configured
SuperSpeed connection. A high-speed-only connection does not produce SS U0.
DCFG speed encodings 5 (unmodeled Gen2), 6 and 7 are rejected atomically on
write and rejected on migration. Both the existing DSTS observation and the
new debug view require the exact supported Gen1 encoding, 4.

Host-mode observations use the existing xHCI SuperSpeed port's power,
connection and link-state fields. An absent xHCI endpoint cannot appear as U0
merely because its reset PORTSC link bits are zero. The permission bit in
GUSB3PIPECTL does not itself prove that a connected peer entered U3. The model
does not manufacture that negotiation or copy an unrelated SoC's PIPE status.

The low four FIFO-selector bits also select the port for GDBGLTSSM. Each
controller has one modeled SS port, index zero; other port selections fail
explicitly. Reads of
these debug registers do not advance a timer, inject an event or execute DMA.

## FIFO and queue capacity

The endpoint-number field follows the pinned Linux consumer. Configured IN
endpoints use the TX FIFO selected by DEPCFG; configured OUT endpoints share
the modeled RX FIFO. Space comes from the programmed FIFO depth. The current
packet engine performs DMA on an explicit host transaction and retains no
prefetched FIFO payload, so an active TRB by itself does not reduce that depth.

Each physical endpoint has one modeled transfer resource. TX/RX request queue
space is one only when the matching endpoint direction is configured,
allocated, enabled, inactive and has no command pending. Starting a real
transfer consumes that resource; completing it releases it. The other
internal queue types have zero modeled capacity because their work is
synchronous. This is an explicit virtual capacity policy; in particular,
GDBGFIFOSPACE's internal event queue is not the guest-memory GEVNT ring.
Host mode and unavailable core clocks expose no gadget queue capacity.

Reserved selector bits and unknown queue types are rejected without changing
the previous selector. Read-only space bits are ignored on a valid RMW write.
Selectors are independent per controller. They use existing migrated core
slots, so no wire-layout expansion is needed. Migration validates the
selector and the single-bus map; read-only link observations are recomputed,
never accepted as forged cached state.

## Verification

`tb371fc/tests/test_usb_debug_reference.py` uses actual QEMU QTest MMIO, the
existing clock/PHY recipe and explicit peer input paths. It covers both
controllers, finite readiness, no-peer status, clock/reset loss, strict
register boundaries, FIFO programming and live transfer ownership. It saves
and loads a real file migration with an owned transfer, then mutates each
new selector/map invariant and requires rejection before RESUME. A separate
system-reset check waits for the actual QMP RESET event.

Runtime results are recorded only after executing a frozen candidate. These
tests do not run an Android kernel or attest physical USB signal behavior.

### Frozen full07 runtime

The first actual run passed all **48 checks** in 17.630702 seconds against
QEMU SHA-256 `cfa34bf0ba7a90ef39cfc09688fea3dbb704b5beca51ba88926bc30c1d4276b5`, built from
source tree `b207a63dc1d707eaffa8a6a64e7bf304bd10d37f`. Both ports exercised the same
contract. A real file migration preserved selectors and an owned transfer;
the receiver completed that transfer. All thirteen corrupt-state receivers
exited before RESUME, and all five ordinary processes exited normally.

The same candidate also passed the existing GCC 19 register checks and five
migration checks, USB 40, ICE 26 and SCM 58 checks: **196 checks** in total.
Source and test hashes remained unchanged during their runs. See
[the detailed DWC3 receipt](../evidence/usb-dwc3-debug-runtime.json) and
[the combined component receipt](../evidence/gcc-usb-full07-runtime.json).
These checks use synthetic peers and data; they do not attest a physical USB
connection or successful Android startup.
