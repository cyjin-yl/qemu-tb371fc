# Venus provider observations

## Scope

This change adds three opt-in observation outputs to the existing GCC and VIDEOCC
models. They allow a later consumer to distinguish an observed digital gate or
reset state from an unobserved initial value. It does not connect a Venus endpoint
to the board, add a firmware/PAS backend, initialize HFI, produce READY, or execute
firmware. The existing register values, reset levels, branch-open outputs, Clock
rates, provider profiles, and register-access rules remain authoritative.

The source base is
[QEMU 3366d6968fef9cf44f9ce28f9d9edc1925880c6a](https://github.com/cyjin-yl/qemu-tb371fc/commit/3366d6968fef9cf44f9ce28f9d9edc1925880c6a).
The GCC/VIDEOCC implementation and register data in that base are the fixed
39d9bd999c5f126e6cd4b30dad0ec7a556c32c69 versions. This document describes the
authored source contract; running the accompanying normal CI is a separate
validation step.

## Source-bound register mapping

| Provider and existing state | MMIO word and bit | New single-line GPIO |
| --- | --- | --- |
| GCC VIDEO_AXI0 branch request, existing branch-open[197] | GCC + 0xb024, bit 0; PA 0x0010b024 | video-axi0-gate-known[0] |
| GCC VIDEO_AXI0 ARES, existing reset[43] | Same word, bit 2 | video-axi0-reset-known[0] |
| VIDEOCC MVS0C ARES, existing reset[2] | VIDEOCC + 0xc34, bit 2; PA 0x0abf0c34 | mvs0c-reset-known[0] |

There are two reset observations and one gate observation. MVS0C ARES is not at
0xbfc. The existing VIDEOCC Clock remains named video_cc_mvs0c_clk; the
observation layer supplies no replacement clock.

The primary Linux source is gregkh/linux at
85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e:

- [gcc-sm8250.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/gcc-sm8250.c):
  lines 3185–3196 define the VIDEO_AXI0 gate; line 3579 defines ARES bit 2.
- [videocc-sm8250.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/clk/qcom/videocc-sm8250.c):
  lines 201–217 define the MVS0C branch and line 326 defines ARES bit 2.
- [pm_helpers.c](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/media/platform/qcom/venus/pm_helpers.c):
  lines 917–935 assert and deassert the declared resets; core_power_v4 invokes
  that routine. This is a possible driver path, not an observation of a
  particular kernel probe.

These sources identify register ownership. They do not establish physical POR
values, a measured gate carrier, or a hardware-known flag. The new validity
outputs are explicitly a reference-model observation contract.

## Selection and ordinary writes

Both providers have a new boolean QOM property, venus-hfi-observation, default
false. They can be selected independently. VIDEOCC selection also requires its
existing enabled-reference property; an isolated observation selection with the
device disabled fails realize. It does not silently select enabled-reference or
mainline-lucid.

With the observation property off, the new outputs stay low, accepted accesses
do not collect observation state, and no observation migration subsection is
emitted. Existing profiles are not enabled by this patch.

With it on, each observation starts unknown. Only an accepted aligned 4-byte
write to the corresponding word records evidence. Rejected sizes, addresses,
reserved bits, and writes to other words do not establish or clear it. A valid
write of zero is sufficient evidence of the model's deasserted/reset or
unrequested/gate state; a synthetic assert/deassert pulse is not required.

For GCC, one accepted 0xb024 write observes both the local request and ARES.
The reset-known output then becomes true. Gate-known additionally requires
one of these existing conditions:

- The local branch is not requested, so the digital gate is known closed.
- The existing explicit parentless-gate-reference policy applies.
- The existing external[80] Clock input has a real connected source.

An open request without a connected source or the explicit parentless policy
therefore remains gate-unknown. The parentless policy describes the existing
digital branch status only. It does not set a Clock period, fabricate Hertz, or
establish bus timing. With no carrier, the original Clock output remains zero.

VIDEOCC's accepted 0xc34 write records reset evidence independently of PLL lock
or the output Clock. Consumers must still check their power, bus, Clock and
reset requirements separately.

The old levels and Clocks are published before the new first-known result.
Once knowledge is established, an ordinary valid write does not artificially
pulse known low. This includes repeated identical writes and changes to the
reset bit. A real level transition still reaches the existing output.

This detail matters to the separate
[HFI component](https://github.com/cyjin-yl/qemu-tb371fc/blob/19e15aa9bf9c8ea6f7a6581419352fcf24664877/hw/misc/qcom-venus-hfi.c):
vhf_gpio at lines 809–832 calls reset_hold on a transition into known-and-held.
Pulsing reset-known while the old held level remains one would create an
additional reset. No such pulse is part of this provider contract.

## Reset and migration

A device reset clears its observation flag and lowers its new known outputs.
It preserves the old reset implementation, including its existing boot profile
register initialization. The property remains selected; another legal write can
establish fresh evidence. This is an observation epoch, not a silicon reset
claim.

The existing GCC v4 and VIDEOCC v1 base field lists and minimum versions remain
unchanged. Each provider adds only its own optional version-1 subsection:

| Subsection | Field order | Bytes |
| --- | --- | --- |
| qcom-sm8250-gcc/venus-hfi-observation | migrated selected profile, observed word | 2 × big-endian u32 |
| qcom-sm8250-videocc/venus-hfi-observation | migrated selected profile, observed word | 2 × big-endian u32 |

The subsection is emitted only when that provider is selected. Profile is
exactly one in an emitted valid stream; observed is exactly zero or one. Known
outputs are recomputed, not independently serialized. The loading guard is
transient and is not serialized.

pre_load clears the incoming profile and observation flag, enables the guard,
and lowers known. The guard remains active throughout the existing base fields,
Clock loading, subsection loading, and validation. The provider rejects a
profile mismatch or invalid observation flag before admitting the incoming
state. Any old register/Clock/deadline validation failure also leaves known low.
Only the complete successful post_load clears the guard and republishes derived
outputs. No load-failure path publishes a known observation.

The fixed
[migration/vmstate.c](https://github.com/cyjin-yl/qemu-tb371fc/blob/3366d6968fef9cf44f9ce28f9d9edc1925880c6a/migration/vmstate.c)
loads subsections before the parent's post_load. Its load lookup does not use
the subsection's save-time needed predicate. Consequently:

- Off-to-off has the old base payload and no new subsection.
- On-to-on preserves cold or observed state.
- Off-to-on is rejected because no selected-profile evidence arrived.
- On-to-off is rejected even though the destination knows the subsection name.
- Invalid profile/observation values and invalid old state are rejected.

Neither provider gains an unconditional migration blocker. This is independent
of any later selected HFI device's unmigratable contract. A global observation
property used without HFI must still have coherent reset and migration behavior.
Cross-version executions are not claimed by source inspection; the unchanged
off wire format and optional-subsection policy are the compatibility mechanism.

## Owned QTest coverage and normal CI

The new test uses the actual compiled device models and real QTest/QMP
transports. Its only reused transport implementation is the existing Rig and
migration waiter. It does not replace provider predicates, invoke a firmware
backend, attach a positive HFI test backend, or create a guest kernel.

Nine named groups cover:

1. GCC gate knowledge with and without the existing parentless policy, while
   the actual carrier remains zero.
2. GCC reset observation, accepted zero, rejected accesses, reset and repeated
   writes without a knowledge pulse.
3. The corresponding VIDEOCC reset behavior.
4. Default, explicit-off and selected runs: equal old register/Clock/reset
   behavior and equal complete provider base payloads.
5. GCC cold/observed migration, including derived gate knowledge.
6. VIDEOCC cold/observed migration.
7. GCC off/on mismatch and corrupt incoming profile, observation and old register.
8. The same independent VIDEOCC migration rejection cases.
9. VIDEOCC observation selection without its required existing reference profile.

The matrix expects 28 owned process outcomes: 17 zero exits and 11 intentional
nonzero exits. It saves eight original migration files, completes five receives,
and rejects ten receives. Those migration files contain only the test's own
synthetic RAM/register state. Corruptions target copies of that owned state.
After each rejected receive exits, the test drains the actual QTest channel to
EOF and rejects any new known raise. Positive receives inspect known through a
RAM transport barrier before any provider MMIO can refresh an output.

The GCC base payload comparison is 645271 bytes; VIDEOCC is 474 bytes. The old
register, bool, deadline and Clock fields are compared as one complete payload,
not reconstructed from the new observation implementation. No comparison of
whole-machine migration files across time or across separately built binaries
is claimed.

The explicit workflow also retains the existing GCC migration-only entry and
the existing mainline VIDEOCC suite. These supply the old 5- and 18-check
migration/profile gates with observation disabled. It does not start the full
kernel runtime workflow. Configure follows the already used TB371FC AArch64
system recipe and adds --enable-werror.

The new workflow runs only on an ordinary first push to
codex/venus-provider-observations-20261213-847964cc. It captures the triggering
commit/tree, a finite 24-file component/test dependency set, and the complete
host QEMU ELF before and after the tests. Those captures do not enumerate every
compiler input; the clean fixed Git tree is retained separately. It preserves
bounded stdout/stderr, exit records and JSON receipts. The final CI verdict is
at most 64 KiB; each printed test output and the new component report is at most
128 KiB. The reused assertion-based transport requires ordinary Python, so this
workflow does not claim optimized-Python coverage.

The review commands, to be executed only by normal CI, are:

    python3 -B tb371fc/tests/test_venus_provider_observations.py \
      --qemu BUILD/qemu-system-aarch64 --out RESULTS/observations
    python3 -B tb371fc/tests/test_gcc_sm8250.py \
      --qemu BUILD/qemu-system-aarch64 --work-dir RESULTS/legacy-gcc --migration-only
    python3 -B tb371fc/tests/test_videocc_mainline_lucid.py \
      --qemu BUILD/qemu-system-aarch64 --out RESULTS/legacy-videocc

These establish component behavior if the actual runs pass. They do not qualify
a Venus probe, firmware availability/execution, PAS authentication, HFI READY,
media decode, analog timing, or physical hardware.

## Fixed source identities

The following are source identities, not runtime or firmware receipts.

| Repository/ref | Path | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| gregkh/linux / 85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e | drivers/clk/qcom/gcc-sm8250.c | 96749 | b3b3865de3a297f906d5562a720d8d304538cef3c8d3703dee026cfd6dba06c8 |
| same Linux ref | drivers/clk/qcom/videocc-sm8250.c | 10256 | be219bb1952dab33ab6d0a419a15c7b4794f30127dd6908851a8035a86646918 |
| same Linux ref | drivers/media/platform/qcom/venus/pm_helpers.c | 25726 | 04e8647f7886696f892db754529c722341336f87a4959708a5a8d1278a0a410c |
| cyjin-yl/qemu-tb371fc / 3366d6968fef9cf44f9ce28f9d9edc1925880c6a | hw/misc/qcom-sm8250-gcc.c | 36304 | 2df91eb9c822475005b3520fdd48c29db3bfe692132764041d6ca1385c32d17b |
| same QEMU ref | include/hw/misc/qcom-sm8250-gcc.h | 1763 | 4b68c077a080cab636cdba0822ebcc0c5e365a7c2555cfc1033db207aafd924a |
| same QEMU ref | hw/misc/qcom-sm8250-gcc-data.inc | 68294 | 2bb0b1acd5801aeb4e4bda93db92420e15640e8ec9e2da77127de1a5c2482946 |
| same QEMU ref | hw/misc/qcom-sm8250-videocc.c | 41044 | ea0067ecdd08add396c9a8c82fff3d0ef26514d41be8175eac020258f01b7fd6 |
| same QEMU ref | include/hw/misc/qcom-sm8250-videocc.h | 2418 | ab4e3f17321397d76389073a6251be8b57f34a8da9302e0191728b44028022ab |
| same QEMU ref | hw/misc/qcom-sm8250-videocc-data.inc | 7184 | 7e98e8885f0cca0781063890c7e0011dac370f60c4ebb8e885f31fa1fd84cbc8 |
| same QEMU ref | system/qtest.c | 30014 | b9278555cbea97cfb0e4a13cf5a65ddf1fe9d9df1e1ff939cb7424ff41adc5f6 |
| same QEMU ref | migration/vmstate.c | 29944 | dc5aca380cef7f94867f700c87c9b46ddd25ef9fbed19bd6a1ae79279a1cd4a4 |
| same QEMU ref | migration/savevm.h | 3712 | fa672e4b12ed5a347b55a04aff26148bb47fd45a7f236b31f00c17ee35281af7 |
| cyjin-yl/qemu-tb371fc / 19e15aa9bf9c8ea6f7a6581419352fcf24664877 | hw/misc/qcom-venus-hfi.c | 30446 | 54665f22c4d6e0b536c46d01714ad822a331b8e1efa19e33a5660e5c8c09da9b |
