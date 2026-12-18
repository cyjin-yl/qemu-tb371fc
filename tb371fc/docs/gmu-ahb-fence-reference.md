# GMU AHB fence range configuration compatibility

This change accepts two exact A650 driver configuration words in the existing
ALLOW-only GMU model. It adds no fenced transaction mode, address comparator,
firmware reply, clock source, power vote or readiness state.

The fixed TB371FC vendor driver writes `0x80a008a0`. Linux 6.12.114 writes
`0x802800a0` for its non-A7xx path, including A650. Before this change the model
accepted only the first word, so the second write would return a bus error if a
native driver reached it. This is a source-level incompatibility, not an observed
native startup failure or a claim that the earlier startup prerequisites work.

## Source identity and exact expressions

| Source | Fixed revision | Bytes | SHA256 |
| --- | --- | ---: | --- |
| Linux `drivers/gpu/drm/msm/adreno/a6xx_gmu.c` | `85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e` | 49621 | `31eae281c92bdd6cfcbacfcb396189f4571d6956567e8670ce983ada58fcfa2b` |
| Linux `drivers/gpu/drm/msm/registers/adreno/a6xx_gmu.xml` | same Linux revision | 11830 | `462b896035f35fd689c2d7b95c18d7c78b669fd21c7055e7c32cbd8cedc700c1` |
| TB371FC vendor `drivers/gpu/msm/adreno_a6xx_gmu.c` | `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1` | 51460 | `d3cb5a1c14a6cde2794ef3e4e268220a738a15420ad74faa7b09aa1c9e7a6f86` |
| TB371FC vendor `drivers/gpu/msm/a6xx_reg.h` | same vendor revision | 59357 | `f3aa3c39e7a0d1d0fec2faab1baac359073fadc9438833e2aa4041a0b06bc109` |
| QEMU parent `hw/arm/tb371fc-gmu.c` | `b7c4c1fa536e6b42a6bd2f496b4f551c240c170d` | 37879 | `15c8c916a26b3c20798f32c360b34d560a103102857944f8d612746041cf1a41` |
| Reused `tb371fc/tests/test_gmu_lm_migration.py` | same QEMU parent | 8404 | `d5bc54f89d1ff709f40fefd2762fa2a50f9a5acdb48a9400e4d032d66ed023e0` |
| Reused `tb371fc/tests/test_gmu_core_fw_start.py` | same QEMU parent | 17314 | `02ee7505d88b52feead11c42da437c7903caf57324ce32ac88eaf597dfdf15f1` |

