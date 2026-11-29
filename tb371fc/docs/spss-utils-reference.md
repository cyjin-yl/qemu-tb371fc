# SPSS utilities: explicit emulation with no Secure Processor

The optional `tb371fc,spss-emulation-reference=absent` machine profile supplies
the four read-only words used by the original `qcom,spss-utils` probe. It selects
the vendor driver's existing **no SPU in emulation** path. The default is
`off`, with no new MMIO mappings and no SPSS-utils child.

This profile identifies an absent Secure Processor in a digital reference
machine. It does not identify physical TB371FC fuses, OEM provisioning, a key
mode, production security state or measured IAR state. It provides no SPU,
PAS/authentication service, firmware execution, CMAC buffer, ready event or
debug-register implementation. The separate one-word SPSS interrupt-mask model
is unchanged.

## Fixed sources and the original-image cross-check

The primary source is
[tem423/android_kernel_lenovo_tb371fc at
9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).

| File | Git blob | Relevant contract |
| --- | --- | --- |
| [drivers/soc/qcom/spss_utils.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/spss_utils.c) | `e3ab1c4b28e53ab7090b831167802f82ef0a9a64` | `spss_parse_dt`, `spss_probe`, `test_fuse_state_show`, `spss_debug_reg_show` |
| [arch/arm64/boot/dts/vendor/qcom/kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi) | `938d949ede903fc0bed8e1560d0c5c46c9145f97` | SPSS-utils addresses and bit positions |
| [drivers/soc/qcom/subsystem_restart.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/subsystem_restart.c) | `2479632e103b4077dc2d88b42cdcfb293461838a` | `subsystem_set_fwname` changes a registered subsystem's firmware name; it does not boot firmware |
| [drivers/soc/qcom/subsys-pil-tz.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/subsys-pil-tz.c) | `68ea839c635556f75665f9613c63a498d824bf22` | `subsys_powerup` propagates `pil_boot` errors; the separate `mask_scsr_irqs` probe write |

The delivered DT agrees with these four addresses and relevant bit positions.
Its dev/test/prod firmware labels are `spss2d/t/p`; the public Kona source uses
`spss1d/t/p`. The no-SPU branch replaces either family with the literal
`nospss`, so the model does not assume that these firmware images are identical.

A read-only cross-check of the unmodified production 4.19 Image used its
matching kallsyms: `spss_probe` starts at `ffffff800867c060`. The recorded
`+0x1a0` fault is `ldr w9, [x22]` at `ffffff800867c200`, the first fuse
read. The Image also contains the TCSR read at `+0x25c`, tests bits 0–1 and
bit 2, assigns firmware type `0x7a` (`'z'`), and contains the `nospss`
literal used before `subsystem_set_fwname`. This verifies the relevant binary
branch against the public source. It is not a claim that this model has already
completed a native kernel probe; native execution has a separate receipt.

## Exact input words

The device type is `qcom-sm8250-spss-utils`. In the absent profile its child is
`/machine/spss-utils`, with `enabled-reference=true`.

| SysBus index | Physical address | Size | Fixed value | Driver interpretation |
| --- | --- | --- | --- | --- |
| 0 | `0x00780234` | 4 bytes | `0x00000000` | Both fuse1 bit 27 and fuse2 bit 26 are read from this same word |
| 1 | `0x007801e8` | 4 bytes | `0x00000000` | fuse3 bit 10, IAR-enabled input |
| 2 | `0x00780218` | 4 bytes | `0x00000000` | fuse4 bits 1–3, IAR-state input |
| 3 | `0x01fc8004` | 4 bytes | `0x00000001` | Nonzero bits 0–1 select emulation; bit 2 clear declares no SPU |

There are **four exact four-byte regions**, totalling 16 bytes. There is no
QFPROM bank, page-sized zero-fill window or surrounding TCSR implementation.
The existing GPU fuse inputs at other addresses remain separate.

The first three values are synthetic reference inputs. All four fuse1/fuse2
combinations select dev, test or production in the driver; no fuse pattern is
an absent-device sentinel. In particular, all-ones would select development
firmware. The model uses the explicit TCSR condition instead:

```c
if ((emulation_type & 3) && !(emulation_type & 4))
        firmware_type = SPSS_FW_TYPE_NONE;
```

This override makes the driver's temporary fuse-based production selection
irrelevant to its final `nospss` firmware name. The model does not modify the
kernel or DT and does not force any secure service to succeed.

Only aligned 32-bit reads at those exact four addresses succeed. All writes,
contained byte/halfword reads and unsupported alignment return a device
transaction error and a specific diagnostic. Other addresses retain the
normal unmapped-memory error.

