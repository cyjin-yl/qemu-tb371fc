# Venus SCM request boundary

The original component is a stateless parser and refusal-only adapter for the
fixed Venus SCM register ABI. Its C, six-case unit and unit Meson entry
remain byte-for-byte those of
`19e15aa9bf9c8ea6f7a6581419352fcf24664877`, tree
`0936a5b78e7083135cbed343538d9eb9b4159a2f`. That commit is the parent of the
board integration described at the end of this document. It retains the
separate HFI component and the externally integrated `a3586a3` correction.

The board integration adds an explicit, default-off route to the refusal
adapter for four ordinary ARM64 PAS 9 calls. It adds no service backend,
firmware loader, guest-memory access, DMA, authentication, remote processor or
HFI endpoint. The header changes only its former no-board-installation comment
to state that the helper itself creates no device or QOM registration and a
board may explicitly select its refusal route. Types and declarations do not
change. The new board call site is the sole additional production connection.

## Register contract

The input is the eight registers passed by the existing SMCCC provider bridge.
The `aarch64` parameter is the caller's execution state. The parser requires
AArch64 and exact ordinary ARM64 SiP function IDs; it does not normalize bits,
ignore upper bits or accept ARM32, fast-call or INFO variants.

| Request | Exact x0 | Exact x1 (arginfo) | Ownership and arguments |
|---|---|---|---|
| INIT_IMAGE | `0x42000201` | `0x82` | x2 = PAS 9; x3 is opaque metadata address |
| MEM_SETUP | `0x42000202` | `3` | x2 = PAS 9; x3/x4 are opaque base/size |
| AUTH_AND_RESET | `0x42000205` | `1` | x2 = PAS 9 |
| SHUTDOWN | `0x42000206` | `1` | x2 = PAS 9 |
| REMOTE_STATE | `0x4200010a` | `2` | x2 is 0 or 1; x3 = remote id 0 |

