# B15 native08: PR47 paired Linux media reaches serial login

This is the single native08 execution authorized after the seven B15 component qualification invocations passed. The complete native observation passed: Fedora reached `multi-user.target` at **147.902171028 seconds** after `cont`, and the serial `tb371fc-research7-vm login:` prompt appeared at **150.419728183 seconds**. The observer retained the full **240.341014649-second** window and then stopped and quit QEMU normally. Runtime, CT launcher, and host controller each recorded `passed: true`.

The primary evidence is [the unmodified runtime result](raw/ct/result.json), [the CT launcher result](raw/ct/launcher-result.json), [the host controller result](raw/host/host-result.json), and [the complete original serial bytes](raw/ct/runtime/serial.log). [qualification.json](qualification.json) summarizes their exact hashes and limits. [serial-observations.json](serial-observations.json) gives selected derived excerpts with a link to their original bytes.

## Frozen production and media

| Identity | Value |
|---|---|
| Production commit | `5aed42114869f2fc63906529ad12ba9572e37ba2` |
| Production tree | `c78eefc42b027bf80697524f07f309de89df3388` |
| Binary | frozen `qemu-system-aarch64-build15`, 70,560,592 bytes |
| Binary SHA256 | `e9193a31b5722ac392327697a5629ec11e1cb54dce8e79aabe42ad27e051c106` |
| Build receipt SHA256 | `e2acf8ff0800d8c0df367ecf1843fea4d5a4a15054037e5590ad276ae69c1595` |
| Freeze receipt SHA256 | `584e6c8fa8db54a28a421965a05e6bbf2530e9f727052d6fb25bac5a1308dc5d` |

The preserved [build receipt](sealed-v3/reference/build15-result.json) and [freeze receipt](sealed-v3/reference/frozen-build15.json) identify the actual B15 build. B13/B14 and the original author's earlier QEMU are distinct binaries. This run does not relabel any of their results as B15 results.

The media and guest hardware arguments exactly follow the successful PR47 `native03` reference at Linux commit `5a45398b8871a52ef03ff6e43a1fbdfb98163d30`. Original reference receipts are preserved under [sealed-v3/reference](sealed-v3/reference/). The executable and three log/socket output argument values are the only differences from that reference QEMU argv; the [frozen contract](sealed-v3/native08_contract.py) verifies the exact four changed positions. The production binary is B15.

| Input | Native08 SHA256 |
|---|---|
| Image | `481ecf5173c06ba84a0ddd89734588d7674cbe8d683d3c554e7ff86068dd5859` |
| Paired early supplier initramfs | `ab1aa6e7747531cd4fdb12c37eb18b64d91fdeb7c72f48440ccb2f364d9e42ff` |
| Root ext4, historical construction digest | `367d2feee318e908dd45d7a6465fd66e12c4a905618ff4eee0194b38b3c83b11` |
| DTB | `e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1` |

This is the separately paired **84-built / 24-initramfs-module** media chain from PR47. It is not the earlier 80-module verification chain. No claim is made that this run verified all 84 modules at runtime. The deliberately unrequested strict 80-module verifier remains `requested: false, evaluated: false, passed: false` in the raw result.

The earlier native06/reference and native07/B14 controls used Image `e096d8b0…`, initramfs `ddca5ac9…`, root `2332b3c0…`, and the same DTB. Both those controls ended without multi-user/login. Native08 changes the complete paired Image/initramfs/root tuple and follows PR47's `ktz8866-reference=on` argv. It also restores the original PR47 container environment and uses B15's explicitly qualified legacy global-only reset compatibility. These are declared differences; the successful native08 result does not isolate one of them as the sole cause of the earlier behavior.

## Observed boot and display boundary

The serial log records early supplier completion with `kmod_exit=0` and `enforcing=1`, an EXT4 mount of the UFS-backed `sda`, root switching, Fedora services, multi-user, and login. Both DSI host probes eventually return zero (guest times 16.940314 and 17.022617 seconds); both PHY probes and the MDSS probe also return zero. Both KTZ8866 backlight halves register later, and the panel device probe returns zero. These probe results are registration evidence.

