> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# Full14 Android userspace and the QSEE service boundary

## Result and scope

The existing `native-full024` run of full14 reached the captured Android first-stage and second-stage init, mounted the logical system partitions, completed ueventd coldboot, and launched the foundational Android service managers. The run ended at its observer time bound with normal host QMP shutdown and QEMU exit 0. There was no observed kernel failure. This establishes startup into Android userspace; it does not establish `sys.boot_completed`, an interactive display, working Keymaster, or access to encrypted userdata.

This review consumed that completed run and inspected the original vendor filesystem and selected firmware metadata with `O_RDONLY`. It launched no new guest, changed no kernel/ramdisk/DT/boot arguments, and added no QSEE implementation. The source, log, RC, ELF and storage hashes are recorded in [the companion evidence](../evidence/full14-qsee-userspace-review.json). The existing full14 evidence remains authoritative for the run and its device qualification; this document adds the QSEE diagnosis.

The captured ramdisk contains Magisk. The six LUN inputs are a verified assembly of captures from different times, with private runtime overlays; they are not certified as an atomic or pristine factory snapshot. Full14 still logged MM8013 probe error `-107`; its successful observation does not repair the separately observed intermittent battery-driver fault.

## What the final init action actually means

The final complete printk is pinned by SHA-256 `2985a84230d89fa90045033e7ec902901eec1b32e8ef20219d13a2c371167145`. Its relevant records are:

| Log line | Guest time | Observed event |
|---|---:|---|
| 707 | 4.971206 s | SCM call `0x42000603` returns `-1`; output registers are `1, 10, 0`. |
| 708–710 | 4.971329–4.971910 s | QSEE logs version `1`, then reports version-query error `-95`; platform probe fails with `-95`. |
| 2785 | 8.422424 s | Kernel executes `/init`. |
| 2788 | 9.075830 s | Android first-stage init starts. |
| 2968 | 56.051054 s | Android second-stage init starts. |
| 4197 | 87.338262 s | Init starts `vendor.keymaster-4-1`. |
| 4200 | 87.429134 s | Init begins the `init` action from `/vendor/etc/init/qseecomd.rc:5`. |

The exact captured RC file, SHA-256 `baae5cd3a786819cc931058a92d9fa72fb3728a0989defd1c7eea5612904769f`, contains these operative lines:

```text
5  on init
6      wait /dev/qseecom
7      start vendor.qseecomd
```

The first command of the last observed action therefore waits for the device whose probe failed earlier. That is a concrete explanation of the next action, not proof that PID 1 is permanently stuck. The last two printk snapshots, 0088 and 0089, have the same tail. Snapshot 0088 has all eight CPUs in `cpu_do_idle`; snapshot 0089 has CPU0 in `memcpy` under `timekeeping_update`, with the other CPUs idle. The latest PID1 stack sample is snapshot 0072, in `epoll_pwait`, before this QSEE action. There is no final PID1 stack proving the wait and no observed wait timeout or subsequent daemon execution.

The referenced AOSP Android 14 implementation gives an omitted `wait` timeout a five-second default (`init/builtins.cpp:145,1113–1129`). This is useful semantics for interpreting the RC; it is not an exact source/binary identity claim for the captured init. The observer's 120.601-second elapsed bound also includes repeated paused diagnostics and must not be treated as 120 seconds of uninterrupted guest execution. [AOSP wait source](https://github.com/aosp-mirror/platform_system_core/blob/android-14.0.0_r1/init/builtins.cpp)

## Why “QSEE version 1” is not a version result

The fixed vendor kernel source identifies this call as SIP owner 2, INFO service 6, command 3, `GET_FEATURE_VERSION`. The request has parameter descriptor `1` and feature ID `10`. Adding the SMC64 bit to the macro-generated ID gives `0x42000603`.

Full14's board dispatch offers the call to its EUD and UFS crypto providers. Neither implements this feature-version query. The generic PSCI fallback then returns not-supported by writing only `x0 = -1`; it leaves `x1 = 1`, `x2 = 10`, and `x3 = 0` from the request. The vendor SCM wrapper captures those registers and maps transport error `-1` to `-EOPNOTSUPP`, or `-95`. `qseecom_init_control()` prints `resp.result` before checking that error. Consequently the logged `1` is the retained argument descriptor, not an authenticated QSEE version, a measured capability, or a response from an executing trusted world.

