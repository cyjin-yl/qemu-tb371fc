> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# native031: six-LUN mount evidence

This read-only review confirms guest enumeration of all six regular LUNs, partition discovery on every disk, creation of the five Android logical partitions, and explicit successful mounts of the five system filesystems and metadata. **A userdata /data mount remains unverified.**

## Fixed observation

The source is the completed `native-full031/printk-0129/kernel-printk.log`: 467,567 bytes, 6,628 lines, SHA-256 `19e4619cc8049c87665cc387109e85760bfb5d37c886391ddc3a5c112d77b8c5`. The serial log is empty and no console.log exists; the evidence below comes from the sealed printk capture.

The run receipt SHA-256 is `20a93414e6f7234773a56dacbc9eb3bff37ecb38c9dee6447aaa9b8486a0d5de`; the full19 binary SHA-256 is `a8122d00b3148e967674a816f71ea55faf1c7fd024f3f327f45af35b7b10b3eb`. The observer stopped at its log-size bound and shut QEMU down normally. Its last captured printk timestamp is 128.713684 s and its first-kernel-failure field is null. This establishes neither a hang nor completed Android boot.

All line numbers and guest timestamps below refer to that single printk file. No boot arguments, device identifiers, UUIDs, raw media, or command-line manifests are reproduced. No guest, build, media read or media rehash was performed for this review.

## What the six-LUN path directly proves

| Layer | Direct observation | Evidence | Limit |
|---|---|---|---|
| Regular LUN enumeration | SCSI addresses 0:0:0:0 through 0:0:0:5 all report Direct-Access devices; sd bindings identify sda through sdf. | Lines 923–962, 987–998; 6.533918–6.664315 s | Enumeration alone does not establish every filesystem. |
| Guest partition discovery | sda: 15 partitions; sdb: 2; sdc: 2; sdd: 4; sde: 59; sdf: 9. | Lines 1493–1499; 7.515924–7.528401 s | This log does not independently validate GPT CRCs or every partition's contents. |
| Logical partition creation | odm_a→dm-0, product_a→dm-1, system_a→dm-2, system_ext_a→dm-3, vendor_a→dm-4. | Lines 3059–3063; 17.400089–17.454214 s | Super is a container, not a filesystem claimed mounted. The complete dm layer chain and physical extents were not inspected here. |
| Persistent filesystem mounts | Ten explicit `__mount(...)=0: Success` records, listed below. | Lines 3038–6265 | These are individual target successes; no /data target is present. |
| Early fstab processing | `mount_all /vendor/etc/fstab.qcom --early` succeeded. | Line 6268; 114.764054 s | Early mode does not establish a late userdata mount. |
| vold | Service started with PID 583. | Line 6119; 109.560407 s | Process startup and filesystem-support queries do not prove mounting or decryption. |
| Checkpoint | `markBootAttempt` child exited with status 0. `needsCheckpoint` was later called. | Lines 6343 / 6583; 118.724917 / 126.615282 s | No `needsCheckpoint` return/result, checkpoint commit, or userdata mount is observed. |

## Explicit successful mounts

Every row below is backed by a literal `__mount(source=...,target=...,type=...)=0: Success` message. The final device-mapper mount devices differ from the initial logical devices; this review does not invent the intervening mapping-table edges.

| Target | Logged source | Filesystem | Guest time (s) | Line / return |
|---|---|---|---:|---|
| /metadata | /dev/block/by-name/metadata | ext4 | 16.638573 | 3038 / 0 |
| /system | /dev/block/dm-8 | ext4 | 18.869117 | 3095 / 0 |
| /system_ext | /dev/block/dm-9 | ext4 | 20.897550 | 3128 / 0 |
| /product | /dev/block/dm-10 | ext4 | 21.143797 | 3140 / 0 |
| /vendor | /dev/block/dm-11 | ext4 | 21.526516 | 3152 / 0 |
| /odm | /dev/block/dm-12 | ext4 | 21.860333 | 3162 / 0 |
| /mnt/vendor/persist | /dev/block/bootdevice/by-name/persist | ext4 | 113.828616 | 6224 / 0 |
| /vendor/firmware_mnt | /dev/block/bootdevice/by-name/modem_a | vfat | 114.076599 | 6240 / 0 |
| /vendor/dsp | /dev/block/bootdevice/by-name/dsp_a | ext4 | 114.355522 | 6247 / 0 |
| /vendor/bt_firmware | /dev/block/bootdevice/by-name/bluetooth_a | vfat | 114.653149 | 6265 / 0 |

