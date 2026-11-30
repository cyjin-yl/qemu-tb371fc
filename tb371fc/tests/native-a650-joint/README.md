# Native A650 joint VS/FS and BARY.F
This change uses the new 2026-11-30 Android-shell capture: 6 input sets, each executed from source and again from the driver's saved program, 12 draws total. The pbuffer is 8x8 and the process runs as shell UID 2000. No root or physical flashing is involved.

The exact captured program is preserved with hashes. Its initial binary is a 4-byte length followed by zlib data; decompression equals the subsequently returned uncompressed program byte-for-byte. The VS and FS instruction streams are unmodified. Shader source, inputs, physical raw-output hashes, extraction offsets and numerical limits are recorded in fixtures/adreno-a650-joint-capture.json.

BARY.F now reads linked per-vertex values using the instruction input slot and register I/J pair. Repeat increments only the enabled source slot, reads the coordinate pair before destination writes, and releases input state only after a successful EI instruction. Missing/invalid/released data and unsupported encodings fail. The generic instruction transaction preserves the preceding register state on failed repeats, including counters and EI.

The joint test runs the real VS first, derives screen positions and perspective weights from its outputs, and runs the real FS. Captured TF/MRT bytes are expectations only. RGBA8 is byte-exact for all six cases. The first five cases also have exact float output words. The unequal-W case has 12 float words per register mode differing by at most 5.96046448e-08; this remains visible, with the original 2^-20 absolute limit and no increased tolerance. It is not a claim of bit-exact silicon interpolation for all values.

The later integration in this candidate also executes native VFD/VPC/RB MMIO through the original SQE handlers, including actual MRT0 DMA. See ../../docs/adreno-a650-joint-varyings.md for that result, its diagnostic bootstrap, dependency provenance and limits. Varying clipping, half/flat interpolation, textures and complete Android graphics remain separate work.

Compile/run the replay with C11, include/, qcom-adreno-ir3.c, test_adreno_ir3_joint.c, and -lm. Existing scalar, register-footprint and previous captured shader tests were run with -Wall -Wextra -Werror and UBSan.

The native-a650-joint directory contains the exact C probe and generated analytic inputs used for this capture. With an Android NDK compiler:
  aarch64-linux-android34-clang -O2 -ffixed-x18 vsfs_native.c -lEGL -lGLESv2 -lm -o vsfs-native-a650
Use a fresh writable output directory and an external 30-second timeout. android_start.c is only for the recorded GCC/manual-Bionic fallback; do not include it with NDK CRT objects. Device system/vendor shared libraries are not shipped here.
