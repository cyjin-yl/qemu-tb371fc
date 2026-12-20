# Isolated IRIS2 HFI transport reference

## Status and scope

This component implements a finite, source-derived HFI queue transport using real
QEMU SMMUv2 translation and guest RAM. It is an increment toward a Venus model,
with no board instantiation or native probe-completion claim. The component and
13 unit cases in this change are authored source; this document records no build,
execution, physical-device, firmware, PAS authentication, migration or native
Linux qualification.

The fixed QEMU parent is `39d9bd999c5f126e6cd4b30dad0ec7a556c32c69`.
The Linux consumer source is `gregkh/linux@85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e`.
SM8250 selects HFI 6xx/IRIS2 in
[core.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/core.c#L844-L872). The actual probe path performs firmware setup,
firmware boot and HFI core initialization before returning from probe; it is not
deferred to the first codec session
([core.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/core.c#L290-L403),
[hfi.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi.c#L50-L82),
[firmware.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/firmware.c#L210-L295)).
Those are remaining native dependencies, not operations performed by this slice.

The component source slice covers six paths: the component C/header, its unit
C, this document, one source entry in `hw/misc/meson.build`, and a standalone
executable in root `meson.build`. A seventh path,
`.github/workflows/tb371fc-venus-hfi-reference.yml`, builds and executes the
isolated unit target through ordinary CI. Existing boards, components,
defaults, kernel/DT inputs and native-runtime acceptance gates remain unchanged.

## Primary source identities

All hashes below identify complete UTF-8 source files, not extracted snippets.
The first group is under the fixed Linux Venus directory linked above.

| Source | Bytes | SHA-256 |
| --- | ---: | --- |
| [hfi_venus.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c) | 41698 | `89e0dbeac4cf94d200eb9ebfc6a7798079408935cb3f5bdc4109e0c73f634b43` |
| [hfi_venus_io.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus_io.h) | 5063 | `767743e0ef215aca2fb39470cd3777c8880b14f9ceb41c220ed423c96caf4b7e` |
| [hfi_cmds.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_cmds.c) | 37732 | `6189fd20ba8a1d61ef9020623cf443e286fe46ba86df02c96bbe75681f80a053` |
| [hfi_cmds.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_cmds.h) | 7644 | `d9b6139557864319cb8fc8976fb2fa33d0f45a43339966f0e82ce9fad4de5d95` |
| [hfi_msgs.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_msgs.c) | 22575 | `b561a9f273808c6b2c9706e00a8340e79bd9652acd15afb58a3da92aa2ccc82a` |
| [hfi_msgs.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_msgs.h) | 5818 | `3844261450368c819719267c5a8453ed0f669548e331cf400a7caa5578a07f50` |
| [hfi_helper.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_helper.h) | 36579 | `61baed4108425e6524670478686bb1ab52f0669b7fda48bce2891b437d4775da` |
| [hfi.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi.c) | 11061 | `1abde9036d7abb7660051233f8d419b495cd3b2dee17b116f69261c65bbef87f` |
| [hfi_parser.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_parser.c) | 9771 | `0252cbb376905a41eedf531bda142eca5d40608b9f5cc401bef172c02306a29a` |
| [core.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/core.c) | 25461 | `cf0dfba57615501ffd43e51367a6bc203402263b370fbc0ef9411b9701c69699` |
| [firmware.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/firmware.c) | 8426 | `faf2f558e6a3c559f37783956c699a578580e2f8ee30a0bd45514bc4909bb8a6` |
| [pm_helpers.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/pm_helpers.c) | 25726 | `04e8647f7886696f892db754529c722341336f87a4959708a5a8d1278a0a410c` |
| [sm8250.dtsi](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/arch/arm64/boot/dts/qcom/sm8250.dtsi) | 177179 | `e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af` |

The reused QEMU SMMU is
[hw/arm/arm-smmuv2.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/hw/arm/arm-smmuv2.c),
39868 bytes, SHA-256
`3418c839a4b9ccee6ac0fdcbcbb6ed735e3f01599037d5d98342550209405d1c`.
The unchanged board is
[hw/arm/lenovo-tb371fc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/hw/arm/lenovo-tb371fc.c),
274032 bytes, SHA-256
`791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495`.
Its SMCCC dispatch is inline in that board source; this change adds no PAS9
service, firmware loader, Venus processor or host multimedia forwarding.

## Admission, inputs and unknown state

The QOM type is `qcom-venus-hfi-reference`, derived from SysBusDevice. It is
not user-creatable, is disabled by default, and has no board instance. Its
internal properties are `enabled-reference`, an explicit `reference-sid`,
and a link to the existing SMMUv2 device. Disabled realization rejects supplied
SID/SMMU inputs. Enabled realization requires SID 0x2100 or 0x2500. These are
the possibilities represented by the fixed DT match 0x2100/mask 0x400; choosing
one in a test is authored input, not measurement of a physical initiator.

Six named GPIO inputs describe power-known, power-on, interface-gate-known,
interface-gate-open, reset-known and reset-asserted, in that order. A connected,
nonzero `core` Clock is additionally required. Unknown/off input denies
register access and suppresses output IRQ. The gate input does not claim a
numeric interface clock. There is no guessed GCC parent carrier or reset
polarity beyond these explicitly supplied reference inputs.

Version and initial IRQ-mask values have separate known bits. Reset makes both
unknown. Unknown reads return a transaction error; zero-filled host fields are
not a silicon power-on image. An explicit software mask write may establish
the two supported bits; a known mask may retain its supplied reserved bits,
but the host cannot change them through this interface.

The normal libqemu object contains no backend attachment function or ready/auth
property. The only positive attachment helper is a static inline API guarded by
`QCOM_VENUS_HFI_UNIT_TEST` in the unit translation unit. It requires a fresh
enabled RESET epoch and callbacks for command handling and independent idle
observation. Version, mask, backend responses and idle state supplied there are
authored test inputs. The production component is compiled once without that
macro. No production command-line or board path can attach this test backend.

After table validation, CTRL_INIT enters WAIT_BACKEND without an attachment:
CTRL_STATUS remains zero and a doorbell is rejected. Successful production
native boot therefore remains unreachable in this slice. With the test backend,
CTRL_INIT admits the transport to RUNNING; the INIT status bit describes this
reference transport admission. The later successful SYS_INIT message separately
establishes `core_initialized`, required for idle/PC-preparation behavior.

## Actual translating DMA and queue contract

Every data operation first checks the existing SMMU's translation-enabled
condition, then performs an actual `dma_memory_read` or
`dma_memory_write` on the borrowed per-SID AddressSpace with memory attributes.
The query prevents architectural bypass admission; it does not replace the
translation or the operation's MemTxResult. The normal BQL serializes the model
callbacks. Each address/range is checked against 0xdfffffff and each actual
operation must independently return MEMTX_OK. A valid table cannot prove that
all future ring pages are present or writable.

[hfi_venus.c:22-95](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L22-L95) and
[queue initialization](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L750-L852) establish:

| Field | Accepted reference value |
| --- | --- |
| Table version / bytes | 0 / 192 |
| First header / header bytes | 24 / 56 |
| Queue count / active count | 3 / 3 |
| Queue order | CMD, MSG, DBG |
| Each ring | 819200 bytes, 204800 dwords |
| Header status / type | 1 / 0x01010000 OR queue index |
| Packet size / receive and transmit watermarks | 0 / 1 and 1 |
| rx_req / tx_req | Each 0 or 1 |
| Receive/transmit IRQ status | Both 0 in the supported contract |
| Indices | Each strictly less than 204800 |
| Ring start | table + 192 + queue-index * 819200 |
| UC address / QT address | Equal, 4 KiB aligned |
| UC advertised size / QT info | 0x300000 / 1 |

The ring capacity is not 1024 or 12288 bytes. Those constants are packet buffers
from lines 42 and 47 of the primary source. They bound this reference's copied
command and response packets; they are not universal silicon packet limits.

All three headers are validated at admission. `pkt_drop_cnt` is not checked
because the primary initialization does not assign it. Nonzero indices are
allowed on ordinary interface resume. Subsequent active queue reads revalidate
the fixed fields and device-owned indices: CMD read_idx and MSG write_idx must
agree with the component's last committed value. CMD write_idx and MSG read_idx
remain host-owned observations. DBG has a validated header but no produced
debug packets or invented diagnostics in this slice.

UC size is an advertised span, not evidence that a single contiguous allocation
exists. The table and rings occupy the source-derived queue layout. An optional
nonzero SFR address must be 4 KiB aligned and its independently translated first
word must advertise 4096 bytes. The model does not clear SFR or fill unused
shared-memory pages.

## Commands, publication and faults

The finite accepted host commands are SYS_INIT (0x10001, 12 bytes, architecture
1), SYS_PC_PREP (0x10002, 8 bytes), SYS_GET_PROPERTY (0x10006, one image-version
property 6, 16 bytes), and SYS_SET_PROPERTY (0x10005: one debug property 1,
24 bytes/mode 1, or one power-plane property 5, 20 bytes/boolean).
The primary construction is in [hfi_cmds.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_cmds.c) and its packet
definitions are in [hfi_cmds.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_cmds.h). Other packets fail closed.

The backend receives a bounded copied command and must not access guest RAM.
Its zero-or-one copied response must match the finite response contract. In
particular a successful SYS_INIT reply needs error=0, size greater than 16 and
num_properties greater than zero; the HFI6 static-capability parser does not
waive these checks
([hfi_msgs.c:253-280](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_msgs.c#L253-L280),
[hfi_parser.c:264-309](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_parser.c#L264-L309)).
The unit's 24-byte successful reply carries one authored MAX_SESSIONS property.
It does not assert an observed firmware capability or firmware identity.

The publication boundary is explicit:

1. Read and validate actual CMD packet and queue headers. Call the backend once.
2. If MSG is full, set its device-side tx_req and retain that response. CMD
   read_idx is unchanged. A later real doorbell retries without invoking the
   backend again. Linux checks tx_req after consuming MSG and may send that
   retry ([hfi_venus.c:687-717](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L687-L717)).
3. With space available, clear tx_req if needed. Commit CMD read_idx before
   exposing any response and update CMD rx_req from the observed remaining work.
4. Write the response bytes, splitting at ring wrap when needed. Publish MSG
   write_idx only after all payload writes succeed.
5. Update response/core state, then add a new message IRQ only if the actual
   MSG header's host-owned rx_req requested it.

One dword is kept empty. A full-ring backend call is not a consumed command:
backend call count can be one while commands_consumed remains zero. A CMD-index
write fault exposes no response. A later payload/index fault retains the
already committed CMD index and any RAM bytes already written. If the second
wrapped segment faults, the first segment is not rolled back; MSG write_idx,
publication count and a new IRQ remain uncommitted. All such failures enter a
terminal FAULT epoch, rejecting further doorbells until reset. They do not
synthesize a watchdog or erase a message IRQ published before the fault.

The 32-command work limit per doorbell is an explicit reference scheduling
budget. It retains unconsumed bytes and indices and records a yield. Only a
later actual doorbell continues; no timer silently drains the remainder and a
yield is not queue completion. This limit is not attributed to the hardware.

DMA counters count successful AddressSpace calls/bytes in the reset epoch.
An unsuccessful multi-segment operation may still have changed RAM before
failure; these counters alone are not a complete bus-transaction trace.

## Registers, IRQ and PM

All supported accesses are aligned little-endian 32-bit accesses. Offsets below
are relative to the 1 MiB Venus aperture, whose primary DT base is 0x0aa00000.
The component is not mapped at that base by this change. Definitions come from
[hfi_venus_io.h](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus_io.h).

| Offset | Supported use |
| --- | --- |
| 0xa001c | IRIS2 CPU_CS A2H clear; writing 1 clears the message source |
| 0xa0048 / 0xa004c | CTRL_INIT / CTRL_STATUS |
| 0xa0050 / 0xa0054 | Queue table info / address |
| 0xa005c | Optional SFR address |
| 0xa0064 / 0xa0068 | UC address / advertised size |
| 0xa0148 / 0xa0150 | H2X enable 0 or 1 / actual H2A doorbell 1 |
| 0xa0168 | X2RPMH reference quiesce request |
| 0xb0000 | Explicitly known version only |
| 0xb000c / 0xb0010 | Pending IRQ status / IRQ mask (1 masks) |
| 0xb0054 / 0xb0058 | Debug-LPI request / released status |
| 0xb0088 | Supported zero preset write |
| 0xc0010 | Reference CPU WFI observation |
| 0xe0000 / 0xe0004 | AON-LPI request / acknowledgement |

Message source is bit 2; IRIS2 watchdog would be bit 3, but this transport never
fabricates a watchdog event. New notification follows successful payload and
index publication and MSG rx_req=1. MSG rx_req=0 still permits polling and
preserves an already pending source. The synchronous-command writer explicitly
requests an interrupt through MSG rx_req
([hfi_venus.c:414-426](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L414-L426)); the host read path resets
rx_req according to whether the message ring is empty. H2X enable is not
invented as an A2H notification gate. The IRIS2 ISR writes CPU_CS clear=1 and
skips the legacy wrapper-clear write
([hfi_venus.c:1127-1156](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L1127-L1156)).
The unsupported wrapper-clear offset and other unknown MMIO fail closed.

The PM states describe a bounded reference protocol, not execution of a Venus
CPU or confirmation that physical power rails changed:

| State / event | Result or necessary observation |
| --- | --- |
| RESET + valid CTRL_INIT | WAIT_BACKEND, or RUNNING with test-only admission |
| RUNNING + PC_PREP reply published | PC preparation accepted; not yet idle |
| Idle observation | Core initialized, no pending response, real CMD and MSG empty, backend idle |
| PC_READY | Accepted PC_PREP and the independent idle observation |
| X2RPMH=3 | Requires PC_READY; enters QUIESCING |
| AON control=1 | Requires quiescing/drained state; acknowledges this reference request |
| Debug control 7 then 0 | Requires AON acknowledgement and retained readiness; enters SUSPENDED |
| Suspended reconfiguration | Table/status become unknown until a fresh valid CTRL_INIT |
| Ordinary CTRL_INIT resume | Revalidates actual headers and retains logical core initialization |
| Reset assertion | New empty reference epoch; no DMA or guest-memory clearing |

The primary IRIS2 path polls CPU WFI plus CTRL idle/PC_READY
([hfi_venus.c:1541-1654](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L1541-L1654)) and its halt path uses
X2RPMH, AON and debug LPI
([hfi_venus.c:561-658](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L561-L658)).
The fixed Linux resume rewrites table registers without repeating SYS_INIT.
For that reason suspended reconfiguration invalidates table/status observations
but preserves `core_initialized`. Both status reads reject the stale
configuration without reading old queues. No secure-monitor remote-state
transition is implemented or inferred from this reference PM sequence.

Reset discards backend admission and cached pending replies. It neither drains
nor replays them and never changes guest RAM. After a new admission,
revalidation and explicit doorbell, previously unconsumed bytes still present
in guest RAM can be submitted again; reset is not a promise of global
exactly-once execution. Clock/power unknown or off freezes accesses and IRQ,
without guessing regulator retention behavior.

A registered VMStateDescription marks this component unmigratable. This slice
provides no migration wire or post-load replay semantics; a missing VMState
descriptor would not have expressed that restriction.

## Unit architecture and verification contract

Root Meson adds `test-qcom-venus-hfi` only for the aarch64-softmmu TB371FC
configuration. It links the same libqemu objects, target dependencies and stubs
used by the target; the component C is not included/recompiled in the unit TU.
Only the unit TU defines the inline attachment macro. The build configuration
is the existing [tb371fc/scripts/build.sh](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/tb371fc/scripts/build.sh)
with its fixed TB371FC device list, `--without-default-features`
configuration and qtest support. The output executable is at the build root, not
`build/tests/unit/`.

The intended interface is `test-qcom-venus-hfi --tap`. This document does not
claim those commands have run. The test initializes QEMU with machine=none,
qtest, no CPU option, no defaults, no display and paused execution. No CPU or
guest is created, and no QEMU main loop or firmware input is used. The existing
qemu_init contract already holds the BQL and replay mutex
([system/main.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/system/main.c#L73-L85)); the unit does not lock them twice.

One stable process-lifetime environment owns 8 MiB of private RAM and the real
SMMUv2 instance. Each fixture performs an actual SMMU reset and clears private
RAM before constructing its page tables. Both 0x2100 and 0x2500 are exercised.
IOVA 0x10000 translates to PA 0x80210000, so a bypass cannot accidentally satisfy
the positive DMA check. Fault cases use actual missing/readonly PTEs and actual
readonly RAM overlays, not mocked DMA return codes.

Every case creates its own endpoint, IRQ sink and register AddressSpace.
Both SysBus devices use `sysbus_realize`. AddressSpace destruction queues RCU
work; the unit drains it before releasing the endpoint owner or reusing its
stack fixture. Overlay removal also drains old FlatViews before releasing the
overlay. The borrowed SMMU stream AddressSpaces are not forcibly destroyed.
The existing SMMU's stream-owner lifetime is kept explicitly process-long;
this unit does not claim SMMU hot-unplug/unrealize reclamation support. The one
external SMMU register view is destroyed and drained before qemu_cleanup.

The authored TAP cases are:

| Case suffix under /venus-hfi/ | Distinguishing observation |
| --- | --- |
| defaults-no-backend | Disabled/unknown inputs and absence of backend cannot complete boot |
| table-contract | Actual translated table/header/SFR rejection, including dword-vs-byte capacity |
| translated-init-irq | Nonidentity translation and RAM publication visible at IRQ assertion |
| msg-rx-req | Fresh rx_req=0/1 notification behavior and preservation of an earlier pending source |
| ring-wrap | CMD and MSG wrap through real RAM |
| msg-full-retry | tx_req, one backend call, no premature consumption, explicit retry |
| doorbell-budget | 32 plus remaining commands; no silent drain |
| translation-faults | Architectural bypass, missing mappings and readonly output fail |
| index-commit-faults | Separate CMD-index and MSG-index failures through readonly RAM overlays |
| partial-output-fault | Earlier output segment retained, no later publication/IRQ |
| packet-ownership | Invalid packets/device-owned index mutation and preservation of older IRQ |
| reset-external-gates | Access gating, full RAM unchanged by reset, fresh admission required |
| pm-reconfiguration | Independent idle gates, ordered suspend and stale-status rejection on resume |

These are 13 cases, one host process and zero migration cases. Looped fixture
epochs are internal subcases, not extra TAP test names or guest boots. The
positive 24-byte SYS_INIT reply, carrier, initial mask/version and backend idle
events are explicitly authored input. A passing component test would establish
only the tested transport behavior.

## Remaining native prerequisites

This slice does not establish a firmware image or authentication, a PAS9 boot or
shutdown backend, actual Venus CPU execution, trusted runtime PM, physical SID
selection, actual reset/version/mask values, an interface-clock carrier, codec
sessions, V4L2 enumeration, functional encode/decode or any physical display/GPU
path. Existing VIDEOCC/GDSC source or component qualification does not close
those gaps.

Native enablement needs separate evidence and an explicit reviewed integration.
No Linux driver binding, ICC sync-state release, strict CPU-to-L3 acceptance,
or native Venus probe success is inferred from this transport/reference source.