The same source shows `qseecom_probe()` taking its `exit_deinit_dev` path after this failure. That path removes the character device, device node and class. This supplies the source-supported link from the failed SMC to the subsequent `/dev/qseecom` wait. This review correlates the exact raw failure with pinned source and the frozen QEMU dispatch; it does not claim a complete binary-equivalence proof for every vendor kernel function.

Relevant fixed vendor source is commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

- [qseecom.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/misc/qseecom.c): SCM translation at 511–542 and 1161–1178; version-query/log/error ordering at 9450–9469; device teardown at 9440–9448; probe at 9643–9707.
- [scm.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/scm.c): error remapping at 79–91 and call/result handling at 351–409.
- The frozen full14 source tree is `03604f3062930c69c0e88846459bfc0c8c543716`. Its board dispatch is in `hw/arm/lenovo-tb371fc.c:2487–2504`; the final not-supported write is in `target/arm/tcg/psci.c:304–317`. Their exact file hashes are pinned with the evidence.

## Complete probe requirements for the captured DT

The captured DT hash is `5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`. The reviewed node is `/soc/qseecom@82400000`. Its flags materially reduce the secure calls made during probe:

| Probe operation | Contract on this DT |
|---|---|
| Cdev, DMA mask and metadata allocation | Real kernel operations; they must succeed normally. |
| Feature 10 query | Mandatory SMC `0x42000603`, parameter ID `0x1`. A future implementation must return a version describing the protocol it actually implements. |
| Feature 15 whitelist query | Same SMC, feature `15`. Unsupported leaves `whitelist_support` false; it is not fatal to probe. |
| CE instance metadata | Read from DT: one HLOS instance, instance 0, QSEE instance 0, disk-encryption pipe pair 2. |
| CE clocks | Skipped by `qcom,no-clock-support`. |
| Bus scaling | Skipped because `qcom,support-bus-scaling` is absent. |
| App-region notification | Skipped by `qcom,appsbl-qseecom-support`. No notification success should be fabricated. |
| Worker threads | Two normal kernel threads are created for listener deregistration and TA unload. |
| Shared-memory bridge | ION heap discovery remains real. The earlier bridge-enable SMC was unsupported; with the bridge disabled, the pinned `qtee_shmbridge_register()` path returns without a secure registration call. |

The DT supplies QSEE shared DMA heaps below 4 GiB: a 20 MiB QSEE region and a 16 MiB TA region, both aligned to 4 MiB. These are allocatable guest-memory pools, not evidence of loaded secure software. The two bootloader-related DT flags cause this driver to mark `cmnlib` and `cmnlib64` as already loaded. Direct Linux entry has not established that assumption in an emulated secure world. [Probe/DT source](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/misc/qseecom.c) · [Shared-memory bridge source](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/qtee_shmbridge.c)

## Original daemon handshake, established from its ELF

The original 64-bit `qseecomd` has SHA-256 `4d00ea20d90e5d499b2eb0508a99ac8287e0baeb981bdc668cbb003655e195c1`. Its fixed listener table is at ELF virtual address `0x5308`, ten entries of 56 bytes. ELF RELATIVE relocations resolve the following actual entries:

| ID | Library | Service |
|---:|---|---|
| `0x2000` | `librpmb.so` | RPMB |
| `0x3000` | `libssd.so` | SSD |
| `0x4000` | `libsecureui.so` | Secure UI |
| `0x000b` | `libdrmtime.so` | Time |
| `0x000a` | `libdrmfs.so` | Filesystem |
| `0x7000` | `libdrmfs.so` | GP filesystem |
| `0x9000` | `libqisl.so` | Interrupts |
| `0xb000` | `libspl.so` | Secure processor |
| `0x1100` | `libGPreqcancel.so` | GP request cancellation |
| `0xc000` | `libops.so` | Output protection |

The original daemon first invokes the RPMB and SSD initialization entries (`qseecomd` addresses `0x237c–0x23c8`). Either nonzero result reaches its error return. Only after those prerequisites and its normal credential setup does it attempt the ten listener start entries. At `0x24f4–0x2568`, it does not branch on the individual start return values; it then sets `vendor.sys.listeners.registered`. That property alone consequently cannot be used as proof that every listener or secure service works.

The original `libQSEEComAPI.so` imports `ion_alloc_fd`, `mmap`, and `ioctl`. The listener libraries import register/receive/respond/unregister operations. The existing kernel, not a QEMU syscall shortcut, owns these IOCTL semantics:

