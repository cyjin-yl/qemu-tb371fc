# Optional Lucid PLL STATUS view for the paired Linux 6.12 image

The existing vendor DISPCC reference remains the default. Enable the additional
Linux register ABI explicitly with both properties:

```
-global qcom-sm8250-dispcc.enabled-reference=on
-global qcom-sm8250-dispcc.lucid-status-reference=on
```

`lucid-status-reference` defaults to off and requires `enabled-reference=on`.
It adds two four-byte read-only leaves at `0x0af00030` and `0x0af01030`, and
accepts the exact mainline PLL configuration alongside the existing vendor
configuration. All other register masks, clock inputs, output gates and virtual
deadlines remain those of the existing digital reference.

## Observed Linux failure and primary sources

The first paired 80-module early-supplier R7 run used QEMU production commit
`26b954fe8a7dc681ccbf879e31099450841689df`, binary SHA256
`79534a766af5f1ef83bee0777da4a4dfc17d1c9d199ace16e98237af359cba2d`.
The original Image/DTB/modules/policy and DSC panel configuration were retained.
The new paired initrd completed normal supplier loading with
`kmod_exit=0 enforcing=1`. The real RSC request reached hardware-controlled
GDSC power-on, and the Linux MDSS driver wrote UBWC `0x103e`, `2`, `1`.

At guest time 15.253953 seconds the next read faulted at physical `0x0af00030`.
The kernel reported synchronous external abort `0x96000010` through
`regmap_mmio_read32le`, `alpha_pll_lucid_prepare`, `of_clk_set_defaults` and
`mdss_probe`. The QEMU invalid-memory log independently identifies a four-byte
read at that address. Userspace, login, simpledrm and a native DPU frame were
not reached. Both independent QMP consoles produced real black screenshots.
The run stopped at that first panic and completed QMP quit/reap with exit 0,
without terminate/kill. The isolated container was removed; all mounted source
inputs remained read-only and their metadata remained unchanged.

The retained run directory is
`/work/r7-native-display-9811-01/run-01` in the Linux build volume.
Its result SHA256 is
`c1dabdbb4fed919416acc8017c78b06c620736826d2a1f7ae1e6c1a8282828a4`;
the parent launcher receipt SHA256 is
`bc5320be5138667f0fd49d996c781cc03cef1ce21e442381690be3edeb300b36`.
This failed run is retained as the old-binary observation, not a native boot pass.

The following public v6.12.114 files match the actual retained kernel files
byte-for-byte:

| Source | SHA256 | Relevant contract |
| --- | --- | --- |
| [clk-alpha-pll.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/clk-alpha-pll.c) | `d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c` | `PLL_STATUS` is relative `0x30`; `LUCID_PCAL_DONE` is bit 27; prepare reads STATUS before deciding whether to enable/disable for calibration. |
| [clk-alpha-pll.h](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/clk-alpha-pll.h) | `573fd082007cacc8008b6a8a11d41441a61d5fb66a98afff8e80d15dc9f285c0` | Lucid uses the Trion register-offset table. |
| [dispcc-sm8250.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/clk/qcom/dispcc-sm8250.c) | `3ca29a9e75955aa707d820f5e67a1b94c34b69f901f4b275d45bab07e8538c56` | PLL0/PLL1 bases are `0`/`0x1000`; mainline `CONFIG_CTL_U1` is `0x329a699c`. |

The existing pinned
[vendor clk-alpha-pll.c](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/94304e12a3509eac7b3716bf574ce0b1fcaacbae/drivers/clk/qcom/clk-alpha-pll.c)
reads PCAL_DONE in MODE instead. That MODE view is preserved. The existing
vendor `CONFIG_CTL_U1=0x029a699c` recipe is also preserved; the additional
`0x329a699c` value is accepted only when the new capability is on. All other
recipe fields remain exact matches.

## Derived state, reset and timing

STATUS exposes only bit 27. It derives from the same `pll_calibrated` state as
the existing MODE bit, with no writable storage. LOCK and ACK remain in MODE;
no undocumented STATUS bits are invented.

| Condition | STATUS.PCAL_DONE |
| --- | --- |
| Cold reset or RESET_N cleared | 0 |
| Invalid recipe, missing XO or incomplete 5-us lock interval | 0 |
| Valid RUN reaches the existing lock deadline | 1 |
| Warm STANDBY after calibration | 1 |
| Device reset after calibration | 0 |

STATUS writes, including zero, fail without changing state. Narrow, wide and
unaligned accesses fail. Reading STATUS cannot bypass a lock deadline, create
a clock or change the requested output gates. The existing 5-us lock and 1-us
latch delays are digital ordering contracts, not measured analog timing.

## Explicit migration capability

The original 130-word storage array, indices, identity, version, 39 storage
windows and 520-byte storage metadata remain unchanged. The parent VMState
payload remains exactly 1,676 bytes. The extra STATUS leaves have no serialized
register entries. Read-only `pll-status-register-count` and
`pll-status-mapped-bytes` report `2` and `8` when enabled, otherwise zero.

When the immutable `lucid-status-reference` property is on, every stream carries
an empty `qcom-sm8250-dispcc/lucid-status-v1` capability subsection. This applies
before any STATUS read and with either PLL recipe. The target clears a local
nonserialized marker in pre-load, records receipt of that subsection, and
requires the marker to agree with its configured capability before publishing
restored clocks. The QEMU loader reads subsections before the parent's
post-load validation.

This gives the following compatibility boundaries:

| Source and target | Result |
| --- | --- |
| Old B09 and new capability-off, default or vendor state | Original wire format; both directions remain supported. |
| Capability-on to capability-on | Original state plus explicit ABI marker; STANDBY, pending lock and calibrated state restore normally. |
| Capability-on to old B09 | Old target rejects the unknown subsection, including STANDBY and before the first STATUS read. |
| Capability-on to new capability-off, or reverse | Target rejects the capability mismatch. |

The tag is unconditional for the selected capability. A tag based only on the
current recipe or on whether STATUS has already been read would miss a future
first read after migration.

## Focused runtime verification

The focused fixture executes real QEMU MMIO and actual unmodified migration
streams. It checks the literal prepare sequence for both PLLs, read-only
semantics, reset, XO interruption, exact lock timing and sparse ownership. It
also verifies all 1,676 parent bytes against the stopped source state and
checks the exact empty subsection bytes before the section footer.

```
python3 -B tb371fc/tests/test_dispcc_lucid_status.py \
  --qemu /path/to/new/qemu-system-aarch64 \
  --legacy-qemu /work/qemu-completeness-9811/qemu-system-aarch64-build09 \
  --out /private/output/lucid-status
```

There are 12 current-binary checks and nine additional checks with a genuine
B09 binary, for 21 total. The additional checks include both default/vendor
migration directions, actual old STATUS read failures and explicit old-target
rejection. The original 42-check DISPCC suite remains unchanged in behavior;
its transport only gains an optional global-property argument for this fixture.
An actual native R7 rerun must separately select the new capability and keep
the paired Image, DTB, initrd, signed modules and original panel settings.
This component does not establish DSI/DSC or native display success.
