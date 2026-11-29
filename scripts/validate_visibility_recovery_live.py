#!/usr/bin/env python3
"""Aligned live dump validation for visibility recovery (interval-aware)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from generate_spell_page import (  # noqa: E402
    compare_inventories,
    parse_character_data,
    parse_character_file,
    parse_inventory_file,
    parse_takp_magelo_export_datetime,
)
from visibility_recovery import (  # noqa: E402
    inventories_to_counts,
    load_visibility_state,
    process_visibility_day,
    total_items,
)

EXPORT_PAGE = "https://www.takproject.net/magelo/export/"
CHAR_URL = "https://www.takproject.net/magelo/export/TAKP_character.txt"
INV_URL = "https://www.takproject.net/magelo/export/TAKP_character_inventory.txt"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "takp-visibility-recovery/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def main() -> int:
    art = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "artifacts" / "2026-11-29-visibility-recovery-impl" / "live"
    art.mkdir(parents=True, exist_ok=True)
    live_dir = art / "dumps"
    live_dir.mkdir(parents=True, exist_ok=True)

    page = fetch(EXPORT_PAGE).decode("utf-8", errors="replace")
    export_stamp = parse_takp_magelo_export_datetime(page)
    if not export_stamp:
        import re

        text = re.sub(r"<[^>]+>", " ", page)
        text = re.sub(r"\s+", " ", text)
        m = re.search(
            r"([A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+UTC\s+\d{4})",
            text,
        )
        export_stamp = m.group(1) if m else "unknown"
    (live_dir / "export_page.html").write_text(page, encoding="utf-8")
    char_bytes = fetch(CHAR_URL)
    inv_bytes = fetch(INV_URL)
    (live_dir / "TAKP_character.txt").write_bytes(char_bytes)
    (live_dir / "TAKP_character_inventory.txt").write_bytes(inv_bytes)
    (live_dir / ".magelo_update_date").write_text(export_stamp + "\n", encoding="utf-8")

    char_path = live_dir / "TAKP_character.txt"
    inv_path = live_dir / "TAKP_character_inventory.txt"
    live_char = parse_character_data(str(char_path), None)
    char_ids = parse_character_file(str(char_path), set(live_char.keys()))
    live_inv = parse_inventory_file(str(inv_path), char_ids)

    # Preceding dump: workspace previous if present, else reconstruct note
    prev_char = REPO_ROOT / "character" / "TAKP_character_previous.txt"
    prev_inv = REPO_ROOT / "inventory" / "TAKP_character_inventory_previous.txt"
    workspace_stamp = REPO_ROOT / ".magelo_update_date"
    prev_stamp = workspace_stamp.read_text(encoding="utf-8").splitlines()[0] if workspace_stamp.is_file() else "unknown"

    comparison_kind = "unavailable"
    arm_a = {}
    arm_b = {}
    if prev_char.is_file() and prev_inv.is_file():
        previous_char = parse_character_data(str(prev_char), None)
        prev_ids = parse_character_file(str(prev_char), set(previous_char.keys()))
        previous_inv = parse_inventory_file(str(prev_inv), prev_ids)
        inv_deltas = compare_inventories(live_inv, previous_inv, None)
        vis = sum(1 for r in inv_deltas.values() if r.get("is_visibility_change"))
        ordinary_adds = sum(
            sum((r.get("added") or {}).values())
            for r in inv_deltas.values()
            if not r.get("is_visibility_change")
        )
        ordinary_rems = sum(
            sum((r.get("removed") or {}).values())
            for r in inv_deltas.values()
            if not r.get("is_visibility_change")
        )
        arm_a = {
            "visibility_events": vis,
            "ordinary_add_units": ordinary_adds,
            "ordinary_remove_units": ordinary_rems,
        }

        # Forward visibility processor in temp dir seeded from committed state
        import shutil
        import tempfile

        td = tempfile.mkdtemp()
        base = Path(td) / "delta_snapshots"
        src = REPO_ROOT / "delta_snapshots"
        shutil.copytree(src / "visibility_state", base / "visibility_state", dirs_exist_ok=True)
        (base / "recovery_ledger").mkdir(parents=True, exist_ok=True)
        # Minimal gear_events manifest for previous-date inference only
        (base / "gear_events").mkdir(parents=True, exist_ok=True)
        manifest_src = src / "gear_events" / "manifest.json"
        if manifest_src.is_file():
            shutil.copy2(manifest_src, base / "gear_events" / "manifest.json")
        # Parse export date — never invent wall-clock "today" when stamp is unknown.
        date_str = None
        if export_stamp and export_stamp != "unknown":
            try:
                dt = datetime.strptime(export_stamp, "%a %b %d %H:%M:%S UTC %Y")
                date_str = dt.strftime("%Y-%m-%d")
            except ValueError:
                date_str = None
        if not date_str:
            manifest_path = REPO_ROOT / "delta_snapshots" / "gear_events" / "manifest.json"
            if manifest_path.is_file():
                days = sorted(
                    json.loads(manifest_path.read_text(encoding="utf-8")).get("days") or {}
                )
                if days:
                    date_str = days[-1]

        if not date_str:
            arm_b = {
                "skipped": True,
                "reason": "unknown_export_timestamp_no_shard_fallback",
                "fail_closed": True,
            }
            comparison_kind = "interval_comparison"
        else:
            result = process_visibility_day(
                date_str=date_str,
                previous_inventories=previous_inv,
                current_inventories=live_inv,
                previous_char_data=previous_char,
                current_char_data=live_char,
                inv_deltas=inv_deltas,
                base_dir=str(base),
                baseline_date="2026-02-09",
                source_provenance=f"live_validate:{date_str}",
            )
            arm_b = {
                "skipped": result.get("skipped"),
                "fail_closed": result.get("fail_closed"),
                "reason": result.get("reason"),
                "attribution_date_used": date_str,
                "export_stamp_resolved": bool(
                    export_stamp and export_stamp != "unknown"
                ),
                "transitions": len(result.get("transitions") or []),
                "ledger_event_units": sum(
                    int(e.get("n") or 0) for e in (result.get("ledger_events") or [])
                ),
                "ledger_add_units": sum(
                    int(e.get("n") or 0)
                    for e in (result.get("ledger_events") or [])
                    if int(e.get("s") or 0) > 0
                ),
                "ledger_remove_units": sum(
                    int(e.get("n") or 0)
                    for e in (result.get("ledger_events") or [])
                    if int(e.get("s") or 0) < 0
                ),
                "aa_interval_events": len(result.get("aa_interval_events") or []),
            }
            # Detect calendar gap
            try:
                live_d = datetime.strptime(date_str, "%Y-%m-%d")
                try:
                    prev_d = datetime.strptime(
                        prev_stamp.strip(), "%a %b %d %H:%M:%S UTC %Y"
                    )
                except ValueError:
                    prev_d = None
                if prev_d and (live_d.date() - prev_d.date()).days != 1:
                    comparison_kind = "interval_comparison"
                else:
                    comparison_kind = "day_over_day" if prev_d else "interval_comparison"
            except Exception:
                comparison_kind = "interval_comparison"
        if export_stamp == "unknown" or (
            comparison_kind == "interval_comparison"
        ):
            # Explicit: never label an interval comparison as a daily comparison.
            if comparison_kind != "day_over_day":
                comparison_kind = "interval_comparison"
    else:
        comparison_kind = "missing_previous_dump"

    latest_shard = None
    manifest = REPO_ROOT / "delta_snapshots" / "gear_events" / "manifest.json"
    if manifest.is_file():
        days = sorted(json.loads(manifest.read_text(encoding="utf-8")).get("days") or {})
        latest_shard = days[-1] if days else None

    report = {
        "export_stamp": export_stamp,
        "workspace_stamp": prev_stamp,
        "latest_shard_date": latest_shard,
        "comparison_kind": comparison_kind,
        "live_character_sha256": sha256_bytes(char_bytes),
        "live_inventory_sha256": sha256_bytes(inv_bytes),
        "live_character_count": len(live_char),
        "live_inventory_character_count": len(live_inv),
        "arm_a_existing_compare": arm_a,
        "arm_b_visibility_recovery": arm_b,
        "notes": [
            "Ordinary Arm A counts exclude visibility rows (existing behavior).",
            "Arm B ledger rows are attribution-only and do not rewrite gear_events.",
            "If comparison_kind is interval_comparison, recovered counts mix calendar gaps with visibility.",
        ],
    }
    (art / "live_validation.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