1. A userspace listener obtains a genuine ION/DMA buffer and passes its FD, userspace mapping, size and listener ID to registration.
2. The kernel validates the mapping, resolves the DMA address, and makes the secure registration call. It first tries SMCINVOKE registration `0x72000206`. Only `-EOPNOTSUPP` triggers the legacy fallback `0x72000201`.
3. `RECEIVE_REQ` sleeps on the kernel listener wait queue until a real pending request or abort. `SEND_RESP_REQ` wakes the corresponding request path. Registering a buffer does not justify creating fictitious secure work or completing an absent TA request.
4. Deregistration and close must release the same registration and allow the kernel's buffer teardown. A reference cannot retain host pointers to freed guest allocations.

The original Keymaster utility library has SHA-256 `b680f108dd88fe36f8e3dbee0c322dcef22716ade4a646dc5eaf519b0d6e49f0`. Its constructor polls `vendor.sys.listeners.registered` for the exact string `true`, sleeping 100 ms between checks (`0x23e8–0x2460`). It then tries `keymaster64`, followed by `keymaster`, under `/vendor/firmware_mnt/image`, with a `0xa000`-byte QSEE shared buffer (`0x2464–0x24a4`). A successful transport start is followed by an actual TA command; an invented app ID would merely move the failure into that protocol. These are static ELF findings, not an observed trace of the daemon running in full14.

The pinned [UAPI](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/uapi/linux/qseecom.h) defines the FD/pointer/size structures; [qseecom.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/misc/qseecom.c) contains listener registration at 1451–1669, client-memory binding at 2021–2070, receive semantics at 4469–4510 and the IOCTL switch at 7615 onwards. Its `GET_QSEOS_VERSION` IOCTL returns the driver's cached `0x14` API version; that is distinct from the secure feature-10 version queried during probe.

## Six regular LUNs do not supply RPMB

This conclusion follows directly from the producer, not from an assumption about a typical UFS layout. The assembled-input result, SHA-256 `662aaa7b21a85b5d8ca34c1c9f22c727e40f784a21cad9e6322541ba77aa2055`, explicitly scopes itself to **six regular UFS LUNs, excluding well-known LUNs and RPMB**. Its storage manifest, SHA-256 `2e63caa62a65bb3dc1fcb99a3b86100001f8b154731d099e57c6cadf8b1ad9c9`, contains only LUNs 0–5 with 4096-byte logical blocks. The pinned kernel defines the separate RPMB well-known LUN as `0xc4`. [Vendor UFS definitions](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/scsi/ufs/ufs.h)

The actual `librpmb.so` is also present, SHA-256 `55067bc7775b61d2b7a36e7149d19563b0904e51b867933bc78f42daf87ea5ea`. It contains the UFS RPMB unit-descriptor query path, searches `/dev/sg%d`, and reports/retries missing RPMB devices. The SSD listener instead opens the ordinary `ssd` partition. Those are distinct resources. This review did not obtain RPMB authenticated frames, an authentication key, a write counter, or secure-storage state; it makes no claim that the physical tablet lacks those resources.

## Assets available, and execution prerequisites still missing

A bounded read of LUN4 verified the GPT CRCs and the FAT16 directory in `modem_a`. It read 200,192 bytes, with the sealed raw file identity unchanged. It did not mount the filesystem, modify either raw storage or overlays, or execute a secure image.

| Original asset location | Verified extent of evidence |
|---|---|
| LUN4 GPT `tz_a` | 4 MiB partition with an ELF header; only the first 512 bytes were inspected. |
| LUN4 GPT `keymaster_a` | 512 KiB partition with an ELF header; not loaded or authenticated. |
| LUN4 GPT `cmnlib_a`, `cmnlib64_a` | 512 KiB each, ELF headers present. |
| LUN4 GPT `uefisecapp_a` | 2 MiB partition with an ELF header. |
| `modem_a:/image/cmnlib.mdt` and `.b00–.b05` | Directory entries present; MDT SHA-256 `78bc677bda57995fd3f8f45701a0c3f5514f0258b804b7a6335ebd67a5bf5c6b`. |
| `modem_a:/image/cmnlib64.mdt` and `.b00–.b05` | Directory entries present; MDT SHA-256 `a732f290adf369bd2714cadef64396a28738e3581e3a20c1c85543b7ec8d1d6b`. |
| `modem_a:/image/securemm.mdt` and `.b00–.b07` | Directory entries present; MDT SHA-256 `599196a1e1798b65645f6d34860745cb351e0e9a34c8f5a8a8b49672f2cddfeb`. |
| `modem_a:/image/widevine.mbn` | Directory entry present; payload not inspected. |

