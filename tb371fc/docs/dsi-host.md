# SM8250 DSI host reference

The integrated board registers one `qcom-sm8250-dsi-host` provider for each of
the two physical host banks. Its current behavior is documented in:

- [Command host, packet DMA and serializer](dsi-host-reference.md)
- [Mainline PHY lifecycle and the legacy PLL profile](dsi-phy-mainline.md)
- [Protocol-vector and reset-test integration](dsi-host-test-integration.md)

The full reference profile uses `-M tb371fc,dsi-host-reference=on` with the
existing MDSS GDSC, MDSS interrupt and DISPCC reference providers. The test
entry point shows the complete machine/global configuration. Explicitly
enabling only `qcom-sm8250-dsi-host.enabled-reference` retains the legacy
control/reset profile; it does not establish a mainline PHY-ready producer.
The default machine leaves the optional hosts disabled.

## Prior qualification and provenance

The earlier PR97 control-only implementation used a different synchronous
packet-sink interface. Its exact source and original documentation remain at
[commit 80804ea5](https://github.com/cyjin-yl/qemu-tb371fc/blob/80804ea5b979c6af7ac77c94dd65d0b90cf31816/tb371fc/docs/dsi-host.md),
and its [runtime receipts](../evidence/dsi-host-20261130-91bf) are retained.
They describe that source revision, including its zero panel-packet result.
The current integration keeps the useful protocol vectors and the real
legacy reset fixture while documenting the changed serializer contract.

The [paired B12 observations](../evidence/dsi-native-9811-20261130/README.md)
use different kernel, DTB, initrd and rootfs identities from PR97's native
boot. Neither run is an equal-input binary comparison with the other.
