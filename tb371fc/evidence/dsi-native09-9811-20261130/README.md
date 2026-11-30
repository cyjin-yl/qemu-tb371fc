# B16 native09: unchanged paired Linux media reaches serial login

The single authorized native09 run reached Fedora `multi-user.target` at **165.414158776 seconds** after `cont` and the serial `tb371fc-research7-vm login:` prompt at **168.456304343 seconds**. It retained the complete **240.410392580-second** observation and then stopped and quit QEMU normally. The runtime, CT launcher, and host controller each recorded `passed: true`.

The primary evidence is the unmodified [runtime result](raw/ct/result.json), [launcher result](raw/ct/launcher-result.json), [host controller result](raw/host/host-result.json), and [complete serial log](raw/ct/runtime/serial.log). The derived [qualification summary](qualification.json) preserves their exact byte hashes and distinguishes serial boot success from display progress. [Selected serial observations](serial-observations.json) retain their original decoded lines and point back to the complete bytes.

## Frozen production and comparison

| Identity | Value |
|---|---|
| Production commit | `dc52cafc008eeba1d3e1389970a3f7b6e8529d02` |
| Production tree | `bc64f4d0e363bed62c74bc55d0261dfb2a9758a1` |
| Binary | frozen `qemu-system-aarch64-build16`, 70,595,672 bytes |
| Binary SHA256 | `d402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd` |
| Build receipt SHA256 | `a96f799d31b313422559e9098c0b71d62ce1ad4832b1e22ee046fd1e1a0a86a7` |
| Freeze receipt SHA256 | `a8b40c17b44710d37483837b2f56598e60efbb31f90b557bf1e321edfad10aad` |

The preserved [build receipt](sealed-v3/reference/build16-result.json), [freeze receipt](sealed-v3/reference/frozen-build16.json), and [49-file source watch](sealed-v3/reference/source-watch.json) identify the actual B16 build. B16 includes the fixed PS5169 change through the real merge `d20d0ba426f64d75a19e3fd84bcc799f5eb07078`, with parents `da7cbdd0ff6903e3f2c37822ce5a84c9ad9a0566` and `efbd6e1a5b1064568b001e89df6e36ee6529bc4b`, followed by the separate PS11 CI commit. The independent DIO work is not part of this candidate.

Native09 keeps native08's complete PR47 media tuple, hardware arguments, environment, resource limits, 48 read-only QOM keys, 240-second acceptance contract, and conditional diagnostic guard. The frozen B16 executable and private native09 output namespace replace B15/native08. Within the observer's in-container QEMU argv, only the QMP socket argument at index 22 changes; the executable is mounted at the same `/qemu/qemu-system-aarch64` path. The immutable [comparison](sealed-v3/comparison.json) and [contract](sealed-v3/native09_contract.py) describe the full boundary.

No `ps5169-reference` option or other hardware option was added for this run. It is a regression observation of the original guest profile on B16, not a claim that native Linux exercised every new PS5169 component contract. The separate eight-suite qualification covers that explicit component profile. These timings are recorded observations, not a performance comparison.

## Paired guest inputs

The media derive from the successful Linux PR47 native03 reference at commit `5a45398b8871a52ef03ff6e43a1fbdfb98163d30`. Its original receipts, exact nanosecond identities, configuration, and argv are retained under [sealed-v3/reference](sealed-v3/reference/).

| Input | SHA256 |
|---|---|
| Image | `481ecf5173c06ba84a0ddd89734588d7674cbe8d683d3c554e7ff86068dd5859` |
| Paired early supplier initramfs | `ab1aa6e7747531cd4fdb12c37eb18b64d91fdeb7c72f48440ccb2f364d9e42ff` |
| Root ext4, historical construction digest | `367d2feee318e908dd45d7a6465fd66e12c4a905618ff4eee0194b38b3c83b11` |
| DTB | `e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1` |

This is the separately paired **84-built / 24-initramfs-module** chain. It does not reuse the older 80-module media, and this native run does not count or qualify every module at runtime. The strict 80-module verifier remains explicitly `requested: false, evaluated: false, passed: false` in the raw result. The older native06/reference and native07/B14 controls used a different Image/initramfs/root tuple and remain unsuccessful controls; they are not relabelled as native09 results.

Kernel, initramfs, and DTB received fresh complete hashes. The 4 GiB root payload was not rehashed during this run. Its digest remains explicitly historical and bound to the exact construction receipt and unchanged device, inode, size, mtime, and ctime. Original raw receipts were parsed with Python integers, so the rounded public summary values were not used for nanosecond comparisons. All four input mounts were read-only, and the UFS-backed root drive used `snapshot=on`. Both input and frozen production identities were unchanged after execution.

