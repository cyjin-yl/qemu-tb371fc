# KTZ8866 verification receipts, 2026-11-30

The compiled QEMU source is `739b2ec474a4300897dee7ac8018a0702a23036b`.
The binary SHA256 is
`ddd50c108721ab7d3879cefc83a488cfc8f184f2dedcaaa470d217b511526b61`.
The final component test source was committed as `9eb4b987` and imported
unchanged as `ad8cd4e2`; these commits change the test, not the compiled device.
The test digest was recorded after the successful run, as stated in the manifest.

| Receipt | What it establishes |
|---|---|
| [build.json](build.json) | Complete QEMU build exited 0 with its source unchanged. |
| [qtest.json](qtest.json) | 20/20 checks against the frozen binary, including both translated DMA SIDs, FIFO, fault recovery and actual idle/active migration. |
| [native-linux.json](native-linux.json) | Native02 reached both KTZ probes, panel probe success, multi-user target and login with unchanged Linux inputs. |
| [native-argv.json](native-argv.json) | Exact QEMU arguments and the one added hardware profile, plus output-path changes. |
| [raw-artifacts.json](raw-artifacts.json) | Original result/log paths and digests, with earlier test-only corrections explained separately. |
| [manifest.json](manifest.json) | Compiled-source, test-source and receipt identities. |

## Native observation

Both chips started with HWEN low and no accepted bytes. Final GPIO54
registers were `0x201` / `0x3`: GPIO function, output enabled, output high.
Both chips ended ready with registers `04=00`, `05=10`, `08=7f` and latched
brightness code 128. Each controller and endpoint accepted 12 TX bytes;
each endpoint recorded 6 register writes. Native02 used FIFO, with zero
DMA byte counters. The component test separately exercised translated DMA.

The primary and secondary probes returned 0 at guest times 110.485967 s
and 110.999058 s. The panel probe returned 0 at 113.822077 s. The observer
ran for 240.396559 seconds, then stopped and reaped its owned QEMU cleanly.
All input hashes in this native02 receipt are historical identities from
earlier preflight, accompanied by matching before/after metadata; none is
presented as a fresh native02 content hash.

The DP bridge chain still deferred. Both DSI hosts had zero transactions
and packets; PHY readiness and transport binding remained false. Panel
probe success establishes attachment and backlight acquisition. It does
not establish that panel prepare, DSI initialization or display scanout ran.
Analog LED current and LCD bias are outside this model.

## Earlier test-only corrections

Run01 omitted W1C acknowledgement after intentionally faulting the shared
SMMU context; run02 expected the entire FSR to clear although FORMAT bit10
is read-only. The final test checks `0x402 -> 0x400`, including the captured
fault address, before using the next SID. No production C was changed for
these corrections. Original run01/run02 logs remain in their own directories.

The [device contract](../../docs/ktz8866-reference.md) describes the model
and the actual remaining DP component frontier. Full publication CI is a separate gate and is not claimed by these local receipts.
