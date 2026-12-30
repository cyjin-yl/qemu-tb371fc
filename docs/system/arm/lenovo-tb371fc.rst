Lenovo TB371FC experimental SM8250 functional subset (``tb371fc``)
==================================================================

The ``tb371fc`` machine models an explicit, bounded digital subset of the
Qualcomm SM8250 (Snapdragon 870) platform found in the Lenovo Xiaoxin Pad
Pro 12.7 2023 (``TB371FC``).  It is intended for kernel bring-up, register
sequencing, interrupt routing, DMA/SMMU translation, and ``VMState``
migration regression testing rather than cycle-accurate or analog hardware
simulation.

Core platform topology
----------------------

- Four Kryo 585 Silver cores (``CPU0..3``, ``kryo585-silver``: the
  tablet's Qualcomm MIDR on QEMU's Cortex-A55 model) and four Arm
  Cortex-A77 r1p0 cores (``CPU4..7``) with GICv3, architectural timers, PDC, GCC, TLMM
  (180 GPIO pads plus dedicated ``UFS_RESET``), SMMUv2, GENI debug UART,
  and UFS 2.0 host/PHY.
- Optional peripheral reference endpoints remain disabled by default so
  baseline board behavior, address maps, and ``VMState`` wire streams stay
  unchanged unless explicitly enabled via ``-machine tb371fc,...`` flags.

Opt-in GENI I2C reference endpoints
-----------------------------------

- ``geni-i2c-enabled=on|off`` (default ``off``): maps the ten declared
  SM8250 GENI I2C serial engines in empty-bus ``GI22`` mode.
- ``mm8013-reference=on|off`` (default ``off``): attaches the ``MM8013``
  word register endpoint at ``0x55`` on ``GENI SE3`` (``0x0098c000``).
- ``ktz8866-reference=on|off`` (default ``off``): attaches dual ``KTZ8866``
  digital backlight register endpoints at ``0x11`` on ``GENI SE5``
  (``0x00994000``) and ``GENI SE11`` (``0x00a8c000``) with shared TLMM
  ``GPIO54`` ``HWEN``.
- ``ps5169-reference=on|off`` (default ``off``): attaches the ``PS5169``
  digital register endpoint at ``0x28`` on ``GENI SE9`` (``0x00a84000``,
  ``GI26`` / ``PS01``).
- ``ps5169-stock-seq=on|off`` (default ``off``, requires
  ``ps5169-reference=on``): opts into the versioned Round 8 stock-sequence
  register profile ``GI2E`` (``0x47493245``) / ``PS02`` (``0x50533032``) on
  ``GENI SE9`` ``PS5169``, adding ``0x04``, ``0x55..0x5b``, ``0x5f..0x61``,
  ``0x65..0x67``, ``0x75``, and ``0x9d`` soft-reset (restoring the explicit
  handoff baseline and tracking ``software-resets`` in a conditional VMState
  subsection) while keeping default ``GI26`` / ``PS01`` ABI untouched.
- ``dio4480-reference=on|off`` (default ``off``): attaches the ``DIO4480``
  digital switch endpoint at ``0x42`` on ``GENI SE19`` (``0x00894000``).
- ``tfa9894-reference=on|off`` (default ``off``): enables ``GENI SE15``
  (``0x00884000``, QUPv3 wrapper 2 S1, SPI 583, ``tfa9894-bus-v1`` profile
  ``0x47493238``) and attaches four NXP ``TFA9894`` (TFA2 N1A1) smart
  audio amplifier ``synthetic-reference-only`` endpoints:

  - ``0x34`` (Primary Left, ``/machine/tfa9894-34``): active-high reset on
    TLMM ``GPIO115`` (``0x0f973000``)
  - ``0x35`` (Primary Right, ``/machine/tfa9894-35``): active-high reset on
    TLMM ``GPIO117`` (``0x0f975000``)
  - ``0x36`` (Secondary Left, ``/machine/tfa9894-36``): active-high reset on
    TLMM ``GPIO118`` (``0x0f976000``)
  - ``0x37`` (Secondary Right, ``/machine/tfa9894-37``): active-high reset
    on TLMM ``GPIO116`` (``0x0f974000``)
