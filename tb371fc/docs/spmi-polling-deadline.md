# SPMI elapsed-deadline visibility under CPU polling

The PMIC arbiter now settles a pending channel whose QEMU virtual-time deadline has already elapsed before returning STATUS/RDATA or accepting the next CMD. It uses the existing validated transaction completion path and reschedules the timer. The configured 1,000 ns transaction delay, command-time write-data snapshot, ownership, byte-span validation, failure status and pre-deadline collision rules are unchanged.

## Source and observed failure

The pinned vendor [SPMI driver](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/spmi/spmi-pmic-arb.c), blob 14c1e38939958af800c8940ba2e35300189b362b, polls STATUS up to 1,000 times and delays one microsecond after an incomplete result.

The same revision of [qpnp-smb5.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/power/supply/qcom/qpnp-smb5.c), blob 10d4fd59e32938a8c857490fe83f3f99305554f2, configures DCDC_ENG_SDCDC_CFG5 through a masked write. Its [register header](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/power/supply/qcom/smb5-reg.h), blob 39c0dc74731bb8f413e443d9492b073d0a1cd944, defines DCDC base 0x1100, offset 0xc4, mask 0xc0, and the requested 3.6 V threshold encoding 0xc0. These are stored configuration bits; the emulator does not derive an analog voltage from them.

The explicit board reference maps SID 2 / peripheral 0x11 to APID 9. The previous implementation exposed completion only when the timer callback ran. A CPU could poll a stale zero after the virtual deadline while that callback was delayed. The unchanged-input full10 observation records this exact register configuration failing with -110, followed by unresolved charger/PD/USB probe dependencies.

The new read-side synchronization neither advances virtual time nor declares early success. It executes the same completion validator only when busy and deadline <= now. An already completed transaction cannot run twice. An invalid or unsupported transaction still fails.

## Real CPU validation

[test_spmi_cpu_poll.py](../tests/test_spmi_cpu_poll.py) runs an actual tiny AArch64 program on CPU0 with tcg,thread=multi and all DAIF interrupt masks set. It performs 134 commands, including 32 seed/read/CPU-masked-write/readback cycles and strict failure cases. CNTVCT measures each one-microsecond polling delay. During execution QTest observes only RAM; it does not read transaction STATUS, invoke model functions, or step the virtual clock.

The frozen full12 binary passed all **15 checks**, all **134 commands**, and had **zero timeouts**. Readback preserves the low six configuration bits. Invalid spans and read-only writes fail without partial effects, unrelated APIDs and IRQ latches stay unchanged, and execution trace bytes match the actual assembled command/poll/counter instructions.

The identical payload was also run on old full11. Its first run had no timeouts; its second run naturally had two STATUS-zero timeouts after 1,000 polls. This is a scheduling-sensitive observation, not a claim that every old run fails. The original runs initially failed an execution-log parser assumption because this QEMU build emits OBJD-T bytes rather than disassembled mnemonics. The corrected parser verifies those bytes against the payload. All original receipts and the unchanged payload hash are retained.

The separate existing full12 regressions passed **26 SPMI**, **8 PDC/GIC routing**, and **40 USB/PMIC** checks. The first USB migration attempt exceeded the AF_UNIX pathname limit; a shorter output directory fixed that fixture problem with the same binary and test bytes.

## Native boundary

Two strict full12 boots with unchanged captured inputs successfully register SMB5, finish late bus handoff, execute /init, and print Android's first-stage-init marker. They later fail UFS Hibern8 exit and then an unsupported ICE diagnostic read. A third attempt exposes an independent battery callback error after the absent MM8013 I2C endpoint fails probing. Those remaining failures are recorded separately; neither full Android boot nor interactive display is claimed.

The captured ramdisk contains a Magisk init wrapper. Raw LUN descriptors are read-only with private writable overlays, but this diagnostic retains the prior complete-hash qualification and does not certify factory provenance or snapshot consistency.

See [CPU polling evidence](../evidence/spmi-cpu-poll-runtime.json), [full12 runtime](../evidence/docbulk-full12-runtime.json), and [the unchanged-input observation history](../evidence/docbulk-original-input-observation.json).

