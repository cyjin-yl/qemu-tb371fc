# Original GMU firmware: remaining CORE_FW_START boundary

The GPU RSCC implementation moves the original firmware beyond its previous
access fault at `0x440e0d30` (TCS0 CMD0 MSGID). The `dbd0-002` run in
`/work/dbd0-gpu-20261129/gmu-core-001/` records seven successful firmware ACKs
for eight host requests; `CORE_FW_START` request header `0x0080020e` remains
unacknowledged. This is progress through the original firmware, not a completed
GPU startup. The run uses the separately identified reconstructed stable-VRM
command-db input, not a claimed raw command-db capture from the tablet.

The firmware image is 41,548 bytes, SHA256
`df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c`.
The new precise bus fault is a CM3 read at instruction PC `0x79ee`, address
`0x1807e598` (GMU register `0x1f966`, host physical address `0x03d7e598`).
`CFSR=0x00008200` records `PRECISERR` and `BFARVALID`;
`BFAR=0x1807e598`. The later handler PC `0x506` is not the faulting load.
`result.json`, `trace.log`, `qmp.json` and `stderr.log` in that run directory
retain the actual queue, CPU, fault and input-hash evidence. The unsupported-read
log's `value=0` is the model's error placeholder, not a successful register
read or a hardware reset-value observation.

## Chip ID is already encoded correctly

The captured DT `qcom,chipid=0x06050002` transforms to `0x06050200` for
`GMU_HFI_SFR_ADDR` (`0x1f982`), matching the harness write. At TB371FC vendor
commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`,
[`adreno.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/gpu/msm/adreno.h)
defines minor as `(id >> 8) & 0xff` and patch as `id & 0xff`;
[`adreno_a6xx_gmu.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/gpu/msm/adreno_a6xx_gmu.c)
packs them before starting the GMU:

```c
gmu_chipid = (chipid & 0xffff0000) |
             (((chipid >> 8) & 0xff) << 12) |
             ((chipid & 0xff) << 8);
/* 0x06050002 -> 0x06050200 */
```

There is no supported numerical chip-ID correction here. The harness comment now names the captured DT ID and vendor encoding. This
comment-only correction does not change the recorded runtime behavior.

## Register semantics remain unestablished

Static decoding of the actual firmware block bytes gives the following local
instruction evidence, independently matching the recorded fault PC:

| Address | Little-endian bytes | Decoded instruction or data |
| --- | --- | --- |
| `0x79ec` | `4d 4a` | `ldr r2, [pc, #0x134]`, literal at `0x7b24` |
| `0x79ee` | `10 68` | `ldr r0, [r2, #0]`, the faulting read |
| `0x79f0` | `08 f1 04 01` | `add.w r1, r8, #4` |
| `0x79f4` | `30 b9` | `cbnz r0, 0x7a04` |
| `0x7a02` | `10 60` | `str r0, [r2, #0]`, on the zero-result branch |
| `0x7b24` | `98 e5 07 18` | Address literal `0x1807e598` |

The following instructions load the same address, add four and read the next
word. This appears to conditionally initialize adjacent registers; these bytes
do not establish their reset values, writable masks, side effects or timing.
This is static byte decoding, not a full symbolic disassembly or a stack trace.

The pinned TB vendor `a6xx_reg.h` does not name `0x1f966`. Neither the checked
Mesa `mesa-25.1.9` GMU XML nor Linux `v6.18` GMU XML supplies its semantics.
Qualcomm's newer
[`adreno_a6xx_gmu_snapshot.c`](https://android.googlesource.com/kernel/msm-modules/graphics/+/refs/heads/android-msm-eos-5.15-android14-wear/adreno_a6xx_gmu_snapshot.c)
lists `0x1f966..0x1f96b` in `a660_gmu_registers` (branch commit
`df85c99c4978e19c47a740ff616bad125a8756e2`, file blob
`9e0c73aabe0687b077e03eb7ff311ebbc26857b5`). A snapshot range establishes an
address range that the driver reads; it neither defines its register behavior
nor proves that A650 firmware cannot access it.

Keep this access as an explicit unsupported bus fault until its actual contract
is established. Returning zero, accepting an opaque write, changing the chip ID
or acknowledging CORE_FW_START would conceal the remaining hardware boundary.
