# Explicit mainline GPU QFPROM word profile

The mainline profile supplies one complete caller-selected 32-bit word for the
Linux 6.12 GPU speed-bin read. It is disabled by default. It adds no GPU,
calibration, ready signal, IRQ, clock, PHY or display completion.

The [original byte/slope model](qfprom-gpu.md) and its historical policies remain
available. Its nine-byte VMState v1 payload is unchanged. The new word profile
has no migration or snapshot support.

## Why the access is four bytes

The frozen Linux image used by native06 has SHA256
`481ecf5173c06ba84a0ddd89734588d7674cbe8d683d3c554e7ff86068dd5859`.
Its unchanged DTB has SHA256
`e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1`.
The OS printed a synchronous external abort at
`qfprom_reg_read+0x44/0x78`, called through the GPU speed-bin nvmem path.
The five OS code words match the exact frozen ELF; the faulting word
`b940010a` decodes to `ldr w10, [x8]`.

The source/DT contract explains that width:

| Stage | Exact contract |
|---|---|
| Provider resource | `/soc@0/efuse@784000`, base `0x00784000` |
| Cell | `gpu-speed-bin@19b`, `reg=<0x19b 1>`, `bits=<5 3>` |
| QFPROM fixup | Offset aligns to `0x198`; field moves to bits `<29 3>` |
| Nvmem core | Four bytes after bit fixup, rounded to four-byte word size |
| Driver read | `readl` of the word intended at `0x00784198..0x0078419b` |

This is an exact ELF check plus source/DT resource arithmetic. It is not a live
virtual-to-physical translation or a runtime FAR observation. The small
[offline diagnosis](../evidence/qfprom-mainline-word/native06-offline-diagnosis.json)
pins the OS logs, frozen build, source files and original offline receipts.
It publishes only the necessary instruction words and one OS-saved operand.

The old model accepts a byte at `0x0078419b` for the original 4.19 contract.
That byte contract cannot satisfy this four-byte load.

## Explicit configuration and access contract

Set `qfprom-gpu-enabled=on` and
`qfprom-gpu-speed-bin-word=0xhhhhhhhh` on `-machine tb371fc`.
All eight lowercase hexadecimal digits and the lowercase `0x` prefix are
required. No default word is provided. The model rejects the word when disabled
and rejects any combination with `qfprom-gpu-speed-bin-byte` or
`qfprom-gpu-isense-slope-word`, including partial legacy combinations.

Only a four-byte read starting at `0x00784198` succeeds. All byte, halfword,
eight-byte, shifted and overlapping reads inside the 32-byte speed guard
fail. All writes fail. The legacy slope guard is disabled in word mode;
the profile does not expose a fuse bank or backing RAM.

The caller supplies the whole word. The model does not derive it from bin 2,
append zeros, copy neighboring bytes, infer calibration, or consult a policy
file. Valid synthetic examples for component tests include `0x89abcdef`,
`0x76543210`, `0x00000000` and `0xffffffff`. A test accepting zero proves
only that explicitly provided zero is valid configuration.

## Read-only diagnostics and reset

The object remains `/machine/qfprom-gpu`.

| Property | Type | Meaning |
|---|---|---|
| `mainline-word-mode` | bool | The immutable word profile was explicitly selected |
| `bound-speed-bin-word` | string | The exact eight-digit word, or `UNBOUND` |
| `accepted-word-reads` | uint64 | Successful aligned word reads |
| `rejected-word-reads` | uint64 | Rejected reads reaching the owned speed guard |
| `rejected-word-writes` | uint64 | Rejected writes reaching the owned speed guard |

The existing `enabled`, `bound-speed-bin-byte` and
`bound-isense-slope-word` getters retain their meanings; both legacy values are
`UNBOUND` in word mode. Getters are side-effect-free. Device and machine
configuration cannot be changed after realization.

Counters start at zero, saturate at `UINT64_MAX`, and reset to zero on system
reset. Reset preserves the complete identity and the enabled speed mapping.
Legacy/off diagnostics stay zero. Unmapped accesses outside this guard do not
increment its counters. A terminal counter is an aggregate, not a timestamped
access trace. The compiled fixture does not claim to execute 2^64 counter
increments.

## Compatibility and migration boundary

Legacy and disabled configurations retain the same always-present
`qcom-sm8250-qfprom-gpu` version-1 section: four-byte profile, one-byte speed,
four-byte slope, all equality-checked. No word or counter field is added to
that payload.

Word mode has an outgoing migration blocker. The existing section also rejects
word mode in pre-save and pre-load, so a legacy/default stream cannot enter a
word-configured target merely because it lacks a new section. Startup with
`-only-migratable`, QMP migration, HMP `savevm`, and HMP `loadvm` must reject
word mode. A failed incoming attempt does not substantiate that unrelated RAM
or devices were untouched.

## Compiled fixture

`tb371fc/tests/test_qfprom_gpu_word.py` uses the unchanged owned-process
QMP/QTest transport and retained legacy section verifier. It reads no model
source as its expected-value oracle and starts no guest CPU. It checks complete
synthetic words, malformed/mixed admission, exact access rejection diagnostics
and counters, mapping, getter purity, immutable configuration, reset, and the
migration/snapshot boundary. It requires actual wait/reap, exact child inventory
and no forced cleanup. The old 39-check fixture remains unchanged.

Run against a separately built binary in a fresh output directory:

```sh
python3 tb371fc/tests/test_qfprom_gpu_word.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --out /absolute/path/to/new-qfprom-word-results \
  --legacy-qemu /absolute/path/to/archived-pre-word-qemu
```

The optional archived binary is checked for absence of the new QOM properties
and a different binary hash. Both default-off and enabled-byte state are sent
from the current binary to that real old binary, re-exported there, restored
by the current binary, and rejected by a word-configured current destination.
The unchanged nine-byte section is verified for each export. Without
`--legacy-qemu`, the receipt explicitly reports that genuine old-binary
compatibility was not exercised. CI runs the new and retained fixtures;
execution results, not this document, establish a pass.

## Conditional virtual bin-2 policy

The separate
[draft reference policy](qfprom-gpu-mainline-word-reference-policy.json) considers
the complete virtual candidate `0x40000000`. It does not select a native run.

The existing named physical cell returned decoded bin 2; that establishes only
`word & 0xe0000000 == 0x40000000` for this aligned mainline access.
The **low 29 bits are unknown**. The candidate explicitly chooses synthetic
zero for all of them. They are not a physical dump, measured reserved bits,
a calibrated value, or an assertion that zero is harmless for real hardware.

The original named-cell observation and byte/slope policy JSON are unchanged.
The measured legacy slope is not exposed in word mode. Before any separately
reviewed native experiment, the compiled fixture, retained legacy fixture,
actual old-binary boundary tests and exact source/binary/media qualification
must pass. Such an experiment can diagnose the next software frontier; it
cannot by itself establish GPU, PHY, rendering, or power/thermal success.