## Observed boot and display boundary

The complete log contains early supplier completion with `kmod_exit=0` and `enforcing=1`, an EXT4 mount of UFS-backed `sda`, Fedora services, multi-user, and login. Both DSI host probes initially defer, then return zero at guest times **19.612944** and **19.685885** seconds. Both PHY probes and the MDSS probe return zero. The panel device and both KTZ8866 backlight halves also register later. Those are probe and registration results.

Display remains incomplete. The log still reports `DSI PLL(0) lock failed, status=0x00000000` and simple-framebuffer clock indices **7, 8, and 10** returning `-110`. Simpledrm subsequently registers `fb0: simpledrmdrmfb`, and the framebuffer probe returns zero at guest time **18.462273** seconds. The later systemd `graphical.target` message is also a service-target milestone; it does not prove a rendered image.

Final read-only QOM observations show both DSI hosts powered but `phy-ready=0`, with zero completed transfers, successful DMA bytes, transmitted packets, and wire bytes. Both PLL banks remain unlocked, with incomplete recipes and configured/active VCO zero. MDSS power is known/on, and UBWC is accessible with the declared SM8250 configuration. The raw result retains `display_frame_verified: false`. This argv does not enable the new `dsi-host-reference` machine profile or a DPU display console, and no DPU frame counter was queried. No native DSI packet, panel acknowledgement, screenshot, or rendered OS frame is claimed.

Type-C is still incomplete in this profile: FSA4480 is reported absent and the PMIC Type-C probe remains deferred. The absence of a new PS5169 guest option is deliberate; successful serial boot does not qualify the full Type-C chain.

## Admission, resources, and cleanup

The separate [runtime release](raw/host/runtime-release.json) records the actual barrier: **qualification16b passed all eight invocations**, aggregate SHA256 `556f463c72f4aa587fe1f6f839f253e33c3ebf95371ee8b2de1bc7627d564abf`, with its own container and process cleanup completed before native09. The earlier qualification16a remains failed because its first PLL rejection target could not create a host thread in the already crowded development container. Its failed receipts were preserved. Qualification16b reused the same B16 binary and unchanged fixtures in a clean, separately limited environment; its success is the release condition here.

Native09 itself retained the original 8 GiB/eight-AP guest under two host CPUs, 10 GiB memory, no swap, 128 PIDs, no network, read-only container root, and a 512 MiB `/tmp` tmpfs. Actual QEMU PID 7 was observed at nice 10 and best-effort I/O priority 7. This is a recorded point sample, not a complete scheduling trace. The visible tmux pane `%2073` and `agent-heavy` admission are retained in the host receipts.

QEMU acknowledged `quit`, exited zero, and was actually waited/reaped. The Docker client and host `pct` client also exited zero and were reaped. No terminate, kill, or forced stop was used. The launcher checked its exact owner/token, removed only the stopped owned container with ordinary non-force `docker rm`, and confirmed its absence. The collector independently confirmed that exact container name absent. The retained tmux pane recorded dead/status `1 0`.

The bounded AP-register diagnostic was not requested because both success milestones appeared. The frozen EL0/EL1-only guard remains unchanged. No guest registers, RAM, stack, GDB, or EL3/firmware data were read by an added diagnostic. Host MMIO writes, IRQ injection, and QOM setters remain false.

## Evidence preservation

[sealed-v3](sealed-v3/) contains the original sealed source/reference files and manifest. Their historical stage/authorization wording is unchanged. The later stage-only release and runtime release are distinct records, so the failed 16a barrier is not overwritten with the successful 16b result. All original runtime, launcher, controller, and serial bytes are retained.

QMP and MMIO logs remain at their original runtime paths; their exact hashes, byte counts, and record counts are in the [collection receipt](raw/ct/collection.json). QMP contains 210 JSON records. MMIO contains five newline-terminated records. The complete serial is 293,659 bytes; the runner's `log_bytes_at_stop=294024` counts serial plus the 365-byte MMIO log. Empty QEMU stdout/stderr are retained. The optional one-shot `container.json` startup capture was not produced and was not fabricated.

The first read-only artifact export exceeded the relay's stdout limit. The collector then transferred an immutable archive in three bounded chunks and verified its full SHA256. This transfer adjustment did not execute a guest, alter the frozen runner, or change any original result. There was exactly one authorized native09 execution.