- ``kbd-hid-reference=on|off`` (default ``off``): enables ``GENI SE13``
  (``0x00a94000``, QUPv3 wrapper 1 S5, SPI 358, ``kbd-hid-bus-v1`` profile
  ``0x47493239``) and attaches the Lenovo TB371FC Keyboard Cover
  ``synthetic-reference-only`` HID-over-I2C v1.0 endpoint at ``0x60``
  (``/machine/kbd-hid``, VID ``0x17ef`` / PID ``0x6175``) wired to TLMM
  active-low reset ``GPIO114`` (``0x0f972000``), active-high wake
  ``GPIO108`` (``0x0f96c000``), and active-low level IRQ ``GPIO110``
  (``0x0f96e000``). Supports attach/detach, HID & report descriptors,
  ``RESET`` / ``SET_POWER`` / ``GET_REPORT`` / ``SET_REPORT``, synthetic
  key report injection, and ``VMState`` migration gating; does not model
  MCU firmware or physical pogo-pin power delivery.
- ``nb7vpq904m-reference=on|off`` (default ``off``): enables ``GENI SE15``
  (``0x00884000``, QUPv3 wrapper 2 S1, SPI 583) and attaches the ON Semi
  ``NB7VPQ904M`` Type-C/DP linear redriver ``synthetic-reference-only``
  endpoint at ``0x1c`` (``/machine/nb7vpq904m``) implementing the Linux 6.12
  ``nb7vpq904m.c`` 8-bit register map (``0x00..0x1f``, read-only
  ``CHIP_VERSION`` ``0x17``, ``>= 0x20`` NACK). Supports standalone mode
  (``nb7vpq904m-bus-v1``, profile ``0x47493241``, ``slave_count = 1``) and
  SE15 coexistence with ``tfa9894-reference=on``
  (``se15-tfa9894-nb7vpq904m-bus-v1``, profile ``0x47493242``,
  ``slave_count = 5``) while preserving standalone ``tfa9894-reference=on``
  (``0x47493238``, ``slave_count = 4``) unchanged; does not model analog
  USB/DP equalization or AUX PHY waveforms.
- ``ctn730-reference=on|off`` (default ``off``): enables ``GENI SE1``
  (``0x00984000``, QUPv3 wrapper 0 S1, SPI 602, ``ctn730-bus-v1`` profile
  ``0x47493243``) and attaches the NXP ``CTN730`` wireless stylus charger
  ``synthetic-reference-only`` WLC-Host endpoint at ``0x28``
  (``/machine/ctn730``, live ``0-0028``) wired to TLMM active-high enable
  ``GPIO160`` (``0x0f1a0000``), active-high reset ``GPIO84`` (``0x0f954000``),
  and active-high level IRQ ``GPIO111`` (``0x0f96f000``). Supports WLC-Host
  ``RESET`` / ``BIST`` / ``CHG_ENABLE`` / ``CHG_DISABLE`` / ``CHARGING_INFO``,
  split header+payload I2C reads, runtime QOM ``pen-docked`` and
  ``pen-battery-percent`` event injection, and ``VMState`` v1 migration; does
  not model 13.56 MHz RF fields or Cortex-M0 firmware.
- ``smb1396-reference=on|off`` (default ``off``): enables ``GENI SE16``
  (``0x00888000``, QUPv3 wrapper 2 S2, SPI 584, ``smb1396-bus-v1`` profile
  ``0x47493244``) and attaches the Qualcomm ``SMB1396`` (``SMB1398_V3``)
  ``synthetic-reference-only`` 16-bit big-endian ``qcom,i2c-pmic`` divide-by-2
  charge pump endpoint at ``0x34`` (``/machine/smb1396``, live ``7-0034``)
  with ``periph-map <0x06 0x26 0x27>``, ``REVID`` ``0x0100`` (``rev4=3``,
  ``type=0x51``), summary IRQ ``0x0550`` + ``INT_TEST``, ``DIV2_CP`` control
  and masked DAC registers, active-low ``irq-n`` output (physical PM8150B
  GPIO 6), and ``VMState`` v1 migration (completing 9/9 original-DT enabled
  GENI I2C buses); does not model analog power conversion or thermal physics.
