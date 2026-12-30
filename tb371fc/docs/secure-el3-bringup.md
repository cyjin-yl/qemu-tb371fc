# Explicit EL3 firmware bring-up

## Contract

The optional `secure-el3=on` machine path enables the architectural secure
execution state on the existing A55/A77 CPU models. CPU0 starts at the validated
ELF entry in EL3; the seven secondary CPUs remain powered off by default. SMC
instructions take the architectural exception path into guest firmware. The QEMU
PSCI conduit is disabled and the board does not connect its EUD/UFS SMCCC
providers. The GIC exposes its architectural security extensions.

This is an explicit firmware bring-up facility. It does not supply Qualcomm
PBL state, authenticate a vendor image, emulate an XPU permission map, implement
a QSEE service, or claim an OEM boot. The existing direct-kernel path stays the
default.

Required inputs are:

* `-bios FILE`: one little-endian AArch64 ELF64 ET_EXEC image.
* `secure-firmware-sha256=HEX`: exact lowercase SHA-256 of the file read.
* `secure-ram-regions=BASE/SIZE[:BASE/SIZE...]`: explicit, page-aligned
  secure-only RAM extents. They are a caller-declared diagnostic memory map.
* `secure-reset-x0=VALUE,secure-reset-x1=VALUE`: explicit initial register
  values. The emulator does not infer what those values mean.

Optional:

* `secure-release-all=on`: all eight CPUs start at the ELF entry instead of
  CPU0 alone. The board has no model of the controller with which secure
  firmware powers up a CPU, so without this option guest firmware cannot
  answer PSCI `CPU_ON`. The firmware tells the CPUs apart by MPIDR_EL1
  (affinity level 1) and parks the secondaries itself. Only CPU0 gets x0/x1.

The region list is limited to 16 regions, 64 MiB in total, below 4 GiB. Regions
must not overlap one another or **any** ordinary board RAM, ROM or MMIO mapping.
This check runs after the board has installed all of its devices. Existing
nonsecure RAM and peripherals are accessible from the secure address space;
the newly declared secure RAM is absent from the nonsecure address space.

The firmware file must be a bounded regular file (64 bytes through 64 MiB).
The backend reads it once into a private host buffer, checks its file identity
and SHA-256, and loads that same buffer. It independently validates all program
headers, fixed virtual/physical addresses, alignment, file extents, overlapping
loads, and containment of each full load-plus-BSS extent inside one actual
secure RAM region. The entry must cover a complete aligned, file-backed
executable instruction. PT_NULL metadata is bounds checked and ignored; it is
not interpreted as proof of authentication. Dynamic executables and unsupported
program-header types/flags are rejected.

Validation finishes before installing secure RAM or registering any guest
image bytes. File data and zero BSS are restored through QEMU's ROM reset
mechanism in the secure address space. Reset restores the explicit x0/x1 and
entry. This initial interface excludes direct Linux boot arguments and the
QEMU PSCI cpuidle reference. Migration is blocked until its state and firmware
handoff contract are qualified.

## Relationship to the offline planner

The independent `feat/tb371fc-secure-firmware-11e` work at
`a14c95d17787ecab0e1771dd1fdf2f0461051da1` introduced an offline ELF load planner.
That planner and its source remain untouched. Its caller-declared
`secure-ram` regions are declarations, not installed hardware. The backend here
independently enforces actual secure-only RAM and ELF invariants at startup.
It does not treat a planner JSON result as an authorization token or execute
JSON-provided writes. A production board profile and original handoff capture
remain separate requirements.

## Compiled architectural checks

Run from a build environment with GNU AArch64 binutils:

```sh
python3 tb371fc/tests/test_secure_el3.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --out /absolute/path/to/a-new-test-directory
```

