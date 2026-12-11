#!/usr/bin/env python3
"""Independent entry point pinning the shared reader to the fifth-run UFS trace."""
import cpufreq_timeout_artifact_review as reader

reader.TRACE_PIN = {"bytes": 19048612,
                    "sha256": "9d15daaa2222b88b4e3a1af4a6f8c442c056fa67ca428295393a2e4ab844b81f",
                    "lf_count": 189870, "line_count": 189870, "ends_with_lf": True}

if __name__ == "__main__":
    raise SystemExit(reader.main())
