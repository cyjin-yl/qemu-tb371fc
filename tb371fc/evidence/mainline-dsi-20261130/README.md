# Final default-branch integration qualification

The accepted production source is PR #105 head **3363bbdc71265f62b9fdafede03b2a346d573522**,
with the late DSI-only production merge c57e4294. The tested complete executable is
SHA-256 **b4ee428f2963fdd4c6f4ae0ef877c0d3a807a46d36ef6e0a2edff9b2eef63b86**.
The CI merge checkout 43d5b311 has the exact same tree as that PR head.
[CI source binding](ci-source-binding.json) records the original artifact proof.

[Qualified results](qualified.json) combine executions of that exact binary:

| Fixture | Accepted execution | Result |
|---|---|---|
| Legacy/global versus strict-machine reset | Local source-pinned snapshot | 2 profiles, 2 rounds each, 2 normal QMP/reaped exits |
| Canonical DSI host | Same local snapshot | ASan/UBSan core 26; real QEMU 27; genuine B10 comparison |
| Legacy reset and canceled PLL deadlines | Same local snapshot | 3 checks |
| DSI PLL | Exact-head complete CI | 36 checks, 3 completed migrations, 2 profile rejections, 4 corrupted-stream rejections, 8 actual stream files |
| SPSS GLINK | Same CI binary | 9 checks; 3 unchanged serialized streams; 5 QMP-acknowledged/reaped exits |
| KTZ8866 | Same CI binary | 20 checks; 5 QMP-acknowledged/reaped exits |

The local PLL attempt remains **failed**. Thirty checks and three normal migrations
completed before a negative receiver could not create a thread. Its actual stderr
was "qemu: qemu_thread_create: Resource temporarily unavailable". The subsequent
read-only inspection found 635 zombies under PID 1 in the shared development
container, whose configured PID limit was 768. The original controller/result and
resource observations are retained. No local failure is changed to a pass.

The same PLL fixture had already passed in the full CI job. The 189,729,599-byte
public artifact's ZIP digest, exact source and binary identities, all three remaining
reports and their detailed predicates were independently checked; see
[the CI remainder qualification](ci-remainder-qualified.json). The unnecessary
local repeat was canceled before any QEMU dispatch. The original development
container, its limits and unrelated processes were not modified.

The original reset/PLL fixtures use their existing terminate/wait cleanup behavior;
this bundle does not add QMP-only cleanup claims to them. The raw PLL report's
source_commit field describes historical hardware-source provenance, not the build
identity. The explicit source/binary binding above supplies the latter.

## Native Linux gate

The same final binary was tested with matched R7 media, an 8-CPU/8-GiB guest and
a separate 2-CPU/2560-MiB container:

- [DIO off](../dio4480-20261130/integration-dsi-native-off.json): **PASS**.
  Multi-user at 147.9125 seconds, login at 150.9230 seconds, and the complete
  240.805-second window. QMP quit and process reap completed normally, input
  metadata was unchanged, and no fatal/OOM/cap event occurred.
- [Experimental DIO on](../dio4480-20261130/integration-dsi-native-on.json): **FAIL**.
  No multi-user/login within 240.410 seconds. The serial log stopped at guest
  17.763 seconds; all sampled APs were in ordinary WFI while the virtual counter
  advanced. Valid 32-bit GIC observations and current DSI fields are included.

Normal cleanup is separate from boot acceptance. The enabled run never reached
the earlier 119-second external abort, so it does not prove that the new reset
policy fixed that abort. Its original fault PC/FAR/call trace is unavailable.
The earlier invalid 8-byte priority reads and unavailable old DSI properties are
explicitly excluded in the retained [older observations](../dio4480-20261130/integration-native-observations.json).

DIO remains opt-in and off by default. These receipts establish main-stack native
userspace acceptance with DIO off. They do not establish a panel frame, physical
display transport, complete Android UI, analog switching, or the separate #104
implementation's compatibility.

## Integrity

Raw JSON is retained byte-for-byte; larger reports use deterministic gzip with
the original JSON digest in [manifest.json](manifest.json). The source snapshot
records all 33 selected Git blobs, their SHA-256 values and the import closure.
The initial three accepted local fixtures and the independent CI remainder keep
their original receipt identities. No new source change is introduced by this
evidence-only commit.
