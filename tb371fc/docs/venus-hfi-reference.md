# IRIS2 HFI reference and opt-in board wiring

## Status and scope

This component implements a finite, source-derived HFI queue transport using real
QEMU SMMUv2 translation and guest RAM. The optional board route described below
connects it without a production backend. The newly authored bounded-continuation
change awaits normal CI. Historical 13-case results below do not verify the new
16-case revision. This source document does not turn unit behavior into firmware,
PAS authentication, native probe, ICC sync or physical-device qualification.

The original isolated component parent is `39d9bd999c5f126e6cd4b30dad0ec7a556c32c69`.
The board slice below uses the independently reviewed provider parent
`c2a2429dfa38fe85d75a9c0cb44951b502cd3444`.
The Linux consumer source is `gregkh/linux@85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e`.
SM8250 selects HFI 6xx/IRIS2 in
[core.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/core.c#L844-L872). The actual probe path performs firmware setup,
firmware boot and HFI core initialization before returning from probe; it is not
deferred to the first codec session
([core.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/core.c#L290-L403),
[hfi.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi.c#L50-L82),
[firmware.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/firmware.c#L210-L295)).
Those are remaining native dependencies, not operations performed by this slice.

The original isolated component source slice covered six paths: the component C/header, its unit
C, this document, one source entry in `hw/misc/meson.build`, and a standalone
executable in root `meson.build`. A seventh path,
`.github/workflows/tb371fc-venus-hfi-reference.yml`, builds and executes the
isolated unit target through ordinary CI. That isolated slice left boards and
runtime defaults unchanged. The explicit board selector below is a separate
integration; kernel/DT inputs and native-runtime acceptance gates remain unchanged.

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
The historical board at that original component parent is
[hw/arm/lenovo-tb371fc.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/hw/arm/lenovo-tb371fc.c),
274032 bytes, SHA-256
`791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495`.
Its SMCCC dispatch is inline in that board source. The HFI component and new
board route add no PAS9 backend, firmware loader, Venus processor or host
multimedia forwarding; the separate optional SCM refusal route is unchanged.

## Admission, inputs and unknown state

The QOM type is `qcom-venus-hfi-reference`, derived from SysBusDevice. It is
not user-creatable and is disabled by default. Only the explicit board selector
below instantiates a board child. Its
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

The 32-command work limit per batch is an explicit reference scheduling budget.
The first batch requires an actual doorbell. If that batch reaches its limit
with commands remaining, it retains a continuation token and schedules one
guarded bottom half on the main AioContext. Each later BH poll processes at most
32 more commands. A real doorbell coalesces an already scheduled continuation;
a register read never consumes commands. A yield is not queue completion, and
this budget is not attributed to hardware.

A full MSG ring retains its pending response but clears the continuation token.
It must wait for the existing host read/tx_req/doorbell retry; it does not spin a
BH, retry from a status read, or retry merely because an external gate reopens.
The continuation supplies no invented packet, ready flag, acknowledgement or IRQ.

DMA counters count successful AddressSpace calls/bytes in the reset epoch.
An unsuccessful multi-segment operation may still have changed RAM before
failure; these counters alone are not a complete bus-transaction trace.

## Registers, IRQ and PM

All supported accesses are aligned little-endian 32-bit accesses. Offsets below
are relative to the 1 MiB Venus aperture, whose primary DT base is 0x0aa00000.
The original isolated component slice did not map that base. The current
board maps it only when the default-off venus-hfi-reference selector is enabled.
Definitions come from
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
without guessing regulator retention behavior. It also cancels scheduling while
retaining an already-notified continuation token. Restored known availability
may schedule that token again, but the GPIO/Clock callback itself performs no
DMA. Fault, reset, CTRL_INIT and entry to quiescing erase the token. Successful
enabled realization allocates the guarded BH; unrealize ends the reference epoch,
cancels/deletes the BH and clears its pointer before the endpoint can disappear.
Disabled realization creates no BH.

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

The intended interface is `test-qcom-venus-hfi --tap`. The new 16-case source
revision has not been executed for this change. The test initializes QEMU with
machine=none, qtest, no CPU option, no defaults, no display and paused execution.
No CPU or guest is created and no firmware input is used. The new tests call
bounded, real `aio_bh_poll(qemu_get_aio_context())`; they do not invoke the
endpoint's internal batch or BH callback or run a full QEMU main loop. The
65-command budget oracle uses only its initial doorbell. Separate coalescing and
backpressure cases intentionally exercise real host doorbells. The existing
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
| doorbell-budget | One doorbell, then real BH polls: 65 GETs commit as 32 / 64 / 65 |
| translation-faults | Architectural bypass, missing mappings and readonly output fail |
| index-commit-faults | Separate CMD-index and MSG-index failures through readonly RAM overlays |
| partial-output-fault | Earlier output segment retained, no later publication/IRQ |
| packet-ownership | Invalid packets/device-owned index mutation and preservation of older IRQ |
| reset-external-gates | Access gating, full RAM unchanged by reset, fresh admission required |
| pm-reconfiguration | Independent idle gates, ordered suspend and stale-status rejection on resume |
| host-backpressure-continuation | Linux notification decisions: held INIT plus 32 GETs finish without an invented tail doorbell |
| continuation-external-gates | Five known/level inputs and a connected Clock freeze scheduled work; restoration schedules without inline DMA |
| continuation-cancel | Coalescing, invalid doorbells, cold/asserted reset, later real translation fault, unrealize and disabled realization |

These are 16 cases, one host process and zero unit migration cases. The original
budget method is revised and three methods are appended; the other 12 original
method bodies are unchanged. Looped fixture epochs are internal subcases, not
extra TAP names or guest boots. The positive 24-byte SYS_INIT reply, carrier,
initial mask/version and backend idle events are explicitly authored input.
A passing component test would establish only the tested transport behavior.

## Bounded continuation revision

The sole source parent for this revision is
`4d1ef80939eb8b4c2c34c6f977e8174c882723be`; the normal push selector is
`codex/venus-hfi-continuation-20261213-847964cc`. It changes only the component
C/header, unit C, board smoke source inventory/unit identity, this document and
the board workflow. No backend or firmware input is added.

The host-side oracle uses the fixed Linux
[CMD write notification](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L391-L429)
and
[MSG read retry](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/hfi_venus.c#L687-L717):
the former rings only when CMD.rx_req asks; the latter rings only after a
successful MSG read observes MSG.tx_req. Setting CMD.rx_req after a budget
yield does not itself notify the host.

The first oracle enqueues 65 literal 16-byte GET commands. The sole doorbell
commits CMD read index 128; successive real BH polls commit 256 and 260.
Backend calls are exactly 32, 64 and 65, with two budget yields and no response
or IRQ. An empty later poll causes no DMA. The fixed
[async.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/4d1ef80939eb8b4c2c34c6f977e8174c882723be/util/async.c#L181-L227)
takes one pending-list slice before invoking callbacks, so a callback's
rescheduled BH belongs to a later poll; no hardware delay is invented.

The second oracle starts with valid authored PC replies occupying the MSG ring.
A held six-dword INIT response has only a five-dword gap including the empty
slot. Thirty-two later GET writes cannot make space. Real BH polls and a gate
off/on cycle must leave the cached reply, RAM and DMA counters unchanged.
Only a successful host MSG read observing tx_req=1 sends a retry doorbell.
That batch publishes INIT and consumes 31 GETs: CMD read/write are 127/131,
MSG write is 6 and MSG.tx_req is zero. Another host read sends no doorbell.
One BH poll alone consumes the last GET, leaving CMD read 131. These prior
PC replies and the backend response are owned test input, not observed firmware
messages.

The fault oracle starts CMD at word 848. After 32 GETs its read index is 976,
exactly the next IOVA page; write index is 980. Removing that actual SMMU PTE
before the BH poll must retain the first 32 commits, fault the next read with
complete FSR 0x402, and produce no HFI IRQ. Restoring the PTE or reopening a gate
must not resume the FAULT epoch. Separate reset and unrealize cases cancel a
scheduled token without changing guest RAM; reinitialization without a fresh
test-only backend remains WAIT_BACKEND.

The board smoke's captured source closure grows from 26 to 30 files by adding
these unchanged scheduling dependencies at the fixed parent. They are captured
before and after testing, alongside all prior sources; the unit file has an
independent current identity pin.

| Added source | Bytes | SHA-256 |
| --- | ---: | --- |
| util/async.c | 20595 | `0f49c8dc78668e33e5407c5bed34c90c8e217ff605de2fb77a5e631535308e3c` |
| util/main-loop.c | 17478 | `70384823d9fc7f78785019be5bd521e1b18a70b5a98eb844db53c9704f39b7ea` |
| include/qemu/main-loop.h | 15706 | `05cd9c98cabe13559abad57756fc9a293e2c2327f0663362c3324d7ec58f4517` |
| include/qemu/aio.h | 29447 | `cf09cfeac28079e27bb08b816a2f4306bd3ee8f34bb189de225a3fb7792a50c2` |

The owned board payload, its 20 checks and 512-access ceiling remain unchanged.
The workflow still captures the same two host executable paths before and after
testing. The unit keeps its 60-second command limit; the board smoke keeps
240 seconds and the job keeps 25 minutes. These are test limits,
not evidence that the new cases have run. Production still has no backend:
this scheduling change cannot authenticate firmware, leave WAIT_BACKEND through
a command, bind the Linux driver or release an ICC initial floor.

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

## Default-off board slice

The original board slice covered six paths: the board, one comment in the
component C and one in its header, this document, the owned board smoke, and its
normal push workflow. At that stage the HFI executable code, types, register
declarations, unit C and both Meson definitions were unchanged. All provider
changes came from the sole parent above. The continuation revision changes the
component and unit as described here; it leaves board/provider wiring unchanged.

The machine properties are:

| Property | Contract |
| --- | --- |
| `venus-hfi-reference` | Boolean, default false; immutable after CPU creation |
| `venus-hfi-sid` | Explicit 0x2100 or 0x2500 reference selection; required with the selector and rejected without it |
| Other provider properties | Remain separately explicit; the board does not quietly enable VIDEOCC, GDSC or the GCC parentless policy |

These SID values come from a finite source-defined match, not an observation of
the actual VPU initiator. Neither selection identifies a physical master or
establishes that it is sufficient for a native driver/firmware pairing.

Off does not instantiate the HFI child, map its aperture, connect its IRQ or
enable either provider's HFI observation property. It adds no HFI migration
section. On creates /machine/venus-hfi, maps exactly the 1 MiB aperture at
0x0aa00000, links the existing apps SMMUv2, and connects its one output to GIC
SPI 174 (INTID 206). The existing component unmigratable VMState is registered
by normal device realization. It rejects outgoing migration, incoming load and
snapshot restore while this child exists. A valid migration stream is not tested
or supported by this slice.

| HFI input | Existing provider and output | Meaning retained |
| --- | --- | --- |
| Power known / on | MVS0C GDSC state-known[0] / power[0] | Actual modeled MMCX parent and local GDSC request |
| Core Clock | VIDEOCC video_cc_mvs0c_clk | A real carrier; QEMU slot 5, not Linux DT clock ID 1 |
| Interface gate known / open | GCC video-axi0-gate-known[0] / branch-open[197] | Explicit digital gate, not a frequency |
| Bus reset known / held | GCC video-axi0-reset-known[0] / reset[43] | A qualified whole-word observation of GCC +0xb024, bit 2 |
| Core reset known / held | VIDEOCC mvs0c-reset-known[0] / reset[2] | A qualified whole-word observation of VIDEOCC +0xc34, bit 2 |

The board ORs **two** reset inputs with three-valued knowledge: either known
assertion means known-held; two known deassertions mean known-released; all other
combinations remain unknown. It publishes a known level before granting the
known flag and withdraws the flag before discarding an unknown level. Repeated
unchanged observations do not create an artificial reset edge. Provider cold
reset or pre-load withdraws knowledge rather than assuming a silicon reset
image. No third physical reset, fixed known=1, test GPIO injection or guessed
interface frequency is introduced.

The GCC parentless reference policy must be selected explicitly if the
unconnected VIDEO_AXI0 parent is to yield a known digital gate. This does not
make a numeric interface carrier available. The owned smoke selects the
already implemented profiles explicitly and supplies actual guest register
writes; it never calls provider QTest fixture setters.

### Register addresses used by the owned board smoke

These absolute addresses add the source offsets to 0x0aa00000. UC and QTBL refer
to shared queue memory, not a VPU firmware entry point or reset PC.

| Register | Address |
| --- | --- |
| CTRL_INIT / CTRL_STATUS | 0x0aaa0048 / 0x0aaa004c |
| QT_INFO / QT_ADDR | 0x0aaa0050 / 0x0aaa0054 |
| UC_ADDR / UC_SIZE | 0x0aaa0064 / 0x0aaa0068 |
| H2X enable / host doorbell | 0x0aaa0148 / 0x0aaa0150 |
| Wrapper IRQ status / mask | 0x0aab000c / 0x0aab0010 |
| CPU status (WFI observation) | 0x0aac0010 |
| GCC VIDEO_AXI0 gate and bus reset | 0x0010b024 |
| MVS0C core branch and reset | 0x0abf0c34 |
| MVS0C GDSC control | 0x0abf0bf8 |

No initial HW_VERSION, WFI, IRQ mask, firmware-side register map, processor
configuration or interrupt is inferred from these host register definitions.

A separate host-source comparison is fixed to
MiCode/Xiaomi_Kernel_OpenSource@2fdca387269615872d4ff798e8da7d33345c1338.
In techpack/video/msm/vidc/hfi_iris2.c, both UC_ADDR and QTBL_ADDR receive
iface_q_table.align_device_addr. In drivers/soc/qcom/peripheral-loader.c,
the loader checks and relocates e_entry; drivers/soc/qcom/subsys-pil-tz.c
passes only pas_id to AUTH_AND_RESET and obtains that id from qcom,pas-id.
The complete matching Kona device-tree binding has not been established here.
These sources do not identify a Venus processor configuration or reset PC,
nor do they turn the queue addresses into a firmware entry or select a physical
PAS domain for this board.

| Fixed comparison source | Bytes | SHA-256 |
| --- | ---: | --- |
| techpack/video/msm/vidc/hfi_iris2.c | 14430 | 460381587f115f75ffb9c9753a62ed469fec0b016fa1e30609fead0434da878d |
| drivers/soc/qcom/peripheral-loader.c | 45906 | b25e3aa0a09a09be2653513216b3f7afdc90a021c9f34e2a624ca89e84c77c63 |
| drivers/soc/qcom/subsys-pil-tz.c | 31946 | 37b5354cf7c89af267dc520f386dc5d1e711b7a6baa812171073b8702d854976 |

### Authored execution matrix and limits

The new test_venus_hfi_board.py reuses the reviewed SCM smoke's bounded
QMP/QTest framing, regular-file snapshots and process cleanup. It does not reuse
its SMC expectations or replace production MMIO with a Python classifier.

Five bounded binutils processes assemble, link, extract and inspect one owned
AArch64 mailbox. The linked ELF fixes the load address and has no unresolved
relocations. QTest supplies owned RAM and reads the mailbox; every device access
is an actual TCG load or store. Separate EL1/EL2 exception-vector paths retain
ESR, FAR, ELR and the exact access PC. A required refusal must be a same-EL
synchronous external abort, not merely a zero-filled read. The program has no
libc, firmware, CPU permission bypass or ready-return stub.

The 20 named checks use 11 QEMU processes:

| Owned processes | Required observations |
| --- | --- |
| Selector absent and explicit off (2) | No HFI child, unmapped read/write aborts, no HFI loadvm blocker |
| On with 0x2100 and on with 0x2500 (2) | Creation-only properties, unknown-state refusal, real providers, nonidentity table translation and status zero |
| Rejected start configurations (5) | Missing SID, SID without selector, invalid SID, disabled required VIDEOCC profile, and -only-migratable |
| Incoming off and on controls (2) | The same owned invalid eight-byte stream reaches ordinary stream rejection off, and the HFI VMState refusal on |

The 0x2100 process additionally tests both known reset assertions, independent
clock/gate/power barriers, malformed table bytes, stream mismatch, architectural
bypass, translation failure and read-permission failure. Its outgoing migration
and HMP load attempt must reject at the selected device's existing migration
gate. These are rejection-path observations, not successful restoration.

The positive DMA fixture maps only the table's page: IOVA 0x10000 translates to
PA 0x81010000 through actual SMMUv2 tables at 0x80600000. The 192-byte table is
read from that physical page, with the advertised three-ring geometry unchanged.
Other ring pages remain unmapped. A valid INIT reaches WAIT_BACKEND; CTRL_STATUS
stays zero. Enabling the host doorbell and placing an owned SYS_INIT packet in
RAM still cannot attach a backend: doorbell access is rejected, the entire
512-byte owned table/command witness remains byte-identical, CMD consumption and
MSG publication do not occur, and HFI pending stays clear.

The permission case selects user access through the real S2CR and removes user
permission from the leaf PTE. The invalid-PTE case produces a translation fault.
Both must leave the expected SMMU context FSR/FAR and GIC INTID 129 pending,
while INTID 206 remains clear. Clearing the actual SMMU FSR must drop that
pending level. The smoke reads GICD_ISPENDR directly; the fixed GIC implementation
ORs the line level into that register for a level-triggered SPI. **It does not
intercept any output or enable a CPU interrupt interface.** Thus it observes
real distributor pending state, not an IAR cycle or CPU IRQ-handler execution.

The first ordinary board run, 49068206623, built with Werror and passed all
13 unit cases, then stopped at owned MMIO request 130: the smoke expected zero
from a nonfaulting context FSR but read 0x400. This fixture selects AArch64
through CBA2R.RW; arm-smmuv2.c adds the read-only address-format bit to FSR reads.
The corrected checks require the complete values 0x400, 0x402 or 0x408, with no
mask hiding additional fault bits. A read after the real W1C now requires 0x400
and the separate GIC pending check still requires deassertion. The fault-bit
values are reported separately from the complete FSR. No model behavior is
changed, and this correction alone does not establish later checks as executed.

There are at most 512 owned MMIO requests, 16 polls per register, five seconds
per mailbox completion and 60 seconds per QEMU rig. Compiler tools and rejected
starts have separate finite subprocess timeouts. Only the first eight and last
eight request samples are retained, with the omitted count explicit. Files used
for finite subprocess output are capped at 64 KiB, the smoke report at 128 KiB,
and the outer CI verdict at 64 KiB. These bounds do not imply a physical-device
deadline.

The normal push workflow builds only AArch64 system QEMU and the current
16-case HFI unit with Werror. The latter's positive callback remains confined to
its unit translation unit; none is available to the production board or mailbox.
The workflow requires exact TAP names/numbering/plan, no skips/TODO or stderr,
the complete 20-check mailbox result, and initial/final source and host ELF
identity. The mailbox separately retains its assembly/object/ELF/raw payload
identities. On failures it retains finite error and last-request fields.

A passing board smoke would establish only these owned software behaviors.
It would not establish actual firmware execution, a firmware-side interrupt
mapping, authentication, native Venus probe completion, V4L2 enumeration,
successful power collapse, ICC synchronization or the strict CPU-to-L3 oracle.
The ordinary Linux/QEMU runtime wrappers, 184 checks and their failure policy
are unchanged.
