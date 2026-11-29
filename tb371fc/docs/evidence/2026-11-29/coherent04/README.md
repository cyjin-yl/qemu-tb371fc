# Coherent04: USB primary power request and subsequent normal boots

The frozen binary is `238253e3e566739054cdd6692526d932c06e6c1ae1800e03e2cccbf04cb6ae85`, built from commit
`f928836f154320caa71650e9bf0eed6fb279cb28`. The only compiled implementation
delta from coherent03 is the source-bound primary USB GDSCR retain-FF bit in
the generated GCC register mask. The CPU/GIC/UFS/USB controller source bytes
and layout are unchanged. The real two-parent upstream8d3 merge is preserved.

## Executed targeted qualification

The exact binary passed **69 checks**: GCC 19, GCC migration 5 and USB/PMIC 45.
All three suites returned zero, their source and binary hashes stayed fixed,
and the aggregate receipt records no remaining QEMU process. The independent
source review also regenerated the data from all nine fixed inputs and found
only the intended `0xf004` mask change. The separate coherent03 620 checks and
TCG wake tests retain their original identity in `../coherent03`; they are not
reported as a new full coherent04 run.

## Original six-LUN normal observation

All six original LUNs enumerated with unchanged producer-sealed raw bases and
fresh writable overlays. The earlier Hibern8 UIC failure and primary GDSCR
rejection were absent. At guest 9.468515 seconds the primary USB PHY read of
offset `0x1308` aborted in `msm_ssphy_qmp_init+0x4a0`. A later independent
unmapped read at `0x780234` occurred in `spss_probe`. The raw run and first-fault
stack are preserved. QEMU was stopped through normal QMP cleanup with its
inputs unchanged. Android userspace was not reached.

## Linux normal-run qualification remained incomplete

Linux13 correctly stopped before CPU execution because its paused topology
validator still expected old GENI identity GI41. The actual upstream layout
reported GI22, with the expected SE4 base, size, IRQ and wrapper. Linux14
updated only that exact expectation and proceeded to real-root userspace.

Linux14 then emitted three heartbeat markers and a final verification marker,
but two heartbeat JSON records contained real missing bytes and NULs. The
unchanged strict collector returned one and produced no complete proof receipt.
These damaged records were not repaired or counted as qualification. Both the
launcher and QEMU cleaned up normally, and the original serial bytes are kept
at their recorded source path and SHA.

The console observations show both the early bootconsole and the registered
GENI console remained enabled, with no bootconsole-disable line and repeated
kernel messages. This supports a concurrent-console handoff hypothesis; it is
not a proven exclusive cause. The next normal input differs only by removing
`keep_bootcon`, leaving the early console, normal `ttyMSM0` console, kernel,
root filesystem and strict proof parser unchanged. Its outcome must be saved
separately rather than inferred here.

The dedicated UFS GDSC retention suite was not executed and is not claimed as
passed. The last fully qualified userspace receipt at this point remains
coherent02/Linux12 in `../coherent02`.
