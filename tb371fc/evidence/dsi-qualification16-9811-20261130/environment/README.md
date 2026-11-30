# Qualification16b isolated environment

This is a runtime environment preparation record, not a component qualification result. No QEMU main, fixture, or OS guest was executed by these preflight containers. The fixed B16 build, original driver and all eight fixtures remain unchanged.

The selected clean SSD image already supplies Python 3.13.5, Git 2.47.3, host and AArch64 GCC 14.2.0, GNU binutils 2.44, and ASan/UBSan. Its sole QEMU linkage gap was libgcrypt.so.20. A separate fresh container made from the fixed clean d1f611 image supplied exactly libgcrypt.so.20 and its direct libgpg-error.so.0 dependency. Neither library came from the polluted development container. Provider metadata includes real paths, SONAME, NEEDED entries, package versions, sizes and SHA256; normal removal is recorded.

The final short-lived SSD probe bound both regular library files read-only at their standard system SONAME paths, with no LD_LIBRARY_PATH override. B10, B14 and B16 ldd returned zero with no missing dependencies. Actual mountinfo confirms read-only root, /work and both libraries. Compiler, binutils and sanitizer binary hashes are in environment.json and the original preflight receipt. Sanitizer option variables were absent. No leak check was suppressed.

The actual qualification will use a fresh --init container with four host CPUs, 4GiB memory, 6GiB memory+swap and a 768-task limit. /work remains read-only. Its one writable persistent mount is the exclusive new original-volume c16b parent at /work/c16b; the unchanged driver receives /work/c16b/r, which must not exist. Original dev can subsequently read the same raw result at /work/c16b/r/result.json. /tmp is private 512MiB tmpfs. Actual Python/QEMU processes inherit nice10 and IO2:7 from the inside-container entry.

The environment owner does not write or run the controller. qemu_devices owns the final controller/plan and runtime evidence. Root approval remains required before that one run. The original failed16a results remain failed, and native09 stays blocked until the actual eight-suite result and cleanup pass. No existing container is restarted, committed, exported, killed, or reconfigured.

Raw files are original bytes. The two unsuccessful image probes retain their real missing dependency findings. The final closure probe is a successful metadata/linker preflight; it is not a compiler execution, migration, or device-model test.
