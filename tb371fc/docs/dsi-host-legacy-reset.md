# Legacy-global DSI software-reset compatibility

## Scope and decision

This change is based on B14 source `14c60678194de01cafa6a30575656f935bc8bea7`
(tree `a2a77b04962b55f65f77d7081e4dacfa3ac8c46e`). It restores the software-reset
eligibility of the earlier global-only host interface from
`80804ea5b979c6af7ac77c94dd65d0b90cf31816`. It is separate from the unresolved
native05c simpledrm/CCF progress difference. No evidence currently attributes
that stop to a host software-reset rejection.

The old host accepted SW_RESET when CTRL_ENABLE was clear, provided ordinary
MMIO was accessible. B14 additionally required a nonzero bus Clock and all six
local clock-control bits. The machine option connects a reference fabric parent,
but the historical globals do not. Enabling that fabric implicitly would change
clock topology and add a carrier that the legacy command line did not select.

The board therefore selects one immutable reset policy before realization:

| Board selection | `legacy-sw-reset-reference` | SW_RESET assertion |
| --- | --- | --- |
| Host disabled | false | MMIO remains unmapped |
| Host enabled by globals, machine option off | true | Power known/on, iface running, CTRL_ENABLE clear |
| `-M dsi-host-reference=on` | false | The same common conditions, plus nonzero BUS and CLK_CTRL bits 0–5 |

The machine selection overrides a conflicting
`-global qcom-sm8250-dsi-host.legacy-sw-reset-reference=on`. Direct device
construction defaults to the strict policy. The qdev property cannot be changed
after realization. Both cold reset and initial realization copy the selected
policy into the core.

Only the SW_RESET eligibility condition uses this flag. No bus rate, PLL lock,
PHY readiness, packet DMA, IRQ, or video completion is fabricated. TX conditions,
the existing reset effects, ordinary MMIO access checks, reserved-bit rejection,
and both host banks' independence are unchanged. A zero write releases SW_RESET
under the existing rules.

## Source basis

Linux v6.12.114
[`dsi_sw_reset()`](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_host.c)
disables CTRL_ENABLE, programs the local clocks, and pulses RESET for 20 ms.
The earlier public QEMU
[host core](https://github.com/cyjin-yl/qemu-tb371fc/blob/80804ea5b979c6af7ac77c94dd65d0b90cf31816/hw/display/qcom-sm8250-dsi-host-core.c)
did not require a numeric fabric carrier for that reset. Compatibility preserves
that bounded reference contract; it does not establish physical reset behavior.

The fixed
[GCC model](https://github.com/cyjin-yl/qemu-tb371fc/blob/80804ea5b979c6af7ac77c94dd65d0b90cf31816/hw/misc/qcom-sm8250-gcc.c)
distinguishes an open parentless gate from an actual Clock frequency.
Its parentless-gate option cannot substitute for the absent fabric parent.

## Migration boundary

Both enabled host profiles already register the same
`qcom-sm8250-dsi-host/enabled-unmigratable` VMState guard and an outgoing
migration blocker for each bank. Registration depends only on
`enabled-reference`, not the reset-policy bit. Incoming old streams cannot
omit the new bit and silently load a different reset policy: **neither enabled
profile accepts an incoming stream at all**. The strict mainline PHY has its
additional existing guard.

No VMState section or field is added. Default-off devices retain their existing
absence from the stream. This change does not relax any migration or snapshot
restriction, and the focused regression does not execute those operations.

## Focused regression

`tb371fc/tests/test_dsi_host_legacy_reset.py` is an authored component fixture.
It compares two QEMU processes and both host banks, initially and after a real
system reset:

- Legacy globals, no machine option: BUS gated off and CLK_CTRL=0x3f still permit
  RESET=1 readback. The initial assertion fails on unmodified B14 for behavior,
  before querying the newly added property.
- Strict machine plus a conflicting legacy global: effective policy remains
  false; the same gated-bus reset is rejected with the exact device diagnostic
  and unchanged RESET readback.
- Legacy local-clock eligibility is retained, while strict missing-local-gate
  reset remains rejected.
- CTRL_ENABLE blocks reset in both profiles.
- Opening the actual GCC gate and restoring local gates allows strict reset.
  This supplies no fabricated carrier to the global-only topology.
- Reset preserves programmed timing and produces no packet, DMA completion,
  PHY-ready state, or IRQ. The focused test does not claim transmission.
- Read-only `query-migrate` still reports both host guards and blockers, plus
  the PHY guard for the strict profile.
- Every owned process must acknowledge QMP quit and be actually reaped without
  forced cleanup.

The report retains actual cleanup records even if the first behavioral assertion
fails on unmodified B14. That run remains failed; it cannot be counted as a
passing new-candidate result. A cleanup failure is also fatal and is recorded
separately from the original assertion.

The fixture uses the existing disconnected parent-supply inputs and programs
the ordinary DISPCC RCGs and GCC gate. It does not call the PHY setup helper.
QTest virtual time is process-scoped: the fixed B14
[accelerator](https://github.com/cyjin-yl/qemu-tb371fc/blob/14c60678194de01cafa6a30575656f935bc8bea7/accel/qtest/qtest.c)
stores the counter, while
[system reset](https://github.com/cyjin-yl/qemu-tb371fc/blob/14c60678194de01cafa6a30575656f935bc8bea7/system/runstate.c)
resets devices without zeroing it. The inherited `step()` assertion therefore
continues to check absolute, monotonic virtual time across the reset.

The existing host fixture gains only an optional extra-globals argument; its
default command line, 26 core checks, 27 integrated checks and assertions remain
unchanged. CI runs the focused test immediately after that existing host step,
using the same binary. Its result, per-process cleanup records and log are under
the existing `tb371fc-results/` artifact directory.

Prepared command for later authorized component validation:

```sh
python3 -B tb371fc/tests/test_dsi_host_legacy_reset.py \
  --qemu /path/to/new/qemu-system-aarch64 \
  --out /new/private/component-output
```

**Status of this candidate:** source review and static checks only. The focused
QEMU regression has not been executed. No native Linux outcome, performance
change, panel success, original firmware execution, or resolution of native05c
is claimed.
