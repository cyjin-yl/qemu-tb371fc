# Venus SCM request boundary

This is a stateless parser and refusal-only adapter for the fixed Venus SCM
register ABI. It has no QOM registration, board attachment, firmware loader,
guest-memory access, DMA, authentication backend, remote processor or HFI state.
Only the standalone unit target links the implementation in this change.

The source parent is
`f9e92aa428a9e62e2fc69af6937b4e6d5db0cdf4`, tree
`6b5d0622db20aeaeda9608411c0818b22229c751`.
This feature merge retains the HFI correction from
`a3586a351c645c5683af814888145af8b5ba69ed` without changing its tree. The existing HFI component, its
13 cases and every board default are outside this change.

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
already enforces that output boundary under the BQL. This component does not
register with that bridge. Current board fallback behavior therefore remains
unchanged: an unhandled call follows the existing -1 NOT_SUPPORTED path.
The adapter's -2/-4 replies are exercised only by direct unit calls here.
Adreno, EUD, UFS, INFO and ordinary PSCI dispatch are not intercepted.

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
