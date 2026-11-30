# Native SQE draw verification evidence — 2026-11-30

This archive preserves the isolated native003 verification of the original
A650 CP_DRAW_INDX_OFFSET handler. It is not the later root integration build.

The input firmware is external and is not included. Its SHA256 is
b4c27420fd6a5c6b511b254cc0fad8cdd40eea38ceb3418f895a1084f4460487.
The tested binary is /work/sqe-draw-1130/qemu-native003; SHA256:
f445655d64e17d2f2896a433a9a2fb278961d7c627b4f6c45058acbd5eca7603.

All compilation and execution occurred in the doesvm CT102
qemu-tb371fc-dev development container, in tmux sqe-draw-1130:0.0.
No original-owner or root integration source was modified.

## Contents

- verification-summary.json: original combined result metadata.
- build-result.json and build-and-test-commands.json: all ten verification
  steps and their exact compiler/link/test arguments.
- source-manifest.json: the three frozen production file SHA256 values.
- dependency-audit.json: read-only ninja dependency/actual-link-target audit.
- standalone/: existing native SQE and new tagged-register C test output.
- original-double/readwrite/: two original-handler draws, exact target bytes,
  full completion/IRQ/busy counters, and QEMU log.
- original-double/readonly/: real SMMU write failure, unchanged target bytes,
  preserved queued descriptor, and fault log.
- original-label/readwrite/: two original-handler draws with an explicitly
  recorded bootstrap initialization of control 0x16b=1, proving the existing
  LABEL branch without modifying its handler instructions.
- frontend/: summary and the eight individual device ordering/error cases,
  with their actual QEMU logs.

The three native results include input firmware SHA, actual diagnostic
instruction-image SHA, and diagnostic bootstrap DWORDs. Default bootstrap
does not set 0x16b. The LABEL case is branch-coverage initialization, not stock
secure-startup evidence.

Every build/test step succeeded. The default double draw executed 52 native
IR3 instructions and wrote 32 color bytes; the complete guarded target matched.
The read-only case completed no draw and wrote no color bytes. The explicitly
tracked LABEL case recorded one rollover and zero cache-flush events.

QEMU logs and command arrays preserve the original absolute run paths for
provenance; archived payloads are the adjacent files listed here. There are no
credentials or firmware blobs in this archive.

QEMU logs are stored as qemu.log.gz, losslessly compressed with mtime=0.
log-archives.json records each uncompressed SHA256 and byte count. No log
whitespace or other content was normalized. The original uncompressed run
logs and the raw evidence copies are retained in the isolated workspace.
