"""Guest MMIO sequences from Linux v6.12.114 7nm v4.1 DPHY.

Only the supplied rig's ordinary MMIO and virtual-time interface is used.
No output clock, readiness, IRQ or PLL lock is injected. These reference timing
values exercise the digital model; they do not describe a physical panel.
"""

PHY_BASE = 0x0AE94400
PHY_STRIDE = 0x2000
REFGEN_NS = 3334  # Explicit 64-XO-cycle digital reference policy.


def configure_mainline_phy(rig, bank, *, wait=True):
    assert bank in (0, 1)
    base = PHY_BASE + bank * PHY_STRIDE
    if wait:
        rig.step(REFGEN_NS)
        assert rig.get(base + 0x140) & 1, 'REFGEN did not qualify'
    for offset, value in ((0x024, 0x60), (0x03C, 0), (0x01C, 0),
                          (0x034, 0x21), (0x038, 0x84), (0x020, 0x53),
                          (0x110, 0x5C), (0x030, 0), (0x10C, 0),
                          (0x0EC, 0x88), (0x104, 0), (0x0F4, 0x3D),
                          (0x0F8, 0x39), (0x100, 0x55), (0x024, 0x7F),
                          (0x0A0, 0x1F), (0x02C, 0x40), (0x014, 0)):
        rig.put(base + offset, value)
    if rig.get(base) & 0xF0 == 0x20:
        rig.put(base + 0x114, 4)
    for i, value in enumerate((0, 0x30, 8, 9, 0x12, 0x20, 8, 9, 4, 2, 4, 0, 0x10, 0x10)):
        rig.put(base + 0x0B4 + i * 4, value)
    for lane, tx in enumerate((0x40, 0x40, 0x40, 0x46, 0x41)):
        address = base + 0x200 + lane * 0x80
        for offset, value in ((0, 0), (4, 0), (8, 0x8A if lane == 4 else 0x0A),
                              (0x10, 0), (0x14, 3 if lane == 0 else 0), (0x18, tx)):
            rig.put(address + offset, value)


def configure_mainline_pll(rig, bank, *, wait=True):
    """Program the mainline subset for 1.152 GHz, no SSC, integer dividers."""
    base = PHY_BASE + bank * PHY_STRIDE
    for offset, value in (
        (0x5BC, 0x12), (0x5E0, 30), (0x5E4, 0), (0x5E8, 0), (0x5EC, 0),
        (0x658, 0x40), (0x694, 6), (0x750, 0x10), (0x748, 0x20),
        (0x758, 1), (0x740, 8), (0x518, 1), (0x504, 3), (0x510, 0),
        (0x520, 0), (0x524, 0x4E), (0x544, 0x40), (0x568, 0xBA),
        (0x578, 0x0C), (0x5A8, 0), (0x5B8, 0), (0x5C8, 8),
        (0x660, 0x0A), (0x668, 0xC0), (0x670, 0x84), (0x670, 0x82),
        (0x678, 0x4C), (0x690, 0x80), (0x590, 0x29), (0x590, 0x2F),
        (0x594, 0x2A), (0x594, 0x3F), (0x760, 0x22),
        (0x654, 0), (0x010, 0x11), (0x528, 0xC0), (0x03C, 1),
    ):
        rig.put(base + offset, value)
    if wait:
        rig.step(4000)
        assert rig.get(base + 0x6B0) == 1, 'mainline PLL subset did not lock'
        for offset, value in ((0x128, 1), (0x128, 0), (0x030, 4), (0x014, 0x30), (0x01C, 1)):
            rig.put(base + offset, value)