## Preserve the earlier failure and recovery

Metadata first reports `check_fs(): mount(...,/metadata,ext4)=-1: No such file or directory` at 12.819519 s (line 2952). Init then launches e2fsck on sda11 (line 2953); e2fsck reports journal recovery at 13.082067 s (line 2965), filesystem modification at 15.814684 s (line 3018), and raw returned status `0x100` at 16.139741 s (line 3028). The final metadata mount then explicitly returns 0 at 16.638573 s (line 3038). The initial failure must not be presented as the final result, and the eventual success must not erase it.

Persist likewise has a temporary check_fs mount at line 6162, an **unmount** at line 6165, and the final successful mount at line 6224. The earlier `full19-native031-readonly-followup.json` field `stages.android_filesystem_mount` incorrectly selected the unmount line. This addendum supersedes that classification while preserving the historical file unchanged.

## Unverified boundary

The captured log contains no explicit successful /data or userdata mount and no F2FS mount record. Filesystem-support queries, vold startup, markBootAttempt success and the needsCheckpoint invocation do not fill that gap. Encryption-key availability, user-data unlock, RPMB operation, checkpoint completion and completed Android boot remain unverified. The run also does not establish pristine factory provenance or an atomic device snapshot.

The companion JSON retains only selected sanitized evidence lines, their guest times, explicit return codes, and the rejected unmount false positive. All 93 mount-related matches in this final capture were examined; scheduled actions, support probes and unmounts were not counted as persistent mount success.

## Build and publication association

This is a documentation/evidence archive for [PR84](https://github.com/cyjin-yl/qemu-tb371fc/pull/84). Existing model code and tests are unchanged. The full19 qualification and runtime identities are recorded separately:

| Evidence | Identity | Recorded result |
|---|---|---|
| Full19 CI | [Run 46240224004](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/46240224004), source commit `b2705408fdd5c67753b098fcbb1201a681d504b8` | `completed` / `success`, from the existing status observation at 2026-11-29T08:46:00Z; not queried again for this archive. |
| Full19 runtime | `native-full031`, binary SHA-256 `a8122d00b3148e967674a816f71ea55faf1c7fd024f3f327f45af35b7b10b3eb` | The completed bounded observation described above. |
| PR76 publication boundary | [PR76](https://github.com/cyjin-yl/qemu-tb371fc/pull/76) remained on **full18** at the recorded publication check. | The full19 CI and runtime evidence must not be presented as a full19 revision already promoted to that PR. |

The original mount-review Markdown and JSON SHA-256 values are retained in the companion JSON. All original mount facts, metadata error/recovery records, the rejected unmount classification, and the unverified userdata boundary are preserved.

## Guest writes and original backing-file protection

The `Write Protect is off` messages describe the guest's **writable COW view**. The existing native031 input-policy/overlay review records six original LUNs attached, base files opened read-only, fresh per-LUN QCOW2 overlays, and unchanged bound inputs. These are the existing run's qualifications; the guest can write its overlays.

The companion JSON cites that review and its matching native031 run-receipt hash, preserving `prior_hash_qualification_only=true`. This documentation update did not open or re-hash the original media, and it does not claim that the guest-visible disks were read-only.

The sealed result names the verification record `input_verification`, with method `pinned prior full-hash completion plus current raw-file identities`. It records `raw_hash_recomputed_this_attempt=false`, `historical_complete_hash_receipt_verified=true`, and `post_hash_immutability_certified=false`. The six `overlay_creation` entries each record `create_returncode=0` and an empty `create_stderr`. These are selected existing receipt fields, not new checks performed by this archive. Prior hash qualification does not establish a fresh full-LUN content verification or post-hash immutability; snapshot consistency and factory provenance remain unverified.
