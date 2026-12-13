# Explicit Venus firmware inputs in the artifact runtime wrapper

This integration keeps the existing native Venus runtime wrapper and adds the
two explicit firmware input selectors at its original phase boundaries.
The consumer still owns construction and complete newc validation. The outer
wrapper authenticates the selected source files and independently compares the
original build, launch and run declarations with the retained selected archive.

This is an input integration. The pinned QEMU executable remains the original
39d9 model. It does not gain the separately developed SCM board selector, a
Venus device, PAS9 execution, a firmware loader or an HFI backend through this
change. A successful input check does not establish a firmware load, a native
Venus probe, a guest result or macOS boot.

## Fixed source graph

| Role | Fixed source |
| --- | --- |
| Orchestration parent | QEMU bb28a0c2a25ce0b3f8d21ec7461d389a6e2644de |
| Actual QEMU model commit | 39d9bd999c5f126e6cd4b30dad0ec7a556c32c69 |
| Actual QEMU model tree | c3938c3b73080e52f644af818f2959f4a8b1da5a |
| Linux runtime commit | 3c65dfb296c87941dc4604150ae04cfe2e211923 |
| Linux runtime tree | 7788bab5b881140b1c332e646df2e74c50c38738 |
| Consumer | 587204 bytes, SHA256 69d6d8e417e6b4167d5af03cb50b7752fbfff05454603b17b33a52f5d68aabc2 |
| Firmware helper | 19334 bytes, SHA256 6dc1a571f3b6173cf8da13b9c39c8b3a4468746b4d0b9690034ca9048d536453 |

The existing source map changes only the Linux consumer and workflow hashes.
An additional fixed eleven-leaf source inventory contains the firmware helper,
the standalone build bridge, their three authored test sources, three documents,
two public historical metadata records and the Round 15 DT source. This extra
inventory is read only when the firmware selector is true. Its metadata hashes
come from the frozen helper's public source declarations.

The consumer captures the actual consumer/helper bytes it loads without
hardpinning the helper in reverse. The helper pins the consumer in one
direction; the independent bridge pins both. The outer commit/tree and selected
source inventory close the chain without embedding the orchestrator's own
future hash in the Linux code.

The helper's metadata provenance still names Linux 52ace76. That declaration
does not substitute for the current runtime source identity. The outer checks
the two actual runtime source identities against its current selected source
map. The public consumer verifier continues to report
source_authentication_verified=false for its own narrower input-check scope.

## Explicit selection and one directory

The wrapper prepare, finish and stage-public parsers accept:

- --native-venus-firmware-inputs
- --native-venus-firmware-directory PATH

The consumer's original build and run parsers receive the same two options.
Selection requires the complete existing native Venus chain: MDSS, VIDEOCC,
memory input and extraction, native QCE/BWMON, UFS and USB. It retains the
admitted N32 cohort and the complete DT checks.

For the runtime output RUNNER_TEMP/cpufreq-runtime, the only accepted input
directory is the absolute sibling RUNNER_TEMP/native-venus-firmware-inputs.
The wrapper does not discover inputs, acquire firmware, infer selection from
directory existence, or create that input directory. The fixed eleven-file
consumer admission remains responsible for its file names, identities, direct
regular files, directory lifetime, source retention and path isolation.

Off rejects a supplied directory and orphan firmware metadata before any new
helper interface is called. Source snapshots also omit the extra inventory.
The workflow sets NATIVE_VENUS_FIRMWARE_INPUTS to the literal false. A future
explicit on selection still needs the fixed files in the named directory; a
missing directory or incomplete inventory is an error. There is no fallback
to the ordinary archive or a broad artifact upload.

## Phase fields and archive identity

| Phase | Added declaration and independent work |
| --- | --- |
| Prepare | native_venus_firmware_selection records explicit selection, fixed directory, contract-v2 and eleven files. It records input_bytes_observed=false and guest_started=false. No archive or input capture is invented. |
| Build | The original consumer creates the ordinary baseline separately and writes the extended gzip directly to inputs/initramfs.cpio.gz. Its three firmware build fields remain the source of the retained receipt, baseline identities and actual loaded source identities. |
| Launch | The original initramfs role selects the extended archive. The three build fields and initial firmware source/archive capture must equal the actual run declaration. |
| Run | The normal runtime retains the same selected archive and its original finally result. The outer compares the complete fixed firmware retention object with a fresh public consumer verification. |
| Independent children | UFS, USB, QCE, BWMON, MDSS, memory extraction and Venus observation receive the same options through their existing initial and final checks. |
| Finish | The existing complete strict failure replay and protected final retention also recheck the selected inputs. An input failure cannot overwrite a previously established original CPU/L3 error. |

The original five build artifact keys remain Image, init,
initramfs.cpio.gz, consumer.dtb and round17-baseline.dtb. The original four
launch roles omit init as before. native-venus-baseline.cpio.gz is separate
from these maps; it adds no launch role or descriptor.

The consumer's public read-only
verify_native_venus_firmware_runtime_inputs function calls the full production
payload checker. The outer uses its finite result, not a filtered view of newc
or a caller-supplied expected archive. The fields mean:

