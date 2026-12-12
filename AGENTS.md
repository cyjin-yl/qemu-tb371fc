# TB371FC execution contract

The user requires QEMU to implement the board's hardware behavior in software.
All graphics and other hardware passthrough/host forwarding is prohibited.
Unsupported hardware behavior must fail explicitly; never fabricate a ready
bit, memory result, fence, interrupt, device response, or display completion.

## Mandatory execution constraints

- Use the dedicated TB371FC build (`tb371fc/scripts/build.sh`) and TCG.
- A650 uses `sp-backend=cpu` only. Host Vulkan, virgl, reims-vgpu,
  `reims-graphics-pci`, VFIO, host USB, host serial/parallel devices, physical
  block devices, vhost and other host hardware/service substitutes are banned.
- reims and host Vulkan source/tests/documents are retained as historical
  material, not an active implementation, fallback, or acceptance path.
- Use `tb371fc/scripts/model_only.py` or the guarded board boot scripts for
  board runs. Do not bypass their refusal with raw QEMU flags, QMP/HMP device
  attachment, external helpers, altered tests, or another machine type.
- Regular image/firmware files, local QMP/QTest/GDB observation, logs and
  software-rendered outputs are allowed. Their presence does not prove that
  unimplemented guest hardware works.
- Builds and QEMU execution are cloud/CI only. No development execution on
  PVE/doesvm, VM100 or CT102. Do not work around environment access controls.
- Keep run evidence, receipts and manifests out of the code repository.
  Source/interface documentation and reproducible tests belong in the repo;
  provide runtime facts separately for the user's private records.

## Scope and claims

Preserve other owners' work, including PCIe/MSI. The QEMU-only PCIe fixture
is not proof of physical SM8250 PCIe, Adreno 650, or NativeMetal readiness.
An authored AFUC fixture is not OEM SQE/GMU/ZAP startup. Report the exact
implementation, actual test result, blocked checks and remaining unsupported
behavior. A successful build or transport is not a rendering acceptance.
