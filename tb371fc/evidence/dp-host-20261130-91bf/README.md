# SM8250 finite DP host: component checks and native progression

The opt-in DP host model passes its compiled component checks and the native06
Linux observation proceeds beyond the preceding DP software-reset failure.
That observation ends in a new synchronous external abort at
qfprom_reg_read+0x44/0x78 while Adreno reads a speed bin. These receipts establish
that progression, not successful native boot or a displayed frame.

## Source and executable identities

| Role | Identity |
|---|---|
| Compiled DP production source | d860f432ea144b1057ab1c2b64962b38db2844eb |
| Production tree | 22d052a663f25a79fa5b75a540065f02089d3e63 |
| Compiled-fixture test source | e9e4cfc4e401d2cb921e154083d15b6bcf7d7cda |
| DP executable used by component/native06 | 70632760 bytes; SHA256 1b12c5b0490d68abaee34d2aba4f3ea9adc3f79298bdbf09cebdc9385345d5bb |
| Pre-DP comparison/native05 executable | 70581032 bytes; SHA256 adda7c30b38b3858dd798c717488ebf277d7a26fa4137dfdbc0d12751c64cf88 |

The full build exited zero, its child was reaped, and its receipt records the
source unchanged. The mode-0555 archive has a different inode from the build
output. Later test, documentation and evidence changes do not change the
recorded compiled-source identity.

## Actual component checks

All 21 required checks and two comparisons with the genuine pre-DP executable
passed in 19.988 seconds. Eleven QEMU children were actually waited for and
reaped: seven normal exits and four expected configuration/incoming rejection
exits. Thirteen wait calls include repeated waits for two rejection children;
they are not thirteen QEMU processes. There was no forced cleanup or unrelated
process signal. The qemu-img child and outer fixture process also exited zero
and were reaped.

The component rig drives otherwise-disconnected upstream MMCX inputs, then
programs the compiled MDSS and DISPCC providers through MMIO. It injects no
DP/MDSS IRQ, HPD state, AUX response or PHY-ready value and executes no guest
CPU. DP PLL was disabled in this fixture.

Fresh initialization records seven writes, eight reads including readback,
one software reset, both 19.2 MHz access clocks, masks 0x24924920/0x924, AUX
enable and ffff/ffff limits. Deliberate invalid accesses cannot synthesize an
AUX completion. Both bounded state snapshots retain zero HPD/IRQ pending and
unbound HPD/AUX endpoints.

Enabled migration, savevm and loadvm are rejected. An independent MDSS guard
rejects current default-off and genuine-old streams with no DP device section.
The default-off current-to-old-to-current roundtrip passes. Stream payloads
were not modified in those tests.

## Native05: preceding DP failure

Native05 used pre-DP production source 73ead413. Its Oops names
dp_catalog_ctrl_reset+0x30/0x80 and b9400114 (ldr w20,[x8]); the candidate ELF
matches all five printed instruction words. The exact driver and DT resource0
identify REG_DP_SW_RESET at source/DT target 0x0ae90010. This attribution did
not use a live VA-to-GPA translation or record a failing physical bus address.
The observation ends in a synchronous-external-abort kernel panic.

## Native06: accepted DP controls, then a new fault

Native06 uses compiled source d860f432 and the same four media02 input
identities. Its final DP counters are 8 accepted reads, 24 accepted writes,
4 software-reset assertions, no rejected accesses and no AUX GO attempts.
HPD state/pending, IRQ pending and IRQ output remain zero; HPD and AUX remain
unbound. The terminal AUX control, IRQ enables and AUX clock are zero while
the interface clock is 19.2 MHz. Those terminal values are distinct from the
cumulative accepted-operation counters.

The public Linux sequence has 2 reads/7 writes/1 reset for host_init and
2 reads/5 writes/1 reset for host_deinit. Twice each is consistent with the
8/24/4 totals. This arithmetic is not an ordered MMIO trace and does not
independently prove the number or order of lifecycle calls.

Other terminal digital state is also recorded: DIO4480 has 23 transmitted
bytes, 1 received byte and 11 register writes; each KTZ8866 has 6 transmitted
bytes, 3 register writes, latched brightness code 128 and enable-register
0x7f. These are reference-register observations, not physical brightness or
analog-switch claims. Both DSI hosts still have zero packets/transactions
and false PHY-ready/transport-bound state. No display frame is verified.

The first fatal line occurs at guest uptime 111.197930. The saved PC is
qfprom_reg_read+0x44/0x78 and LR is __nvmem_cell_read+0x74/0x200. The printed
words are 7100055f 5400018b 8b214108 d3428129 (b940010a). Selected stack frames
continue through nvmem_cell_read_variable_common, variable_le_u32,
adreno_read_speedbin, a6xx_gpu_init, adreno_bind, component_bind_all,
msm_drm_bind and the DSI/nt36523 attach path. This receipt identifies the new
fault by function and code only; it assigns no physical MMIO address to it.

The observer requests stop 8.001531 seconds after detecting the failure and
actually pauses at 9.974045 seconds after detection. The measured observation
wall time is 130.190512 seconds; total observer time is 136.002376 seconds.
One cont was requested and acknowledged. QMP quit was acknowledged, QEMU
exited zero and was actually reaped without forced cleanup. Both snapshot
error lists are empty and input metadata remains unchanged. Host exit zero
does not establish guest success; the recorded stop reason is kernel-failure.

## Provenance and scope

- [build.json](build.json): bounded build and archive receipts.
- [component.json](component.json): checks, states and child cleanup.
- [execution.json](execution.json): fixture execution and input identities.
- [native05-frontier.json](native05-frontier.json): the preceding DP fault.
- [native06.json](native06.json): the new observation and terminal state.
- [manifest.json](manifest.json): exact relative file coverage and hashes.

Raw source paths identify preserved workspace artifacts, not repository paths.
The four earlier JSON projections retain their reviewed bytes. The native06
result and serial log are fully SHA-verified before selecting fields and
serial lines. Nested binary, ELF, source and log identities retain their
recorded provenance.

Media content hashes come from the completed media02 construction receipt.
The native preflight compares fresh input metadata without rehashing the
4 GiB root filesystem or reading media payloads. Before/after equality is a
comparison at those observations, not continuous mutation monitoring.

No migration/snapshot body, executable, media image or complete CPU state is
included. No GENI register-array or W1C interrupt-history inference is needed
for this projection. Full publication CI is a separate gate and is not
claimed by these local receipts.
