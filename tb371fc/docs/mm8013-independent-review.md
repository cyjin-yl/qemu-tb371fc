> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# MM8013 independent original-consumer review

This review binds the opt-in reference-101 device and its GENI FIFO test to the actual TB371FC consumer. It does not claim that the synthetic reference values measure a physical battery or that a new guest boot has passed.

## Inputs

| Input | SHA-256 |
| --- | --- |
| Original prepared `kernel.bin`, 37,445,648 bytes | `ef9e7b5cdb9ef3c66977a04d6b6e21cf83e83f2f45476390c861827d1bb1cf0f` |
| Original prepared `full.dtb`, 973,052 bytes | `5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207` |
| Original `original-all.disasm`, 67,537 bytes | `347654b041a2695a7eb97609c2b70a8d98b0d7a231a8ff289832997addfcda24` |
| Linux MM8013 source, commit `865730eec5435ce40a5dc3c615077d04c8f95098` | `f9eac483c633b0dc130f1b0a6b7cc0e31b4c7b253740a911f35cb72fd4a2ecdd` |
| TB371FC GENI I2C source, commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1` | `3b9561a5ce7420da2102ce11f2a2e68eed16df3347d2b9fbe91770ef3f29b4a8` |
| TB371FC GENI header, same commit | `ff0313eaa597c87be8dc83fc7f9befc89ec0bdf26889f98aa1a5652ce980dff7` |

Primary public sources:

- [Linux MM8013 driver](https://raw.githubusercontent.com/torvalds/linux/865730eec5435ce40a5dc3c615077d04c8f95098/drivers/power/supply/mm8013.c).
- [TB371FC GENI I2C driver](https://raw.githubusercontent.com/tem423/android_kernel_lenovo_tb371fc/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/i2c/busses/i2c-qcom-geni.c).
- [TB371FC GENI header](https://raw.githubusercontent.com/tem423/android_kernel_lenovo_tb371fc/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/linux/qcom-geni-se.h).
- [Linux SMBus protocol documentation](https://docs.kernel.org/i2c/smbus-protocol.html).

The accompanying `mm8013-original-function-pins.json` records 22 original disassembly blocks, original addresses, lengths and hashes. Every displayed instruction word was independently compared with the original Image at virtual-address base `0xffffff8008080000`. Extents include a trailing alignment NOP where present; they are explicitly the exported disassembly blocks.

A direct FDT token walk found `/soc/i2c@98c000/mitsumi,mm8013@55`, compatible `mitsumi,mm8013c06`, address `0x55`, status `ok`. Its parent has register base `0x98c000`, size `0x4000`, status `ok`. The emulator routes this instance to GENI SE3.

## Original probe and control identity

Original `mm8013_probe` at `0xffffff8008beb478` allocates a 160-byte object and publishes it at global `0xffffff800a4f4b28` before its first I2C operation. It writes word `0x0008` to command `0x00`, waits 4 ms and reads the response. The error branch frees the object without clearing that global. Later `hq_batt_id_get` loads the global and dereferences it. This independently supports the observed failed-probe/use-after-free diagnosis.

The original battery-ID helper accepts responses `0x0101` through `0x0103`. The pinned mainline driver explicitly defines ID `0x0101` and the same control command `0x0008`. Reference-101 therefore has a concrete identity source. Its response must remain zero until a valid complete control write commits; no guessed ID or universal acknowledgment is justified.

## Original register consumers

The following are normal-success helper paths decoded from the original Image. The emulated registers hold raw 16-bit words; conversions below belong to the consumer.

| Command | Original helper behavior |
| --- | --- |
| `0x00` | Control write `0x0008`, 4 ms delay, then read ID. |
| `0x06` | Temperature: raw minus 2731. |
| `0x08` | Voltage: raw multiplied by 1000. |
| `0x0c` | Nominal capacity: raw passthrough. |
| `0x12` | Full-charge-capacity helper: raw above 10000 has 10000 subtracted. |
| `0x14` | Current: signed 16-bit raw multiplied by 1000, without sign inversion. |
| `0x16` | Time-to-empty helper: raw passthrough; no multiplication by 60 is present. |
| `0x2a` | Cycle helper accepts nonnegative signed values; a high-bit value follows the cached-value fallback. |
| `0x2c` | State of charge: raw capped at 100. |
| `0x2e` | State of health: raw passthrough. |
| `0x30` | Charge-voltage setter divides signed input by 1000, truncating toward zero, and writes a word; getter multiplies the raw word by 1000. No clamp is visible. |
| `0x3c` | Design-capacity helper: raw passthrough. |

The original stock full-capacity command is **0x12**, while the pinned mainline source uses **0x0e**. The original current helper also differs from mainline's sign convention. The original `get_property` full/design branches perform their register reads but return the constant 10,200,000; exported helpers have the transformations listed above. These differences must not be erased by treating mainline as byte-identical to stock.

The reference profile exposes a full 16-bit writable `0x30` latch, initially 4200. Tests check zero, `0x1234`, `0x8001`, and `0xffff`; they deliberately impose no unsupported voltage clamp. Profile current zero avoids inventing a charging-direction measurement.

## Wire protocol and FIFO ordering

SMBus Word Data is little-endian: a write is command, low byte, high byte, STOP; a read is command write, repeated START, low byte, high byte, master NACK, STOP. A command-only write with STOP must not leave an implicit selection for a later unrelated read.

The pinned vendor driver uses FIFO for messages of at most 32 bytes. It launches M_CMD before enabling TX watermark. Its ISR reads M_STATUS, RX_STATUS, DMA TX status, DMA RX status, then DMA mode. For TX watermark it packs bytes into a little-endian 32-bit FIFO word, disables watermark after the final byte, and clears the old interrupt snapshot. Command completion is observed subsequently. RX and DONE may coexist; the ISR drains the receive FIFO before clearing status. STOP_STRETCH is bit 2 and is set for all but the last message.

The independent fixture follows this ordering instead of pre-filling TX FIFO. It additionally checks the declared receive metadata: LAST bit 31, valid-byte count in bits 30:28, and word count. The original ISR relies on the requested byte count while draining; the metadata checks are an explicit controller contract check.

Writes commit only when a complete three-byte word reaches a normal STOP. Half writes, fourth-byte overflow, invalid control values, writes to read-only commands, repeated START in a partial/complete write, and cancellation must not commit. Address changes during a held transfer must be checked explicitly because QEMU's I2C core can otherwise retain the previous slave.

## Reviewed implementation and verification scope

Independent static review found no probe-path blocker in these versions:

- `hw/i2c/mm8013.c`: `c7e4c307cad00cede24df07903f1f27b21b56efc1e97badc1fbe2cc6ae7fa4be`.
- `hw/misc/qcom-sm8250-geni-i2c.c`: `de1602fd7e76a7e6c41383418cf5e9cec7990a491cb7a50240db77afa8103315`. The integration owner subsequently reported a description-line wrapping change only; the ready integration manifest is authoritative for final source hashes.

Ready independent fixture:

```sh
python3 tb371fc/tests/test_mm8013_boundaries.py \
  --qemu /path/to/build04/qemu-system-aarch64 \
  --out /path/to/fresh-result-directory
```

Fixture SHA-256: `ab7660deba34aaf7bd2d80ab10f4a57f4f7d69acfa40362c286477e05acd3f68`.

It starts three owned QTest processes: a default-off empty-bus case, the opt-in reference-101 case, and an idle-migration receiver. It covers the original probe transaction, register words, byte order, negative addressing/command/write cases, cancellation and IRQ clearing, held-bus address rejection, two busy migration refusals and one idle migration transfer. Child cleanup records are retained. It does not run guest CPUs.

At handoff, the fixture passed Python syntax compilation; runtime execution belongs to the parent's single build04 gate. No QTest success, guest success, physical-battery fidelity, or unsupported active-transaction migration is claimed by this review.
