# Canonical component integration qualification

The isolated candidate built from canonical `f00f44c446255e95389328fc4abd862515f7e67b`
plus `canonical-components.patch` passes all six affected device test families.
The binary SHA-256 is
`04ed3db0ad3de8f31033dfdf1b8676346cf4a5b49b080d4e8ab057474cd92fe4`.

| Family | Passed checks |
| --- | ---: |
| MM8013 FIFO/SMBus and idle migration | 3 |
| Canonical GENI topology/default profiles/migration | 76 |
| SPSS explicit absent profile | 28 |
| USB reference and migration | 46 |
| GCC registers | 19 |
| GCC migration | 5 |
| Total | 177 |

The seven compiled units are the board, GCC, GENI I2C, USB, MM8013, SPSS utils
and I2C core. The canonical03 final link had omitted I2C core even though its
compile recipe existed; the derived build explicitly adds that object. The
remaining 1,145 objects and thin-archive members were frozen from coherent03.
The original source repository and build directory were not modified.

The first USB migration-negative case encountered an output-directory path
longer than the Unix socket limit. Its raw failed report remains retained.
All 34 ordinary USB cases had already passed. The same unchanged fixture's
12 migration cases then passed using `/work/cc11e-g2`; the ordinary cases and
previous MM8013/GENI/SPSS successes were reused, not rerun. No device-model
change or new binary was required for this harness correction.

Final source, fixture and binary hashes were unchanged. No owned QEMU process
remained. This is compiled device/QTest integration evidence; no original
kernel, root disk, six-LUN guest or native CPU boot was started by this
qualification. The earlier public stock03 evidence is a distinct run.

The detailed receipts, complete commands, exact source patch and binary hashes
are recorded in [qualified.json](evidence/2026-11-29/canonical-components/qualified.json).
The [integration note](canonical-components-20261129.md) describes the preserved
GI21/GI22 topology, distinct GIF3 profile and component provenance.
