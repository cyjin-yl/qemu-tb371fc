# Mainline integration: GENI, endpoint and captured-driver qualification

All four suites passed against the same complete CI binary, SHA-256
`db898f9bd12cc49e1767c5bb28871f9b2103630f7acdcc42e38f2a95dd6741d7`.
The CI checkout `0edc2b0a` has the same tree as PR head `1b110044`;
[source and artifact binding](../mainline-core-20261130/ci-source-binding.json)
records that provenance. These runs remain attached to that exact freeze.
The later c57e4294 production merge adds the separately qualified legacy DSI
software-reset policy. It requires its own build and integration acceptance;
these earlier raw reports are not relabeled as executions of that later binary.

| Suite | Executed result | Scope |
|---|---:|---|
| GENI empty bus | 76/76 | Native enabled topology, FIFO/DMA address rejection, clocks/resets, normal migration and malformed/profile rejection matrix |
| MM8013 | 20/20 | Word transport, translated DMA and unmodified idle/active state streams |
| DIO4480 | 11/11 | Explicit power handoff, digital USB2/SBU route controls, negative accesses, SID 0x63 DMA and migration |
| Captured-driver VS/FS | 19/19 | Actual QEMU execution of captured shader programs, constant/register limits, clipping and DMA access failures |

[Qualification](qualification.json) contains every named verdict and the
binary, script, fixture and firmware digest bindings. The raw JSON reports
are retained without edits; large reports are gzip-compressed with their
original JSON digest in [the manifest](manifest.json). All scoped inputs and
the QEMU binary were unchanged after the run.

These are emulator component tests. They do not rerun physical drawing,
complete Android display, analog switching, or native Linux boot. The GPU
runner reads an already present SQE image with the fixed digest asserted by
the committed test. No firmware bytes are included here. The DIO Linux
probe and the paired idle-stall observation remain separate evidence.

## Separate CI workflow count correction

[The DWC3 debug receipt](ci-dwc3-debug.json) preserves the later CI run's
48 successful named checks and all expected process exits. That run built
its own binary, whose digest is recorded in the receipt; it is not folded
into the four-suite binary qualification above. The job failed after the
test passed because its workflow assertion still expected 46 checks.
Only that exact assertion is corrected to 48. The separate USB reference
suite continues to require its independently verified 46 checks.
