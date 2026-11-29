<!--
SPDX-License-Identifier: GPL-2.0-or-later
-->

# GDSC initialization used by Linux 6.12

## Failure and source boundary

The PR74 development board run reached PSCI CPU idle domain initialization,
then failed in `gpu_cc_sm8250_probe -> qcom_cc_really_probe -> gdsc_register`.
Its faulting 32-bit write to GPU CX GDSCR at `0x03d9106c` carried
`0x00282001`. The model rejected supported wait fields as unknown bits.
This run used diagnostic Image SHA-256
`b3afbda5791c34553cb9ccd94a6e4df72cc3edf703d55d1dadcd8b7e5ae69a86`;
it was not a completed userspace boot or the later full-kernel acceptance run.
The saved x3 value is not evidence of an earlier register read.

Primary driver sources are pinned to Linux v6.12.114:

- [gdsc.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/gdsc.c):
  `gdsc_init`, `gdsc_check_status`, and `gdsc_update_collapse_bit`.
- [gpucc-sm8250.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/gpucc-sm8250.c):
  CX `gdscr=0x106c`, `gds_hw_ctrl=0x1540`, `VOTABLE`; GX
  `gdscr=0x100c`, `POLL_CFG_GDSCR`, clamp/reset at `0x1508`.
- [camcc-sm8250.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/camcc-sm8250.c):
  all six camera descriptors use `POLL_CFG_GDSCR`.
- [dispcc-sm8250.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/dispcc-sm8250.c)
  and [videocc-sm8250.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/videocc-sm8250.c):
  direct GDSCR power polling and their wait values.

The exact diagnostic and full-build driver copies were independently compared.
The common gdsc.c is 15,565 bytes, SHA-256
`8446bd9f49c4e2f1b49dd614b399e25fe0eec532bb92cc0b5fd039041542dee5`;
gpucc-sm8250.c is 8,272 bytes, SHA-256
`d51151ae5ac359a24e809fe4aea17b1d7fce55f809e813af52afe6f582a305ee`.

## Stored wait configuration

| GDSCR field | Mask | Default Linux value |
| --- | --- | --- |
| CLK_DIS_WAIT, bits 15:12 | `0x0000f000` | 2 |
| EN_FEW_WAIT, bits 19:16 | `0x000f0000` | 8 |
| EN_REST_WAIT, bits 23:20 | `0x00f00000` | 2 |

`gdsc_init` reads GDSCR, clears mask `0x00fff006`, and inserts
`0x00282000`. It clears HW_CONTROL/SW_OVERRIDE and sets the three wait
fields; it preserves SW_COLLAPSE, retention, and a carried read-only power bit.
With the explicit cold reference control equal to 1, the actual write is
`0x00282001`. It is a configuration update to an already-collapsed domain.
MDSS overrides the waits to rest/few/clock = 2/2/15, giving `0x0022f000`.

All six existing GDSC model types now store the complete fields in their
existing control word. The CX control mask is `0x00fff801`; GX, camera,
MDSS, NPU and VIDEO use common mask `0x00fff803`, with each existing
domain-specific HW_CONTROL restriction still applied. These fields do not
provide a rail, introduce a vote, validate an unknown provider, or imply
physical timing. CX retains its configured `transition-ns`, including an
already-pending absolute deadline. The other models retain their existing
synchronous digital predicates. Protocol reset clears the added fields.

NPU receives the same bounded control-field support because its GDSCR uses the
same register protocol. This is not a claim that a mainline SM8250 NPU driver
was exercised in this run; its strict and explicit pending-read profiles remain
distinct. Unsupported bit24, SW_OVERRIDE, invalid widths and other reserved
bits continue to fail atomically at the individual device-transaction boundary.

## Completion status owned by GDSC

Linux's `POLL_CFG_GDSCR` selects a read at GDSCR + 4. It checks bit16 for
power-up complete and bit15 for power-down complete. These are status fields in
CFG_GDSCR; the same bit positions in GDSCR are unrelated wait configuration.

| Owner | GDSCR | CFG_GDSCR |
| --- | --- | --- |
| GPU GX | `0x03d9100c` | `0x03d91010` |
| Camera BPS | `0x0ad07004` | `0x0ad07008` |
| Camera IPE | `0x0ad08004` | `0x0ad08008` |
| Camera SBI | `0x0ad09004` | `0x0ad09008` |
| Camera IFE0 | `0x0ad0a004` | `0x0ad0a008` |
| Camera IFE1 | `0x0ad0b004` | `0x0ad0b008` |
| Camera TITAN_TOP | `0x0ad0c144` | `0x0ad0c148` |

GX gains one separate four-byte window. Camera retains six mappings, each
containing exactly two four-byte words, for 48 mapped bytes and 12 registers.
These addresses remain excluded from the sparse GPUCC/CAMCC owners.

CFG reads derive from the same existing qualified power predicate: known-on
returns `0x10000`, known-off returns `0x8000`, and unknown or disabled
reads fail. All writes fail without changing control or provider state. There
is no new stored status, reset assumption, firmware response, or synthetic
success bit. CX continues to use its separate bit31 status at `0x03d91540`;
MDSS and VIDEO continue to poll their control's bit31.

Camera's vendor-reference hardware-mode policy still permits BPS/IPE only.
The mainline SBI descriptor's HW_CTRL behavior is a separate remaining mode
contract; this change does not silently enable an unmodeled hardware requester.

## State and migration

The fields live in the existing serialized control word; no VMState field or
version is added. Camera/MDSS/NPU/VIDEO already serialize a static control mask
with `VMSTATE_UINT32_EQUAL`; the updated mask rejects an incompatible old
contract in either direction. Camera's existing mapped-byte identity also
changes from 24 to 48 and rejects the older geometry. Its six-domain payload
remains exactly 194 bytes; MDSS/NPU remain 64 bytes and VIDEO 142 bytes.
GX/CX retain their prior configuration checks, and an old destination rejects
control words containing the new wait bits via its old control mask. These
source-level compatibility statements are not executed cross-version results.

## Focused validation

The existing real-QTest suites are extended within their existing cases:

- GPU CX (26): cold `R=1 -> W=0x282001 -> R -> status=0), external-power
  RMW carrying bit31, subsequent VOTABLE vote, configuration-only deadline
  stability, reset, and timing readback in process migrations.
- GPU GX (37): the same cold control RMW followed by CFG polling, on/off and
  unknown completion readback, rejected CFG writes, disabled-reference errors,
  reset and migrated derived status.
- Camera (29): all six Linux initialization sequences and CFG views, strict
  status writes/unknown reads, exact eight-byte geometry, boundary accesses,
  and full-control migration without MMIO repair.
- MDSS (20), NPU strict (21), NPU pending (26), and VIDEO (22):
  wait-field storage and readback through their existing control, reset,
  provider and migration tests; old bit16 rejection cases move to the still
  reserved bit24.

The component and migration counts are not increased to hide changed cases.
The component tests use QTest transactions against compiled QEMU, real QMP
process migrations and existing stream checks; there is no alternate emulated
test implementation. Source preparation and Python syntax checks alone do not
claim those runtime cases passed. Required execution is the seven GDSC gates,
their existing neighboring GPUCC/CAMCC/DISPCC/VIDEOCC ownership and migration
gates, and the full aggregate gate with the unchanged strict failure policy,
followed by a fresh native run using the qualified binary and bound inputs.
