# A650 GMU LM configuration: bounded storage and conditional firmware progress

## Result and scope

This change implements storage for six words at GMU DWORD offsets
`0x1f966..0x1f96b`. The descriptive name “LM configuration” is local: public
A6xx headers do not name these words. The identification comes from the
original A650 firmware's initialization and enable/disable call paths.

A word is readable only after an accepted write establishes it. Reset clears
all six validity bits. No hardware reset values have been observed, so the
default machine still faults on the original firmware's first read at PC
`0x79ee`. The implementation does not supply zero or all-ones reset values
merely because the firmware recognizes those sentinels.

An explicitly supplied diagnostic initial state lets the original firmware
perform its own six initialization writes and advance to a different MMIO
fault, GMU `0x1f8d0` at PC `0x6b7a`. This is conditional progress, not a
successful CORE_FW_START: both runs receive seven preceding firmware ACKs,
and neither receives a CORE_FW_START ACK.

## Evidence

The pinned Lenovo kernel is
[tem423/android_kernel_lenovo_tb371fc at 9d8abebf](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
Its `drivers/gpu/msm/a6xx_reg.h` identifies the neighboring ISENSE and
SPTPRAC registers; its A660 snapshot range lists the six-word region.
A snapshot range establishes an address range, not reset values or A650
bit semantics.

The primary executable evidence is the unmodified captured `a650_gmu.bin`,
SHA256 `df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c`.
No firmware bytes are redistributed by this change.

Firmware function `0x79a0` selects a platform-dependent table at
`0x00157314`; the A650 row begins four bytes into it. It conditionally
initializes the words below and preserves other existing values.

| GMU DWORD | Initialize when read equals | Firmware store PC | A650 stored value |
|---|---:|---:|---:|
| 0x1f966 | 0x00000000 | 0x00007a02 | 0x0001000c |
| 0x1f967 | 0x00000000 | 0x00007a1a | 0x000c1606 |
| 0x1f968 | 0x00000000 | 0x00007a26 | 0x00000000 |
| 0x1f969 | 0xffffffff | 0x00007a40 | 0x07060706 |
| 0x1f96a | 0xffffffff | 0x00007a5a | 0x07a108a7 |
| 0x1f96b | 0xffffffff | 0x00007a6c | 0xffffffff |

The associated function at `0x54c8` reads the first two words at
`0x54da/0x54e4` and writes each back with bit 0 set at
`0x54e0/0x54ea`, then writes `0x18` to the preceding control
`0x1f965`. The function at `0x51e4` writes zero to that preceding
control and clears bit 0 in both words. The linked ISENSE function at
`0x544c` refers to the assertion string `EnableIsense` at `0x38e2`
and writes ISENSE control `0x1f95d` and GPU CS enable `0x23120`.

The storage model therefore accepts disabled configuration only. Bit 0 set
in either of the first two words is rejected without changing data or
validity. The third word only has a demonstrated zero configuration and
rejects nonzero writes. The remaining configuration words retain accepted
values. The preceding control, following unimplemented word, sampling,
enable behavior, LM interrupts and completion are still unsupported.

## Explicit diagnostic input

The harness has an opt-in `lm-config-initial-state` property naming a
24-byte file of six little-endian words. The input is checked for exact
length, disabled first and second words, and a zero third word. The harness
applies it with checked MMIO transactions and exits on a rejected write.

The runner requires a separate SHA256 argument and records the source as a
caller-supplied conditional diagnostic state, with
`silicon_reset_values_observed: false`. The harness also prints this
qualification. No file means no initial configuration.

The diagnostic input used for this experiment is:

```python
import hashlib
import struct
from pathlib import Path

data = struct.pack("<6I", 0, 0, 0, 0xffffffff, 0xffffffff, 0xffffffff)
assert hashlib.sha256(data).hexdigest() == (
    "5b786102982eaf11f4ca28f1e83c3ccc6b7ae5e3cf0d3d47cfa3c8161569380e")
Path("lm-unconfigured-diagnostic.bin").write_bytes(data)
```

These sentinels are an experiment input. Their recognition by firmware is
not evidence that silicon resets to them. The command-db input used by the
existing harness is also a reconstruction from the original AOP allocator,
not a live command-db RAM capture.

## Migration

The main GMU VMState remains version 2 with its previous fields and order.
The six data words already reside in the existing register array. A
version-1 `tb371fc-gmu/lm-config` subsection carries the validity mask only
when at least one word has been established.

`pre_load` clears validity before any optional subsection is loaded.
This prevents an old stream, or a new stream with unknown LM state, from
inheriting configuration validity previously present on the destination.
`post_load` rejects validity bits outside the six-word range, enabled
first/second words and a nonzero valid third word.

The default uninitialized state emits no subsection and remains compatible
in both directions with the legacy native010 binary. An initialized state
requires a receiver that understands the optional subsection.

## Verification

Build receipt: `/work/gmu1130/build002/result.json`.

Binary:
`/work/gmu1130/qemu-system-aarch64-lm002`, SHA256
`62b0c367cb28907753b250ac9310997658082c9961ea05734981700d0ea5beaf`.

The link command is derived from the complete 607-argument
`verification007/build007.json` command. It preserves the previous IR3,
raster, RPMh, board and SQE override objects and replaces only the GMU and
harness objects. Compilation uses the real QEMU build flags including
`-Werror`; hashes confirm the original objects were not modified.

### Actual MMIO behavior

`/work/gmu1130/lm-registers-004/result.json`: 8/8 checks passed.

The QTest process verifies unknown initial reads, retention of all six
written words, rejection of the unsupported enable and third-word values,
no mutation on rejected writes, validity unaffected by IRQ routing setup,
faulting adjacent controls, invalidation on system reset, and a clean QEMU
exit. The original firmware runs independently demonstrate architectural
bus-fault behavior, including CFSR/BFAR.

### Actual migration

`/work/gmu1130/lm-migration-001/result.json`: all four cases passed.

- New uninitialized state to legacy native010.
- Legacy native010 state to a new receiver that was deliberately primed
  with six valid words before load; all six become unknown after load.
- Sparse initialized state to a new receiver primed with all six words;
  only the two migrated valid words remain readable.
- All six initialized words retain their values through migration.

These use two real QEMU processes, QMP migration over a Unix socket and
QTest reads after load. The machine is
`tb371fc,rpmh-profile=reference,rpmh-boot-configured=off,ufs-enabled=off`.
The test is component migration; it does not claim UFS or firmware-startup
migration.

Legacy binary SHA256:
`6b58e49c9996193bafd087f0d412e26c5531c45d6a9e57f85b218ddde46071f6`.

### Original firmware

| Run | Initial LM input | ACKs | CORE_FW_START ACK | First unsupported CM3 access |
|---|---|---:|---|---|
| `core-default-002` | None | 7 | No | read 0x1f966 at PC 0x79ee |
| `core-conditional-002` | Explicit diagnostic file | 7 | No | read 0x1f8d0 at PC 0x6b7a |

The conditional run records the six original firmware store PCs and reads
back the exact A650 values in the table. Its CFSR is `0x00008200` and
valid BFAR is `0x1807e340`. This is the next unresolved register, not a
timeout attributed to the old LM read.

## Next frontier: power/clock status

Pinned vendor headers identify `0x1f8d0` as
`A6XX_GMU_SPTPRAC_PWR_CLK_STATUS`. Mesa's A6xx GMU XML describes
SPTPRAC power transition/state, SP clock, GMU power, GX HM power and GX HM
clock fields. Firmware function `0x6b70` reads the register and checks
mask `0xc0`; it returns state 2 when either GX-off field is asserted and
state 1 otherwise. Its startup caller expects state 2.

This does not justify supplying zero for the other fields or an invented
GX-off response. In the pinned kernel, `adreno_has_sptprac_gdsc()` is true
only for A630 and the A615 family, not A650. The legacy SPTPRAC power-control
sequence is therefore not sufficient evidence for A650's low six fields.

The existing GX GDSC reference model has separate known and powered signals.
Its disabled-reference state is unknown, not a measured powered-off state.
Any future status composition must retain that distinction. GPUCC's
GX-GMU branch also cannot be equated to GX-HM core clock without source
evidence. No new power-status readback is added by this change.
