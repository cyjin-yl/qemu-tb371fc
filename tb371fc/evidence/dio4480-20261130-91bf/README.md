# DIO4480 verification receipts, 2026-11-30

The compiled QEMU source is `73ead413a6e92d468abdb98464529aaee4ea1bdf`,
with source tree `1692e0bfa92830eaf7e3f209e74e89514efd9178`.
The 70,581,032-byte binary has SHA256
`adda7c30b38b3858dd798c717488ebf277d7a26fa4137dfdbc0d12751c64cf88`.
Both local component runs used its independent read-only archive.
The corrected test and documentation commit is
`db346f41f1508a4f46e9d82db88eb7fab6fe9027`. It does not change production code;
no binary rebuild or production repair is attributed to this test correction.

| Receipt | What it establishes |
|---|---|
| [build.json](build.json) | The complete QEMU build exited 0, reaped its child, and retained the same source. |
| [archive.json](archive.json) | A separate inode with mode 0555 preserves the compiled binary and its build receipt identity. |
| [qtest-dio.json](qtest-dio.json) | 25/25 checks, exact Linux probe traffic, real translated DMA faults, six completed migration states, and nine reaped children. |
| [qtest-ktz.json](qtest-ktz.json) | 20/20 existing KTZ checks on the same new binary, covering the shared GENI transport regression risk. |
| [qtest-dio-execution.json](qtest-dio-execution.json) / [qtest-ktz-execution.json](qtest-ktz-execution.json) | Pre-run and post-run fixture/binary identities, bounded process execution, exit status and actual wrapper child reaping. |
| [native-linux.json](native-linux.json) | Native04 crossed the FSA/Type-C/AUX/DP probe boundary, then stopped on a guest kernel abort before the observation deadline. |
| [native-argv.json](native-argv.json) | Exact native04 command and changes from native03, with identical Linux inputs and guest command line. |
| [raw-artifacts.json](raw-artifacts.json) | Original local paths, byte counts and SHA256 values, plus the separately labeled first CI failure. |
| [manifest.json](manifest.json) | Compiled source, test source, binary and compact receipt identities. |

## Component observations

The DIO fixture replayed the actual Linux FSA-compatible driver's 13 messages:
23 transmitted payload bytes, one received identity byte (`f1`), and 11
committed register writes. The five timing bytes at `08..0c` changed from
`01` to `00`; `10` changed from `00` to `09`. The complete `08..10` bank
ended as `000000000000000009`. This evidence checks consumed bytes and
register effects; a successful driver probe alone would not prove these
writes because the driver does not propagate their errors.

The tests also exercised SID `0x63` non-identity DMA translation and failure
before TX delivery, failure after one real RX wire byte but before guest
memory delivery, and a partial TX translation failure. Six actual migrations
covered idle, held pointer, active TX, active RX, a power-interrupted held
transaction and an aborted hidden RX tail. The incompatible default-profile
target exited 1 as expected; all nine owned DIO processes were reaped, with
no forced termination. All five KTZ children exited normally and were reaped.

These are compiled-device tests with no guest CPU execution. They do not
establish physical DIO identity, analog switching, a DP partner, PHY readiness,
DSI traffic or scanout.

## Native04: dependency progress and a new kernel failure

Native04 ended on a guest kernel failure after **128.662230 seconds of observed
wall time**, before its requested 240-second limit. The first error was:

```text
[  119.283517] Internal error: synchronous external abort: 0000000096000010 [#1] PREEMPT SMP
```

The observer stopped its owned QEMU, obtained quit acknowledgement, and
actually waited for exit 0 without forced cleanup. That host-side exit is not
a successful guest boot. Neither a multi-user target nor a login prompt was
observed in this attempt, and no `Initialized msm` line appeared.

The early supplier helper completed with `kmod_exit=0` and `enforcing=1`.
The FSA-compatible client on `19-0042` returned 0 at guest time 11.206949 s.
The final DIO state independently confirms 23 accepted TX bytes, one RX byte,
11 register writes, and `08..10=000000000000000009`, with zero address NACKs,
rejected writes or RX aborts. These are the measured native04 totals, not values
copied from the component test. SE19 reported the same payload totals and zero
DMA bytes, establishing that this native exchange used FIFO.

The Type-C controller returned 0 at 51.498935 s, AUX bridge 1 at 51.627230 s,
AUX bridge 0 at 51.923645 s, and the DP controller at 52.024010 s. These probes
had remained deferred in native03. Their completion establishes software
binding under the selected reference profile; it does not establish a connected
DP partner, a link training result, analog routing or display output.

Both KTZ chips registered, each with six accepted TX bytes and three register
writes. GPIO54 ended at `0x201` / `0x3`, and both chips ended digitally enabled
with `04=00`, `05=10`, `08=7f` and latched brightness code 128. The panel log
contains a deferred probe, but no completed panel probe before the stop. The
DPU bound DSI0 at 119.117903 s and DSI1 at 119.183163 s, immediately before the
reported abort. The abort address and instruction are not inferred from this
ordering. Both DSI hosts still had zero transactions and packets, with PHY
readiness and transport binding false. No display frame was verified.

The four Linux input digests match native03 and come from the completed
media02 construction receipt `c72aa29c...`. Native04 preflight checked fresh
file metadata and did not rehash or read the input payloads. Before/after input
metadata matched. The archived QEMU binary was separately content-hashed by
seal. No host MMIO writes, host IRQ injection or QOM property writes were used
by this observation. CPU register dumps remain only in the original private
result; they are excluded from the compact receipt.

## First CI failure and test-only correction

The first CI run `46350336700`, job `141622162237`, passed three checks and
failed when reading two bytes from `05`: one legal byte was accepted before
the next register hit the unsupported range. The fixture expected one readable
FIFO word. GENI correctly exposed zero words because an aborted short tail
has no successful `RX_LAST` marker. The byte remained pending in the FIFO.

Commit `db346f41` changed the test to distinguish accepted bytes from exposed
FIFO words. It also saves and restores the error state, confirms that W1C alone
does not clear the tail, observes the next READ fail as ILLEGAL, then uses the
real CANCEL operation before a fresh successful read. CANCEL preserves the
historical byte counters and recorded RX progress. Production C and its
completion rules were unchanged; no `RX_LAST` or DONE was fabricated.

The original CI artifact is [retained by the run](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/46350336700/artifacts/15346396152).
Its ZIP byte count and SHA256 in `raw-artifacts.json` are CI upload-log reports,
not a claim of a downloaded or locally verified ZIP. The retained [failure excerpt](first-ci-failure.log) and its
[provenance metadata](first-ci-failure.json) preserve the exact failing section;
they are not the complete CI log or artifact ZIP.

The [device contract](../../docs/dio4480-reference.md) describes the finite
register and transport scope. Full publication CI is a separate gate and is
not claimed by these local receipts.
