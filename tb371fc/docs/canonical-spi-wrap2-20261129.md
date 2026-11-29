# Canonical wrapper 2 SPI addon

This is an isolated delta on canonical component commit
`1553a0b5bc9fa616cc391e5ddea7a26b9028f6f0`, whose binary passed 177 affected
component checks. It preserves the f00f44 UFS retention/provider implementation,
canonical SDCC2, GI21/GI22 topology and native-SE4 alias, GIF3 battery profile,
and EUD read-only behavior.

The explicit `geni-spi-reference=on` device is wrapper 2 SE0 at `0x880000`,
interrupt SPI 373, QOM child `/machine/geni-spi-wrap2-s0`. The pinned vendor
clock binding IDs are 120/136/137, corresponding to the GCC provider indices
119/135/136 and wrapper 2 clock names. The clock votes are register `0x52010`
bits 4/2/1, and reset 26 is register `0x1e000`. The board profile is 2 and rejects
the earlier diagnostic wrapper 1 wiring. The default remains off.

Wrapper 2 AHB parents and the documented wrapper version register are available
with SPI alone. Reset 26 has one GPIO owner and a shared fanout to enabled
wrapper 2 I2C engines and SPI. The canonical descriptor table and its accessor
are unchanged. The new device is prepared before GCC and realized immediately
after the existing canonical SDCC2 init call.

The controller is the reviewed source02 implementation, SHA256
`ba166f46f214b2587712fb00993217283356a7c3de738dc6de17f56bd8a36eb5`.
It provides bounded eight-bit FIFO transfers, IRQ/cancel/reset behavior, an
empty pulled-high MISO bus and internal loopback. It does not provide a Novatek
identity, firmware, touch samples, DMA transfers or GSI events. Unsupported
formats/transfers fail through the actual controller status. Idle migration
is validated, with active/held/unconsumed transactions rejected.

The independent consumer fixture is source02 SHA256
`c419e521fdca0a0b94fa16342cad674376b7b499a6375fb19bbb82d142e0e8e3`.
Its pinned public sources include the Lenovo clock binding, GCC definitions,
SPI driver and GENI helper at commit
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`. The root-owned diagnostic build07
passed SPI 13, GENI 11 and MM8013 3 checks with binary
`b399159594c988fc75e3292b410690b88d53c95b2955ee2f4bccea86ee92b01c`.
That result qualifies the diagnostic lineage; this canonical addon requires
its own incremental build and affected checks before claiming qualification.

No original disk or native guest is part of the addon integration check.

## Executed canonical qualification

The isolated canonical addon subsequently compiled and passed SPI 13,
canonical GENI 76, and SPI-on MM8013 3 checks (92 total) on binary SHA-256
`9129fd6777b3f36a7340f2fdbae0945901c1848cd55533e8125d88ef29d6c382`.
The failed first include recipe, corrected second build, complete raw checks
and process cleanup are preserved under
`docs/evidence/2026-11-29/canonical-spi-11e00`. No original guest was launched.
The parent 177-check result applies to its separate exact binary.
