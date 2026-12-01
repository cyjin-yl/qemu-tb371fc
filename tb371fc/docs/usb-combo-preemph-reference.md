> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# Combo USB PHY TX pre-emphasis registers

The original six-LUN Android run `stock02` advanced past primary USB GDSC
retention and SPSS probing, then read physical address `0x088e9308` from
`msm_ssphy_qmp_init+0x4a0`. The combo PHY has base `0x088e8000`; the missing
word is TXA_PRE_EMPH at offset `0x1308`. The fixed Lenovo binding header also
names the corresponding TXB word at `0x1708`.

The minimal integration patch is
[`usb-combo-preemph-reference.patch`](../patches/usb-combo-preemph-reference.patch).
It adds exactly these two offsets to the existing sparse combo-PHY register
contract and adds their focused validation and migration coverage. It applies
cleanly to the separate canonical integration tree. Its full08 base hashes,
source pin, canonical preimage hashes and qualified evidence are recorded in
[`usb-combo-preemph-reference.json`](../data/usb-combo-preemph-reference.json).
The pending bulk USB source is maintained by the canonical integration owner;
this patch preserves that source rather than replacing it with another copy.

Both controls retain byte-wide digital settings under the existing SS PHY
write/reset policy. Tuning alone does not signal PLL lock or produce a pipe
clock. The required initialization recipe, clocks, reset and power sequencing
continue to determine readiness. Unknown neighboring words and writes above
one byte remain rejected. The secondary UNI six-bit policy in the qualified
full08 candidate is unchanged; the patch does not modify that policy in the
integration target.

The qualified combined binary has SHA-256
`1cc2fe653ae14535b75465b5de5e933fb43d8ee016216422043da89ccde6e79f`.
All **46 USB checks pass**, including independent lane storage, reset, rejected
neighbors and wide writes, absent readiness before the complete recipe,
clock-loss behavior, and preservation of both words through a real QEMU
migration stream. Existing PMIC, DMA, dual-controller and negative migration
checks also pass. These are compiled qtest device transactions, not a claim
of physical USB signal quality or completed Android boot.