- ``rtc6226-reference=on|off`` (default ``off``): attaches the Richwave
  ``RTC6226`` ``synthetic-reference-only`` 16-bit big-endian FM radio tuner
  endpoint at ``0x64`` on ``GENI SE15`` (``/machine/rtc6226``, standalone
  ``GI2F`` or coexisting with ``tfa9894-reference`` and/or
  ``nb7vpq904m-reference`` up to 6 slaves on ``GI2I``), supporting the
  ``0x16aa``/``0x96aa`` wakeup sequence, ``DEVICEID`` ``0x1688``, ``CHIPID``
  ``0x1120``, power/tune/seek state, 32-byte burst reads, TLMM ``GPIO51``
  active-low ``fmint`` falling-edge interrupt, and ``VMState`` v1 migration;
  does not model RF demodulation, RDS frames, or I2S audio.
- ``nt36532-panel-reference=on|off`` (default ``off``, requires
  ``dsi-host-reference=on``): attaches a ``synthetic-reference-only`` Dual-DSI
  Tianma ``NT36532`` DSC 1.1 panel endpoint (``/machine/dsi-panel-nt36532``)
  to ``dsi-host0`` and ``dsi-host1`` with TLMM ``GPIO69`` active-low reset,
  Novatek ``0xff`` command pages, DCS ``0xb3`` 144 Hz / standard refresh mode
  tracking, 128-byte VESA DSC 1.1 PPS validation (``736x20``, ``1472x1840``),
  and MIPI-spec ``DSIH_RDBK0..3`` BTA responses.
- ``dpu-dsc-reference=on|off`` (default ``off``): enables SM8250 DPU 6.0
  ``DSC_0..DSC_3`` (``0x81000..0x81c00``) and ``DSC_CTL`` (``0x82800..0x8280f``)
  under ``DPV2`` on ``/machine/dpu-linear``, validating ``<2 2 2>`` split-panel
  DSC 1.1 parameters and compressed/widebus INTF timings while rendering
  composite RGBA output (without altering default ``DPV1`` behavior).
- ``adreno-3d-g1=on|off`` (default ``off``): opts into Adreno 650 3D pipeline
  Slice G1 on ``/machine/adreno-a650`` (``IR3 cat4`` SFU
  ``rcp/rsq/log2/exp2/sin/cos/sqrt/hrsq/hlog2/hexp2``, ``GRAS_SU_CNTL`` face
  culling, ``DI_PT_TRISTRIP`` / ``DI_PT_TRIFAN`` with ``PC_RESTART_INDEX``,
  ``u8/u16/u32`` GPU-VA indexed draws, and multi-instance per-instance VFD
  fetches) while keeping default strict negative tests and ``VMState`` unchanged.
- ``adreno-3d-g2=on|off`` (default ``off``, implies Slice G1): opts into Adreno
  650 3D pipeline Slice G2 on ``/machine/adreno-a650`` (``Z16_UNORM`` /
  ``Z24_UNORM_S8_UINT`` / ``Z32_FLOAT`` depth testing & writes, packed and
  separate two-sided stencil operations, ``RGBA8`` / ``RGBA32F`` alpha blending,
  and per-MRT component write masks).
- ``adreno-3d-g3=on|off`` (default ``off``, implies Slices G1+G2): opts into
  Adreno 650 3D pipeline Slice G3 on ``/machine/adreno-a650`` (``IR3 cat5``
  ``SAM`` / ``SAML`` / ``ISAM`` / ``GETSIZE`` with 64-byte ``A6XX_TEX_CONST``
  and 16-byte ``A6XX_TEX_SAMP`` GPU-VA descriptors, 2D nearest/bilinear
  filtering, wrap modes, swizzles, and sRGB decode).
