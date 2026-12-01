# Independent persistent UFS RPMB

The SM8250 UFS device has an optional RPMB region backed by a separate private
file. It executes UFS SECURITY PROTOCOL IN/OUT through the existing UTP, PRDT,
SMMU and interrupt path. Its initial media is blank and its authentication key
is unprogrammed. No reference key, successful authenticated reply, QSEE version
or trusted-application response is supplied by the host.

Enable it explicitly on a new private path:

```sh
mkdir -m 700 /private/virtual-rpmb
qemu-system-aarch64 -M tb371fc \
  -global qcom-sm8250-ufs.rpmb-file=/private/virtual-rpmb/media.bin \
  ...
```

The file must initially **not exist**, or contain a valid state created by this
model. An empty, malformed, truncated or unknown-version existing file is
rejected, never initialized over. Mount the containing directory writable when
using a container; atomic file replacement cannot work through a file-only bind
mount. The directory must be owned by the QEMU effective user and must not be
group/other writable. The state and stable sidecar lock are regular, singly
linked, owner-only `0600` files. Symlinks are rejected for both leaves.

Without `rpmb-file`, the existing disabled RPMB descriptor, SCSI responses,
ordinary LUNs, default migration format and all existing UFS properties retain
their behavior. Only the SM8250 wrapper exposes the option; PCI and generic
SysBus UFS do not acquire a new configuration property.

## Protocol and actual work

The single region is region 0 of W-LUN `0xc4`, with 512 addressable 256-byte
blocks (128 KiB). The descriptor advertises exactly that region and capacity.
SECURITY PROTOCOL IN (`0xa2`) and OUT (`0xb5`) require protocol `0xec`, protocol
specific value `0x0001`, byte lengths, consistent UPIU direction/length, a whole
number of 512-byte frames, and at most 64 frames. Other regions, INC_512 and
unsupported command fields fail with SCSI CHECK CONDITION.

| Operation | Implemented behavior |
| --- | --- |
| Program key, `0x0001` | Stores the guest's 32-byte key once, durably. An already programmed medium rejects another programming request, including after reset/reopen. |
| Read counter, `0x0002` | Returns the actual counter, echoes the submitted nonce, and calculates HMAC-SHA256 when a key exists. Unprogrammed media returns result `0x0007`, without a MAC. |
| Write data, `0x0003` | Checks programmed state, expiration, bounds, frame/header consistency, the final frame's MAC, and the supplied counter. Commits all selected data and increments the counter once per successful command. |
| Read data, `0x0004` | Reads real stored data, echoes the nonce, uses the standard zero read-counter field, and authenticates all returned frames with the MAC in the final frame. Invalid reads expose no stored payload. |
| Read result, `0x0005` | Selects the actual prior result; it does not perform another write or increment. |

HMAC covers the concatenation of bytes 228–511 of every frame, in order. The
production adapter uses QEMU's HMAC-SHA256 implementation, and compares all 32
MAC bytes without an early mismatch exit. It never accepts a fixed test MAC.
Bad authentication returns `0x0002`, stale counters `0x0003`, address failures
`0x0004`, and exhausted writes `0x0085`. Counter `0xffffffff` never wraps.
Unimplemented operations fail rather than reporting successful secure work.

The model snapshots the complete input from the PRDT before authentication or
persistence. An input DMA failure cannot program a key or commit a prefix of a
write. Output preparation does not consume the pending response: a failed
SMMU/DMA write can be retried with a valid buffer. Existing UFS completion and
interrupt handling remains authoritative. The model does not bypass the SMMU
or complete commands through a host-side peripheral-state oracle.

An authenticated write is a synchronous bounded operation in the existing UFS
execution context. The maximum payload committed per command is 16 KiB; the
independent medium is 128 KiB. This implementation does not claim hardware
latency, NAND endurance, multi-region support, RPMB purge, secure write protect
or original-tablet secure-storage identity.

## Persistence and failure semantics

The version-1 file contains a 128-byte header followed by 128 KiB of media data.
Header integers are big endian. The layout is:

| Offset | Bytes | Meaning |
| --- | ---: | --- |
| `0x00` | 8 | `QURPMB1` followed by NUL |
| `0x08` | 4 | Format version, 1 |
| `0x0c` | 4 | Header size, 128 |
| `0x10` | 4 | Block count, 512 |
| `0x14` | 4 | Persistent write counter |
| `0x18` | 4 | Key-programmed flag, 0 or 1 |
| `0x1c` | 4 | Reserved zero |
| `0x20` | 32 | Programmed key; zero before programming |
| `0x40` | 32 | SHA-256 of the complete file with this field zeroed |
| `0x60` | 32 | Reserved zero |
| `0x80` | 131072 | Data blocks |

