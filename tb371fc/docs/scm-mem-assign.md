# SCM memory assignment reference

`-M tb371fc,scm-mem-assign-reference=on` makes the board answer
`qcom_scm_assign_mem()` and act on it. The device remembers which virtual
machines own each page. When the guest touches a page it gave away, the access
ends in a synchronous external abort, and `-d guest_errors` logs a line such as:

```
scm-mem-assign: CPU6 write of 1 bytes at 0xbb400000 denied: 0xbb000000+0x800000 was assigned to VMID mask 0x2000400000 (HLOS is not an owner)
```

It is off by default, like the other references. Without it nobody answers the
call, Linux gets an error, and the pages stay ordinary RAM.

## Why it exists

Stable Linux 7.3.4 to 7.3.9 froze the tablet under memory pressure. fastrpc gave
the 8 MiB ADSP remote heap to the DSP at probe, while `sm8250.dtsi` declared it
`reusable`, so the page allocator still lent those pages out. The CPU that
touched one stopped without any message. Finding it took days of bisecting on
the device. The evidence is in tb371fc-mainline at `3a54396`:
[the cause](https://github.com/cyjin-yl/tb371fc-mainline/blob/3a54396/docs/hang-testing.md#the-cause)
and
[the confirming runs](https://github.com/cyjin-yl/tb371fc-mainline/blob/3a54396/docs/hang-handoff.md).
With this reference the same mistake is an Oops with a backtrace within seconds.

## Interface

| Part | Behaviour |
|---|---|
| Call | service MP (`0x0c`), command ASSIGN (`0x16`), 32- and 64-bit, fast and yielding forms |
| Buffers | layout of Linux `drivers/firmware/qcom/qcom_scm.c` (v7.3.10): regions, source VMIDs, new owners with permissions |
| Discovery | `IS_CALL_AVAIL` answers for itself and for ASSIGN; other queries go to the other providers |
| Granule | 4 KiB; addresses and sizes must be aligned and inside board RAM |
| Source VMIDs | must equal the current owners of every page, otherwise nothing changes and the call fails |
| Permissions | HLOS (VMID 3) read and write are enforced; execute is recorded, not enforced |
| Other masters | device DMA is treated as HLOS, because no DSP or other VM exists on this board |
| Debugger | a gdb read through a virtual address still sees the content |
| Reset | all pages return to HLOS |
| Migration | owners are saved and checked on load |
| Device tree | the generated tree gets a `/firmware/scm` node; a tree given with `-dtb` is not changed |

The guard is a memory region over the affected pages only. All other RAM keeps
its direct path, so nothing slows down until pages are given away.

`secure-el3` excludes this option, because native EL3 firmware owns SCM there.

## Modelled, not measured

Nothing here was compared with the tablet's firmware, call by call.

- **The abort.** On the tablet the CPU never completes the access and nothing is
  reported. The model aborts instead, on purpose: an Oops names the bug.
- **Checks and error codes.** The refusal of a wrong source VMID, the alignment
  rule, the limits (256 regions, 64 owners, 1024 separate ranges) and the values
  `-2`, `-3` and `-5` are choices of this model.
- **DMA.** That the hardware blocks device DMA to such pages is assumed.
- **Boot state.** The model starts with every page owned by HLOS. The tablet's
  firmware already owns several regions by then.
- **SHM bridge, PAS and all other SCM calls** stay unsupported.

## Tests

`tb371fc/tests/test_scm_mem_assign.py` runs a small bare-metal guest (four
cases). It is part of the workflow.

```sh
python3 tb371fc/tests/test_scm_mem_assign.py \
  --qemu build-tb371fc/qemu-system-aarch64 --out /tmp/scm-mem-assign
```

1. Pages given away abort on load, store, `dc zva` and an LSE atomic, also on a
   second CPU that had the page in its TLB. Neighbouring pages work. Pages taken
   back work and keep their content. A second hand-over by HLOS is refused.
2. Without the option the call is unsupported and no access aborts.
3. A warm reset returns the pages.
4. Migration keeps the owners.

### The real bug, by hand

`tb371fc/tests/scm_mem_assign/linux/` holds the inputs of a check with a real
kernel. It is not in the workflow, because it needs a kernel build. fastrpc
cannot probe here (no ADSP), so `scm-heap-repro.c` makes the same
`qcom_scm_assign_mem()` call for the same region from an initcall.

1. Take Linux v7.3.9. Copy `scm-heap-repro.c` to `drivers/firmware/qcom/`, add
   `obj-y += scm-heap-repro.o` to the Makefile there, and give `QCOM_SCM` a
   `default y`.
2. Configure as `build_smoke_kernel.sh` does, plus `CONFIG_QCOM_SOC=y`,
   `CONFIG_CMA=y`, `CONFIG_DMA_CMA=y` and `CONFIG_KALLSYMS=y`.
3. Build `init.c` statically as `/init` of an initramfs.
4. Dump the generated tree (`dumpdtb=`) and add
   `/reserved-memory/adsp-rpc-remote-heap` as in `sm8250.dtsi`, once with
   `reusable` (7.3.9) and once with `no-map` (7.3.10).
5. Boot each with `-m 1G` and `ufs-enabled=off`.

Result on 2026-12-22:

| Option | Heap | Runs | Outcome |
|---|---|---|---|
| on | `reusable` | 3 | 3 Oopses: external abort in `clear_page()`, called from the page allocator |
| on | `no-map` | 3 | 3 clean runs to power-off |
| off | `reusable` | 1 | clean run: the bug is invisible |
