# Canonical TB371FC component integration

This patch is based on canonical commit
`f00f44c446255e95389328fc4abd862515f7e67b`. It integrates the missing
primary-USB, absent-SPU and MM8013 changes from public commit
`b6a84c8616fcda9ee3df5dd0a31de961dd201c29` without replacing canonical
device implementations wholesale.

## Component origins

| Change | Public commit |
| --- | --- |
| Primary USB GDSCR bit 11 | `3bb66eda8b7d04d052e7c21c6cc0e740bc094f67` |
| Explicit absent-SPU read-only probe inputs | `a68ae83db7d13b2c7b7e08029d18b456c8aeae42` |
| GENI FIFO transport and MM8013 reference-101 | `bcbd0deda6facfe254d506b43f274af8797e1d07` |
| Primary USB pre-emphasis control words and regression | `925291168294385a4d26283ed6ac7c0ec411a430` |

The complete public clean build and test workflow passed at the public
commit above:
https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/46221045494

That workflow and the original stock03 evidence are bound to the public
candidate. They are not proof of compilation, migration compatibility or
guest execution of this merged canonical candidate. Runtime qualification
must identify the resulting binary and these exact merged sources.

## Canonical contracts preserved

The existing SDCC2 model and `sdcc2-reference` option, EUD read-only
profile, PCIe/AOSS/SMCCC configuration, and UFS retention/provider validation
remain in place. No UFS or GCC retention implementation is replaced. The
only generated GCC register-mask change is bit 11 at primary USB GDSCR
offset `0xf004`; existing CBCR masks remain unchanged.

GENI retains its canonical ten-controller enabled topology, the original
nine-controller disabled topology, and the board's `geni-i2c-native-se4`
compatibility alias. The instance table is byte-identical to the canonical
input. Empty controllers continue to use GI22 (`0x47493232`) when enabled
and GI21 (`0x47493231`) when disabled.

Only SE3 (instance ID 3, base `0x0098c000`, SPI 604) opts into FIFO when
`mm8013-reference=on`. The new FIFO profile is named `fifo-i2c-v3`
and uses GIF3 (`0x47494633`). This is a virtual migration identity,
not a claim about silicon. Earlier GIF1/GIF2 streams must be rejected,
rather than silently interpreted as the changed canonical topology.
The immutable 64-byte controller profile still checks actual attached
slave count; the 305-byte base state is unchanged, and completed FIFO state
uses the optional 88-byte subsection. Active or bus-held transactions reject
migration. The new board configuration sections do not establish whole-board
compatibility with older streams.

MM8013 remains opt-in with little-endian word transactions, explicit NACK,
and a source-backed synthetic reference identity. The SPSS extension remains
the explicit `spss-emulation-reference=absent` profile. Neither changes
firmware authentication or supplies a secure-processor success response.

The USB increment adds only primary control words `0x1308` and `0x1708`
with the existing mask and readiness rules. It does not widen the whole
PHY aperture or synthesize an analog lock.

## Build and bounded validation

Reconfigure Kconfig/Meson so the new MM8013/SPSS units are included, then
compile the board, GCC (its generated include changed), GENI I2C, MM8013,
SPSS utils and USB model. Reuse only coherent objects from this canonical
build, including its unchanged ARMCPU layout, GIC, UFS and provider sources.
The normal I2C core must also be compiled and linked: canonical03 contains
its compile-database recipe but omits the object from the final executable.

Required affected gates are the canonical GENI topology/migration fixture,
MM8013 FIFO boundaries and idle migration, SPSS absent-profile boundaries
and migration, USB reference controls/migration, and GCC register/migration
coverage. The USB fixture derives its expected count from its test tuple;
adding the pre-emphasis case increases USB_TESTS from 14 to 15. The GCC
register suite remains 19 cases with the primary domain added to its
existing retention-mask test. Existing UFS retention/provider, SDCC2 and
EUD evidence is preserved; no additional original-disk boot is authorized
by applying this patch.

Use the fixture's normal compiled-QEMU entry points:

```sh
python3 tb371fc/tests/test_geni_i2c_sm8250.py --qemu "$QEMU" --out "$OUT/geni"
python3 tb371fc/tests/test_mm8013_boundaries.py --qemu "$QEMU" --out "$OUT/mm8013"
python3 tb371fc/tests/test_spss_utils_reference.py --qemu "$QEMU" --out "$OUT/spss"
python3 tb371fc/tests/test_usb_reference.py --qemu "$QEMU" --out "$OUT/usb"
python3 tb371fc/tests/test_gcc_sm8250.py --qemu "$QEMU" --work-dir "$OUT/gcc" > "$OUT/gcc.json"
python3 tb371fc/tests/test_gcc_sm8250.py --qemu "$QEMU" --migration-only --work-dir "$OUT/gcc-migration" > "$OUT/gcc-migration.json"
```

The CI change is packaged separately against the observed live workflow
preimage, to preserve the canonical owner's existing integration-gate edits.
Check its preimage hash before applying it. The main source patch contains
no workflow edit.