- ``adreno-3d-g4=on|off`` (default ``off``, implies Slices G1..G3): opts into
  Adreno 650 3D pipeline Slice G4 on ``/machine/adreno-a650`` (A6xx
  ``TILE6_3`` 4 KiB macrotiled render targets and textures plus UBWC v3
  flag-buffer ``0xff``/``0xfe`` fast-clear materialization and sampling via
  ``RB_MRT_FLAG_BUFFER`` and ``A6XX_TEX_CONST``).
- ``adreno-3d-g5=on|off`` (default ``off``, implies Slices G1..G4): opts into
  Adreno 650 3D pipeline Slice G5 on ``/machine/adreno-a650`` (``IR3 cat0``
  ``KILL`` fragment discard with late-Z, ``SP_FS_OUTPUT_CNTL0.DEPTH_REGID``
  ``gl_FragDepth`` export, 2D mipmaps with ``SAML`` nearest/trilinear
  filtering, and ``SP_BINDLESS_BASE[0..4]`` bindless descriptor sets).

``tfa9894-reference`` contract scope and non-claims
---------------------------------------------------

Each ``tfa9894-reference`` slave exposes ``synthetic-reference-only=true``
on QOM and models strictly the digital 8-bit register pointer + 16-bit
big-endian I2C register contract required by TFA2 driver probe, state
transitions, hardware/software reset, and migration verification:

- Read-only ``REVISIONNUMBER`` (``0x03``) returning ``0x1a94`` (N1A1) and
  read-only ``R25C`` (``0xf5``) returning ``0x1f40`` (8000 mOhm synthetic
  25 C reference impedance).
- ``SYS_CONTROL0`` (``0x00``, POR ``0x0001`` with ``PWDN=1`` and
  self-clearing ``I2CR`` soft-reset bit 1), ``SYS_CONTROL1`` (``0x01``,
  POR ``0x0000`` including ``MANSCONF``), ``SYS_CONTROL2`` (``0x02``, POR
  ``0x0800``), and deterministic 16-bit RW retention across control, TDM,
  ``HIDE_UNHIDE_KEY`` (``0x40``), volume, and MTP shadow registers.
- Dynamically derived read-only ``STATUS_FLAGS0`` (``0x10``: ``VDDS``,
  ``PLLS``, ``CLKS``, ``SWS``, ``AMPS``, ``AREFS``) and ``STATUS_FLAGS4``
  (``0x14``: ``MANSTATE`` ``0 -> 1 -> 6 -> 9`` across ``PWDN``,
  ``MANSCONF``, and ``AMPE``).
- Active-high TLMM hardware reset (``1`` = in reset, I2C NACK, POR
  restoration; ``0`` = released, normal I2C ACK) and ``VMStateDescription``
  migration gating that rejects ``on``/``off`` profile mismatches.

It does **not** model analog speaker acoustics, coil excursion or thermal
physics, TDM PCM audio waveforms, boost-converter analog currents, or
CoolFlux DSP firmware container execution.

Firmware framebuffer placement
-------------------------------

- ``firmware-framebuffer-base=<address>`` (default ``0x9c000000``, requires
  ``firmware-framebuffer=on``): selects the page-aligned guest-RAM base of the
  existing 2944x1840 a8r8g8b8 scanout. The complete 32 MiB region must fit in
  guest RAM. This permits an explicit handoff such as the macOS 27 Route A
  ``PE_Video`` base ``0xbe000000`` without inventing DPU/GPU register behavior.

GPU CX power probe
------------------

