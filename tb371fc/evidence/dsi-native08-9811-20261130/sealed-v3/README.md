# Native08 PR47 media draft

This is a local, unexecuted plan. No native08 container or guest has been started,
and no files have been staged to CT102. B15 build receipt is now read and bound:
source `5aed42114869f2fc63906529ad12ba9572e37ba2`, tree
`c78eefc42b027bf80697524f07f309de89df3388`, binary SHA256
`e9193a31b5722ac392327697a5629ec11e1cb54dce8e79aabe42ad27e051c106`
(70,560,592 bytes), build receipt SHA256
`e2acf8ff0800d8c0df367ecf1843fea4d5a4a15054037e5590ad276ae69c1595`.
The original 8,039-byte receipt is included under `reference/`; all eight steps
returned zero and source_unchanged is true. The copied binary was observed as
0555 and not a symlink. This agent did not repeat its full binary hash.

The actual 533-byte freeze receipt now exists with SHA256
`584e6c8fa8db54a28a421965a05e6bbf2530e9f727052d6fb25bac5a1308dc5d`.
Its original bytes are included under `reference/` and every identity field
matches the build receipt and plan. The completed legacy-reset runner
(`12bf8044dc41a768940ea28a1056f4dfbf4f768cea1a0872e6595442fd4f3274`)
records two successful profiles and two normally reaped QEMU processes.
The other qualification suites were still running when this local draft was
sealed. **Root owns the complete qualification barrier and the release to run
native08; this sealer does not start it.**

## Reference and exact media

- Linux PR45: `f6608c1d50d79e1356335e3109bcaf03b21aa898`.
- Linux PR47: `5a45398b8871a52ef03ff6e43a1fbdfb98163d30`.
- Public evidence:
  <https://github.com/cyjin-yl/TB371FC-6.12/tree/5a45398b8871a52ef03ff6e43a1fbdfb98163d30/docs/research/2026-11-30/evidence/native-display-media-91bf>.
- Original native03 result: 58,255 bytes, SHA256
  `4648a1c4aa48a865af10e389163cf6c48908e6f337f722c6fecd493cc7cd6deb`.
  The exact result, input-preflight, plan, sealed-plan and Docker argv are copied
  under `reference/`. Public build and media receipts also retain their exact
  original byte hashes.

| Artifact | SHA256 |
| --- | --- |
| Image | `481ecf5173c06ba84a0ddd89734588d7674cbe8d683d3c554e7ff86068dd5859` |
| Paired initramfs | `ab1aa6e7747531cd4fdb12c37eb18b64d91fdeb7c72f48440ccb2f364d9e42ff` |
| Paired root image | `367d2feee318e908dd45d7a6465fd66e12c4a905618ff4eee0194b38b3c83b11` |
| Unchanged DTB | `e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1` |

All input nanoseconds are parsed with Python integers from the raw result and
input-preflight and compared for exact equality with the media receipt. The
public native03 summary contains rounded nanoseconds and is deliberately not
used as the stat oracle. Its precision differences are recorded in
`preparation-comparison.json`. No input payload was read during this preparation.

The source reference used QEMU `739b2ec4` / `ddd50c10...`; this remains a historical
reference identity only. It is never filled into the pending B15 identity.

## Environment comparison

The guest command is the actual PR47 native03 command, changing only the QEMU
executable and the private serial, QMP and MMIO log paths. Relative to native07,
its sole additional machine option is `ktz8866-reference=on`; kernel, initramfs
and root media change as one paired set. The DTB and kernel command line remain
the same. No `dsi-host-reference=on` machine option is added.

Both runs use the same runtime image, 8 GiB/8 AP guest, 2-CPU quota, 10-GiB
container limit, no swap, 128-PID limit, no network and a 512-MiB `/tmp` tmpfs.
The draft restores the original read-only `/work` volume, the single pixman file
mounted at its normal `/usr/lib/x86_64-linux-gnu/libpixman-1.so.0` location, and
only the explicit `TMPDIR` environment variable. The native07-only locale,
Python and `LD_LIBRARY_PATH` overrides are removed. Its `--init` and `--rm`
options are removed as well; after normal reap, the launcher removes only its
token-matching, already stopped container with ordinary `docker rm`.

The prior `/opt/qemu-libs` directory was inspected once without recursion or
following links. It contains only one regular file, the same pixman bytes
(`806ef6cd...`). No additional library override was found. The path/environment
alignment is not evidence that this difference caused the unsuccessful runs.

The required explicit `nice 10` and best-effort I/O priority 7 remain inside the
container and are checked on the actual QEMU PID. The original native03 receipt
does not establish an equivalent scheduling observation; this difference is
declared. Ownership labels, private paths, and stronger input/cleanup checks
are also explicit harness differences.

## Observer and acceptance

The native07 QMP class, AP-register observer, QOM observer and final acceptance
expression have identical Python ASTs. The original 15-second shared deadline,
AP-only identity checks and stop-on-EL2 rule remain intact. The same canonical
48 read-only QOM fields are used. No native03 GPIO HMP query is copied. No new
MMIO, IRQ, setter, RAM, stack or remote CPU observation is introduced.

Success still requires both serial multi-user and login, no fatal marker, the
bounded 240-second observation, normal acknowledged QMP quit/reap, unchanged
inputs/binary, and normal container cleanup. The 80-module verifier is not
requested: this is PR47's independently paired 84-built/24-initramfs-module set,
and no claim that every module loaded at runtime is made.

## Files for later root-owned staging

Stage `native08-plan.json`, `native08_contract.py`, `launch-native08.py`,
`observe.py`, and the complete `reference/` directory into the independent CT
output `/tank/hot/tb371fc-build-20261123/r7-native-display-9811-08` only after
the actual B15 pin and peer review are complete. Existing output is never reused.
The controller remains root-owned under tmux and agent-heavy admission.

The eventual launcher CLI takes explicit hashes:

```text
python3 -B launch-native08.py --plan-sha256 <new-sealed-plan-sha256>
  --runner-sha256 <observe.py-sha256> --launcher-sha256 <launcher-sha256>
  --contract-sha256 <native08_contract.py-sha256>
```

The draft has only local AST and pure reference-contract checks. Prior drafts
with the missing B15 pin were explicitly rejected; this actual freeze passes
the pure contract. The root hash remains explicitly historical to this run:
its provenance is the previous matching-media construction receipt, and no
fresh full root payload hash is claimed. No QEMU, image mount, media parse,
disk operation or remote execution occurred as part of these checks.
