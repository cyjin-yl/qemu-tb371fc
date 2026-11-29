# NPU probe resources and SMP2P reference peer

`-machine tb371fc,smem-profile=reference-empty,npu-smp2p-reference=on`
selects a bounded digital reference topology for the original NPU driver probe
and its SMEM state-provider dependencies. It includes the NPU core revision
aperture, power-domain qualification, source-qualified NPU fabric gates, an
APPS:NPU SMEM private partition, and an IPCC-addressed SMP2P peer. The default
machine keeps its existing unknown/disabled NPU behavior.

This profile does not execute NPU firmware, perform a PAS/PIL authentication
operation, report firmware-ready or force-stop acknowledgements, or run a
neural network. A successful QTest checks a software-visible contract; it is
not evidence that the original Android kernel or its NPU firmware booted.

## Fixed evidence and dependency order

The driver contract is pinned to the public Lenovo source mirror
[`tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
The mirror is a source reference, not a demonstrated byte-identical source
tree for the captured production kernel.

| Source | Relevant contract |
| --- | --- |
| [`drivers/media/platform/msm/npu/npu_dev.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/media/platform/msm/npu/npu_dev.c) | `npu_probe()` calls `npu_hw_info_init()` before registering the mailbox bridge. Hardware identification calls `npu_enable_core_power()`, enables the listed clocks, reads the core version, then releases power. `npu_setup_ipcc_bridge_mbox()` supplies the SMP2P node's mailbox provider. |
| [`drivers/media/platform/msm/npu/npu_mgr.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/media/platform/msm/npu/npu_mgr.c) | `npu_host_init()` creates host-side state without loading firmware. `npu_bridge_mbox_work()` does not send the queued bridge message while firmware is unloaded; `npu_bridge_mbox_send_data()` is the actual IPCC send path. |
| [`drivers/soc/qcom/smp2p.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/smp2p.c) | `qcom_smp2p_alloc_outbound_item()` allocates and initializes the host item. `qcom_smp2p_outbound_entry()` registers each outbound SMEM state provider. Registration does not require a remote firmware-ready message. The incoming item is inspected through the interrupt path. |
| [`drivers/soc/qcom/smem.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/smem.c) | `qcom_smem_alloc()` rejects item IDs outside the SIII item count and uses the matching private partition. `qcom_smem_alloc_private()` defines the uncached header, alignment, canary, and free-offset updates. |
| [`drivers/soc/qcom/smem_state.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/smem_state.c) | State providers are registered by the guest driver; a missing provider yields a deferred lookup. QEMU does not write a Linux provider registry or bypass that lookup. |
| [`drivers/clk/qcom/npucc-kona.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/clk/qcom/npucc-kona.c) | The `npu_cc_noc_ahb_clk` branch has no declared parent. The AXI and DMA branches name `gcc_npu_noc_axi_clk` and `gcc_npu_noc_dma_clk`. Their branch status is distinct from an unavailable numeric fabric rate. |

The original DT input has SHA-256
`5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`.
Its relevant bindings are:

| Node/resource | Original DT values |
| --- | --- |
| `/soc/qcom,smp2p-npu` | APPS PID 0, remote PID 10; incoming SMEM item 617, outgoing item 616; `slave-kernel` and `master-kernel` entries. |
| SMP2P receive interrupt | IPCC client 7, signal 2, rising-edge interrupt. |
| SMP2P mailbox | The NPU mailbox bridge, phandle `0x3f`, channel arguments 7:2. This is not a direct IPCC phandle. |
| NPU driver mailbox channels | IPCC 7:0, 7:2, and 7:3. Only 7:2 is implemented by the SMP2P peer. |
| Core ID | Core window base `0x099f0000`; the driver's initial version read uses offset zero. |
| NPU GDSC | `0x09981004`, `npu_core_gdsc`; its DT node has no parent-supply property. Its AHB control clock is GCC ID `0x2b`. |
| SMEM lock | TCSR mutex index 3, at `0x01f43000`. The existing mutex model supplies the guest allocator's lock. |

The relevant dependency sequence is NPU regulators and clocks, core-version
read, NPU mailbox bridge registration, SMP2P outbound allocation, then guest
SMEM state registration. Incoming remote messages are a later protocol event.
This explains why adding only an incoming SMP2P interrupt cannot repair a
driver probe that fails earlier at the power-domain or clock stage.

## Explicit reference choices

### SMEM

The existing 2 MiB SMEM reservation remains at `0x80900000`. The new profile
uses the version-12 table with two partitions. A 4 KiB APPS:NPU private
partition occupies offset `0x1fe000`; the preceding global partition is
shortened by one page. The partition has hosts 0 and 10 and a 64-byte cache
line field. SIII advertises **618 items**, making both 616 and 617 valid IDs.
The old empty profile retains its original one-partition, 512-item template.

Only remote-owned item 617 is preallocated. It contains a 340-byte SMP2P
version-1 header and entries, aligned to 344 bytes, with the `slave-kernel`
entry initially zero. The guest must allocate item 616 and register its own
`master-kernel` state. The particular partition placement is a reference
allocation choice, not a recovered physical SMEM dump.

The peer checks the table, host pair, item bounds, canary, alignment, padding,
duplicate IDs, free/cached cursor limits, version, PIDs, and entry counts
before modifying shared RAM. It recognizes the uncached allocator contract
used by the pinned SMP2P source. Cached allocation, unrelated SMEM protocols,
and arbitrary partition layouts are outside this profile.

### IPCC and SMP2P

IPCC has a bounded destination-route table in addition to the existing AOP
fallback callback. The NPU peer consumes only messages from local client 8
to recipient 7, signal 2. Recipient 0 still reaches the AOP peer.

A real mailbox send triggers parsing of items 616/617. A valid first exchange
opens the peer and creates an actual pending IPCC receive event. Receive
enable, mask, pending, interrupt assertion, and clear remain controlled by
the IPCC model. Sending while the outbound item is missing or malformed
does not create a receive event.

Feature negotiation intersects the host feature bits with supported
`SSR_ACK` bit 0. The peer's restart-ack flag follows the host restart-done
flag only when this feature is negotiated. An unchanged transaction does
not create an interrupt loop. Application state is recorded but never
echoed back as a fabricated firmware response. In particular, a force-stop
request does not generate a firmware stop acknowledgement.

Under QTest only, `qtest-remote-state` and `qtest-remote-restart` supply
external protocol events for tests. They update shared RAM and the real
IPCC receive latch. These setters are absent during ordinary TCG execution.

### Power, core version, and clocks

The NPU GDSC's `no-parent-supply-reference` option reflects the absence of a
parent supply in the captured DT. The normal collapse/request transition
still determines domain feedback. A known parent alone does not report the
domain as powered.

The core-version aperture is exactly one read-only 32-bit word. It accepts a
read only when the reference is enabled, the domain is known and powered,
and the actual NPU core Clock is running. `reference-version` defaults to
zero as an explicit virtual revision; it is not a measured silicon revision.
Unpowered, unclocked, disabled, or write accesses return a transaction error.

The pinned vendor GCC names `gcc_npu_axi_clk` and `gcc_npu_dma_clk`, while
NPUCC names `gcc_npu_noc_axi_clk` and `gcc_npu_noc_dma_clk`. The source does
not establish a CCF alias between those spellings. This profile therefore
does not invent such an alias. It exposes separate digital fabric source
availability inputs to NPUCC. For each AXI/DMA branch, availability, known
domain, powered domain, and branch request must all hold before gate status
is on. Numeric rates remain zero/unknown unless a real Clock provider is
connected. The board selects both reference sources as available and wires
the actual GDSC known/power outputs to NPUCC. Other named NPUCC inputs retain
their existing provider requirements.

The GCC option `parentless-gate-reference=on` is automatically selected by
the NPU machine option. Its generator derives **81 parentless branches**
from the pinned official
[`OnePlusOSS/android_kernel_oneplus_sm8250@94304e12a3509eac7b3716bf574ce0b1fcaacbae/drivers/clk/qcom/gcc-kona.c`](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/94304e12a3509eac7b3716bf574ce0b1fcaacbae/drivers/clk/qcom/gcc-kona.c)
declarations. They have no `parent_names`, `parent_hws`, `parent_data`, or
`num_parents` field; enable offsets and masks must match the existing
descriptors. There are 76 status-bearing branches and 5 branches without a
status register. The source-derived category is recorded in
`gcc-sm8250-registers.json` and `qcom-sm8250-gcc-data.inc`.

For an unconnected branch in this category, gate status follows the existing
local/remote request and HWCG semantics independently of an unknown rate.
A connected but stopped Clock still keeps its branch off. The named USB
PHY/mux inputs are outside this category and still need a running selected
source. The old default profile keeps its prior behavior, including the
previous GPU fabric gate exception. USB/PCIe GDSC retain-FF request masks at
`0x10004` and `0x6b004` are preserved from the previously merged generator
update.

## Reset and migration

The SMEM ROM template is restored on system reset; guest allocator writes
are ordinary RAM and migrate with RAM. Peer negotiation state, counters,
power inputs, and the core Clock migrate as device state. IPCC pending and
enable state use its existing migration representation.

The SMEM profile, NPU GDSC topology, NPUCC fabric profile and topology
revision, peer profile/core revision, and GCC parentless profile are checked
on incoming migration. A default-profile destination cannot accept a stream
from the new topology, or vice versa. NPUCC also requires the fabric
subsection when that topology is selected. No cached host pointer or guest
heap offset is migrated and trusted without bounds checking.

## Reproducible checks

```sh
python3 tb371fc/tests/test_npu_smp2p.py \
    --qemu /path/to/qemu-system-aarch64 --out /path/to/new-results-directory
```

The fixture drives actual compiled QEMU MMIO, shared RAM, TCSR locking,
IPCC messages, GPIOs, QOM observations, reset, and file migration. Its
independent Linux-format heap allocator creates the host-owned item through
guest-visible memory transactions. No guest CPU or NPU firmware is executed.

The 25 checks cover private-partition geometry, allocation prerequisites,
real interrupt masking/clear, SSR negotiation, malformed heaps and headers,
the full 16-entry bound, unavailable core resources, independent fabric
source/domain/request conditions, all 76 source-derived GCC status branches,
connected-but-stopped inputs, named USB mux qualification, AOP coexistence,
state after real file migration, a corrupted topology field, independent
GCC profile rejection in both directions, whole-profile rejection in both
directions, and reset. The report records the tested binary, script, and
metadata hashes, individual branch names, migration stream hashes, and
explicitly states that neither guest code nor firmware was executed.

Native boot results belong to the separate frozen-candidate boot receipt.
This fixture's success alone does not establish that every original NPU
probe, remoteproc operation, or later runtime path has completed.
