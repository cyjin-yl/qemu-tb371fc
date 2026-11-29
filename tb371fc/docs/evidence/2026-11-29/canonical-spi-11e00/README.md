# Frozen canonical SPI wrapper 2 qualification

This directory preserves actual results for the isolated SPI addon on component
parent `1553a0b5bc9fa616cc391e5ddea7a26b9028f6f0`, itself based on canonical
`f00f44c446255e95389328fc4abd862515f7e67b`.

The binary SHA-256 is
`9129fd6777b3f36a7340f2fdbae0945901c1848cd55533e8125d88ef29d6c382`.
It passed 13 corrected wrapper 2 SPI groups, 76 canonical GI21/GI22 groups and
three MM8013 groups with SPI enabled. Every owned QEMU process was reaped; no
guest CPU or original disk was used. These 92 checks are separate from the
177 checks on the parent binary and are not a count of unique combined tests.

The initial compilation failure is preserved in `build01-result.json`.
Its missing quote-local board header was corrected by adding the frozen TU
parent include directory. No C source changed between the two attempts. The
successful second attempt compiled only the board and new SPI model and linked
the previously frozen canonical component objects. This was not a full clean
build; the public CI workflow remains the clean-build reproduction path.

The source manifest was created before compilation and truthfully retains its
historical `compiled: false`. This qualification manifest and exact build/test
receipts record the subsequent executed checks. Large raw JSON is losslessly
compressed with deterministic gzip. Its original hash and byte count remain in
the manifest and are checked by decompressing the stored file byte for byte.

PR85 now publicly contains the exact f00 base as an ancestor. Its 16 later
commits are not silently substituted for these inputs: they contain additional
USB/GCC/CI changes and have their own owner qualification. This handoff preserves
the exact reviewed f00 lineage, GI21/GI22 topology, GIF3 battery profile,
retention/provider semantics, SDCC2 and EUD behavior. It does not overwrite the
current canonical owner's branch and does not claim captured Android success.

The device and fixture use the pinned corrected vendor clock/reset contract:
wrap2_s0 plus wrapper 2 M/S AHB, GCC provider indices 119/135/136, reset 26,
vote register 0x52010 bits 4/2/1, and the explicit opt-in board profile 2.
See the source documentation for supported FIFO/IRQ/idle-migration scope and
unsupported DMA/GSI/touch-controller behavior.
