<!--
SPDX-License-Identifier: GPL-2.0-or-later
-->

# Restricted ETMv4.2 interface

The eight 4-KiB ETM apertures at 0x07040000..0x07740000 (stride 0x100000)
provide a virtual ETMv4.2 programming interface. Authentication is permanently
closed. This is not a measurement or full emulation of the tablet's ETM
macrocells, and it does not produce instruction trace, ATB traffic, external
events, DMA, interrupts or integration traffic.

## Architectural profile

The interface follows [Arm IHI 0064H.b](https://documentation-service.arm.com/static/6538dc3217d99062093dd35d).
The selected values are deliberately smaller than the Cortex-A77 macrocell
described by its TRM; they do not copy the DT's cached AMBA ID 0x000bb95d.

| Register | Value | Meaning |
| --- | --- | --- |
| DEVARCH / DEVTYPE | 0x47724a13 / 0x13 | ETMv4.2 / PE trace source |
| IDR0 / IDR1 | 0x00000001 / 0x4100f420 | One event, architecture 4.2 |
| IDR2 | 0x20001088 | IA64, ContextID32, VMID32, VMIDOPT |
| IDR3 | 0x02700000 | One PE, NS EL0/1/2, fixed SYNCPR=12 |
| IDR4 | 0 | No optional comparators; fixed FALSE/TRUE selector pair |
| IDR5 | 0x00070000 | Seven-bit trace ID; no optional input/counter/sequencer |
| IDR6..13 | 0 | Reserved or no speculative/data/conditional resources |
| AUTHSTATUS | 0x08 | NS non-invasive debug implemented but disabled; no Secure state |
| PID / CID | 0x000bb000 / 0xb105900d | Virtual part zero, Arm designer family / Class 9 |

For v4.2, zero NUMEVENT and NUMRSPAIR encodings retain one event and the fixed
selector pair. The resource-free v4.3 encoding is not used. DEVAFF0/1 come from
the associated realized CPU's MPIDR value, including its M/U bits; they are not
inferred from a peripheral ID. Both the original full DT and the native final
DT resolve the eight ETM CPU phandles, in increasing aperture order, to CPU
reg values 0, 0x100, ... 0x700. The board has EL2 and no EL3.

The OS Lock resets locked and disables the trace unit. It does not block MMIO
register accesses. Software Lock resets locked and makes all writes except
LAR ineffective, including OSLAR writes. Powered reserved and unimplemented
words are RES0H; malformed widths/alignment are rejected before any mutation
(Tables 7-4 and 7-6). Configuration writes while enabled are ignored. With no address or PE
comparators, VICTLR.SSSTATUS is RES1 even after reset or a write of zero.

The virtual debug and core domains stay powered. PDCR.PU records the power
request; clearing it permits power removal but does not force it. PDSR reports
power and OS Lock, and STICKYPD clears on read only when Software Lock permits.
PRGCTLR/OS Lock changes complete synchronously: enabled/unlocked clears IDLE;
disabled/OS-locked sets IDLE and PMSTABLE. Authentication does not fabricate a
timeout. Under section 3.5.11, closed authentication leaves register access
available but prevents new trace, including event packets.

## Driver and validation boundary

The saved R7 bring-up kernel configuration for this change has
`# CONFIG_CORESIGHT_SOURCE_ETM4X is not set`. Its native run exercises generic
AMBA identity enumeration, not the etm4x driver's probe or enable path.

Separately, the Linux 6.12.114 etm4x source reads identification and
configuration before registering a source and does not reject AUTHSTATUS
early. The register test covers that interface; it does not establish that
R7 executed this driver. Enumeration or configuration is not evidence that
tracing is authorized or functional.

`test_coresight_etm.py` uses the existing QTest/QMP transport to exercise all
eight instances, locks, masks, power status, reserved words, the driver's
mandatory MMIO sequence, malformed accesses, reset and ordinary migration
with distinct states. It does not execute Linux. Migration retains the
profile/MPIDR identity and all programmable state; authentication is an
immutable constant, not migrated writable state.

Run with `python3 tb371fc/tests/test_coresight_etm.py --qemu /path/to/qemu-system-aarch64 --out /new/result/directory`.
