#!/usr/bin/env python3
"""Audit every recovery ledger record for attribution-date integrity."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from visibility_recovery import (  # noqa: E402
    LEDGER_SHARD_RE,
    load_json_gz,
    load_ledger_events,
    load_visibility_state,
    ledger_dir,
)


GAP_PROVENANCES = {
    "historical_visibility_gap_restore",
    "forward_visibility_gap_restore",
}
MISTAG_PROVENANCES = {
    "historical_mixed_mistagged_v1",
}
KNOWN_PROVENANCES = GAP_PROVENANCES | MISTAG_PROVENANCES | {
    "forward_aa_stat_visibility",
    "forward_interval_aa",
    "interval_aa_across_inventory_gap",
    "test",
}


def _date_ok(d: str | None) -> bool:
    return bool(d) and len(d) >= 10 and d[4] == "-" and d[7] == "-"


def audit_ledger(base_dir: str) -> dict:
    events = load_ledger_events(base_dir)
    failures: list[dict] = []
    by_prov: Counter[str] = Counter()
    by_subtype: Counter[str] = Counter()
    shard_mismatches = 0
    pre_evidence = 0
    missing_fields = 0
    undistinguished = 0

    # Map month -> event ids from actual shard files (source of truth for shard placement)
    shard_months: dict[str, set[str]] = {}
    ld = ledger_dir(base_dir)
    if os.path.isdir(ld):
        for name in os.listdir(ld):
            m = LEDGER_SHARD_RE.match(name)
            if not m:
                continue
            month = m.group(1)
            payload = load_json_gz(os.path.join(ld, name)) or []
            shard_months[month] = {
                e.get("id") for e in payload if isinstance(e, dict) and e.get("id")
            }

    for ev in events:
        eid = ev.get("id")
        fod = ev.get("first_observed_date") or ""
        prov = ev.get("provenance") or ""
        subtype = ev.get("subtype")
        gap_start = ev.get("visibility_gap_start")
        last_rel = ev.get("last_reliable_date")
        interval_start = ev.get("interval_start")
        by_prov[prov] += 1
        if subtype:
            by_subtype[str(subtype)] += 1

        issues: list[str] = []
        if not _date_ok(fod):
            issues.append("missing_or_invalid_first_observed_date")
            missing_fields += 1
        else:
            expected_month = fod[:7]
            # Shard membership
            found_months = [m for m, ids in shard_months.items() if eid in ids]
            if not found_months:
                issues.append("event_id_not_in_any_shard")
            elif expected_month not in found_months:
                issues.append(
                    f"shard_month_mismatch:expected={expected_month}:found={found_months}"
                )
                shard_mismatches += 1

        # Provenance distinguishability
        is_mistag = prov in MISTAG_PROVENANCES or subtype == "mis_tagged_v1"
        is_gap = prov in GAP_PROVENANCES
        if is_mistag and is_gap:
            issues.append("provenance_conflict_gap_and_mistag")
            undistinguished += 1
        if is_mistag:
            if gap_start not in (None, ""):
                issues.append("mistag_has_visibility_gap_start")
            if subtype != "mis_tagged_v1":
                issues.append("mistag_missing_subtype")
                undistinguished += 1
        elif is_gap:
            if not gap_start:
                issues.append("gap_missing_visibility_gap_start")
                undistinguished += 1
        elif prov and prov not in KNOWN_PROVENANCES:
            issues.append(f"unknown_provenance:{prov}")

        # Never attribute before supporting observation
        support_dates = []
        if _date_ok(gap_start):
            support_dates.append(gap_start)
        if _date_ok(last_rel):
            support_dates.append(last_rel)
        if _date_ok(interval_start):
            support_dates.append(interval_start)
        if _date_ok(fod) and support_dates:
            # Attribution must be >= the latest lower-bound among gap_start / interval_start
            # For gaps: fod >= gap_start; for mistag: fod >= interval_start (observed day)
            lower = None
            if is_gap and _date_ok(gap_start):
                lower = gap_start
            elif is_mistag and _date_ok(interval_start):
                lower = interval_start
            elif _date_ok(gap_start):
                lower = gap_start
            if lower and fod < lower:
                issues.append(f"attributed_before_evidence:{fod}<{lower}")
                pre_evidence += 1

        if issues:
            failures.append(
                {
                    "id": eid,
                    "c": ev.get("c"),
                    "i": ev.get("i"),
                    "s": ev.get("s"),
                    "n": ev.get("n"),
                    "first_observed_date": fod,
                    "provenance": prov,
                    "subtype": subtype,
                    "issues": issues,
                }
            )

    # AA sidecar in visibility_state
    state = load_visibility_state(base_dir)
    aa_events = state.get("aa_interval_events") or []
    aa_leaderboard_eligible = [
        e for e in aa_events if isinstance(e, dict) and e.get("leaderboard_eligible")
    ]

    add_units = sum(int(e.get("n") or 0) for e in events if int(e.get("s") or 0) > 0)
    rem_units = sum(int(e.get("n") or 0) for e in events if int(e.get("s") or 0) < 0)

    return {
        "ledger_event_count": len(events),
        "add_units": add_units,
        "removal_units": rem_units,
        "by_provenance": dict(by_prov),
        "by_subtype": dict(by_subtype),
        "failure_count": len(failures),
        "shard_mismatches": shard_mismatches,
        "pre_evidence_count": pre_evidence,
        "missing_fields": missing_fields,
        "undistinguished": undistinguished,
        "aa_interval_events": len(aa_events),
        "aa_leaderboard_eligible_count": len(aa_leaderboard_eligible),
        "pass": len(failures) == 0 and len(aa_leaderboard_eligible) == 0,
        "failures_sample": failures[:50],
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-dir",
        default=str(REPO_ROOT / "delta_snapshots"),
    )
    parser.add_argument(
        "--out",
        default=str(
            REPO_ROOT
            / "artifacts"
            / "2026-11-29-visibility-recovery-impl"
            / "attribution_audit.json"
        ),
    )
    args = parser.parse_args()
    result = audit_ledger(args.base_dir)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write compact summary without full failures list duplicated
    summary = {k: v for k, v in result.items() if k != "failures"}
    summary["failures"] = result["failures"]
    out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in summary if k != "failures"}, indent=2, sort_keys=True))
    print(f"Wrote {out} ({summary['failure_count']} failures)")
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
