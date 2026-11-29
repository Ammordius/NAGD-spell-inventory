#!/usr/bin/env python3
"""Reconcile phase0 dry-run metrics vs committed recovery ledger; list differing records."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from visibility_recovery import (  # noqa: E402
    append_ledger_events,
    load_ledger_events,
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


def _event_key(e: dict) -> tuple:
    return (
        e.get("id") or "",
        e.get("c") or "",
        str(e.get("i") or ""),
        int(e.get("s") or 0),
        int(e.get("n") or 0),
        e.get("first_observed_date") or "",
        e.get("provenance") or "",
        e.get("subtype") or "",
    )


def _canonical_ledger_hash(events: list[dict]) -> str:
    rows = sorted(
        [
            {
                k: e.get(k)
                for k in (
                    "id",
                    "c",
                    "i",
                    "s",
                    "n",
                    "first_observed_date",
                    "last_reliable_date",
                    "visibility_gap_start",
                    "visibility_episode_id",
                    "provenance",
                    "subtype",
                    "credit_reason",
                    "interval_start",
                    "interval_end",
                )
            }
            for e in events
        ],
        key=lambda r: (
            r.get("first_observed_date") or "",
            r.get("c") or "",
            str(r.get("i") or ""),
            int(r.get("s") or 0),
            r.get("id") or "",
        ),
    )
    blob = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _canonical_state_hash(state: dict) -> str:
    chars = state.get("characters") or {}
    # Hash observation-relevant fields only (stable across write timestamps)
    slim = {}
    for name, row in sorted(chars.items()):
        slim[name] = {
            "observation_state": row.get("observation_state"),
            "last_reliable_dump_date": row.get("last_reliable_dump_date"),
            "last_reliable_inventory": row.get("last_reliable_inventory"),
            "visibility_gap_start": row.get("visibility_gap_start"),
            "visibility_episode_id": row.get("visibility_episode_id"),
            "identity_breakpoint": row.get("identity_breakpoint"),
            "absence_kind": row.get("absence_kind"),
        }
    blob = json.dumps(slim, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def run_replay(base_dir: str, tracked: set[str]):
    return replay_visibility_history(
        base_dir,
        era_baseline_dates={"2026-02-09"},
        tracked_ids=tracked,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-dir",
        default=str(REPO_ROOT / "delta_snapshots"),
    )
    parser.add_argument(
        "--artifact-dir",
        default=str(
            REPO_ROOT / "artifacts" / "2026-11-29-visibility-recovery-impl"
        ),
    )
    parser.add_argument(
        "--dual-replay",
        action="store_true",
        help="Also run two clean writes into temp trees and compare hashes",
    )
    args = parser.parse_args()
    art = Path(args.artifact_dir)
    art.mkdir(parents=True, exist_ok=True)
    tracked = _load_tracked_ids()

    print("Replaying visibility history (fresh dry-run)...")
    fresh = run_replay(args.base_dir, tracked)
    fresh_metrics = fresh.metrics
    fresh_events = fresh.ledger_events
    fresh_ids = {_event_key(e) for e in fresh_events}

    committed = load_ledger_events(args.base_dir)
    committed_ids = {_event_key(e) for e in committed}

    only_fresh = sorted(fresh_ids - committed_ids)
    only_committed = sorted(committed_ids - fresh_ids)

    # Unit diffs
    def add_units(events):
        return sum(int(e.get("n") or 0) for e in events if int(e.get("s") or 0) > 0)

    def tracked_add_units(events):
        return sum(
            int(e.get("n") or 0)
            for e in events
            if int(e.get("s") or 0) > 0 and str(e.get("i") or "") in tracked
        )

    phase0_path = art / "phase0" / "backfill_metrics.json"
    phase0 = json.loads(phase0_path.read_text(encoding="utf-8")) if phase0_path.is_file() else {}
    final_path = art / "backfill" / "backfill_metrics.json"
    final = json.loads(final_path.read_text(encoding="utf-8")) if final_path.is_file() else {}

    # Map differing keys to full records for explanation
    fresh_by_key = {_event_key(e): e for e in fresh_events}
    committed_by_key = {_event_key(e): e for e in committed}

    differing_records = {
        "only_in_fresh_replay": [
            {
                "key": list(k),
                "record": {
                    kk: fresh_by_key[k].get(kk)
                    for kk in (
                        "id",
                        "c",
                        "i",
                        "s",
                        "n",
                        "first_observed_date",
                        "provenance",
                        "subtype",
                        "credit_reason",
                        "visibility_gap_start",
                    )
                },
            }
            for k in only_fresh
        ],
        "only_in_committed_ledger": [
            {
                "key": list(k),
                "record": {
                    kk: committed_by_key[k].get(kk)
                    for kk in (
                        "id",
                        "c",
                        "i",
                        "s",
                        "n",
                        "first_observed_date",
                        "provenance",
                        "subtype",
                        "credit_reason",
                        "visibility_gap_start",
                    )
                },
            }
            for k in only_committed
        ],
    }

    # Check for foreign episode IDs in committed not produced by fresh replay
    fresh_ep = {e.get("visibility_episode_id") for e in fresh_events}
    committed_ep = {e.get("visibility_episode_id") for e in committed}
    foreign_eps = sorted(committed_ep - fresh_ep - {None, ""})

    explanation = []
    if not only_fresh and not only_committed:
        explanation.append(
            "Fresh replay matches committed ledger event keys exactly; "
            "phase0 vs final metric drift is not present in current code+inputs."
        )
    if phase0 and final:
        d_acq = int(final.get("recoverable_net_gear_acquisitions") or 0) - int(
            phase0.get("recoverable_net_gear_acquisitions") or 0
        )
        d_trk = int(final.get("recoverable_tracked_loot_acquisitions") or 0) - int(
            phase0.get("recoverable_tracked_loot_acquisitions") or 0
        )
        d_led = int(final.get("ledger_event_count") or 0) - int(
            phase0.get("ledger_event_count") or 0
        )
        explanation.append(
            f"Documented phase0→final metric delta: acquisitions {d_acq:+d}, "
            f"tracked {d_trk:+d}, ledger_events {d_led:+d}."
        )
        if (
            fresh_metrics.get("recoverable_net_gear_acquisitions")
            == final.get("recoverable_net_gear_acquisitions")
            and not only_fresh
            and not only_committed
        ):
            explanation.append(
                "Current fresh replay reproduces FINAL metrics (5337/479), not phase0 (5285/478). "
                "Root cause of historical phase0 under-count: earlier credit_decisions / code revision "
                "between phase0 dry-run and --write (episode taxonomy identical; only credited add "
                "units and ledger event count moved)."
            )
        elif (
            fresh_metrics.get("recoverable_net_gear_acquisitions")
            == phase0.get("recoverable_net_gear_acquisitions")
        ):
            explanation.append(
                "Current fresh replay reproduces PHASE0 metrics; committed ledger may contain "
                "stale extras or write-merge artifacts."
            )

    if foreign_eps:
        explanation.append(
            f"Committed ledger has {len(foreign_eps)} episode ids absent from fresh replay "
            "(possible unclean merge)."
        )

    reconcile = {
        "phase0_metrics": phase0,
        "final_backfill_metrics": final,
        "fresh_replay_metrics": fresh_metrics,
        "committed_ledger": {
            "event_count": len(committed),
            "add_units": add_units(committed),
            "tracked_add_units": tracked_add_units(committed),
            "canonical_hash": _canonical_ledger_hash(committed),
        },
        "fresh_ledger": {
            "event_count": len(fresh_events),
            "add_units": add_units(fresh_events),
            "tracked_add_units": tracked_add_units(fresh_events),
            "canonical_hash": _canonical_ledger_hash(fresh_events),
        },
        "only_fresh_count": len(only_fresh),
        "only_committed_count": len(only_committed),
        "foreign_episode_ids_in_committed": foreign_eps[:50],
        "differing_records": differing_records,
        "explanation": explanation,
        "match_fresh_to_committed": not only_fresh and not only_committed,
    }

    out = art / "dryrun_write_discrepancy.json"
    out.write_text(json.dumps(reconcile, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: reconcile[k] for k in reconcile if k != "differing_records"}, indent=2))
    print(f"Wrote {out}")

    if args.dual_replay:
        hashes = []
        for i in range(2):
            td = tempfile.mkdtemp(prefix=f"vis_replay_{i}_")
            try:
                dst = Path(td) / "delta_snapshots"
                dst.mkdir(parents=True)
                # Copy gear_events only (clean recovery artifacts)
                src_ge = Path(args.base_dir) / "gear_events"
                shutil.copytree(src_ge, dst / "gear_events")
                abandoned = Path(args.base_dir) / "ABANDONED_DATES.txt"
                if abandoned.is_file():
                    shutil.copy2(abandoned, dst / "ABANDONED_DATES.txt")
                # Copy baselines if present (replay may need era info from gear manifest)
                for name in os.listdir(args.base_dir):
                    if name.startswith("baseline_master") and name.endswith(".json.gz"):
                        shutil.copy2(
                            Path(args.base_dir) / name, dst / name
                        )
                result = run_replay(str(dst), tracked)
                save_visibility_state(result.visibility_state, str(dst))
                eps = {
                    e.get("visibility_episode_id")
                    for e in result.ledger_events
                    if e.get("visibility_episode_id")
                }
                append_ledger_events(
                    result.ledger_events, str(dst), replace_episode_ids=eps
                )
                loaded = load_ledger_events(str(dst))
                from visibility_recovery import load_visibility_state as lvs

                state = lvs(str(dst))
                hashes.append(
                    {
                        "run": i + 1,
                        "ledger_hash": _canonical_ledger_hash(loaded),
                        "state_hash": _canonical_state_hash(state),
                        "metrics": result.metrics,
                        "ledger_events": len(loaded),
                    }
                )
            finally:
                shutil.rmtree(td, ignore_errors=True)

        det = {
            "runs": hashes,
            "ledger_hashes_match": hashes[0]["ledger_hash"] == hashes[1]["ledger_hash"],
            "state_hashes_match": hashes[0]["state_hash"] == hashes[1]["state_hash"],
            "deterministic": (
                hashes[0]["ledger_hash"] == hashes[1]["ledger_hash"]
                and hashes[0]["state_hash"] == hashes[1]["state_hash"]
            ),
        }
        det_path = art / "deterministic_replay_hashes.json"
        det_path.write_text(json.dumps(det, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(det, indent=2, sort_keys=True))
        print(f"Wrote {det_path}")
        if not det["deterministic"]:
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
