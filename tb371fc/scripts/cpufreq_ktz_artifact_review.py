#!/usr/bin/env python3
"""Independent KTZ failed-run data review entry point.

Rebinds the shared reader's pinned trace identity to the KTZ failed run
48803437528 artifact 16533227417 (member
cpufreq-runtime/guest/pdc-mmio.log) and delegates to the reader's main().
The reader module keeps the merged-base pin so the shared regression tests
stay green on this branch; only this entry point rebinds it at runtime.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cpufreq_timeout_artifact_review as reader

reader.TRACE_PIN = {"bytes": 67108864,
                    "sha256": "d1f8084bcffb8cbf0fc044b25469609aec56bb11b65cfa24fec4d1049be6b84d",
                    "lf_count": 688564, "line_count": 688565, "ends_with_lf": False}

raise SystemExit(reader.main())