| Field | Byte identity |
| --- | --- |
| selected_gzip | Actual selected compressed initramfs.cpio.gz, matching the build artifact and both launch/run copies |
| selected_newc | The complete uncompressed selected newc archive from the construction receipt |
| baseline.gzip | The separately retained ordinary gzip |
| baseline.newc | The complete ordinary archive before the eleven additions |
| receipt_identity | Canonical compact JSON bytes of the fixed successful input receipt |
| source_identities | Actual consumer/helper source bytes |
| input_capture | Initial/final named captures of two runtime sources and baseline/selected archives |

These gzip and newc identities are deliberately separate. The wrapper also
rereads the original selected gzip, the actual guest launch copy and the
baseline gzip. Their successful observations do not independently reopen a
closed runtime descriptor or continuously observe an inode between checks.

The new firmware summary and receipt wrappers use an actual pretty-JSON plus
newline 128 KiB budget. This does not claim that a complete existing build/run
record fits in 128 KiB. The original archive, serial and trace bounds remain
unchanged. No firmware receipt is copied in full into each of the seven child
summaries.

## Unchanged runtime requirements

The existing 184 checks, strict CPU/L3 predicates, N32/four-header/full-DT
requirements, 600-second timeout and 64 MiB serial/trace limits remain in
place. The guard still admits the same model-only command and seven descriptors:
one QEMU executable, four launch files, the owned UFS fixture and the USB model
input. This input selection does not add host hardware forwarding or a new QEMU
machine property.

Memory extraction and Venus observations still require the original normal
post-exit serial tuple. A timeout, nonzero exit or missing normal tuple cannot
be repaired with a failure-time serial file. Firmware input retention and an
unchanged strict L3 failure can both be true; neither promotes the global
runtime verdict or the false firmware/PAS9/HFI/probe fields.

## Public artifact staging in on mode

The original off upload list remains available only under the explicit false
workflow condition. In on mode, the workflow calls stage-public after the
ordinary finish step, including a finish that retained the original strict
CPU/L3 failure. A separate upload step runs only if staging completed
successfully. It uploads only the fixed cpufreq-public directory.

The staging operation reauthenticates the selected sources, verifies the
original phase receipts, calls the real firmware input checker, and repeats
the source/input checks after copying. It retains the original build/run files
in place throughout. Its private copy continuation permits only sixteen named
files: the prepare/finish and seven child JSON receipts, build JSON,
launch/run JSON, serial and MMIO text, and build/run text logs. Unknown names,
directories, globs, archives, modules, executables and arbitrary binaries are
not selected.

Every selected JSON file must be a UTF-8 JSON object with unique fields and
finite values. Text files must be valid UTF-8 without binary control bytes.
Sources must be direct regular files with one link, no symlink aliases and
stable named observations. JSON files have a 2 MiB cap, the Venus child retains
128 KiB, serial/MMIO text retains 64 MiB per file, and build/run logs have a
4 MiB cap. The aggregate copied bytes are limited to 160 MiB and the staging
manifest to 128 KiB.

Before any destination is created, every candidate also must differ from the
selected gzip, selected newc, baseline gzip/newc and all eleven fixed and
actually captured firmware input identities. This rejects an identical byte
copy hidden under an otherwise allowed name. Name/type restrictions and the
budgets remain required even when no denied hash matches. The operation does
not claim a general content detector for arbitrary encodings of data.

Copies are created exclusively, compared with the observed source identities
and stored with a finite manifest. A complete final traversal checks the exact
staging file/directory set, all original and copied identities, still-absent
optional files, direct single-link file types, the aggregate budget and the
actual manifest bytes. This gate runs after the last copy and again after the
source/firmware rechecks; a manifest flag cannot replace it. Failure leaves no
successful staging outcome, so no fallback upload is selected. Missing real firmware inputs do
not trigger acquisition or an on-mode guest run in this workflow.

## Authored host validation and limits

The existing host suite grows from 64 to 72 methods. The eight new methods
compose the existing complete owned N32 fixture without inheriting and
repeating its test methods. They exercise:

- Off selection, orphan rejection and the absence of new source/helper reads.
- Prepare declarations and public fixed admission rejecting synthetic files.
- All seven existing children using the real selected archive verifier.
- Phase/source/receipt mismatches and gzip-versus-newc confusion.
- Full archive mutation and actual pretty-output budgets.
- Timeout/nonzero/missing-normal serial behavior without a parser fallback.
- Real original 184/CPU/L3 replay and unchanged error priority after a late input change.
- Allowlisted, typed, bounded publication and retention of original archives.

Positive firmware continuations replace only the private acquisition boundary
with the real retained-input primitive and conspicuously synthetic owned bytes.
The fixed production identity table remains unchanged and the public path must
reject those bytes. The real bundle/header/newc validation, public verifier,
retainers, old protocol parsers, strict replay and publication functions run
inside those authored continuations. Compiler, DT decoding, prior public
artifact pins and the guest boundary remain the explicitly authored external
seams of the existing fixture.

The pinned Linux 3c65 source has separate normal PR CI evidence: run
49062632452 completed 54 host suites, 489 ordinary and 489 optimized tests,
including the eight new runtime methods in both modes. Its existing full C
compilation also completed. These are Linux host fixture and compile results;
they do not qualify this new outer integration or a guest.

The eight new outer methods above are authored source until their own normal
CI executes them. They never acquire or execute the fixed eleven firmware
files, run a real guest or qualify a firmware/PAS9/HFI/native-probe result.
