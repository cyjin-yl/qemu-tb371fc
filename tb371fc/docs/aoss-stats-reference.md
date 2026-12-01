# SM8250 PM statistics reference

`qcom-aoss-stats` implements the guest-visible PDC profiling registers, three
RPM sleep-statistics records, and an empty DDR statistics set. The TB371FC
machine enables the data contract with `aoss-stats-reference=on`. It is off by
default. The device remains present when off so migration can reject a
destination configured with a different reference profile.

The purpose is to complete the source-defined statistics interfaces adjacent
to the EUD initcall group. These interfaces were identified by inspecting the
production initcall sequence and consumers; this change does **not** establish
that any of them was the next native boot failure. The tests execute QTest
transactions and migration, not the production kernel or AOP firmware.

## Fixed consumer sources

All vendor source references below use
`tem423/android_kernel_lenovo_tb371fc` at
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

- [kona-pm.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona-pm.dtsi)
  defines the three platform nodes, their address resources, and three RPM
  records. The delivered production DT has the same resources.
- [rpmh_master_stat.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/rpmh_master_stat.c),
  `msm_rpmh_master_stats_update()`, defines the PDC profiling-unit order,
  `UNIT_DIST = 0x14`, `REG_VALID = 0`, `REG_DATA_LO = 4`, and
  `REG_DATA_HI = 8`. It checks validity before consuming timestamps.
- [system_pm.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/system_pm.c),
  `system_sleep_exit()`, calls the master-statistics update after successful
  system sleep. A local USB or GPU power-domain transition is therefore not
  sufficient evidence of this system-sleep event.
- [rpm_stats.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/rpm_stats.c),
  `msm_rpmstats_copy_stats()` and `msm_rpmstats_append_data_to_buf()`, define and
  consume the RPM records. The copy operation reads `accumulated` directly;
  it does not add the currently active interval.
- [ddr_stats.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/ddr_stats.c),
  `ddr_stats_show()`, expects key `0xa1157a75`, a count no greater than 20,
  then 16-byte entries containing name, count, and duration.

The RPM source has a conditional SMD tail. The delivered production Image
uses **32-byte records**, without that tail: `rpmstats_show` at
`0xffffff80086b0fc0` scales its index by 32 (`sbfiz ... #5, #32` at
`0xffffff80086b106c`) and reads fields at 0, 4, 8, 16, and 24. This was checked
against the fixed production Image SHA-256
`ef9e7b5cdb9ef3c66977a04d6b6e21cf83e83f2f45476390c861827d1bb1cf0f`
and its kallsyms, SHA-256
`e32ef8e07019bd35105f7e2ddd6b7f47b9c23d828575afa6858b0ade37c49ab0`.
That check establishes the consumer layout; it does not identify the contents
of a physical statistics record.

## Address map and read contract

| MMIO index | Window | Size | Contents |
| --- | --- | --- | --- |
| 0 | `0x0b221200` | `0x60` | Four PDC profiling units |
| 1 | `0x0c3f0048` | `0x60` | Three 32-byte RPM records |
| 2 | `0x0c3f00b8` | `0x148` | DDR header; no reference entries |

The existing offset-register models are unchanged. They expose the reference
offsets `0xf0048` at `0x0c3f0004` and `0xf00b8` at `0x0c3f001c`, added to
the consumer base `0x0c300000`. The body windows follow those existing
reference offsets. Neither the offsets nor these new record values claim to
be a measurement of a running tablet.

The existing offset profiles remain separate opt-ins. A complete guest
configuration retains both existing options in addition to the new machine
property:

```sh
-machine tb371fc,aoss-stats-reference=on \
-global qcom-sm8250-rpm-stats-offset.enabled-reference=on \
-global qcom-sm8250-ddr-stats-offset.enabled-reference=on
```

The executable test supplies both offset options and reads the actual offset
words before following them to the new bodies. It keeps the offset profiles
the same on both sides of AOSS profile-mismatch migration tests.

The board maps only the PDC profiling window with overlap priority 1 over the
existing broad PDC interrupt-controller region. Its `0x60` extent does not
replace the PDC enable, interrupt configuration, or version registers.

All three windows are read-only. Guest writes return a memory transaction
error. With the profile disabled, reads also return an error. Unsupported
PDC register accesses and absent DDR entries fail with a guest-error
diagnostic; they do not manufacture a status bit or record.

### PDC profiling

Each unit starts at `unit * 0x14`. Only aligned 32-bit reads of VALID at +0,
timestamp low at +4, and timestamp high at +8 are implemented. Remaining
positions, including the trailing padding in the `0x60` resource, reject
accesses.

| Unit / GPIO index | Vendor consumer designation |
| --- | --- |
| 0 | Power down start |
| 1 | Power up end |
| 2 | Power down end |
| 3 | Power up start |

The named GPIO group `pdc-event[4]` accepts actual producer events. A rising
edge latches the current reference counter and sets VALID to 1. A repeated
high level has no effect. A falling edge only rearms the next rising edge; it
does not erase the previous sample. Reset clears validity, timestamps, and
remembered input levels.