- ``tb371fc-gpu-power-probe=on|off`` (default ``off``, requires an enabled
  ``rpmh-profile``): selects a deterministic known-collapsed GPU CX GDSC
  reset reference and emits bounded QEMU error-log records for GDSCR control
  and status reads/writes, rejected accesses, and completed power-on/off
  transitions. Records include parent RPMh availability, software collapse,
  external-vote state, and cumulative counters. The same diagnostics are
  available through the read-only ``/machine/gpu-cx-gdsc`` QOM properties
  ``probe-reads``, ``probe-writes``, ``probe-rejected``,
  ``probe-on-transitions`` and ``probe-off-transitions``.

This property only makes the existing normal software/votable digital CX
controller observable. It does not create a vote, force parent power on,
emulate analog rails, execute Adreno instructions, or connect GPU rendering
to DPU scanout. Guests must submit a valid GPU-DRV RPMh ``cx.lvl`` ARC write
and complete the TCS before expecting CX power-on.

QCA6390 on SM8250 PCIe0
-----------------------

``pcie-reference=on,qca6390=on`` attaches a single PCIe network controller
at 01:00.0 (17cb:1101, subsystem 17cb:0108, revision 00). Both options
default off. RC0 still requires GCC, the QMP PHY sequence, GPIO79 PERST#,
LTSSM, bus numbers and outbound iATU programming. The QEMU-specific DT
node ``/soc/pcie@1c00000`` describes the firmware contract. The two-bus
ECAM view at 0x68000000 isolates PCI configuration from native DBI and
iATU registers. Bus 1 uses the same CFG0 window at 0x60100000.

The outbound aperture at 0x60400000 has 2 MiB; the bridge's memory window and
one identity-mapped iATU window decide which part of it reaches the 1 MiB
64-bit BAR0. The endpoint has an MSI capability with 32 vectors. The root
complex's own receiver (DBI 0x820-0x830) takes them and drives SPI 141.

The model fetches the images that a driver offers through BHI and BHIE with
the card's own DMA and checks their form. It does not run them and cannot
check their signature. It then behaves as the started firmware does: MHI goes
to READY, M0 and AMSS, the command ring and the IPCR channels 20 and 21 work,
QRTR announces the WLFW service, and that service answers the requests up to
the start of the WLAN firmware. There is no radio, copy engine or data path,
so WLAN_MODE gets QMI's error "not supported". Offsets of the BHI, channel
and event blocks and the memory that the firmware asks for are model
parameters. There is no migration with this endpoint. Run
``python3 tb371fc/tests/test_qca6390.py --qemu PATH`` on the dedicated build.

QEMU-only paravirtual PCIe lane
-------------------------------

- ``paravirt-pcie=on|off`` (default ``off``): adds a generic ECAM PCIe host
  (GPEX) and a GICv2m MSI frame for paravirtual devices such as
  ``reims-graphics-pci``, the Metal reference lane of the Route A macOS
  bring-up. **This is not SM8250 hardware** and the tablet has nothing like
  it. The SM8250 PCIe0 model is independent of this lane. The
  lane's FDT nodes carry ``qemu,model-note`` saying so.

  - ECAM ``0x6c000000`` (16 MiB, buses 0-15), MSI frame ``0x6fff0000``
    (``arm,gic-v2m-frame``; ``MSI_SETSPI_NS`` makes SPIs 896-959 pending),
    INTx A-D on SPIs 892-895 with the standard slot swizzle. These sit in
    the span the SM8250 map leaves unassigned between PCIe0/PCIe2 and DDR,
    and above every SPI the upstream SM8250 DT wires (707) or this machine
    wires (727).
  - Two 32-bit windows map PCI memory 1:1: 256 MiB at ``0x70000000`` and
    1 GiB at ``0xc0000000``. macOS lays every BAR out below 4 GiB, and
    ``reims-graphics-pci``'s BAR 2 is 1 GiB, so the second window is needed
    and the lane refuses RAM above 1 GiB, which would reach it.
  - The pair has the shape of QEMU ``vmapple``'s, which is
    Virtualization.framework's: macOS 27.3 drives it with its own
    ``AppleVirtualPlatformPCIE`` and ``AppleVirtualPlatformPCIEMSIController``.
    QEMU's GICv3 has no message-based SPIs (``GICD_TYPER.MBIS == 0``) and
    the machine enables no LPIs, so a v2m frame is the MSI path. Linux stacks
    v2m frames only on a GICv2, so a Linux guest uses INTx here.
  - The frame's ``MSI_TYPER`` sets bit 31 (arm-gicv2m's ``x-macos-compat``).
    ``AppleVirtualPlatformPCIEMSIController`` asserts that bit before it
    takes the first INTID from bits 28:16 and the count from bits 12:0;
    Linux masks both fields and ignores it. Mohamed Mediouni's vmapple RFC
    series (v7) adds the same quirk for the same reason.

