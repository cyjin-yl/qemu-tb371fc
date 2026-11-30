# A650 VS/FS ABI review evidence

The companion review is [adreno-vsfs-abi-review.md](../../docs/adreno-vsfs-abi-review.md).
This package contains observations and reproducible review tools; it does not
replace the root C test or any production source.

- `footprint/`: the published baseline accepts full register counts 5, 6 and 0
  for a shader that writes through scalar register 20.
- `original-fixture-disasm/`: authoritative Mesa disassembly of the original
  hand-authored VS/FS bytes.
- `schedule/`: constrained NOP/SY fix, exact disassembly, C test receipt and
  deterministic fixture derivation. The patch is historical review material,
  not an instruction to overwrite later root changes.
- `parser/`: eight malformed-boundary rejections and three exact stage
  extraction checks. The unchanged decoder and capture are in the IR3 package.
- `root-review/`: identical eight-case C review before/after the no-VFD
  step-rate condition fix. The review uses the captured VS's complete active
  prefix and the scheduled hand-authored palette FS.
- `mesa-abi-sources.json`: precise Mesa 25.1.9 source hashes.
- `qemu-snapshot-reset-source.json`: evidence withdrawing the ordinary
  snapshot-load stale-constant hypothesis.
- `template-upgrade/` is delivered in the separate eight-file upgrade package;
  original physical manifests and pixel bytes remain unchanged.

`replay_review.py` rewrites only the recorded helper/include paths for an
explicit checkout and records compiler/source hashes. The default boundary
review requires the final raster implementation; the baseline-footprint mode
requires the published 167c7be checkout. Existing raw receipts retain their
original container paths. See the companion document for commands and scope.