No native producer is currently attached. In that configuration all four
VALID fields remain zero, including after arbitrary elapsed virtual time.
An individual peripheral GDSC is not treated as a substitute for CX-off.

### RPM records

| Offset in record | Width | Field |
| --- | --- | --- |
| `0x00` | 32 bits | Type tag, little endian |
| `0x04` | 32 bits | Entry count |
| `0x08` | 64 bits | Last entered counter |
| `0x10` | 64 bits | Last exited counter |
| `0x18` | 64 bits | Accumulated completed duration |

The complete 96-byte payload supports bounded byte, halfword, word, and
doubleword reads, including unaligned reads. It is serialized explicitly
in little-endian order; host struct padding is not exposed.

The named GPIO group `rpm-state[3]` represents the state of three independent
reference records. An inactive-to-active transition increments the entry
count and records `last_entered_at`. An active-to-inactive transition records
`last_exited_at` and adds exactly `exit - entry` to `accumulated`. Repeated
levels do not change any field. Entry counts saturate at `UINT32_MAX`.

While a record is active, its accumulated field still contains only completed
intervals. Reads have no side effects. This keeps accumulation independent
of polling frequency and avoids adding an active interval twice. The PDC
inputs do not automatically drive the RPM inputs: the available consumer
sources do not establish a mapping from profiling-unit events to firmware
record identities.

By default all three type tags are zero and `rpm-type-known-mask` is zero.
These are anonymous reference slots, not identified physical modes. Optional
device string properties `rpm0-type`, `rpm1-type`, and `rpm2-type` accept
exactly four printable ASCII bytes, for example `REF0`. Such a label is an
explicit reference configuration. The label does not establish that a tablet
used that mode. The known mask records which labels were supplied.

### DDR records

The header contains the consumer key `0xa1157a75` and an entry count of zero.
Only the first eight bytes are readable. Accesses to entry payload space
reject rather than present anonymous entries with invented frequencies.

There is no trusted entry-name/frequency set in the available evidence, and
no DDR state producer is attached. An empty reference set is therefore the
entire supported DDR contract. It is not a record of zero physical DDR
activity and is not a claim that a real system has no DDR operating points.

## Counter and observability

The reference counter is
`floor(QEMU_CLOCK_VIRTUAL_ns * counter-frequency / 1000000000)`.
Its default is 19,200,000 Hz, consistent with the vendor statistics consumer's
conversion constant. The explicit `counter-frequency` property accepts
1 through 1,000,000,000 Hz. A different value changes the reference fixture;
the vendor RPM conversion is still fixed at 19.2 MHz.

The frequency bound and nonnegative signed virtual-clock domain keep all
counter values within `INT64_MAX`. Event timestamps are monotonic across
accepted events. A backward external event time is rejected without changing
that event's state.

Read-only QOM properties on `/machine/aoss-stats` are:

- `reference-identity`: ABI marker `0x41535431`.
- `enabled-profile`: zero or one.
- `rpm-type-known-mask`, `rpm-record-count`, and `ddr-entry-count`.
- `counter-ticks`: the current reference time.
- `last-event-ticks`: the timestamp of the last accepted timed event.

No QOM setter can inject a completed sleep history or DDR result.

## Migration and reset

The version-1 payload has 219 bytes, independent of host structure padding:
72 configuration bytes and 147 event-state bytes. Configuration binds the
ABI, enabled profile, counter frequency, record counts, explicit tag mask and
values, and all three physical bases and window sizes. Source and destination
must match every field. Enabled-to-disabled and disabled-to-enabled migration
are both rejected.

The event-state validator rejects nonboolean levels/validity, impossible
timestamp ordering, accumulated duration beyond completed time, state in an
unused record, data in the disabled profile, and timestamps beyond the
representable virtual-clock range. Active intervals and remembered GPIO
levels are migrated, so a repeated high level after restore cannot add an
entry or relatch a timestamp. An active interval completes once on a later
real falling edge.

System reset clears event history and input levels while preserving the
configured profile, tags, frequency, and layout. The model does not clear
statistics on ordinary reads.

## Actual executable test

Run against a QEMU binary built from the complete integrated source:

```sh
python3 tb371fc/tests/test_aoss_stats.py \
  --qemu /absolute/path/to/qemu-system-aarch64 \
  --out /absolute/path/to/new-aoss-test-directory
```

The suite requires 29 checks with no skips. It uses real QTest accesses and
GPIO events, checks every bounded RPM byte/width combination, verifies
negative MMIO cases from actual error logs, and performs actual QEMU file
migration. It tests a pending interval across restore, both profile
directions, tag/frequency identity, altered configuration fields, invalid
event states, counter saturation, and reset. Migration mutations target the
verified 219-byte complete section frame and footer, not a matching string
in the descriptive JSON trailer.

The result records the actual QEMU and fixture SHA-256 values, confirms they
remain unchanged during the run, and retains QMP/QTest transcripts, logs,
and migration-stream hashes. QTest's external stimulus clock is aligned
after incoming migration when necessary; that alignment is recorded
explicitly and does not modify the migrated device history. These tests
establish the reference protocol, not successful native boot or physical
power measurements.
