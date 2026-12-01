# UFS ICE diagnostic register contract

This extends the opt-in digital ICE reference with the complete diagnostic
sequence used by the pinned Lenovo `crypto_qti_debug()` implementation. It
does not change encryption admission, capability discovery, BIST, key handling,
PHY readiness, clock voting, or UIC error completion.

## Pinned source

Both files are from
[`tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1):

- [`drivers/soc/qcom/crypto-qti-common.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/crypto-qti-common.c),
  Git blob `51a4a9beb10c1c1e8e9ab7b8d0fe87cef098b49b`, defines the 49-word
  diagnostic read list and the 31 test-bus selector writes.
- [`drivers/soc/qcom/crypto-qti-ice-regs.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/crypto-qti-ice-regs.h),
  Git blob `38e5c3543c016aad6f8554b0ede02fd8669990f9`, supplies the offsets.

## Read and write behavior

The existing VERSION, FUSE, IRQ status/mask, BIST and ADVANCED_CONTROL words
retain their previous behavior. In particular, BIST and the interrupt mask
report the live digital model state; reading the error dump cannot complete a
failed BIST or enable an encryption request.

The additional read-only words are CONTROL (`0x0000`), RESET (`0x0004`), five
PARAMETERS (`0x0014..0x0024`), INVALID_CCFG_ERR_STTS (`0x0030`), IRQ_CLR
readback (`0x0048`), four error syndromes (`0x0050..0x005c`), BYPASS_STATUS
(`0x0074`), ENDIAN_SWAP (`0x1004`), and the two fourteen-word counter banks
(`0x1100..0x1134`, `0x1200..0x1234`). These exact words return explicitly
inactive zero observations and log that reference behavior. The model has no
silicon parameter, counter or syndrome producer. Zero is not a physical
register sample or evidence that an earlier UFS or crypto request succeeded.
The virtual engine has no global bypass path for a rejected crypto request.

TEST_BUS_CONTROL (`0x1010`) stores and returns the selector. Its supported
values are zero, `(bus << 28) | 1` for bus 0 through 15 except 13, and
`0xd0000001 | (stream << 16)` for stream 0 through 15. These are exactly the
31 enabled selections made by the driver, plus the reset/disabled value.
Other values are rejected atomically. TEST_BUS_REG (`0x1014`) reads zero
because no internal test-bus producer is connected; it exposes no key data.

All accesses remain aligned 32-bit operations behind the existing crypto
profile and host-accessibility checks. Writes to the added read-only words,
unknown offsets, reserved selector bits and unsupported access sizes remain
errors. No surrounding window is made read-as-zero.

## Reset and migration

A cold power loss, block reset or machine reset clears the test-bus selector.
Qualified idle retention preserves it, as it preserves the existing ICE
digital controls. HCE disable alone leaves the independent diagnostic mux
unchanged and still disables admission through the existing HCI contract.

The existing ICE and UFS version-1 migration layouts remain unchanged. A
nonzero selector adds the optional `qcom-sm8250-ufs/ice-debug` subsection with
one big-endian uint32. An old stream or a zero selector has no subsection;
pre-load initializes the value to zero. Duplicate, zero-valued, disabled-ICE,
invalid-selector and inconsistent cold/off incoming states are rejected before
resume. Keys, key staging bytes, counters and test-bus data are not serialized.

## Observed failure and scope

The unchanged-device-input full12 run reached Android first-stage init and
then failed during a UFS Hibern8 exit. The controller had retained its HCE,
request lists and protocol state. Its error dump reached `crypto_qti_debug()`
and faulted on the formerly unsupported ICE CONTROL read at offset zero.
That diagnostic abort was secondary to the UFS error. The saved fatal clock
snapshot separately showed qref at zero while XO, PHY AUX and the host clocks
had resumed. This implementation does not override or hide that missing
clock qualification. The frozen full13 candidate passed all 27 focused diagnostic checks and all
26 existing ICE reference checks. The focused suite covers all 49 dump words,
31 selectors, eight invalid selector classes, functional BIST/IRQ/ADV state,
reset and retained-power behavior, real migration and five malformed incoming
states. The initial focused run had a fixture-only error: the disabled profile
intentionally reports VERSION `0xff000000`, FUSE 1 and busy BIST, rather than
zero VERSION. Correcting that expectation required no model or binary change.
The raw failed attempt is retained.

Full13 binary SHA-256 is
`9f8def13677d8d6a1399a9e193952cecd24f33e62d4857ef4e77702631cf03de`;
source tree is `19dc6bb7a87e78332c2bf05666577b1f4fa5e327`. The final
diagnostic fixture SHA-256 is
`2e15ef1683a2a3205a1cad720368bee09216c4c8bf63282250a62ab6c894c970`.
The 27-check result SHA-256 is
`177e8c1b5d54a66ab86f2b032e79410d6cca3402e6b4da99bffb83e46f1a1e22`.
See [the runtime evidence](../evidence/ufs-ice-debug-runtime.json). These are
component results. The separate full13 native attempt encountered an earlier
battery-driver failure and did not independently validate the complete ICE
dump in that boot.