QEMU can dispatch a crossing transaction as one operation to its starting
region, or split it into multiple accesses. The first form is rejected by the
model's exact offset/width check. In the split form, an aligned eight-byte read
may read the valid low word and then encounter an unmapped upper word. The
fixture requires the precise whole-operation rejection or a recorded error for
the outside bytes. It does not treat QTest's `OK` protocol reply or returned
error bytes as a bus-success indication. QTest does not expose `MemTxResult`.

## Driver behavior beyond the words

`spss_parse_dt` reads the mode word twice, TCSR once, and the two IAR words.
It obtains the debug-register address from DT but does not read it during this
probe. The SPU CMAC area is also not read by this part of the probe.

For the absent case, `spss_probe` passes `nospss` to
`subsystem_set_fwname("spss", ...)`. That function can return `-EINVAL` when
the subsystem is not registered; the model does not suppress this error.
Later firmware loading still follows the normal PIL error path. No successful
secure boot or authentication is synthesized.

The source's `test_fuse_state_show` handles dev/test/prod states and returns
`-EINVAL` for the no-SPU state. That source-defined error remains intact.
`firmware_name_show` can expose `nospss` after a successful driver probe.
These are statements about unchanged driver code, not results of the QTest
fixture.

The debug words at `0x01886020` and `0x01886024` remain unimplemented.
Userspace requesting the source's raw debug-register sysfs reads can still
encounter a bus error. There is no invented debug value or claim that every
SPSS sysfs operation is supported. CMAC/ioctl/PAS/READY operations are outside
this absent-SPU contract.

## Reset, configuration and migration

The model has no timer, clock, IRQ or mutable guest state. Reset preserves the
four immutable input words. QOM reports their reference identity and read-only
values, and explicitly reports false for physical fuse capture, processor
presence, PAS, CMAC, firmware execution, ready and debug-register modeling.

The machine's always-present migration section
`tb371fc/spss-emulation-reference-config` uses an equality-checked uint32
profile identifier: 0 for off and 1 for absent. Its runtime setter rejects
changes after machine initialization. The actual child is only created for
absent. Therefore, off-to-absent and absent-to-off migration fail before
resumption instead of silently adding or dropping the input contract.

The child's v1 migration payload is exactly 64 bytes:

| Offset | Bytes | Field |
| --- | --- | --- |
| 0 | 4 | profile |
| 4 | 4 | reference identity `0x53505531` |
| 8 | 4 | register count, 4 |
| 12 | 4 | word width, 4 |
| 16 | 32 | four uint64 MMIO bases |
| 48 | 16 | four uint32 reference values |

Post-load compares every field with the receiver's enabled profile and fixed
layout/values. A changed base, width, count, fuse word, identity or SPU-present
bit is rejected. No key or security state is serialized. There is no migration
compatibility claim with a binary that lacks the new board profile identity.

## Runtime verification

Run the focused fixture with the fully integrated candidate:

```sh
python3 tb371fc/tests/test_spss_utils_reference.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --out /absolute/path/to/new-result-directory
```

The fixture uses the existing owned-process QMP/QTest transport. Its 28 checks
cover default and explicit off, invalid profile strings, the exact map and
source-defined probe order, read-only/width/alignment boundaries, unmapped
neighbors and debug words, immutable runtime properties, reset, independence
from the separate SPSS IRQ-mask profile, actual file migration in both
matching configurations, both profile mismatch directions, and seven
independently corrupted child fields. Migration sections are located by
complete headers and footers, with all 64 payload bytes verified before
mutation. Rejection receivers are checked after process exit and QMP drain
for absence of a RESUME event.

The fixture hashes the actual candidate and helper/test inputs before and
after execution, retains commands/protocols/streams, and verifies cleanup of
only its own children. It executes no guest CPU and does not attach private
Android inputs. A passing fixture is a digital component result; original
kernel progress and any later boot failure are reported separately.

## Original boot continuation integration (2026-11-29)

The root11e00 SDHC2 continuation reached this driver at physical `0x00780234`
and aborted before first-stage init. The existing explicit reference is reused
without changing its four values or source contract. The integration keeps the
three zero-valued fuse words synthetic and selects the existing `nospss` path
with TCSR emulation word 1; no physical fuse capture is asserted.

The combined candidate also carries the primary USB GDSCR retain-FF correction.
Its SHA256 is `26315b0dedf3ee8f0eafed0348b6381d29783c5ab916892cc539e3998344307d`.
All 28 SPSS checks pass against that linked candidate, as do the 19 GCC register
and 5 migration groups. The actual combined receipt is
`/work/qemu-sdhci-11e00/build03/spss/result.json`; source transfer provenance is
`/work/qemu-sdhci-11e00/spss-integration01/manifest.json`.

The separate original-kernel continuation uses
`sdhci2-reference=on,spss-emulation-reference=absent` with the sealed original
kernel, ramdisk, full DT, bootargs and six backing LUNs under fresh overlays.
Component checks are not a claim that Android init or userspace executed.
