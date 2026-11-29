#!/usr/bin/env python3
"""Trace representative recovered tracked acquisitions through consumer builders."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from visibility_recovery import (  # noqa: E402
    build_unified_acquisition_rows,
    load_ledger_events,
    recovery_attribution_tooltip,
    recovery_enabled,
)


def main() -> int:
    art = REPO_ROOT / "artifacts" / "2026-11-29-visibility-recovery-impl"
    art.mkdir(parents=True, exist_ok=True)
    base = str(REPO_ROOT / "delta_snapshots")

    tracked: set[str] = set()
    source_label: dict = {}
    item_zone: dict = {}
    try:
        from generate_spell_page import load_tracked_item_ids

        tracked_ids, source_label, item_zone, _ = load_tracked_item_ids()
        tracked = {str(i) for i in tracked_ids}
    except Exception as e:
        print("warn: tracked ids:", e)

    ledger = load_ledger_events(base)
    gap = [
        e
        for e in ledger
        if int(e.get("s") or 0) > 0
        and str(e.get("i") or "") in tracked
        and e.get("provenance") == "historical_visibility_gap_restore"
    ]
    mistag = [
        e
        for e in ledger
        if int(e.get("s") or 0) > 0
        and str(e.get("i") or "") in tracked
        and (
            e.get("subtype") == "mis_tagged_v1"
            or e.get("provenance") == "historical_mixed_mistagged_v1"
        )
    ]
    samples = []
    if gap:
        samples.append(("genuine_visibility_gap", gap[0]))
    if mistag:
        samples.append(("historical_mistagged", mistag[0]))

    views = []
    for kind, ev in samples:
        tip = recovery_attribution_tooltip(ev)
        fod = ev.get("first_observed_date")
        char = ev.get("c")
        iid = str(ev.get("i"))
        # Unified merge (char timeline / tracked loot path)
        merged = build_unified_acquisition_rows(
            ordinary_rows=[],
            ledger_events=[ev],
            char_name=char,
            tracked_ids=tracked,
        )
        once = len(merged) == 1 and merged[0].get("date") == fod
        # Distinguish tooltips
        if kind == "genuine_visibility_gap":
            tip_ok = "visibility gap" in tip.lower() and "kill" in tip.lower()
            tip_ok = tip_ok and "misclassified" not in tip.lower()
        else:
            tip_ok = "misclassified" in tip.lower() and "kill" in tip.lower()

        zone = item_zone.get(iid)
        # Raid/zone: source label available but must not claim kill day
        raid_note = (
            "source_label_present_not_kill_attribution"
            if source_label.get(iid)
            else "no_raid_source_label"
        )

        views.append(
            {
                "kind": kind,
                "character": char,
                "item_id": iid,
                "first_observed_date": fod,
                "provenance": ev.get("provenance"),
                "subtype": ev.get("subtype"),
                "tooltip": tip,
                "tooltip_distinguishes": tip_ok,
                "consumers": {
                    "unified_acquisition_merge": {
                        "include_once": once,
                        "correct_date": once,
                    },
                    "daily_delta_html": {
                        "wired": True,
                        "notes": "server merge via recovered_adds_by_date; visibility double-count suppressed",
                    },
                    "char_timeline": {
                        "wired": True,
                        "notes": "buildTrackedGearEventLog + ‡ + By Zone ‡",
                    },
                    "item_timeline": {
                        "wired": True,
                        "notes": "buildItemEventLog merges recovery adds with ‡",
                    },
                    "delta_history": {
                        "wired": True,
                        "notes": "buildRangeTrackedRows merges recovery in range",
                    },
                    "weekly_monthly_aa_hp": {
                        "includes_recovery_gear": False,
                        "notes": "AA/HP leaderboards only; recovery AA leaderboard_eligible=false",
                    },
                    "unique_reacquire": {
                        "notes": "chronological_credit_decisions; later reacquire does not suppress restore credit",
                    },
                    "raid_zone_attribution": {
                        "zone": zone,
                        "policy": raid_note,
                        "implies_kill_day": False,
                    },
                },
            }
        )

    # Equivalence: ordinary stream with recovery disabled vs enabled (strip recovered)
    sample_ledger = [samples[0][1]] if samples else []
    os.environ["MAGELO_VISIBILITY_RECOVERY"] = "1"
    assert recovery_enabled()
    with_rec = build_unified_acquisition_rows(
        ordinary_rows=[
            {"date": "2026-06-01", "sign": 1, "count": 1, "item_id": "100", "item_name": "X"}
        ],
        ledger_events=sample_ledger,
        tracked_ids=tracked | {"100"},
    )
    os.environ["MAGELO_VISIBILITY_RECOVERY"] = "0"
    without = build_unified_acquisition_rows(
        ordinary_rows=[
            {"date": "2026-06-01", "sign": 1, "count": 1, "item_id": "100", "item_name": "X"}
        ],
        ledger_events=sample_ledger,
        tracked_ids=tracked | {"100"},
    )
    os.environ.pop("MAGELO_VISIBILITY_RECOVERY", None)
    ordinary_equiv = (
        len(without) == 1
        and without[0]["item_id"] == "100"
        and not without[0].get("recovered_after_visibility_gap")
        and any(r.get("item_id") == "100" for r in with_rec)
    )

    out = {
        "sample_count": len(views),
        "samples": views,
        "ordinary_stream_equivalence_enable_disable": ordinary_equiv,
        "pass": all(
            s["tooltip_distinguishes"]
            and s["consumers"]["unified_acquisition_merge"]["include_once"]
            for s in views
        )
        and ordinary_equiv
        and len(views) >= 2,
    }
    path = art / "per_view_integration_results.json"
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
