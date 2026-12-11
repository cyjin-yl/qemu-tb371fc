# PS5169 digital handoff reference

This optional endpoint connects the Linux TB371FC PS5169 candidate to actual
GENI SE9 byte transactions. It models a small digital register interface. It
does not model USB or DP signals, AUX electrical behavior, cable detection,
link training, regulator wiring, or an observed silicon reset image.

## Evidence and explicit inputs

The 2026-11-30 read-only Android observation binds `hq_redriver@28` under
I2C controller `0xa84000` to `ssusb redriver hq`. Android numbered that adapter
3; the corresponding mainline hardware instance is SE9. The retrieved physical
FDT was originally exported on 2026-11-29, not recaptured live on November 30.
Its SHA-256 is
`5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`.
Neither that DT nor the permitted current sysfs reads establish the supply,
reset connection, EQ values, or revision bytes.

The register addresses and expected ID 0x6987 follow the
[Linux candidate in PR46](https://github.com/cyjin-yl/TB371FC-6.12/pull/46)
and retained R207 diagnostic source. There is no guessed board revision:
the caller supplies all 256 handoff bytes, including 0xae/0xaf, in an ordinary
file. The test deliberately uses synthetic revision **0xbeef**.

Selection requires all three explicit inputs:

```text
-machine tb371fc,ps5169-reference=on
-global ps5169-reference.handoff-file=/absolute/path/handoff.bin
-global ps5169-reference.firmware-powered=on
```

The machine option defaults off. An attached endpoint without explicit power
NACKs its address, including when a handoff file is present. Power without a
valid handoff file is rejected. The handoff file must be exactly 256 bytes and
contain ID bytes 0x87, 0x69 at 0xac, 0xad. Its path can differ after migration;
its bytes and initial power policy must match.

## Register and transport behavior

| Registers | Digital operation |
| --- | --- |
| 0x40 | Route byte |
| 0x50, 0x51, 0x52, 0x54, 0x5d, 0x5e, 0x77, 0x78 | EQ bytes |
| 0x5c | Gain byte |
| 0x8d, 0x90 | LFPS bytes |
| 0x9f, 0xa0, 0xa1 | AUX polarity, AUX monitoring and HPD bytes |
| 0xac–0xaf | Read-only ID and caller-provided revision |

Transactions accept a register pointer and at most one write byte, or one to
two sequential read bytes. Unsupported pointers, writes to ID/revision,
overlong writes and other slave addresses fail. The accepted first byte of an
overlong write remains written; the rejected extra byte is not applied.

The GENI profile is GI26 (`0x47493236`) on SE9 at 0xa84000. It uses the existing
clock-driven FIFO and SE-DMA transport, real I2C start/send/receive callbacks,
and wrapper-1 SMMU SID **0x43**. The endpoint qualifies each receive byte before
QEMU's I2C callback, whose return type cannot express failure. A read crossing
an unsupported register aborts with failure, without a fabricated byte or
successful completion. Existing empty-bus, MM8013 and KTZ profile identities
remain distinct. No public controller-state layout was changed.

A concrete model recovery defect was found by the new test: a read of 0xa1
followed by unsupported 0xa2 received one real byte, then left that partial
FIFO word invisible while its nonzero count blocked the next command. The
controller now marks already-received FIFO bytes LAST on terminal stop. It
keeps the failure status and does **not** set CMD_DONE. Draining the accepted
byte permits the next transaction. DMA byte counts and fault behavior are
unchanged. This is a defect observed in the QEMU model, not a claim that the
physical GENI controller has this bug.

The model does not assert an unknown physical reset pin on machine reset.
The explicit reference-power input can remove the virtual handoff, and a new
explicit assertion re-applies the provided byte image. Register state and
protocol state are migrated, with immutable fixture checks.

## Validation

Run the actual device and GENI transport test:

```sh
python3 tb371fc/tests/test_ps5169_reference.py \
  --qemu /absolute/path/qemu-system-aarch64 \
  --out /new/output/directory
```

The 2026-11-30 run passed **11 checks** in 7.220 seconds: unpowered and default-off
NACKs, repeated-start and combined ID/revision reads, route/AUX/HPD transitions,
tuning retention, invalid address/register/ID writes, overlong writes, the
partial FIFO recovery counterexample, power loss, exact guest-memory DMA
bytes through SID 0x43, and matching-fixture migration. Every created child
was waited and reaped without forced cleanup. These are QTest transactions;
no guest CPU or physical link execution is implied by that result.

The private incremental build reused the completed KTZ build's unchanged
objects, compiled the two changed C units plus the new endpoint, and then
rebuilt the GENI unit for the recovery fix. Its SHA-256 is
`b51a07a0bdc4f34574637e44baa7501129240b9da6135a266b36bbece3f56b2c`.
The proposed source blobs exactly match the compiled/tested workspace.
The base for this change is PR99's merge `dccd7bd7` on
`tb371fc-verified-completeness-r2-9811`; it is not a statement that this work
has reached the repository's default branch.

A separate native TCG run used the matching Linux R7 Image, same-certificate
PS5169 module, a newly constructed 85-module diagnostic initramfs and the
candidate DT with four explicitly recorded QEMU bootloader handoff properties.
With diagnostic `clk_ignore_unused`, the real kernel accepted all five
supplier modules and PS5169 with `module.sig_enforce=1`, and reported:

```text
i2c 9-0028 name=tb371fc-ps5169 driver=../../../../../../../bus/i2c/drivers/ps5169
```

This is an observed driver-binding milestone under the explicit reference
profile. The first run stopped producing serial output at
`clk: Disabling unused clocks`. The second run reached the binding above, but
did not emit the diagnostic completion marker before its 180-second timeout.
Full diagnostic acceptance therefore remains **false**. The clock argument
is a diagnostic workaround, not a production clock fix. No physical boot,
physical USB/DP function, Fedora boot, or display completion is claimed.

The adjacent result JSON records artifact hashes, component checks and the
separate native observation without converting the latter into a full pass.

## Combined B16 qualification

The fixed PS merge `efbd6e1a5b1064568b001e89df6e36ee6529bc4b` is included in
the DSI/KTZ candidate source `dc52cafc008eeba1d3e1389970a3f7b6e8529d02`.
The [B16 component evidence](../evidence/dsi-qualification16-9811-20261130/README.md)
uses executable SHA-256
`d402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd` and
retains the unmodified original PS fixture and helper assertions. Attempt 16b
passed all eleven PS checks and all eight combined invocation verdicts.
Its [original PS result](../evidence/dsi-qualification16-9811-20261130/runtime/ps/result.json)
has SHA-256 `9f691118cec00b0c35509c069a51a1ed754502fc5b10b80b0f3a34a8975ce305`.
The workflow adds this same PS11 entry immediately after the KTZ component
entry; that wiring is distinct from a completed public CI result.

All five PS QEMU children have normal QMP quit/reap exit-0 receipts. The
synthetic 256-byte handoff, including revision `0xbeef`, has SHA-256
`076161a2387e62d3e9379734d0230d0ab0f77a9b7378d986a93b72e060cf593c`.
The matching-profile idle stream has SHA-256
`fcd3275c7b2eabb66d114c9f97e38a0e085ed8eb6475f8a27a8671a6dd270229`.
This covers the original fixture's actual idle restore, not additional active,
cross-profile or corrupted-stream scenarios. No physical handoff capture,
USB/DP/AUX electrical path, cable/partner, link training or panel was tested.

The earlier 16a combined attempt remains failed because its unrelated PLL
target hit a process-resource limit. Its PS result is retained under the old
attempt rather than substituted for the successful 16b rerun. The standalone
PS and diagnostic native observations above keep their original identities and
acceptance limits.

## Opt-in Round 8 stock-sequence profile (`ps5169-stock-seq=on`)

Read-only stock Android `4.19.157-perf+` kernel analysis on physical TB371FC
(`TB371FC-6.12` PR #68) extracted `ps5169_default_seq` (28 three-byte tuples)
and all 9 mode tables (`USB`, `USB_FLIP`, `USB_remove`, `DP`, `DP_FLIP`,
`DP_remove`, `USB_AND_DP`, `USB_AND_DP_FLIP`, `USB_AND_DP_remove`). To execute
the complete board init sequence **without altering the original `GI26`/`PS01`
register set, negative-pointer NACKs, or VMState wire format**, pass the
strictly default-off modifier:

```text
-machine tb371fc,ps5169-reference=on,ps5169-stock-seq=on
```

- GENI SE9 identity switches from `GI26` (`0x47493236`, `"ps5169-bus-v1"`) to
  `GI2E` (`0x47493245`, `"ps5169-stock-seq-bus-v1"`).
- Device identity switches from `PS01` (`0x50533031`) to `PS02` (`0x50533032`)
  with an optional VMState subsection `ps5169-reference/stock-seq` carrying
  `software-resets` (omitted when `ps5169-stock-seq=off`, keeping `PS01`
  streams bit-for-bit identical). Cross-profile `GI26 <-> GI2E` migrations are
  rejected in both directions.
- Enables the 16 additional stock registers: `0x04` (base idle `0x44`),
  `0x55..0x5b`, `0x5f..0x61`, `0x65..0x67`, `0x75` (EQ/gain/bias tuning), and
  `0x9d` (I2C soft reset: writing bit 7 `0x80` restores registers from the
  explicit caller-provided handoff fixture while preserving RO `0xac..0xaf`,
  latches `0x9d`, and increments `software-resets`; writing `0x00` releases).
- Validated by `tests/functional/aarch64/test_ps5169_stock_seq_reference.py`
  (8 AArch64 bare-metal TCG + VMState checks, JSON and TAP). No USB/DP
  electrical behavior or unverified silicon POR image is claimed.

## Guarded synthetic power inputs

The model-only launcher accepts exactly these two additional boolean properties,
using the canonical values `on` and `off`:

- `ps5169-reference.firmware-powered`
- `dio4480-reference.firmware-powered`

They declare software model inputs. They do not establish a measured board rail,
reset state, PS5169 revision or a physical Type-C/USB connection. Enabling PS5169 reference
power still requires an explicit, exactly 256-byte `handoff-file`; its
existing regular-file guard and the device's ID/size checks remain in force.
The DIO4480 property declares the model's settled-power reference condition.
Neither property changes the default-off policy or unpowered I2C NACK behavior.

The existing public fixture in `tb371fc/tests/test_ps5169_reference.py` and
`tests/functional/aarch64/test_ps5169_stock_seq_reference.py` generates byte
`i` as `(37 * i + 11) & 255`, then sets `0xac..0xaf` to
`87 69 ef be`. Its 256 bytes have SHA-256
`076161a2387e62d3e9379734d0230d0ab0f77a9b7378d986a93b72e060cf593c`.
Revision `0xbeef` is synthetic. Stock sequence tables do not establish the
remaining initial register bytes. A consumer must explicitly select this input,
retain its identity, validate the original regular-file argv with the guard,
and bind the verified private file descriptor before execution. The guard alone
does not prove that a consumer supplied or retained those bytes.

The ordinary launcher checks in `tb371fc/tests/test_model_only.py` exercise the
two approved property names and reject other names, noncanonical values and
pseudo-filesystem handoff paths. No new model reset, migration, register or
electrical behavior is introduced by this input allowance.
