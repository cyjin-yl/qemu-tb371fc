# Coherent03 build, device tests and normal captured-kernel observation

The fresh source build is commit f00f44c446255e95389328fc4abd862515f7e67b.
The frozen 69,115,936-byte binary has SHA256
1c3a2bc77051ef4615e768678af473a2329a9d6a16f1d6288d758b688b2b8950.

## Executed qualification

The 18 component suites completed 620 checks on this exact binary. Their source
and binary hashes did not change, and the aggregate receipt records no remaining
QEMU processes. The separate TCG cpuidle suite completed 12 checks using eight
processes; the wake/provider probe completed original, extended and
extended-with-SCM modes using three further processes. All eleven TCG processes
were reaped, without signals or an increase in OOM counters.

The TCG qualification covers retained standby with actual timer/GIC/SGI wake
requests and migration. It does not claim physical context-loss implementation.
The dedicated UFS GDSC retention suite was not executed; no pass is claimed for it.

## Normal captured-kernel run

The existing sealed six raw LUN bases were opened read-only with fresh overlays.
All six LUNs enumerated again. The previous UFS Hibern8 'Controller not ready to
accept UIC commands' failure was absent from this run. The first observed failure
was instead a USB primary GDSCR retain-FF request rejected at GCC offset 0xf004,
followed by an unmapped read in spss_probe at physical address 0x780234.

The observer saved the actual failure and quit QEMU normally; the preserved input
identities were unchanged. This run did not reach Android userspace and does not
certify every retention corner case. The boot inputs include the previously
captured ramdisk and are not described as a pristine Android trust chain.

Linux real-root userspace was independently verified with coherent02; that
receipt remains in ../coherent02. It is not relabelled as a coherent03 boot.

## Source convergence

The independent review found every compiled-source addition from upstream
8d3db2a3845344155e9a576267a154469be1a90e already present in coherent03's source.
The later two-parent merge preserves those C/H bytes and records the real
upstream parent. A following build will separately qualify the one-register USB
primary GDSCR correction.
