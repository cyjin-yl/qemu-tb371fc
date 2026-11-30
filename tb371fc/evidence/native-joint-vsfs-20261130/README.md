# Physical A650 joint VS/FS capture and independent review

The TB371FC capture at **2026-11-30 02:40:37 UTC** executed twelve vendor GLES draws: six source-program cases followed by the same six cases after program-binary reload. This directory preserves the original readbacks and a separate validation against the exact Python reference committed in `63ae197fbc02f070bf914dab8314bfb761727c09`.

The capture used a native C port under Android shell UID 2000. Its executable SHA-256 is recorded in `manifest.json`; root access was unnecessary. The archived vertex and fragment shader sources are byte-identical to the reference probe, whose SHA-256 is `6b4cc5cde8e3a812338d887f1aae78673bc679a6a05c66210243a8a71ca2d5dc`.

## Observed results

| Case | Covered pixels in each draw | Maximum float error |
| --- | ---: | ---: |
| identity | 28 | 0 |
| vertex_transform | 6 | 0 |
| varying_inputs | 28 | 0 |
| fragment_uniforms | 28 | 0 |
| combined_reflection | 10 | 0 |
| perspective_w | 28 | 5.960464477539063e-8 |

The independent review passes all twelve cases and 108 checks:

- Vertex input bytes and transform-feedback outputs match the analytic reference exactly.
- RGBA8 bytes match exactly, including untouched background pixels.
- Float output error stays within the reference tolerance of `2^-20`.
- The distinct float and integer MRT attachments agree bit-for-bit after reversing their component permutations.
- All thirty corresponding source-program and binary-reload files are byte-identical.

The saved program binaries themselves have different sizes (2,111 and 17,356 bytes). The comparison concerns their observed shader outputs; the archive retains both binaries.

## Reproduce the independent review

From the repository root:

```sh
python3 tb371fc/evidence/native-joint-vsfs-20261130/revalidate.py
```

The script verifies the archive and each member against `manifest.json`, checks the exact reference source, and validates the original readbacks in a temporary directory. It can write a fresh report with `--out /path/to/review.json`. This command does not access or execute a physical GPU.

`native-capture.tar.gz` contains 69 explicitly selected files: the twelve draws' vertex inputs, transform feedback and three MRT outputs, shader sources, renderer/driver identification, original result, and the two program binaries. These binaries contain the authored GLSL program. No SQE/GMU firmware, credentials, transport keys or device serial is included.

## Native runner source association

The repository fixture [adreno-a650-joint-capture.json](../../tests/fixtures/adreno-a650-joint-capture.json) records the same capture-runner executable SHA-256, `86ce5e855acd3ae7360499198a6b5a444d9141d87d33c4da12bfda53fabface8`, together with source SHA-256 `4156f26920ae9082823f1364679a5e2a4450d7145127b6e1a49ea876794fb16e`. The actual [vsfs_native.c](../../tests/native-a650-joint/vsfs_native.c) bytes at commit `1b1100449a5d44bf2ea97b21d8a2d05904d7e56a` independently hash to that source value. The fixture also records the same Python-reference hash used here.

[source-association.json](source-association.json) preserves this exact association and the Git object identities. The native directory has a build example; a complete historical compiler/toolchain/header receipt was not found in the checked directory. Reproducibility of the compiled runner remains unverified. This source check performed no compilation or additional physical draw. The 69-file capture archive remains unchanged and does not itself contain the C sources.

## Scope

This is bounded physical Adreno 650 vendor-GLES evidence, including varying interpolation, unequal clip W and program-binary reload. The review preserves the original capture time and records its own validation time separately; it performed no additional physical draws.

The C port's executable hash identifies the original capture runner. Its source is not part of this bundle. The committed Python probe provides the exact shaders, inputs and oracle used for this independent verification.

The QEMU implementation has its own execution and memory-access tests. These twelve physical draws do not establish QEMU's complete VS/FS implementation, authenticated SQE startup, Android graphics startup, display scanout, general textures, or GPU performance.
