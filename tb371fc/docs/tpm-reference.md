# TB371FC TPM 2.0 reference

`-machine tb371fc,tpm-reference=on` adds a software TPM for firmware and
OS enumeration. The property defaults to `off` and is fixed after machine
creation. Off leaves the aperture unmapped and the generated tree, ACPI
handoff and `query-tpm` free of this device. No physical TB371FC TPM,
Qualcomm secure-world implementation or measured address is implied.

## Interface

| Surface | Reference contract when enabled |
| --- | --- |
| `/machine/tpm` | QEMU [`tpm-tis-device`](../../hw/tpm/tpm_tis_sysbus.c), five 4 KiB localities at `0x6b000000` through `0x6b004fff`, GIC SPI 891, level high |
| `query-tpm` | `tpm0`, model `tpm-tis`, backend `libtpms` |
| Generated DT | `/soc/tpm@6b000000`, `tcg,tpm-tis-mmio`, `reg = <0 0x6b000000 0 0x5000>`, `interrupts = <0 891 4>` |
| `qemu,acpi-ssdt` on that node | Checksummed SSDT declaring `\_SB.TPM0`, `_HID` `MSFT0101`, `_UID` 1, `_CRS` with the same MMIO window and GSI 923. Default ACPI device status applies. |
| `qemu,acpi-tpm2` on that node | Checksummed TPM2 revision 4, client class, zero control area, start method 6 (memory-mapped FIFO), zero method parameters, no optional log fields |

The [board implementation](../../hw/arm/tb371fc-tpm.c) connects the TIS
FIFO to [libtpms](https://github.com/stefanberger/libtpms) in QEMU's process.
The guest controls locality and sends commands, including `TPM2_Startup`.
The dedicated build excludes the passthrough and socket emulator backends.
No host TPM, service, `-tpmdev`, `-chardev` or physical presence interface
is used. The board refuses `on` when built without libtpms support.

## Windows firmware handoff

The [Windows boot manager](https://github.com/cyjin-yl/tb371fc-windows/blob/ac5b7674ff22da4cbc68a9c8cac6d2d4d2dc1c2a/firmware/Windows.c)
owns the ACPI root and removes the FDT before Windows starts. Existing
firmware ignores the TPM node. Apply the [companion patch](../patches/tpm-windows.patch)
to that revision of `cyjin-yl/tb371fc-windows` and rebuild its UEFI kernel
on a cloud builder using its [firmware instructions](https://github.com/cyjin-yl/tb371fc-windows/blob/ac5b7674ff22da4cbc68a9c8cac6d2d4d2dc1c2a/firmware/README.md).

```sh
# Run from the Windows repository with QEMU_SRC pointing to this tree.
patch -p1 < "$QEMU_SRC/tb371fc/patches/tpm-windows.patch"
bash firmware/build.sh "$work"
```

Use the resulting `out/uefi.kernel` and the board-generated DT with the
guarded launcher. The patch skips installation when the node is absent,
checks the node and both tables, then passes the TPM2 and SSDT to
`EFI_ACPI_TABLE_PROTOCOL` before removing the FDT. The firmware must trust
its loader and generated DT because AML is executable. Checksums only detect
corruption. A supplied `-dtb` replaces the generated handoff and is outside
this profile's firmware contract.

## State and limitations

NVRAM lives in process memory across board reset and is lost on process exit.
Fresh launches create independent TPMs. Migration streams contain sensitive
state. Protect them like guest RAM. `tb371fc/tpm-reference-config` compares
the profile on both ends even when disabled. Matching enabled machines
transfer the TIS state and libtpms permanent and volatile blobs. Use the
same libtpms version on both ends. The component check disables UFS.

The tables describe enumeration. This profile supplies no measured boot,
TCG2 EFI protocol, event log, firmware TPM startup sequence, durable key
storage or hardware isolation. No Windows PnP, Windows security readiness,
BitLocker, attestation or full-board migration result is claimed.

## Reproducible checks

Install `libtpms-dev` before configuration and `acpica-tools` for `iasl`,
alongside the dedicated build dependencies. Run on cloud or CI only.

```sh
out=$(mktemp -d /tmp/tb-tpm.XXXXXX)
JOBS=4 BUILD_DIR="$out/build" sh tb371fc/scripts/build.sh
python3 -B tb371fc/tests/test_tpm_reference.py \
    --qemu "$out/build/qemu-system-aarch64" --out "$out/test"
```

The guarded paused-TCG tests inspect the default and enabled DT and QMP
declarations, disassemble AML, verify TPM2 fields and checksums, request
locality, issue startup and capability commands, check duplicate startup
failure and exercise all four migration profile combinations. No OS runs.