The vendor file is a public source mirror with Linux Foundation and Qualcomm
copyright notices. Its exact expression is at
[`adreno_a6xx_gmu.c` lines 1016–1017](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/gpu/msm/adreno_a6xx_gmu.c#L1016-L1017),
and the register write is at lines 1096–1097:

```c
(1U << 31) | ((0xAU << 2) << 18) | 0x8A0U /* 0x80a008a0 */
```

The fixed mainline implementation uses upper `0xa` and lower `0xa0` in the
non-A7xx branch, then places them in bits 30:18 and 17:0 respectively:
[`a6xx_gmu.c` lines 835–846](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gmu.c#L835-L846).

```c
(1U << 31) | (0xAU << 18) | 0xA0U /* 0x802800a0 */
```

These sources establish the values written by the two drivers. They do not
establish the range comparator's physical units or prove that the values are
interchangeable on silicon. The model stores either word only while its AHB
interface is in the already-supported ALLOW state.

The fixed vendor register header names RANGE_0 as GPU register index
`0x23b11`; the board's GPU register base is `0x03d00000`. The component test
therefore accesses host physical address `0x03d8ec44`. The Linux XML supplies
the corresponding GMU-relative register at word offset `0x9311`; it is not
interpreted as a second host physical address.

## Unchanged state contract

| Operation | Result |
| --- | --- |
| Reset | Existing explicit model ALLOW state (`CTRL=0`), `RANGE_0=0` unconfigured, `STATUS=0`; no claim about a physical reset sample. |
| Write RANGE_0 = vendor or mainline word with CTRL=0 | Store the exact 32-bit word for subsequent readback. No status, IRQ, FW_INIT_RESULT or HFI update. |
| Write RANGE_0 = any other value | Existing unsupported-access bus error; functional state unchanged. The existing unsupported-write diagnostic counter increments. |
| Write CTRL=0 | Existing ordering and MODE_COMMITTED status bit 4 behavior preserved. It is not a new firmware or HFI acknowledgement. |
| Write CTRL!=0 | Existing explicit unsupported-access error. No non-ALLOW mode becomes active. |
| Write RANGE_1 or STATUS | Existing unsupported-access error. |
| Write STATUS_CLR | Existing allowed mask `7 | BIT(4)`; other bits still rejected. |
| Migration | Existing VMState version 2 register array carries the selected word and status; no new field, subsection, mode or completion replay. |

CTRL=0 as ALLOW is documented by the fixed
[vendor recovery and suspend code](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/gpu/msm/adreno_a6xx_gmu.c#L1235-L1237)
and by
[Linux `a6xx_gmu.c` lines 475–477 and 976–981](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gmu.c#L975-L981).
The existing model's bit 4 implementation is preserved; this patch does not
derive an additional hardware acknowledgement from those driver writes.

A zero RANGE_0 is still readable after reset. Zero is not added to the ordinary
range-write allowlist. The A7xx expression `0x80c808a0`, modified A650 words,
nonzero CTRL and unsupported setup/status writes remain rejection cases.

The parent VMState post-load callback validates LM configuration, not an exact
fence word. There was no single-word migration restriction to update. This
patch keeps reset, pre-load, post-load, VMState fields and migration blockers
byte-for-byte unchanged. The regression covers normal streams from the same
new executable; it does not construct invalid streams or claim migration
testing against an older QEMU executable. Previously accepted vendor state
retains its wire representation.

## Component regression

The new standalone test is
`tb371fc/tests/test_gmu_ahb_fence.py`. It imports the existing LM migration
`Rig` and `transfer` helpers without changing them. Those helpers use the
board's ordinary QTest component transport:

```text
tb371fc,rpmh-profile=reference,rpmh-boot-configured=off,ufs-enabled=off
-accel qtest -S
```

This is the established QTest component path using the actual QEMU ELF. It is
not a guarded TCG boot or a firmware startup. No kernel, firmware image, HFI
input, device dump or external service is provided. The two imported helper
source identities are checked before any child is created and again at the
end. Because the legacy helpers contain assertions, this test explicitly
rejects Python `-O`.

Invocation for a separately authorized normal cloud build:

```sh
python3 tb371fc/tests/test_gmu_ahb_fence.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --qemu-sha256 THE_ACTUAL_BUILT_ELF_SHA256 \
  --out /new/short/output/directory
```

There are ten ordered checks:

1. `explicit_reset_unconfigured_allow`
2. `vendor_range_exact_readback_no_completion`
3. `mainline_range_exact_readback_no_completion`
4. `allow_commit_and_status_clear_unchanged`
5. `unsupported_writes_preserve_functional_state`
6. `reset_clears_range_without_firmware_release`
7. `mainline_range_migrates_without_replay`
8. `mainline_restored_state_rejects_invalid_writes`
9. `vendor_range_migrates_without_replay`
10. `vendor_restored_state_rejects_invalid_writes`

The reset case first proves a nonzero stored configuration, requests a real
QMP system reset, and waits for that value to clear before checking the complete
state. It cannot pass by leaving the pre-reset state untouched. Illegal writes
are checked through the real MMIO callback: each must emit its register/value
rejection diagnostic and increment only the diagnostic counter. The test
does not interpret QTest's transport-level `OK` reply as a successful MMIO
transaction.

Two independent source/target pairs migrate the mainline and vendor words.
Each destination is first primed with the other range word and the opposite
MODE_COMMITTED status. The restored register/status/activity/counter snapshot
must equal the source snapshot exactly. This checks preservation without a
synthetic CTRL replay. Both destinations then repeat the real invalid-write
checks. All four children remain paused; reset-release and firmware-status
write counters must remain zero.

### Owned-child exit and retention

The child inventory is exactly `mainline-source`, `mainline-target`,
`vendor-source`, `vendor-target`. Each migration uses its own Unix socket
directory. No PID is selected by name or looked up outside these four owned
`Popen` objects.

The wrapper first requires an explicit QMP quit followed by a wait of up to
five seconds and an actual zero exit. This sets the per-child
`normal_quit_exit0` flag. It then uses the inherited cleanup, including its
bounded quit/wait, terminate/wait(3), and kill/wait(3) fallback when needed.
A further cleanup exception still triggers an owned terminate/kill fallback
and final wait. Any fallback cannot satisfy the explicit quit flag: even a
SIGTERM that ultimately exits zero remains a failure. A nonzero exit, cleanup
exception, missing child or unretained file cannot be a successful result.
Constructor failure is retained as failure and still triggers owned cleanup.

Every completed child retains `stderr.log`, `trace.log` and `qmp.json`:
twelve files in total. They are hashed after child exit and checked again
before success. The actual ELF, this test and both helpers are likewise
rechecked by inode/metadata/bytes/SHA256. The complete `result.json` has schema
`tb371fc-gmu-ahb-fence-v1`, a 256 KiB output cap, all ten checks, the two actual
migration statuses and all four actual exit codes. Standard output is only
the finite final summary. The result starts failed and can become passed only
after the test inventory, exits, migration statuses and final retention gates
all succeed.

## Boundaries that this does not close

Nine scope fields stay false: firmware loaded, GMU firmware executed,
non-ALLOW modes implemented, physical range units measured, native Linux GMU
started, physical hardware tested, full board verified, macOS verified and
migration tested against an older binary.

CXO parent/enable knowledge is unchanged. The source-level A650 startup also
writes FALNEXT at GMU register index `0x1f8f1`, before the range write; the
current model's shared-register list contains FAL `0x1f8f0` but not FALNEXT.
That separate register's effects are not implemented here. Firmware loading,
the actual Cortex-M3 program, FW_INIT_RESULT, HFI_CTRL_STATUS and their waits
retain their existing contracts. Accepting a range configuration cannot
supply any of those missing behaviors.

This candidate contains model source, an authored regression and source
documentation only. It has not been compiled or executed by its author.
Normal cloud test results, when available, must be reported separately and
must not be inferred from this document.
