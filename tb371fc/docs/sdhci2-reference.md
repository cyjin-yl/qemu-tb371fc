> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# SM8250 SDHC2 reference controller

The captured TB371FC Android kernel reached all six UFS LUNs and their GPT
partitions in `full08-native001`, then aborted in `sdhci_msm_probe` when it
wrote `0xa1c` to unmapped physical address `0x0880420c`. The optional
`sdhci2-reference=on` machine property supplies that controller at
`0x08804000..0x08804fff`. It is off by default and fixed after machine creation.

## Source contract

The board resources and Qualcomm register layout are grounded in:

- The captured `/soc/sdhci@8804000` DT node: `qcom,sdhci-msm-v5`, one
  `hc_mem` resource, host SPI 204, power SPI 222, GPIO 14 card detect,
  and the SDCC2 AHB/apps clock names.
- Lenovo's [`sdhci-msm.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mmc/host/sdhci-msm.c),
  SHA256 `a060de4baf762a9e355364fc8c1f9817f5f4cb3b0bf5111c35461ca6cd5d009a`,
  including the v5 offset table, probe, power IRQ, reset workaround, and
  register save/restore sequences.
- That revision's `sdhci.c`, `sdhci.h`, `slot-gpio.c`, and `gcc-kona.c` for
  standard register access widths, card-detect polarity, and clock programming.
- The repository's existing generic QEMU SDHCI implementation for command,
  FIFO, DMA, SD bus, card state, and host interrupts.

The synthetic reference core version is `0x10000034`, with IP catalog zero.
It selects the documented CM DLL programming family; it is not a measured
hardware revision. No SD card is created. GPIO 14 low means an empty slot in
the captured active-high card-detect configuration.

## Behavior

Standard accesses delegate to a real generic SDHCI child. Only known Qualcomm
vendor registers are accepted; unknown offsets and unsupported widths fail
the memory transaction. CAP0 overrides reach the child's capabilities while
preserving its upper capability word.

Qualcomm's power controller retains the guest's requested bus power separately
from generic SDHCI's filtered power register. This matters with an empty slot:
the generic controller clears POWER_ON, but the driver still needs a BUS_ON
interrupt to finish its PMIC handshake. Power status latches independently of
its mask, CLEAR is W1C, and ACK does not clear pending status. Voltage requests
through HOST_CONTROL2 support byte, word, and packed dword accesses. CMD/DAT
reset retains requests; RESET_ALL transitions them off while preserving the
vendor mask and capabilities. The FUNC2 host reset request self-clears without
rewriting the separate DLL configuration.

The board connects the existing `gcc_sdcc2_ahb_clk` and
`gcc_sdcc2_apps_clk` outputs. DLL lock requires a live core clock, DLL enable,
and deasserted reset/power-down. This is a digital reference, with no analogue
timing claim. Vendor registers and power requests have migration state;
end-to-end migration is not part of the boot validation below.

## Focused validation

Run the existing owned-child QMP/qtest transport with:

```sh
python3 tb371fc/tests/test_sdhci_reference.py \
  --qemu /path/to/qemu-system-aarch64 \
  --out /path/to/new-result-directory
```

The two fixtures cover default-off rejection and five enabled groups: vendor
probe, empty-slot power/IRQ, voltage access widths, software reset, and idle
PM/clock/hole behavior. The clock sequence uses Kona's actual 400 kHz RCG
settings and polls UPDATE completion, as the driver does. Expected frequency
remains exactly 400 kHz. The unknown `0x204` hole must produce real rejection
diagnostics without changing controller state; a qtest `OK` alone is not
treated as successful MMIO.

On 2026-11-29 all six groups passed against diagnostic binary SHA256
`01147824d56595e85f4d958647b33cb316b3076069110f3f169395d1441d3294`.
Both children acknowledged QMP quit, exited zero and were reaped without
terminate/kill. The fixture executes no guest CPU. Receipt:
`/work/qemu-sdhci-11e00/qtest02/result.json`.

This diagnostic binary adds the SDHC2 device, its board wiring and unchanged
generic SD modules to the previously qualified full08 candidate. It does not
substitute for a clean canonical build or for the original-kernel boot run.

## Original boot validation

The follow-up uses the producer-sealed original kernel, ramdisk, full DT,
bootargs and all six raw LUNs, with fresh writable QCOW2 overlays. Only the
explicit SDHC2 machine property changed from the consumed full08 run.

The real kernel passed probe at 7.475622 s:

```text
mmc0: SDHCI controller on 8804000.sdhci [8804000.sdhci] using 32-bit ADMA in legacy mode
```

It then observed card-detect GPIO 1114 low, applied its BHT power-off path,
reported card removal and drove power GPIO 1175 low. The original SDHC2
external abort is resolved. No card transfer is claimed.

The next fatal accesses are outside this device: the USB primary GDSC retained
flip-flop request (`0x800` at physical `0x0010f004`), followed by an SPSS probe
read at `0x00780234`. The latter kills PID 1 during kernel initcalls; the
original Android first-stage init has not executed. This is the observed
boundary, not an Android userspace success.

Receipts are under
`/work/qemu-sdhci-11e00/stock01/native001`, with the enclosing
`runner-result.json` reporting no resource interruption. The final extracted
printk SHA256 is
`aae7b56d10a2d1c1ea6cbe625c9a426433f0dd1f589967279c0324445f188711`;
the QEMU log SHA256 is
`cccc7cdd227d66c74d017d45c5c3c022b8113b70ef51533d8dee6b9f4c58b847`.
