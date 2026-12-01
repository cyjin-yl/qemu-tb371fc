# PR97 public run versus our native03

These runs are not a controlled binary A/B comparison. Kernel, initrd, DTB and root identities all differ, several execution options differ, and the two published PR97 JSONs do not specify host CPU/memory limits or scheduling priority.

The fixed public evidence is [native-linux.json](https://github.com/cyjin-yl/qemu-tb371fc/blob/80804ea5b979c6af7ac77c94dd65d0b90cf31816/tb371fc/evidence/dsi-host-20261130-91bf/native-linux.json) and [native-argv.json](https://github.com/cyjin-yl/qemu-tb371fc/blob/80804ea5b979c6af7ac77c94dd65d0b90cf31816/tb371fc/evidence/dsi-host-20261130-91bf/native-argv.json) at `80804ea5b979c6af7ac77c94dd65d0b90cf31816`. Both downloaded files were verified against their exact Git blob SHA-1 and byte length. PR97's actual tested source is `97a1ee494e356b5f78284ab29cc2c46265a7a1a5`; our native03 tested `96409f160d771ab4e6502f6df1942d3c80c5f539`.

## Four boot inputs

| Input | Native03 bytes / SHA256 | PR97 bytes / SHA256 |
|---|---|---|
| kernel | 41228296 / `932b52845cd593cce0dd5835f43176df074cb10e1224634c63f326368f9eac69` | 41103368 / `e096d8b0f21e8f9644abe78df0eef8098b5a9baa03abfee7f28f5a1a71646965` |
| initrd | 32412110 / `524058710c06a4e93456941276f0743d0edb8a987dcf7867a2750b322f4af6ea` | 32434857 / `ddca5ac944634cebbdfb26e740893d8c6f52b5b2f332e5dd935b2f5576067ab5` |
| dtb | 126961 / `c0df167f539e3f68d7aed019a27ac323109c276c016cf5db6ba67326c0e11e49` | 126965 / `e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1` |
| rootfs | 4294967296 / `56df475d293effb8d1acadc9b3ce007757cf3fd01b2b6914fafae1e94ede3b7f` | 4294967296 / `2332b3c0702c3c66fe01a4b5feb2fe31db2a3825e137697ae043b119c31b5a21` |

Both root digests are historical. Both runs use read-only media and metadata checks; neither claims a new full-file root hash for this run.

Our receipt names the paired base initrd, `native-development-v1` parent profile, construction receipt hashes, and only two changed members (`init`, `init.tmpfs-wait`). PR97 publishes a different opaque Linux initrd hash and explicitly states that it was not parsed. It does record the early-suppliers COMPLETE marker with enforcing=1, but the published JSONs do not bind its module contents to our paired initrd. This does not prove PR97's initrd is invalid; it establishes that the input identity and provenance are different.

## Execution differences

- Both guests are 8 GiB / 8 CPUs, TCG multi-threaded, headless, no NIC, using the same runtime image `sha256:fb12f4c02e029303b49c18dd617ee965b9506ec85a0da93f023fe0ee97970f0f`. Both expose a private snapshot overlay over read-only UFS LUN0 media.
- Native03 has a 2-CPU / 10-GiB container cap, 10-GiB memory+swap cap, nice 10 and best-effort I/O 7. PR97's two JSONs do not declare matching host limits or priorities.
- Both use kernel `loglevel=8`, `initcall_debug`, SELinux enforcing and module-signature enforcement. Native03 additionally passes `earlycon=qcom_geni,0xa90000`, `systemd.log_target=kmsg`, `systemd.log_level=debug`, `systemd.show_status=yes` and `tb371fc.native-verify=1`.
- Native03 enables `firmware-framebuffer=on` and machine `dsi-host-reference=on`. PR97 uses its own `qcom-sm8250-dsi-host.enabled-reference=on` global and explicitly disables legacy `sde-rsc-init-reference`. These are distinct implementations and interfaces, not one interchangeable flag.
- Native03 additionally enables virtual RTC time and the linear DPU, and supplies `-rtc base=utc,clock=vm`.
- Native03 QEMU diagnostics include `invalid_mem` along with `unimp,guest_errors`; PR97 uses `guest_errors,unimp`.

The exact semantic option sets and complete bootargs are recorded in `comparison.json`; private filenames and QMP socket names are preserved in the raw argv evidence.

## Outcomes and limits

PR97 records multi-user at 129.673784s and login at 132.684248s **wall time since QMP cont**, within a 240.822032s observation. Those values are not guest-kernel timestamps. Its DSI host probes both returned zero. It explicitly reports no verified native display frame; both host transfer counts and PLL VCO values remain zero, with PLL configuration and lock false. The reported remaining blockers include PLL lock, KTZ8866 backlight and missing DRM bridge.

Our native03 ran its 600-second observation without panic, entered systemd/udev, and completed both DSI probes, but did not obtain its full native userspace proof or login. simpledrm bound and the firmware framebuffer had nonzero pixels; no native DPU frame was observed. It exited through normal QMP quit/reap and its container was removed.

Public PR97 evidence independently supports its own userspace advance. Because inputs, logging, optional devices, verification contracts and possibly host resources differ, it cannot identify the cause of native03's slower progress or show that swapping only the QEMU binary would reproduce PR97's result. No new guest or private owner-tree read was performed for this comparison.
