#!/usr/bin/env python3
"""Historical visibility-recovery backfill (dry-run by default).

Replays gear_events chronologically, seeds visibility_state for open gaps, and
writes a supplemental recovery ledger. Does not rewrite gear_events shards.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from visibility_recovery import (  # noqa: E402
    append_ledger_events,
    disable_recovery_ledger,
    enable_recovery_ledger,
    load_visibility_state,
    replay_visibility_history,
    save_visibility_state,
)


def _load_tracked_ids() -> set[str]:
    try:
        from generate_spell_page import load_tracked_item_ids

        tracked_ids, _, _, _ = load_tracked_item_ids()
        return {str(i) for i in tracked_ids}
    except Exception:
        return set()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-dir",
        default=str(REPO_ROOT / "delta_snapshots"),
        help="delta_snapshots directory",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Persist visibility_state and recovery_ledger (default is dry-run)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Do not write (default)",
    )
    parser.add_argument(
        "--era-baselines",
        default="2026-02-09",
        help="Comma-separated baseline era dates eligible for recovery",
    )
    parser.add_argument(
        "--artifact-dir",
        default="",
        help="Optional directory for JSON summaries",
    )
    parser.add_argument(
        "--disable-ledger",
        action="store_true",
        help="Mark recovery ledger disabled (rollback without deleting shards)",
    )
    parser.add_argument(
        "--enable-ledger",
        action="store_true",
        help="Clear the ledger disabled flag",
    )
    args = parser.parse_args()

    base_dir = args.base_dir
    if args.disable_ledger:
        disable_recovery_ledger(base_dir)
        print(f"Recovery ledger disabled in {base_dir}")
        return 0
    if args.enable_ledger:
        enable_recovery_ledger(base_dir)
        print(f"Recovery ledger enabled in {base_dir}")
        return 0

    write = bool(args.write)
    eras = {p.strip() for p in args.era_baselines.split(",") if p.strip()}
    tracked = _load_tracked_ids()

    print(f"Replaying visibility history from {base_dir} (eras={sorted(eras)})...")
    result = replay_visibility_history(
        base_dir,
        era_baseline_dates=eras,
        tracked_ids=tracked,
    )
    metrics = result.metrics
    print(json.dumps(metrics, indent=2, sort_keys=True))

    if write:
        save_visibility_state(result.visibility_state, base_dir)
        episode_ids = {
            e.get("visibility_episode_id")
            for e in result.ledger_events
            if e.get("visibility_episode_id")
        }
        counts = append_ledger_events(
            result.ledger_events,
            base_dir,
            replace_episode_ids=episode_ids,
        )
        print(f"Wrote visibility_state ({len(result.visibility_state.get('characters') or {})} chars)")
        print(f"Wrote recovery ledger months: {counts}")
    else:
        print("Dry-run only; pass --write to persist visibility_state and recovery_ledger.")

    if args.artifact_dir:
        art = Path(args.artifact_dir)
        art.mkdir(parents=True, exist_ok=True)
        (art / "backfill_metrics.json").write_text(
            json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (art / "quarantined_episodes.json").write_text(
            json.dumps(result.quarantined, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        # Compact episode summary without full inventories
        compact = []
        for ep in result.episodes:
            compact.append(
                {
                    k: ep.get(k)
                    for k in (
                        "character",
                        "classification",
                        "subtype",
                        "visibility_date",
                        "disappearance_date",
                        "last_reliable_date",
                        "baseline_date",
                        "visibility_episode_id",
                        "reason",
                        "identity_breakpoint",
                        "gap_days",
                    )
                    if k in ep or ep.get(k) is not None
                }
                | {
                    "net_added_units": sum((ep.get("net_added") or {}).values()),
                    "net_removed_units": sum((ep.get("net_removed") or {}).values()),
                    "credited_add_units": sum(
                        int(d.get("credited_count") or 0)
                        for d in (ep.get("credit_decisions") or {}).values()
                        if d.get("credit")
                    ),
                }
            )
        (art / "episodes_compact.json").write_text(
            json.dumps(compact, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        open_gaps = {
            name: {
                "character": g.char_name,
                "disappearance_date": g.disappearance_date,
                "last_reliable_date": g.previous_date,
                "baseline_date": g.baseline_date,
                "episode_id": g.episode_id,
                "identity_breakpoint": g.identity_breakpoint,
                "inventory_units": sum(g.last_reliable_inventory.values()),
            }
            for name, g in result.open_gaps.items()
        }
        (art / "open_gaps_seeded.json").write_text(
            json.dumps(open_gaps, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (art / "aa_interval_events.json").write_text(
            json.dumps(result.aa_interval_events, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if write:
            state = load_visibility_state(base_dir)
            (art / "visibility_state_summary.json").write_text(
                json.dumps(
                    {
                        "version": state.get("version"),
                        "character_count": len(state.get("characters") or {}),
                        "hidden": sum(
                            1
                            for c in (state.get("characters") or {}).values()
                            if c.get("observation_state") == "hidden"
                        ),
                        "visible": sum(
                            1
                            for c in (state.get("characters") or {}).values()
                            if c.get("observation_state") == "visible"
                        ),
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        print(f"Wrote artifacts under {art}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
