# R7 DSI native evidence — 2026-11-30

This directory preserves small receipts from native03 and native04, plus a fixed public PR97 input comparison. Copied files retain their original bytes. No screenshots, complete serial logs, guest images, firmware or QEMU binaries are included. Paths to such files in receipts are provenance only.

## Tested production identity

Both local observations used **B12**:

- source: `96409f160d771ab4e6502f6df1942d3c80c5f539`
- tree: `04d06357849b03c9f0696151568600370e5ca6e3`
- binary SHA256: `3b6d32a3dde07f385ccd5a9d7ba06ec819406335f049f4037c5f4e042d750fa4`
- binary size: 70,511,376 bytes

These results do not qualify a later integration binary. Both runs used the same kernel, paired supplier initrd, DTB and root identity. The root digest is historical; each run checked read-only mounting and unchanged metadata. Actual QEMU scheduling was nice 10 / best-effort I/O priority 7.

## native03: host probes advanced; strict userspace proof remained false

The 600-second observation ended at its deadline without a kernel panic. Linux reached systemd/udev, but `userspace_passed=false` and `login_observed=false`; no full native verifier proof was obtained. Both DSI hosts eventually probed successfully: `ae94000.dsi` at guest 17.309818s and `ae96000.dsi` at 17.385180s. Earlier return 517 entries were deferred probes.

`simpledrm` bound and firmware-framebuffer pixel metadata was nonzero. That is distinct from the native DPU: its frame and DMA counters remained zero, with no complete frame. Both DSI host transfer counters remained zero. This is not native-display qualification, and the screenshot contents were not visually reviewed for this evidence set.

## native04: diagnostic completed; BIT5 requested, valid recipe unobserved

This 120-second diagnostic used the same B12 and inputs. QEMU argv differed from native03 only in the private random QMP socket. Two read-only QOM batches completed: 193/193 fields after the first complete PLL0 error line (guest 15.536822s), and 193/193 at the deadline. Batch durations were 0.344116s and 0.511778s; all returned values matched.

Bank0 `CTRL0=0x20` means **BIT5 was already set/requested**. Do not describe it as an absent BIT5 request. B12's then-current qualification predicate required the full `0x60` mask; the observed `bias-settled=false` records that implementation's qualification outcome. Both banks had zero written markers for the 30 required recipe words, zero VCO/output clocks, no pending lock, and deadlines of -1. Supply, XO and refgen readiness were present. A valid programmed recipe was not observed.

The guest continued during each sequential batch. These are not atomic snapshots, and written markers can be cleared by reset. They **do not prove that restore/programming never happened** before or between samples. `pll_diagnostic_complete=true` does not change the false userspace/login or native-frame verdicts.

Both runs requested normal QMP quit, reaped QEMU with exit 0, sent no terminate/kill, and confirmed removal of their exact containers. Launcher exit 1 preserves the missing-userspace-proof verdict; cleanup was normal. Receipt `elapsed` is the last progress emission, not total runtime.

## PR97 comparison boundary

The copied public JSONs are fixed at `80804ea5b979c6af7ac77c94dd65d0b90cf31816`; their exact Git blob hashes and sizes were verified. All four kernel/initrd/DTB/root identities differ from native03. Logging, verifier and optional-device arguments also differ. Guest 8 GiB/8 CPUs and the runtime image match, but the two public JSONs do not disclose equal host limits or scheduling.

PR97's multi-user 129.673784s and login 132.684248s are **wall seconds since QMP cont**, not kernel timestamps. Its evidence does not verify a native display frame. Its opaque initrd metadata does not establish equivalence with our paired initrd. These runs cannot serve as a controlled binary A/B comparison.

`manifest.json` lists every payload and README byte count/SHA256. Nested capture manifests retain the original source-log hashes; those complete logs and images are not included. `pr97/comparison.json` contains the exact input and argument differences.

## Archived execution scripts

`native03/scripts/` contains the actual B12 launcher from draft-v3 and its runner; `native04/scripts/` contains the draft-v2 launcher and diagnostic runner. These four files are byte-for-byte archival copies. They were not run during evidence packaging and are **not CI execution entrypoints**. Their frozen run names and guards must not be reused to overwrite historical runs.

The launchers retain their original PVE CT102 filesystem paths: Linux workspace `/tank/hot/tb371fc-build-20261123`, QEMU volume `/tank/docker/doescontainer/docker/volumes/qemu-tb371fc-build/_data`, and the respective `r7-native-display-9811-03` / `r7-native-display-9811-04` output directories. They require the original Docker/runtime and read-only inputs described in the launch receipts; these paths are not portable repository-relative fixtures.

Inside the container, both runners retain `/work/r7-native-psci-init-1248-20261129-16` for the baseline input identities/argv and `/work/r7-display-suppliers-9811/construction03` for the paired supplier initrd. Both import the external helper `/work/r7-native-psci-init-1248-20261129-16/runtime-source/scripts/research/launch_second_stage.py` only after checking SHA256 **`da328f6408244b35c3bd6d5f8d16cbf5641178fe277ccf753f81c1f1b8ce4847`**. That helper and the external guest media are not bundled here.

`manifest-v1.json` preserves the previous manifest bytes and its historical README hash. The current `manifest.json` covers the updated README, all unchanged original evidence, the four archived scripts and that historical manifest. B12 production identity and all original receipt bytes remain unchanged.
