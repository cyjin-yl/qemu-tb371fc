# SDCC2 empty removable slot reference

Enable with `-M tb371fc,sdcc2-reference=on`. It defaults off. This is a digital
reference around QEMU's existing generic SDHCI controller, with no attached SD
card by default. It does not assert analog DLL lock, tuned sampling, a card response, data
transfer completion, or successful power acknowledgement.

Set `-M tb371fc,sdcc2-reference=on,sdcc2-drive=sd` to populate the slot
with an existing `-blockdev` node named `sd`. The drive property resolves
only a backend ID. The canonical launcher validates the block graph.
For a protected synthetic card use a raw `sd` block node with `read-only=on`
on both raw and file nodes. The socket reports write protection and CMD24,
CMD25 and CMD38 return R1 WP_VIOLATION even if a host ignores the switch.
The backend grants only consistent read access. SPI and eMMC still require
writable drives. Ejection drops the old permissions. Insertion negotiates
permissions for the new medium before publishing the socket switch, including
when the host defers insertion until the removal interrupt is acknowledged.
Run `python3 tb371fc/tests/test_sdcc2_media.py --qemu /absolute/new/qemu-system-aarch64`
to exercise both modes under guarded TCG with local QTest observations.
This does not exercise a guest driver.

## Source and wiring

The consumer is Lenovo kernel commit
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`,
`drivers/mmc/host/sdhci-msm.c` (SHA-256
`a060de4baf762a9e355364fc8c1f9817f5f4cb3b0bf5111c35461ca6cd5d009a`).
The captured node is `/soc/sdhci@8804000`, compatible
`qcom,sdhci-msm-v5`; the MCI-removed offset table defines the vendor registers.
The first observed fault was the driver's write of POR value `0xa1c` at
`0x0880420c`.

| Connection | Captured/vendor identity | QEMU connection |
| --- | --- | --- |
| Standard SDHCI | base 0x08804000, total aperture 0x1000 | generic bank 0x100 bytes |
| MCI-removed vendor controls | offsets 0x200 through 0x388, explicit register list | vendor bank at 0x08804100; all undefined offsets reject |
| Host / power IRQ | SPI 204 / 222, level high | two independent IRQ outputs |
| Interface clock | vendor GCC 138, gcc_sdcc2_ahb_clk, CBCR 0x14008 | generated GCC index 137, real branch-open input |
| Core clock | vendor GCC 139, gcc_sdcc2_apps_clk, CBCR 0x14004 | generated GCC index 138, real output frequency and gate |
| Controller reset | GCC_SDCC2_BCR 29, 0x14000 | GCC reset output 29 |
| Card detect | TLMM GPIO 14, flags 0 (active high) | actual SD-bus card-present output; low while empty |

The interface branch has no modeled upstream parent rate, so access is qualified
by its real gate. Core clock stability requires both a real running source and
an enabled branch. No frequency is invented for the interface input.

The core revision `0x10000071` and capability personality `0x116834b4` are
explicit virtual reference choices. They are not captured silicon values.
The inherited generic controller implements SDMA/ADMA capabilities; this board
attaches no media by default. Defined digital DLL/DDR configuration words retain writes,
including the five HSR words supplied by the captured DT. Status does not
manufacture analog lock or calibration.

## State and error behavior

Power-on/off and IO-voltage changes create pending requests on the separate
power IRQ. Status, masks, W1C clear and guest acknowledgement remain separate.
A request does not acknowledge itself, and an acknowledgement never inserts a
card. GCC reset restores the generic controller and vendor POR state.

The generic engine already times out commands that require a missing card's
response. A DATA_PRESENT command with response NONE needs an additional empty
slot guard: generic command/register handling runs with its data engine
suppressed, the programmed block size is restored, and a clocked request reports
standard data timeout. PIO, SDMA and ADMA cannot consume a nonexistent card's
data. A stopped source does not issue a command or create a timeout.

Incoming state validates register masks, read-only fields, power request
consistency, real insertion state, clock stability, and the full held-reset
standard register state. With no card, pending insert/data callbacks, transfer
flags, nonzero FIFO position and gap-stop state are rejected. FIFO storage itself
is not required to be zero on reset.

The device profile and board option are fixed before realization. The mandatory
GCC section also binds the SDCC2 selection: old streams default to profile zero,
an enabled source emits an optional nonzero subsection, and post-load rejects a
different destination selection. This closes the case where a truly old stream
has no new board section. Default-off streams emit neither new profile section.

## Validation entry point

Run the actual compiled binary with:

```sh
python3 tb371fc/tests/test_sdhci_sm8250.py --qemu /absolute/new/qemu-system-aarch64 --out /absolute/new/sdcc2-results
```

The default suite saves a real SDCC2-off stream, proves that both new profile
sections are absent, reloads it into off successfully, then requires the same
stream to fail with the exact GCC SDCC2 diagnostic on an enabled receiver.
`missing_profile_section_verified=true` records this completed positive/negative
pair. Parentless-gate policy is explicitly matched so it cannot supply a
different rejection.

This demonstrates the missing-SDCC2-profile case, not general compatibility with
older whole-machine snapshots. The optional `--legacy-qemu` plus
`--legacy-qemu-sha256` path separately reports
`legacy_whole_machine_compatibility_verified`; without those arguments it remains
false. A historical full07 whole-machine stream was observed to fail against the
canonical board at the independent camera profile (30 versus 18). That failure
is retained and is not waived or counted as an SDCC2 rejection. No claim of
full07 whole-machine compatibility is made.

The suite uses one 128 MiB QTest process at a time and no private storage.
It checks the source-defined probe sequence, power IRQ and acknowledgement,
strict access/width rejection, clock loss/restoration, GCC reset, genuine
same-profile migration, and both option mismatches. No-response data commands
exercise PIO, SDMA and ADMA64 through halfword, word and upper-byte triggers,
checking RAM sentinels, descriptor storage, addresses, counts and timeout status.
It also rejects single-field impossible FIFO/gap/held-reset states from real
migration streams, and demonstrates missing-profile off-to-off load before requiring the same
stream's off-to-on rejection. Historical whole-machine compatibility is a
separate optional result.

Source review is not runtime qualification. The actual gate receipt must bind
the compiled binary, source hashes, checks and reaped child processes. The
separate older 11e00 SDCC2 implementation/build is not evidence for this source.

The first coherent02 v2 run preserved 86 successful checks but ended in a fixture error: the local register-loop variable overwrote the default-off snapshot path, so QMP tried to open the filename `604`. That failed run remains a failed receipt. The v3 test keeps a distinct `off_stream` path and requires an existing Path before starting a rejection receiver; the binary and model sources are unchanged. Qualification requires a new complete run, including the precise missing-profile rejection and malformed-state cases.