Display remains incomplete. The log still reports DSI PLL(0) lock failure and simple-framebuffer clock indices 7, 8, and 10 returning `-110`. Simpledrm subsequently registers `fb0: simpledrmdrmfb` and its device probe returns zero. That registration does not prove pixels reached a panel or a QEMU display.

Final read-only observations show, for **both** DSI banks: `phy-ready=0`, zero completed transfers, zero successful DMA bytes, zero transmitted packets/wire bytes, and no recorded host DMA fault/BTA timeout. Both PLL banks remain unlocked with configured/active VCO zero and incomplete recipes. MDSS power is known/on and UBWC is accessible with the declared SM8250 configuration. The observer reports `display_frame_verified: false`. This argv does not enable the new `dsi-host-reference` machine profile or a DPU display console, and no DPU frame count was queried. No screenshot, panel acknowledgement, native DSI packet, or rendered OS frame is claimed.

Type-C is also not closed: the FSA4480 device is reported absent and the PMIC Type-C probe remains deferred in this serial log. Reaching login does not turn these remaining devices into successful hardware emulation.

## Resource, input, and cleanup evidence

The guest retained 8 GiB / eight AP CPUs under a Docker limit of two host CPUs, 10 GiB memory, no swap, 128 PIDs, no network, a read-only container root, and the original 512 MiB `/tmp` tmpfs. Actual QEMU PID 7 inside the container was observed at nice 10 and I/O class best-effort priority 7. This is a point observation recorded by the runner, not a complete scheduling event trace. The original author's run did not provide an equivalent priority sample, so these timing values are not a performance comparison.

All four media mounts were read-only, with `snapshot=on` on the guest root drive. Kernel, initramfs, and DTB received fresh complete hashes. The 4 GiB root payload was **not** rehashed during this run: its hash is explicitly historical, bound to the exact original construction receipt and unchanged device/inode/size/mtime/ctime identities. The exact nanoseconds come from the original raw receipts parsed as Python integers; the rounded public summary values are not used for equality checks. Both input and production identities were unchanged at the end.

QEMU acknowledged `quit`, exited zero, and was actually waited/reaped. The Docker client and host `pct` client also exited zero and were reaped. No terminate/kill/forced stop was used. The launcher verified its exact owner/token, used ordinary non-force `docker rm` on the stopped container, and confirmed the exact container name absent. The collector independently repeated that absence check. The tmux pane remained on exit and recorded status zero.

The frozen observer's QMP, QOM, and AP-register functions are unchanged from the reviewed observer. Its conditional AP-register diagnostic was **not requested** because both success milestones appeared. No guest register, RAM, stack, GDB, or EL3/firmware diagnostic was added. Host MMIO writes, IRQ injection, and QOM setters are all false.

## Evidence preservation

[sealed-v3](sealed-v3/) contains all 30 original sealed source/reference files plus their original manifest. Its `executed: false`, `staged: false`, and pending authorization text describe the seal-time state and remain unchanged. The separate [stage release](raw/host/stage-release.json) records the later explicit root authorization and the verified seven-invocation qualification aggregate SHA256 `15bf83eb75bee3b51623244b2b17e07c7e79c464cf2b3daf98db829e9ff2b07f`. Stage, unique launch attempt, exact tmux command, controller, and final receipts are retained under [raw/host](raw/host/).

The full serial is retained. QMP and MMIO logs remain at their original runtime paths; this public package records their original byte counts, line counts, and SHA256 in [the raw collection receipt](raw/ct/collection.json), as requested. QMP has 210 JSON records; MMIO has five newline-terminated records. Empty QEMU stdout/stderr are retained. The optional one-shot startup `container.json` capture was not produced, and no replacement was fabricated; authoritative final cleanup evidence is in the launcher and independent collection receipt.

Two pre-execution/export bookkeeping failures are recorded in `qualification.json`: a case-sensitive Docker-absence preflight failed before any directory/run creation, and the initial artifact collector required the optional missing `container.json`. Neither started or repeated a guest, changed the frozen runner, or altered an original receipt. The single authorized native08 execution completed successfully.