The remote-state id is not the PAS id. The five kinds are taken from the
[SCM wrappers](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/firmware/qcom/qcom_scm.c#L480-L495)
and [PAS wrappers](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/firmware/qcom/qcom_scm.c#L588-L780).
The [argument encoding](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/firmware/qcom/qcom_scm.h#L19-L42)
makes INIT_IMAGE's second argument RW: `QCOM_SCM_ARGS(2, VAL, RW) == 0x82`.
The [SMC encoder](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/firmware/qcom/qcom_scm-smc.c#L158-L180)
selects ordinary calls for these non-atomic wrappers. This component does not
claim that a new guest has selected or executed this convention.

### Parser result and output ownership

`qcom_venus_scm_decode(args, aarch64, &kind)` reads a valid eight-register
array. `kind` is a required, separate writable enum object; it must not alias
the input array. The input registers are never modified.

- Unknown function, caller bitness, PAS id or remote id/state:
  `UNHANDLED`, with `kind = REQUEST_NONE`.
- Known service ownership but wrong arginfo:
  `INVALID_ARGUMENTS`, with `kind = REQUEST_NONE`.
- Exact ownership and arginfo:
  `DECODED`, with the corresponding request kind.

Ownership is checked before arginfo. Other PAS IDs and remote-state uses must
remain available to another provider, even when their arginfo differs.
Unused registers have no new zero-value requirement.

`DECODED` is only a register-shape classification. It does not mean that a
metadata pointer is readable, that a size is nonzero, that base plus size does
not overflow, or that a range belongs to reserved memory. No address is
dereferenced, translated, copied into persistent state or retained after the
call. The descriptor output contains only the request kind.

### Refusal-only adapter

`qcom_venus_scm_reject(args, aarch64)` uses the real parser:

| Decode result | Adapter return | Register effect |
|---|---|---|
| UNHANDLED | false | all eight registers unchanged |
| INVALID_ARGUMENTS | true | x0 = SCM -2; x1..x3 = 0; x4..x7 unchanged |
| DECODED | true | x0 = SCM -4; x1..x3 = 0; x4..x7 unchanged |

The [fixed SCM status codes](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/firmware/qcom/qcom_scm.h#L151-L176)
are transport values, not Linux errno values. SCM -2 becomes Linux -EINVAL;
SCM -4 becomes Linux -EOPNOTSUPP. No path emits transport success, including
AUTH_AND_RESET and SHUTDOWN. A zero x1 does not make a negative x0 successful.
There are no interrupted, WAITQ, retry or busy replies.

The [existing provider interface](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/include/hw/core/smccc-provider.h)
requires unsupported calls to return false without register changes and
returns only x0..x3 for handled calls. The
[CPU bridge](https://github.com/cyjin-yl/qemu-tb371fc/blob/39d9bd999c5f126e6cd4b30dad0ec7a556c32c69/target/arm/tcg/psci.c#L37-L73)
already enforces that output boundary under the BQL. The helper does not
register itself with that bridge. The explicit board route described below
can select its -2/-4 refusals; absent/off and all unhandled calls retain the
existing -1 NOT_SUPPORTED fallback. Adreno, EUD, UFS, INFO and ordinary PSCI
dispatch are not intercepted.

## Firmware and lifecycle limits

The fixed
[MDT loader](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/soc/qcom/mdt_loader.c#L241-L304)
calls PAS_INIT_IMAGE before segment loading. PAS_MEM_SETUP is conditional on a
relocatable image. A fixed-address image need not send MEM_SETUP, so this
component does not enforce INIT -> MEM -> AUTH ordering.

INIT_IMAGE's register ABI contains no metadata length. The SCM wrapper copies
metadata into a coherent buffer, passes its DMA address, and frees that buffer
on return when the caller provides no context.
[Venus's qcom_mdt_load path](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/soc/qcom/mdt_loader.c#L452-L465)
passes a NULL context. The
[wrapper's lifetime](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/firmware/qcom/qcom_scm.c#L603-L647)
does not authorize a future AUTH call to read a saved metadata address.

Linux copies the image segments into guest reserved memory. Metadata parsing,
segment presence or a matching hash would not by themselves establish secure
authentication, trust roots, rollback policy, XPU protection or a running
firmware processor. Those inputs and behaviors are absent from this component.

A failed load does not imply an automatic PAS_SHUTDOWN: the fixed
[Venus probe unwind](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/core.c#L375-L423)
skips that shutdown label when venus_boot itself fails. The parser has no
initialized/authenticated/running/stopped state and cannot invent rollback,
reset or idempotent shutdown behavior.

The fixed [PM path](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/firmware.c#L57-L79)
uses BOOT_SET_REMOTE_STATE with id 0 and tolerates -EINVAL only on resume.
That compatibility behavior is not evidence of successful remote startup.
This component does not emit that particular compatibility result for a
decoded request; it has no backend and returns SCM -4.

There is no new VMState, migration, IRQ, clock, reset or power transition.
No production success property or test-only authentication setter exists.
The HFI reference component's authored backend is not called.

## Unit and build boundary

The unit compiles `hw/arm/qcom-venus-scm.c` exactly once through the existing
`tests/unit/meson.build` extra-source mechanism for system builds. It uses
the ordinary qemuutil/GLib unit harness, not libqemu, qemu_init or a machine.
The test literals are authored from the pinned Linux ABI; they are not
retained guest or firmware observations.

The six TAP names are:

- `/venus-scm/known-abi`
- `/venus-scm/unhandled-domain`
- `/venus-scm/invalid-arginfo`
- `/venus-scm/unavailable-replies`
- `/venus-scm/opaque-memory-arguments`
- `/venus-scm/stateless-ownership`

They cover input immutability, failure output kind, unknown ownership,
ordinary/fast and 32/64 distinctions, exact arginfo, signed SCM refusal
values, x4..x7 preservation, opaque addresses, and repeated out-of-order
requests. Even a correctly shaped AUTH request is refused. The tests do not
simulate firmware loading or claim that arbitrary memory arguments are valid.

After the project's existing TB371FC configure recipe, retaining its warning
gates and enabling `--enable-werror`, the independent target and invocation
are:

```sh
ninja -C build tests/unit/test-qcom-venus-scm
build/tests/unit/test-qcom-venus-scm --tap
```

These are proposed normal-CI commands, not an execution receipt. This source
candidate has not been compiled or run by its author. It grants no native
Venus probe, firmware, PAS, HFI, supplier-sync, strict-L3 or physical-device
qualification.

## Fixed primary source identities

Linux paths below use gregkh/linux commit
`85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e`. QEMU interface paths use
cyjin-yl/qemu-tb371fc commit `39d9bd999c5f126e6cd4b30dad0ec7a556c32c69`.

| Repository | Path | Bytes | SHA-256 |
|---|---|---:|---|
| Linux | `drivers/media/platform/qcom/venus/firmware.c` | 8426 | `faf2f558e6a3c559f37783956c699a578580e2f8ee30a0bd45514bc4909bb8a6` |
| Linux | `drivers/soc/qcom/mdt_loader.c` | 13187 | `135cca918b03f795d31cd12831aa84cab03a21ee39cda8665d09218d2cca5567` |
| Linux | `drivers/firmware/qcom/qcom_scm.c` | 56539 | `8af2c944568fb7572d06b31e66da45147b46287b1c1e9579923655c7fde5d1b3` |
| Linux | `drivers/firmware/qcom/qcom_scm-smc.c` | 5702 | `ca09a19e64cb4c0b0d675d20dbca192af21cd52f15018e782c94957d8c42a46e` |
| Linux | `drivers/firmware/qcom/qcom_scm.h` | 5035 | `c04b1b829f0b507a85d905a44199a332b5a779746004523db94f04c270e7fbfc` |
| Linux | `include/linux/arm-smccc.h` | 21198 | `8500376dc10940cd9b0e645971591db995b8f806b36e92e770b791edec8048da` |
| QEMU | `include/hw/core/smccc-provider.h` | 909 | `b689398d2a43e547b947efca722a73a63349a34eb69f60c5465179bf9bac0f29` |
| QEMU | `target/arm/tcg/psci.c` | 12119 | `9a8bf42c40a5e889975efe82f004f21d1301c61e58d37262e542d7ad082c9a15` |
| QEMU | `target/arm/kvm-consts.h` | 8932 | `799dd4a60ac90828864a4cef0568af82a34d84a0ebcae95355fd2304e58a374c` |
| QEMU | `hw/misc/qcom-eud.c` | 14350 | `4421d51b96c80c494a0cca453cd2ff1290df2db25a2a48a057dd542be9ae7202` |

## Default-off TB371FC board route

This integration changes six paths relative to the fixed component parent:
the existing board, its ARM Meson source list, the one header comment described
above, this document, a standalone mailbox smoke and its normal-push workflow.
The SCM C/unit files and unit Meson file retain their original bytes. All HFI
files, root Meson entries,
earlier component workflows and other board features remain inherited.

The board and ARM Meson baseline at the component parent are byte-for-byte
the corresponding files at the actual runtime model source,
`39d9bd999c5f126e6cd4b30dad0ec7a556c32c69`. This source relationship does not
transfer the earlier runtime's qualification to a newly built executable.

| Machine selection | Additional behavior |
|---|---|
| Property absent | No Venus route, migration blocker or VMState registration |
| `venus-scm-boundary=off` | Same behavior as absent |
| `venus-scm-boundary=on` | Four ordinary AArch64 PAS 9 identities reach the original refusal adapter |
| Selected with `secure-el3=on` | Initialization rejects the combination before CPU creation |
| Mutation after CPU creation | Property setter rejects the mutation |

The selected provider connection follows the existing Adreno, EUD and UFS
providers. Their ownership order is unchanged. The new call site first
requires AArch64 execution and the exact ordinary 64-bit SiP PIL service
prefix `0x42000200`. The original component then checks the complete function
ID, PAS ownership and arginfo. The board does not widen, mask or reinterpret
the component's argument contract.

The board route returns SCM transport status -4 for a decoded request and -2
for matching ownership with wrong arginfo. Neither result means a Linux errno,
successful authentication, validated metadata or a completed hardware
transition. Only x0 through x3 are written by the existing provider bridge;
the full eight-register mailbox checks that x4 through x7 remain unchanged.

Other PAS IDs, unknown commands, 32-bit function IDs, atomic function IDs and
upper-bit variants fall through to the existing dispatcher. Remote-state
`0x4200010a` also falls through: although the standalone component can decode
its limited shape, this board slice deliberately routes only PIL/PAS.
The ordinary PSCI switch remains authoritative. For unsupported calls,
the existing PSCI fallback writes x0=-1 while leaving the other guest registers
unchanged; this differs from saying the complete guest result is untouched.

There is no Venus MMIO registration, IRQ 174 connection, SMMU stream, DMA
identity map or firmware execution in this integration. There is no positive
backend, production test backend, success setter or host hardware forwarding.
The existing HFI component is not activated.

### Selected-only migration and restore refusal

The selected configuration has no migration compatibility contract. At board
initialization it installs the existing migration blocker and registers an
on-only VMState description named `tb371fc/venus-scm-boundary` with
`unmigratable=true`. Registration success is tracked separately. Finalization
unregisters that description only when registered and frees the existing
migration blocker through its owning API. Default-off registers neither.

The two gates serve different paths in this fixed tree. The blocker covers
outgoing migration and saving; `qemu_savevm_state_blocked()` checks the
unmigratable VMState before incoming stream parsing and before snapshot disk
rollback/reset. A source-only outgoing blocker would not cover an off-source
to on-target restore. Both gates are therefore part of the selected-only
configuration boundary. `-only-migratable` is rejected at initialization.

The smoke invokes HMP `loadvm` with a nonexistent owned snapshot name and
checks that the selected configuration rejects at its VMState gate before
disk lookup. A separate fresh target uses `-incoming defer` and QMP
`migrate-incoming` with an owned invalid eight-byte input file and
`exit-on-error=false`. The on target must report the named VMState block;
the off control must instead reach the ordinary stream-error path. This is
an actual negative incoming/load test, not a successful migration or restore
test. It uses no disk image or external migration artifact.

### Owned TCG mailbox and bounded evidence

`tb371fc/tests/test_venus_scm_board.py` assembles a small ARMv8-A program with
ordinary public binutils. It rejects relocations and requires one aligned
`smc #0` opcode. QTest writes only request registers and handshake fields
to owned RAM at `0x80050000`. CPU0 executes the program at `0x80200000`
under TCG. The program, not Python, executes the SMC and stores x0..x7,
CurrentEL and a monotonically increasing guest call counter.

The three configurations absent/off/on each execute 28 requests, for 84
actual mailbox replies if the smoke completes:

- Four PAS functions, each with correct arginfo, wrong arginfo, another PAS,
  a 32-bit function ID and an atomic function ID: 20 requests.
- Unknown PIL command, unknown SiP service, a wide function ID, both excluded
  remote-state values and a repeated PAS call after foreign requests: six.
- PSCI version and PSCI features for the version function: two.

All eight returned registers are compared with the bounded declared ABI
expectation. Absent and explicit-off results must be identical. The test
does not call the C classifier from Python or copy its decoding algorithm.
The original six-case real-C unit remains a separate test.

The mailbox waits at most five seconds for one request. QMP and QTest lines
are limited to 8 KiB and their event loops to 128 and 64 replies respectively.
Connection waits are limited to ten seconds. The subprocess wrapper gives
the complete smoke 240 seconds and each payload tool 30 seconds. These
time bounds are test safeguards, not emulated hardware timing guarantees.

Each QEMU stdout/stderr and payload-tool log is capped at 64 KiB by
RLIMIT_FSIZE. The smoke result is capped at 128 KiB; failure retains the
request, returned registers or partial mailbox when available, and finite
stderr details. Missing or partial evidence cannot become a passing result.
Cleanup first requests QMP quit, then uses bounded terminate/kill fallback;
forced cleanup fails an otherwise completed smoke.

The smoke captures the current source HEAD/tree, tracked cleanliness,
three unchanged component identities plus the comment-adjusted header,
fourteen relevant source-file
identities/stat metadata, and the complete QEMU ELF before and after the
test. The workflow additionally retains both the QEMU and unit ELFs across
the tests and rechecks sources even on a preceding step failure. These
are observations of the CI checkout and owned test processes. They are
not firmware provenance, original runtime FD identities or guest-driver
observations.

### Normal CI entry and pending execution

The dedicated workflow is
`.github/workflows/tb371fc-venus-scm-board.yml`. It accepts a first-attempt
normal push on `codex/venus-scm-board-20261212-847964cc`, uses a read-only
repository token and a checkout without persisted credentials, and builds
only the AArch64 system target plus the standalone SCM unit. It retains
`--enable-werror` and the existing TB371FC device configuration.

The workflow requires all six exact TAP names with no failure, skip or TODO,
then the 84 mailbox results and configuration/refusal checks. It prints unit
and mailbox logs only after their 64 KiB size gates. The always-run final
step saves a finite verdict and checks source and executable retention;
the always-run upload contains only owned results and the two executables.

At authoring, these checks are source-reviewed test code, not execution
results. Root will publish and read the normal CI result separately.
Any eventual passing result covers only this synthetic refusal slice:
Linux Venus probe, PAS authentication, remote firmware execution, HFI
initialization, physical-device behavior and the existing strict L3 oracle
remain unqualified.