``tests/qtest/tb371fc-paravirt-pcie-test`` drives QEMU's ``edu`` device on the
lane through ECAM: its MSI written to the frame makes its SPI pending in the
GIC, and its INTx reaches the SPI the FDT's ``interrupt-map`` names, through
its BAR in the 1 GiB window.

``reims-graphics-pci`` on the lane
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The device is steelbrain's qemu-reims-vgpu ``reims-graphics-pci``: a Metal
GPU for a macOS guest, whose commands the reims-vgpu library (Rust, linked
statically through its C API) carries out on the host's Vulkan. It is built
only where that library is found:

.. code-block:: shell

  PKG_CONFIG_PATH=<reims-vgpu dist>/lib/pkgconfig \
    ./configure --target-list=aarch64-softmmu --enable-reims-vgpu ...

``reims_vgpu`` is an ``auto`` feature: without the library, as in this
tree's CI, the device is left out and nothing else changes. With it,
``LENOVO_TB371FC`` selects ``REIMS_GRAPHICS_PCI``.

- The machine answers the device's pool room through ``x-pool-room-base``
  and ``x-pool-room-size`` (read-only), as ``vmapple`` does: from 4 GiB,
  past the lane's top window, to the end of the CPU's physical addresses,
  in whole GiB. The library grows the guest's Shared pool there in blocks
  of host memory. Both are 0 without the lane.
- Guest RAM from a shared memfd lets the GPU take IOSurfaces without a copy:

  .. code-block:: shell

    qemu-system-aarch64 \
      -object memory-backend-memfd,id=ram,size=1G,share=on \
      -M tb371fc,paravirt-pcie=on,memory-backend=ram -m 1G \
      -device reims-graphics-pci

  ``REIMS_VGPU_WINDOW=0`` opens no host window per display.

- No firmware places the device's BARs, and none needs to: macOS 27.3's
  ``AppleVirtualPlatformPCIE`` reports both windows to IOPCIFamily as plain
  memory ranges, and IOPCIConfigurator allocates every BAR from them at
  boot, a prefetchable one included. BAR 2 (64-bit prefetchable, 1 GiB) can
  only take the whole 1 GiB window. ``tests/qtest/tb371fc-reims-graphics-test``
  places the BARs so and reads the device's registers through BAR 0 and its
  region through BAR 2; it is built only with the library.

Where this port differs from qemu-reims-vgpu:

- A host Linux older than 7.2 is a warning, not a refusal. The floor guards
  an AMD GPU's import of a udmabuf over large pages; this tree's hosts
  (lavapipe in a container, Turnip on the tablet) import none into an AMD
  GPU, and run Linux 6.x.
- Scroll is sent as wheel notches only. qemu-reims-vgpu's smooth scrolling
  needs an input-layer scroll event this tree does not have, and no device
  on this machine would take it.
- No KVM prefault and no WHPX direct paths: this tree builds the KVM stub,
  and its WHPX has neither the populate nor the direct MSI the device uses
  (``hw/display/reims-graphics-pci-compat.h``). The paths it keeps are the
  ones TCG takes.
- The device's exit and cleanup use two notifier hooks the fork adds to the
  core, ``qemu_add_cleanup_notifier`` and ``qemu_run_exit_notifiers``, and
  ``qemu_chr_stdio_term_exit``, which restores a stdio chardev's terminal
  before an ``_exit``.