The digest detects an incomplete or corrupted backing file. It is not an
authentication boundary against a host administrator. The key is necessarily
present in the private emulator backing file and memory. It is never exposed
as a QOM property, trace payload, protocol readback or device VMState field.
Request buffers, temporary complete images and released device state are
explicitly cleared before freeing them.

A stable sidecar lock remains held across file replacement. Before every
update the existing complete image is checked against its previous digest.
Updates write a new `0600` temporary file in the same directory, fsync it,
replace the complete state atomically and fsync the directory. The new key,
data and counter become an acknowledged success only after every step
succeeds. First creation is exclusive and cannot overwrite another file.

Any persistence failure latches an error until the device is reopened. This
includes a directory fsync failure after rename: the new file might already
exist, so continuing with the old in-memory counter would be unsafe. The
command receives an error, not an authentication success, and a guest reset
cannot clear that failure. On a later reopen, the complete old or new state is
read and validated. A previously acknowledged command is durable under the
host filesystem's normal fsync/atomic-rename contract.

Host administrators can still copy/restore private files. This software model
does not establish physical anti-rollback storage or recover an original
tablet's authentication key, write counter, encrypted data or TEE services.
No original regular UFS LUN is used as RPMB storage.

## Reset, migration and snapshots

HCE and board reset clear only volatile result/read state. They retain the
programmed key, counter and data. Reopening QEMU retains them through the same
independent file.

Enabled RPMB is deliberately non-migratable in this implementation. An ordinary
QEMU migration blocker refuses migration before serialization. The existing
SM8250 UFS `pre_save` and `pre_load` callbacks also reject RPMB explicitly,
covering snapshot APIs and incoming streams created by configurations without
RPMB. No new section is silently optional on load; no backend state is restored
from a snapshot; no key or write counter is serialized into device VMState.
Default-off streams retain their existing layout.

## Reproduction and evidence boundaries

The standalone test compiles the **production** frame engine and file backend
with warnings as errors and UBSan. OpenSSL and Python independently calculate
the expected authentication results. It covers protocol negatives, maximum
counter transition, durable restart, exclusive locking, invalid existing files
and injected failures of data fsync, rename and directory fsync. The syscall
failure wrappers belong only to its test adapter, not the production device:

```sh
python3 tb371fc/tests/test_ufs_rpmb_core.py --out /private/new-rpmb-core-results
```

The actual QEMU suite sends UPIUs through nonidentity SMMU mappings and real
PRDT buffers, including rejected input DMA and read-only output DMA. It checks
IRQ assertion/W1C, data and authenticated counter across HCE and process reset,
default-off behavior, and genuine `savevm`, `loadvm`, outgoing and incoming
migration paths. Its disabled snapshot and migration stream are produced by
QEMU and are not edited. `qemu-img` is needed for the private qcow2 snapshot
fixture. Use short output paths for Unix sockets:

```sh
python3 tb371fc/tests/test_ufs_rpmb.py \
  --qemu /path/to/frozen/qemu-system-aarch64 \
  --expected-qemu-sha256 ACTUAL_FROZEN_BINARY_SHA256 \
  --out /private/new-rpmb-qemu-results
```

Receipts state which executable/source hashes actually ran. Host-only results
are not QEMU validation, and these device tests are not Android, QSEE, original
Keymaster, original RPMB or physical-tablet acceptance. A normal Android boot
must still execute its own real trusted-service dependencies.

## Fixed public contracts

- [Linux UFS RPMB transport](https://github.com/torvalds/linux/blob/315f4bd234b3b8a3ed3a71fd4c53b110cf373720/drivers/ufs/core/ufs-rpmb.c)
  and [shared frame definitions](https://github.com/torvalds/linux/blob/315f4bd234b3b8a3ed3a71fd4c53b110cf373720/include/linux/rpmb.h).
- [SanDisk ufs-utils frame producer](https://github.com/SanDisk-Open-Source/ufs-utils/blob/fc0fcc26edd955522c16ba5f61e49498330d8955/ufs_rpmb.c)
  and [SCSI CDB producer](https://github.com/SanDisk-Open-Source/ufs-utils/blob/fc0fcc26edd955522c16ba5f61e49498330d8955/scsi_bsg_util.c).
- [OP-TEE client 4.6.0 RPMB frame/HMAC producer](https://github.com/OP-TEE/optee_client/blob/4.6.0/tee-supplicant/src/rpmb.c).
  Its optional RAM emulator is not used as the persistent backend.
- QEMU's [2026-10-26 RPMB proposal](https://www.mail-archive.com/qemu-devel@nongnu.org/msg1238658.html),
  particularly its [JESD220H descriptor/CDB references](https://www.mail-archive.com/qemu-devel@nongnu.org/msg1238668.html)
  and [authenticated access checks](https://www.mail-archive.com/qemu-devel@nongnu.org/msg1238666.html),
  corroborates field order, error precedence and result-register behavior. That
  proposal's volatile four-region storage is not imported or claimed durable.