The source-owned synthetic ELF fixture initializes EL3 vectors, enters
nonsecure EL1, and issues two SMCs with PSCI and QSEE call numbers. Its own EL3
handler records the call and returns a test constant. That handler is guest
test code, not an emulator SCM implementation. The fixture also attempts to
read secure RAM from nonsecure EL1 and records the real synchronous data abort.
A second reset verifies that BSS and entry registers are restored.

Checks use a 128 MiB machine, single-thread TCG, bounded QMP waits and no original
firmware or storage images. They also verify default CPU/GIC/PSCI properties,
secondary power state, and rejected file pins, malformed ELF inputs, dynamic
images, entry errors, memory collisions, overlapping/straddling segments,
address overflow, missing initial registers, Linux argument mixing and
unqualified migration. Results identify the exact QEMU binary and fixture.

## Original firmware findings and remaining inputs

Read-only examination of the known original partition ranges established:

| Image | Exact identity | Entry and occupied memory |
| --- | --- | --- |
| TZ_A, 4 MiB partition | SHA-256 `b2b3d3ffe078f9d5d03fa7b56effd2d585de4adac286338a3d050c1df3dbb2ba` | ELF64 ET_EXEC, entry `0x14680000`; load extents lie in `0x14680000..0x14693998` and `0x1c018000..0x1c3d5040` with holes |
| XBL_A, 3.5 MiB partition | SHA-256 `eaf27cf49114d144282e86880c017fbadb3442df97bd30449e386f77e804da55` | Outer ELF entry `0x148157a8`; an embedded secure ELF is carried in its segment at file offset `3046704` |
| Embedded XBL_SEC, 90112 bytes | SHA-256 `6f2c83665c1ee38e472b32e574c9647099b6b46cd5550f58e38771d56b69ae22` | ELF64 ET_EXEC, entry `0x1469b000`; executable `0x1469b000..0x146aa000`, writable `0x146aa000..0x146ae000` |

These are local file identities and static firmware observations. They do not
certify factory provenance or signature validity. No firmware payload is
included in the repository.

At TZ entry, incoming x0/x1 are preserved in TPIDR_EL0/TPIDR_EL1. The entry
selects SCR_EL3, later initializes its own stack and VBAR_EL3, and saves the
arguments at `0x1468d008`. Before those arguments are interpreted, its helper
at `0x146849a8` performs a read at `0x0c2f0000` (instruction
`0x146849ac`), with additional conditional reads at `0x0c2f0020` and
`0x0c2f0024`. Those addresses are not mapped by the current board. Their
specific silicon register names and required reset values have not been
established. Returning zero to pass this branch would invent hardware state.

The embedded XBL_SEC entry retains incoming x0 at `0x146abe18`, clears
`0x14698000..0x1469b000` for early use, sets its own stack and vectors,
and ultimately prepares a nonsecure EL1 return. In function
`0x146a08bc`, it requires nonzero x0 and a nonzero pointer at
`[x0 + 0x98]`. Subsequent code consumes structures pointed to by offsets
`0xc8`, `0xd0`, `0xe0` and `0xf0` within that nested object, as well
as other fields of the outer object. The ELF headers do not contain these
runtime pointer targets. Zero-filled PBL handoff data is therefore not a
supported replacement.

An original complete handoff capture or an exact matching, documented ABI is
still needed, including the pointed-to structures and their provenance.
The current facility accepts register values but does not fabricate those
structures. Required early MMIO behavior, reset state, vendor authentication
policy, later TA loading and secure storage must also be supplied by their
actual implementations. Enabling EL3 alone cannot make QSEE/keymaster work.

Primary platform context:
[Qualcomm TEE v5.8 on Snapdragon 865 Security Target Lite, 80-NR875-21 Rev. AA](https://www.commoncriteriaportal.org/files/epfiles/NSCIB-CC-0244671-STLite.pdf)
identifies the SM8250 PBL, XBL_SEC and TEE components and describes their
hardware/firmware dependencies. Its evaluated binary versions are not asserted
to match these local images. The precise entries and handoff reads above come
from the pinned local firmware, not a guessed ABI from another Snapdragon.
