# USB3 link-state diagnostic reference

The production `dwc3_msm_resume` reads USB3 `GDBGLTSSM` at offset 0xc164
and compares bits 25:22 with U3. The pinned driver header defines this
register and state field. The extracted production instruction at
`dwc3_msm_resume+0x650` is `b9400108`; the function slice SHA-256 is
`cfcae3e4459d15ce264a737277f21730d428e8d8f438b73c6c2ed1b98ae7eea8`.

The read-only field is derived from the existing reference state:

| Conditions | State |
| --- | --- |
| Core clock/power or qualified PHY unavailable | SS.Disabled (4) |
| Qualified PHY, no running SuperSpeed peer connection | Rx.Detect (5) |
| Running SuperSpeed reference connection with explicit external input | U0 (0) |

A read does not attach a peer, create an event, or complete PHY calibration.
No U3 power-state success is synthesized. Other diagnostic bits are zero in
this bounded digital reference. Unsupported writes remain rejected. The
USB3.1 0xd050 address is not aliased into this USB3.0 controller.

The full08 USB suite passes 45 actual checks including the new read-only,
no-peer, explicit-connection, clock-loss and reset cases. It retains the
existing DMA, IRQ and migration coverage. The canonical source additionally
preserves the newer read-only absent-EUD view and shared PMIC identity.

Pinned source: https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/usb/dwc3/core.h
