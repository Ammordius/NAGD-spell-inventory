#!/usr/bin/env python3
from __future__ import annotations

import json
import zipfile
from pathlib import Path

ART = Path(__file__).resolve().parent
REPO = ART.parents[1]


def main() -> None:
    members = [
        "implementation_summary.md",
        "historical_backfill_summary.md",
        "GO_NO_GO.md",
        "rollback_instructions.md",
        "production_integration_plan.md",
        "provenance.json",
        "acquisition_differences.json",
        "era1_baseline_findings.md",
        "regression_test_results.md",
        "performance_storage.md",
        "attribution_audit.json",
        "dryrun_write_discrepancy.json",
        "dryrun_write_discrepancy.md",
        "deterministic_replay_hashes.json",
        "multiprocess_lifecycle_results.json",
        "interrupted_ingestion_results.json",
        "ci_persistence_privacy_audit.md",
        "per_view_integration_results.json",
        "ordinary_stream_equivalence.json",
        "live_consecutive_day_gate.json",
        "recovered_adds_by_date.json",
        "sample_recovered_tracked.json",
        "phase0/audit_correction.md",
        "phase0/backfill_metrics.json",
        "backfill/backfill_metrics.json",
        "backfill/quarantined_episodes.json",
        "live/live_validation.json",
        "html_previews/delta_recovered_sample.html",
        "html_previews/char.html",
        "html_previews/item.html",
        "html_previews/delta-history.html",
        "remediation_diff_summary.md",
    ]
    zf = ART / "review_packet.zip"
    with zipfile.ZipFile(zf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in members:
            path = ART / rel
            if path.is_file():
                z.write(path, rel)
    print("wrote", zf, "bytes", zf.stat().st_size)


if __name__ == "__main__":
    main()