No filename beginning with `keymaster` was present in this observed `modem_a:/image` directory. A separate `keymaster_a` partition exists. This distinction matters because the original userspace loader may first look up an app expected to have been loaded by the bootloader, before attempting a filesystem load. The table does not certify all split-image payloads, signatures, firmware compatibility, or other partitions/slots as equivalent. `/vendor/firmware_mnt/image` is the original library's expected mount path; this review does not claim that full14 had reached that mount at its final snapshot.

Executing the original trusted software would require a compatible secure boot/monitor path, secure address-space and memory ownership, the QSEE OS/TA loader and its authentication policy, the actual TA ABI, and the required secure-storage/key state. Direct Linux boot with a narrow host SMCCC provider has not supplied those prerequisites. Files found on regular LUNs cannot replace them. Original userdata additionally depends on its existing wrapped-key path; returning a synthetic Keymaster success cannot recover that data.

## Feasible future reference scope

An explicit, default-off **QSEE transport reference with absent TAs** is technically feasible. It would be a limited protocol implementation and useful diagnostic device, with no claim of original trusted-world identity or protected-key capability. The version and call-availability answers must describe the implemented ABI. This review intentionally does not choose a convenient version value just to pass probe.

The companion JSON derives these IDs from the pinned macros rather than handwritten service shifts:

| Operation | Yielding SMC64 | Parameter ID | Required behavior for such a reference |
|---|---|---|---|
| Call availability | `0x42000601` | `0x1` | Report only implemented calls; preserve existing EUD/UFS ownership. |
| Feature query | `0x42000603` | `0x1` | Implement feature 10 consistently; report unsupported whitelist feature 15 honestly. |
| Legacy listener registration | `0x72000201` | `0x83` | Validate ID and guest RAM range; retain a bounded registration with real lifetime. |
| SMCINVOKE registration | `0x72000206` | Same registration arguments | Explicit unsupported result permits the vendor's legacy fallback; do not claim the unrelated SMCINVOKE object protocol. |
| Listener deregistration | `0x72000202` | `0x1` | Remove a real registered ID; reject invalid state. |
| Listener response | `0x72000203` | `0x2` | Reject unsolicited responses; complete only a genuinely pending operation. An absent-TA profile has none. |
| App lookup | `0x72000103` | `0x22` | Validate the bounded app-name buffer, then return the defined QSEOS not-found result with no app ID. |
| App start | `0x72000101` | `0x3` | Unsupported image execution must fail; never return an invented authenticated app ID. |
| App data | `0x70000001` | `0x885` | No active TA means failure, with no fabricated response bytes. |

IOCTL FD validation, ION allocation/mapping and blocking waits would continue to execute in the original guest kernel. A host reference belongs at the existing SMCCC provider boundary. The current UFS provider answers unsupported INFO availability queries with zero, so a new provider's availability dispatch must precede that fallback rather than being silently masked by it.

Concrete negative requirements are malformed parameter descriptors, wrapped or inaccessible guest-memory ranges, overlong app names, duplicate/invalid listener lifetimes, responses without a pending request, unknown function/feature IDs, and all unsupported TA, RPMB provisioning/erase and protected-key operations. Rejected operations must not access unrelated RAM, populate success-shaped output buffers, or touch the raw LUNs. Reset and migration must preserve or reject this finite registration state explicitly, without retaining host pointers.

Even a correct transport reference would not satisfy the original daemon's independent RPMB initialization requirement. It is therefore not proposed here as an implementation that completes Keymaster or decrypts original userdata. The next implementation decision should follow the current owner's newer userspace observation and the intended whole-device service scope. No version-only patch, fake TA/RPMB response, new guest replay, or QSEE model was added by this review.

## Evidence handling

The published JSON contains hashes, necessary guest paths, source URLs and selected non-personal log records. It omits host paths, raw boot arguments, serial numbers, proprietary ELF payloads, raw partitions and secure data. ELF disassembly and full extraction receipts remain in the private diagnostic scope for audit. The exact original vendor-RC receipt hash is `6557a845ee337d286a2057dc5fb6fb960aa5727f9488d5f4a46a5db1e2226d73`: an earlier local JSON transport rounded nanosecond identity integers; the remote original was unchanged and was reacquired byte-for-byte. RC contents and their individual hashes were unaffected.
