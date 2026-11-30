# Native display candidate and paired media — November 30

This evidence records construction of a fresh R7 native display candidate and
matching Linux media. It addresses the software suppliers required by the
current diagnostic DT. It does not identify the physical board's retimer or
audio-switch silicon, establish a physical display pass, or inherit an older
generic/native run.

## Completed build

The build started from the reviewed configuration work at commit
`2e50b8015a3c0afc170a845951605fece1d26467`; the later `f6608c1d` receipt
generation fix does not alter the compiled kernel inputs. The executed
candidate recipe is `de6d56c3db0c8b2c3a31d2ca72de9a0524ebc815a15841918e862aa81202482a`.
The exact display-only configuration is `db7c3c966f87f03a21664282ec2dd284ec53a2d8c5612df97b3e3090e1109381`.

[build-result.json](build-result.json) records the successful full Image and
84-module build, its source/config/artifact identities, and the successful
offline signature and ABI receipts. The build completed at 02:52:55 UTC in
3226.29 seconds. The wrapper reaped the actual builder with exit code zero.

The public signing certificate is 1324 bytes with SHA-256
`8415f5828f7eaa932637a66f6c3e54c1d1ab31e6d093ac8b71fa86b3d5114893`.
No old private key was copied. Offline signature verification does not by
itself establish the running kernel's keyring import or module acceptance.

## Source-based initramfs

[early-suppliers-build-result.json](early-suppliers-build-result.json) records
the independently compiled `oomd-journal-v1` supplier loader and its size-bound
waiter. They retain the exact earlier source behavior and binary identities:
`/init` is 73176 bytes, SHA `f47926f16dd2be78d252e43d3cc71d60ad820363e232dbae7f33a1a596073223`;
the waiter is 71872 bytes, SHA
`3fcc8b94529b20814d6cc0a598bd7462a091fa6fe66f471af94f044fa146ee4e`.
The unchanged policy is `250a1e13c712ac62ec60638fd208062cb1164a809a5e12b3cb6f85206b698f75`.

The tracked whitelist maps every non-module payload to independently known
Fedora files, tracked sources, the fixed policy, the new bootstrap build, or
explicit generated text. [source-preflight-result.json](source-preflight-result.json)
records the completed reconstruction of 510 non-module members and the fresh
target-library cache. No existing initramfs archive was opened. The final
archive contains the same 24-module subset, replaced with new-build bytes and
new depmod/built-in metadata.

## Paired media

[media-result.json](media-result.json) is the exact successful constructor
receipt; [media-wrapper-result.json](media-wrapper-result.json) records actual
exit, reap and unchanged-helper checks. Construction completed at 03:12:12 UTC
in 40.75 seconds, and all 13 owned subprocess phases exited zero.

| Input | Bytes | SHA-256 |
| --- | ---: | --- |
| Image | 41,236,488 | `481ecf5173c06ba84a0ddd89734588d7674cbe8d683d3c554e7ff86068dd5859` |
| New initramfs | 32,535,916 | `ab1aa6e7747531cd4fdb12c37eb18b64d91fdeb7c72f48440ccb2f364d9e42ff` |
| New ext4 root | 4,294,967,296 | `367d2feee318e908dd45d7a6465fd66e12c4a905618ff4eee0194b38b3c83b11` |
| Unchanged diagnostic DTB | 126,965 | `e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1` |

The ext4 label is still `tb371fc-r7-f45`. Before the first new-image write,
the complete new copy matched baseline SHA
`2332b3c0702c3c66fe01a4b5feb2fe31db2a3825e137697ae043b119c31b5a21`.
The source's inode, size and modification/change times remained unchanged.
The final output has a separate inode and its own complete hash.

The new archive's exact 574-member map passed checks for type, complete mode,
zero owner IDs, link targets and payload identity. The active root module tree
contains exactly 84 modules and 14 metadata/index files in 65 directories.
[readback-summary.json](readback-summary.json) binds the 113 replacement-file
readbacks and their byte-identical raw SELinux contexts. Modes and owners were
preserved, including the distinct module, module-index, boot, System.map and
userspace label types. Read-only fsck and the actual filesystem-label query
passed. Historical other-release files and unselected maintenance media are
outside the new active-module and selected-boot-input contract.

The retained [first attempt](first-attempt.json) stopped at target depmod
before any image copy or update. The temporary replacement tree lacked
Fedora's `lib -> usr/lib` alias. The final helper adds only that fixed alias
to the temporary tree; all signature, source, namespace and readback gates
remain enforced.

## Validation boundary

[construction-tests.json](construction-tests.json) records twelve passing
pure-memory negative tests on the final source. An independent review also
checked twenty source/metadata/receipt cases and cross-checked the completed
module, raw-label and stat records without reopening an archive or rescanning
the four-GiB output.

The constructor executes known Fedora user-space cache/index tools through
QEMU user mode. It does not boot a kernel or load a module. Native execution
uses the separately sealed Image/initramfs/rootfs/DTB tuple, retaining
`module.sig_enforce=1`, `enforcing=1`, `rdinit=/init.tmpfs` and the existing
early-policy/tmpfs arguments. Actual native keyring, supplier and display
outcomes belong to that subsequent run's receipt.

## Native03 observed outcome

The subsequent 240.445-second native observation completed normally with
exit zero and an actual wait/reap. [native03-summary.json](native03-summary.json)
binds the raw 58,255-byte observation receipt
(`4648a1c4aa48a865af10e389163cf6c48908e6f337f722c6fecd493cc7cd6deb`),
the finite serial excerpts and the selected device properties. The observer
continued QEMU exactly once, performed no MMIO writes, IRQ injection or
QOM writes, and left all four media stat records unchanged.

The guest reported early-supplier `COMPLETE kmod_exit=0 enforcing=1` at
kernel timestamp 11.473912 seconds. The command line retained
`module.sig_enforce=1`. The serial log explicitly records successful module
initializers for `qcom_rpmh_regulator`, `icc_bcm_voter`, `qnoc_sm8250` and
`dispcc_sm8250`. This is runtime acceptance evidence for the observed
supplier load path. It does not claim that all 24 initramfs modules or all
84 offline-verified modules were loaded.

The complete 292,204-byte serial log has zero matches for the recorded
signature-rejection, unknown-symbol and fatal-event patterns. Multi-user
target was observed 139.564 wall seconds after continue; the login prompt
was observed at 142.074 wall seconds. Those observer wall times are distinct
from bracketed kernel timestamps in the serial excerpts.

Both KTZ endpoints received twelve transmitted payload bytes and six register
writes, with brightness code 128 and enable register `0x7f`. GPIO54's final
read-only sample was configuration `0x201`, output `0x3`. The panel probe
returned zero at kernel timestamp 115.590845 seconds. The model still reports
that analog output is not represented, so these observations establish
register and probe progress without establishing an illuminated panel.

The current display frontier is the FSA device at `19-0042): the new driver
reports `-ENODEV: FSA4480 not found` at kernel timestamp 12.335452 seconds.
Type-C, DP and AUX bridge probes remain deferred with the recorded 517 return.
The NB7 probe's zero return alone does not establish a real I2C endpoint or
the physical tablet's silicon identity. Both DSI hosts still report zero
transactions and packets, `phy-ready=false` and `transport-bound=false`.
No display frame is claimed.
