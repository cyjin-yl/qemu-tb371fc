# Software board models only

TB371FC must reproduce board hardware behavior in software. Graphics and all
other hardware passthrough or host forwarding are prohibited. Unsupported
operations must fail explicitly; host devices/services cannot replace missing
board models. `AGENTS.md` makes this an implementation/execution constraint.

## Enforced entry points

- A650 accepts `sp-backend=cpu` only. Other backends and any `vulkan-socket`
  fail before probing a socket or GPU.
- The dedicated TB371FC configuration disables `REIMS_GRAPHICS_PCI`; the
  board no longer selects it when a host library happens to exist. The PCIe
  software fixture is preserved and is not A650 acceptance.
- `prng-virtual=on` and enabling the former host-entropy PRNG are rejected
  before opening an entropy backend. Physical PRNG behavior remains unimplemented.
- `scripts/model_only.py` validates commands before QEMU starts. Board boot,
  runtime, migration and layout scripts use the same guard. It adds
  `-no-user-config -nodefaults` to actual argv so automatic configuration
  cannot introduce unreviewed devices/backends. Unknown launch options, host
  device attachment, graphics/GL backends, KVM, host serial, external block
  protocols and physical device paths fail. Qcow2 backing paths are checked;
  external data files and unknown incompatible features fail.
- Regular image/firmware files, local Unix or explicit loopback QMP/QTest/GDB
  control, logs and software model output are allowed. QMP/HMP must not be
  used to attach prohibited devices or bypass the launcher contract.

Example:

```sh
python3 tb371fc/scripts/model_only.py /path/to/qemu-system-aarch64 \
  -M tb371fc -accel tcg -display none -monitor none -serial stdio \
  -kernel /path/to/Image -initrd /path/to/initramfs.cpio.gz
```

Use `tb371fc/scripts/build.sh`. This guard is the supported board execution
interface; unrelated upstream QEMU machine/host-device code has not been
deleted. New launch options require review for software model semantics.
Builds/runs are cloud/CI only, never PVE/doesvm/VM100/CT102.

## History and acceptance

Host Vulkan helper, reims and virtual PRNG history remain for provenance.
The old Vulkan diagnostic refuses execution; PRNG CI now checks refusal.
Earlier host execution results do not establish physical A650/PRNG behavior.
The [EVENT_TS tests](adreno-a650-event-ts.md) use native PM4, authored AFUC,
software A650, SMMU writeback and IRQ. OEM SQE/GMU/ZAP startup remains a
separate gate.

Run `python3 -B tb371fc/tests/test_model_only.py`. Add
`--qemu /path/to/qemu-system-aarch64` to test actual startup rejection and
absence of reims from the dedicated binary. Main CI includes these tests,
all 14 event cases, authored raster readwrite/readonly and eight front-end
ordering cases. Run evidence belongs outside the source repository.
