#!/usr/bin/env python3
"""Persistent character visibility state and attributed recovery ledger.

Inventory reconstruction continues to consume authoritative gear_events (including
v:1). This module stores frozen last-reliable inventories across visibility gaps
and a supplemental attribution ledger for acquisitions first observed on restore.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

VISIBILITY_STATE_VERSION = 1
RECOVERY_LEDGER_VERSION = 1
VISIBILITY_STATE_DIR = "visibility_state"
RECOVERY_LEDGER_DIR = "recovery_ledger"
STATE_FILE = "visibility_state.json.gz"
LEDGER_MANIFEST = "manifest.json"
LEDGER_SHARD_RE = re.compile(r"^recovery_(\d{4}-\d{2})\.json\.gz$")

# Heuristic: restored inventory far below prior without identity break → incomplete dump.
SPARSE_RESTORE_RATIO = 0.20
SPARSE_RESTORE_MIN_PRIOR = 40

ENV_DISABLE = "MAGELO_VISIBILITY_RECOVERY"


def recovery_enabled() -> bool:
    val = (os.environ.get(ENV_DISABLE) or "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def normalize_item_map(row: dict[str, int] | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for key, value in (row or {}).items():
        n = int(value or 0)
        if n > 0:
            out[str(key)] = n
    return out


def diff_counts(
    before: dict[str, int], after: dict[str, int]
) -> tuple[dict[str, int], dict[str, int]]:
    added: dict[str, int] = {}
    removed: dict[str, int] = {}
    for item_id in set(before) | set(after):
        prior = int(before.get(item_id, 0) or 0)
        curr = int(after.get(item_id, 0) or 0)
        if curr > prior:
            added[item_id] = curr - prior
        elif prior > curr:
            removed[item_id] = prior - curr
    return added, removed


def inventory_rows_to_counts(items: Iterable[dict[str, Any]] | None) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for item in items or []:
        iid = str(item.get("item_id") or "").strip()
        if not iid or iid.upper() == "NULL" or iid == "0":
            continue
        counts[iid] += 1
    return {k: v for k, v in counts.items() if v > 0}


def inventories_to_counts(
    inventories: dict[str, list[dict[str, Any]]] | None,
) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for char_name, items in (inventories or {}).items():
        counts = inventory_rows_to_counts(items)
        if counts:
            out[char_name] = counts
    return out


def total_items(counts: dict[str, int] | None) -> int:
    return sum(int(v or 0) for v in (counts or {}).values())


def reliable_aa_total(row: dict[str, Any] | None) -> int | None:
    if not row:
        return None
    if row.get("aa_total") is not None:
        return int(row.get("aa_total") or 0)
    if row.get("aa_unspent") is not None or row.get("aa_spent") is not None:
        return int(row.get("aa_unspent") or 0) + int(row.get("aa_spent") or 0)
    return None


def aa_observation_reliable(aa_total: int | None, *, placeholder_zero: bool = False) -> bool:
    """Reject obvious placeholder zeros; genuine zeros are allowed when flagged."""
    if aa_total is None:
        return False
    if aa_total == 0 and not placeholder_zero:
        # Caller decides; default treat zero as potentially placeholder when prior was large.
        return True
    return aa_total >= 0


def make_episode_id(char_name: str, gap_start: str, baseline_date: str) -> str:
    raw = f"{char_name}|{gap_start}|{baseline_date}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def make_ledger_event_id(
    episode_id: str,
    char_name: str,
    item_id: str,
    sign: int,
    count: int,
    first_observed_date: str,
) -> str:
    raw = f"{episode_id}|{char_name}|{item_id}|{sign}|{count}|{first_observed_date}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _atomic_write_bytes(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=".tmp_vis_",
        suffix=".gz" if path.endswith(".gz") else ".tmp",
        dir=os.path.dirname(path) or ".",
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json_gz(path: str, payload: Any) -> None:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    buf = gzip.compress(raw, compresslevel=6)
    _atomic_write_bytes(path, buf)


def atomic_write_json(path: str, payload: Any) -> None:
    raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_vis_", suffix=".json", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_json_gz(path: str) -> Any:
    if not os.path.isfile(path):
        return None
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def load_abandoned_dates(base_dir: str = "delta_snapshots") -> set[str]:
    path = os.path.join(base_dir, "ABANDONED_DATES.txt")
    out: set[str] = set()
    if not os.path.isfile(path):
        return out
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            # Support ranges YYYY-MM-DD ... YYYY-MM-DD or single dates
            if "..." in line or "…" in line:
                sep = "..." if "..." in line else "…"
                a, b = [p.strip() for p in line.split(sep, 1)]
                cur = datetime.strptime(a, "%Y-%m-%d")
                end = datetime.strptime(b, "%Y-%m-%d")
                while cur <= end:
                    out.add(cur.strftime("%Y-%m-%d"))
                    cur = cur.fromordinal(cur.toordinal() + 1)
            elif re.match(r"^\d{4}-\d{2}-\d{2}$", line):
                out.add(line)
    return out


# ---------------------------------------------------------------------------
# Visibility state
# ---------------------------------------------------------------------------

OBSERVATION_STATES = frozenset(
    {"visible", "hidden", "unknown", "initial_observation"}
)


def empty_visibility_state() -> dict[str, Any]:
    return {
        "version": VISIBILITY_STATE_VERSION,
        "updated": None,
        "characters": {},
    }


def visibility_state_path(base_dir: str = "delta_snapshots") -> str:
    return os.path.join(base_dir, VISIBILITY_STATE_DIR, STATE_FILE)


def load_visibility_state(base_dir: str = "delta_snapshots") -> dict[str, Any]:
    path = visibility_state_path(base_dir)
    data = load_json_gz(path)
    if not data or not isinstance(data, dict):
        return empty_visibility_state()
    data.setdefault("version", VISIBILITY_STATE_VERSION)
    data.setdefault("characters", {})
    return data


def save_visibility_state(state: dict[str, Any], base_dir: str = "delta_snapshots") -> str:
    state = dict(state)
    state["version"] = VISIBILITY_STATE_VERSION
    state["updated"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    path = visibility_state_path(base_dir)
    atomic_write_json_gz(path, state)
    return path


def default_char_visibility(
    char_name: str,
    *,
    observation_state: str = "unknown",
    char_id: str = "",
) -> dict[str, Any]:
    return {
        "name": char_name,
        "id": char_id or "",
        "observation_state": observation_state,
        "last_reliable_dump_date": None,
        "last_reliable_inventory": {},
        "visibility_gap_start": None,
        "visibility_episode_id": None,
        "source_provenance": None,
        "last_reliable_aa": None,
        "absence_kind": None,
        "identity_breakpoint": False,
        "aa_gap_start": None,
        "aa_last_reliable_date": None,
    }


# ---------------------------------------------------------------------------
# Recovery ledger
# ---------------------------------------------------------------------------


def ledger_dir(base_dir: str = "delta_snapshots") -> str:
    return os.path.join(base_dir, RECOVERY_LEDGER_DIR)


def ledger_shard_path(base_dir: str, month: str) -> str:
    return os.path.join(ledger_dir(base_dir), f"recovery_{month}.json.gz")


def ledger_manifest_path(base_dir: str = "delta_snapshots") -> str:
    return os.path.join(ledger_dir(base_dir), LEDGER_MANIFEST)


def empty_ledger_manifest() -> dict[str, Any]:
    return {"version": RECOVERY_LEDGER_VERSION, "months": {}, "disabled": False}


def load_ledger_manifest(base_dir: str = "delta_snapshots") -> dict[str, Any]:
    path = ledger_manifest_path(base_dir)
    if not os.path.isfile(path):
        return empty_ledger_manifest()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("version", RECOVERY_LEDGER_VERSION)
    data.setdefault("months", {})
    data.setdefault("disabled", False)
    return data


def save_ledger_manifest(manifest: dict[str, Any], base_dir: str = "delta_snapshots") -> None:
    atomic_write_json(ledger_manifest_path(base_dir), manifest)


def load_ledger_events(
    base_dir: str = "delta_snapshots",
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[dict[str, Any]]:
    if not recovery_enabled():
        return []
    manifest = load_ledger_manifest(base_dir)
    if manifest.get("disabled"):
        return []
    months: list[str] = []
    if start_date or end_date:
        # Derive month list from shard files intersecting range
        for name in sorted(os.listdir(ledger_dir(base_dir))) if os.path.isdir(ledger_dir(base_dir)) else []:
            m = LEDGER_SHARD_RE.match(name)
            if m:
                months.append(m.group(1))
    else:
        months = sorted((manifest.get("months") or {}).keys())
        if not months and os.path.isdir(ledger_dir(base_dir)):
            for name in sorted(os.listdir(ledger_dir(base_dir))):
                m = LEDGER_SHARD_RE.match(name)
                if m:
                    months.append(m.group(1))
    out: list[dict[str, Any]] = []
    for month in months:
        path = ledger_shard_path(base_dir, month)
        rows = load_json_gz(path) or []
        if not isinstance(rows, list):
            rows = rows.get("events") or []
        for ev in rows:
            d = ev.get("first_observed_date") or ev.get("d") or ""
            if start_date and d < start_date:
                continue
            if end_date and d > end_date:
                continue
            out.append(ev)
    out.sort(
        key=lambda e: (
            e.get("first_observed_date") or "",
            e.get("c") or "",
            e.get("i") or "",
            int(e.get("s") or 0),
        )
    )
    return out


def _replace_month_ledger_events(
    base_dir: str,
    month: str,
    keep_predicate,
    new_events: list[dict[str, Any]],
) -> int:
    path = ledger_shard_path(base_dir, month)
    existing = load_json_gz(path) or []
    if not isinstance(existing, list):
        existing = existing.get("events") or []
    by_id: dict[str, dict[str, Any]] = {}
    extras: list[dict[str, Any]] = []
    for e in existing:
        if not keep_predicate(e):
            continue
        eid = e.get("id")
        if eid:
            by_id[str(eid)] = e
        else:
            extras.append(e)
    for ev in new_events:
        eid = ev.get("id")
        if eid:
            by_id[str(eid)] = ev
        else:
            extras.append(ev)
    merged = sorted(
        list(by_id.values()) + extras,
        key=lambda e: (
            e.get("first_observed_date") or "",
            e.get("c") or "",
            e.get("i") or "",
            int(e.get("s") or 0),
        ),
    )
    atomic_write_json_gz(path, merged)
    return len(merged)


def append_ledger_events(
    events: list[dict[str, Any]],
    base_dir: str = "delta_snapshots",
    *,
    replace_episode_ids: set[str] | None = None,
) -> dict[str, int]:
    """Append/replace ledger events. Idempotent on event id."""
    if not events and not replace_episode_ids:
        return {}
    by_month: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in events:
        d = ev.get("first_observed_date") or ""
        if len(d) < 7:
            continue
        by_month[d[:7]].append(ev)
    if replace_episode_ids:
        # Ensure months that may contain those episodes are rewritten even if no new events
        for name in os.listdir(ledger_dir(base_dir)) if os.path.isdir(ledger_dir(base_dir)) else []:
            m = LEDGER_SHARD_RE.match(name)
            if m and m.group(1) not in by_month:
                by_month[m.group(1)] = []

    counts: dict[str, int] = {}
    replace_episode_ids = replace_episode_ids or set()
    for month, month_events in sorted(by_month.items()):

        def keep(e: dict[str, Any]) -> bool:
            ep = e.get("visibility_episode_id")
            if ep and ep in replace_episode_ids:
                return False
            return True

        n = _replace_month_ledger_events(base_dir, month, keep, month_events)
        counts[month] = n

    manifest = load_ledger_manifest(base_dir)
    for month, n in counts.items():
        manifest.setdefault("months", {})[month] = {"events": n}
    save_ledger_manifest(manifest, base_dir)
    return counts


def disable_recovery_ledger(base_dir: str = "delta_snapshots") -> None:
    manifest = load_ledger_manifest(base_dir)
    manifest["disabled"] = True
    save_ledger_manifest(manifest, base_dir)


def enable_recovery_ledger(base_dir: str = "delta_snapshots") -> None:
    manifest = load_ledger_manifest(base_dir)
    manifest["disabled"] = False
    save_ledger_manifest(manifest, base_dir)


def build_ledger_rows_from_net(
    *,
    char_name: str,
    episode_id: str,
    first_observed_date: str,
    last_reliable_date: str | None,
    visibility_gap_start: str | None,
    net_added: dict[str, int],
    net_removed: dict[str, int],
    provenance: str,
    subtype: str | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
    credit_decisions: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    credit_decisions = credit_decisions or {}
    for item_id, count in sorted(normalize_item_map(net_added).items()):
        decision = credit_decisions.get(item_id) or {"credit": True, "reason": "net_gain"}
        if not decision.get("credit"):
            continue
        n = int(decision.get("credited_count") or count)
        if n <= 0:
            continue
        eid = make_ledger_event_id(episode_id, char_name, item_id, 1, n, first_observed_date)
        row = {
            "id": eid,
            "c": char_name,
            "i": str(item_id),
            "s": 1,
            "n": n,
            "recovered_after_visibility_gap": True,
            "first_observed_date": first_observed_date,
            "last_reliable_date": last_reliable_date,
            "visibility_gap_start": visibility_gap_start,
            "visibility_episode_id": episode_id,
            "provenance": provenance,
            "interval_start": interval_start or visibility_gap_start,
            "interval_end": interval_end or first_observed_date,
            "credit_reason": decision.get("reason"),
        }
        if subtype:
            row["subtype"] = subtype
        rows.append(row)
    for item_id, count in sorted(normalize_item_map(net_removed).items()):
        n = int(count)
        if n <= 0:
            continue
        eid = make_ledger_event_id(episode_id, char_name, item_id, -1, n, first_observed_date)
        row = {
            "id": eid,
            "c": char_name,
            "i": str(item_id),
            "s": -1,
            "n": n,
            "recovered_after_visibility_gap": True,
            "first_observed_date": first_observed_date,
            "last_reliable_date": last_reliable_date,
            "visibility_gap_start": visibility_gap_start,
            "visibility_episode_id": episode_id,
            "provenance": provenance,
            "interval_start": interval_start or visibility_gap_start,
            "interval_end": interval_end or first_observed_date,
            "credit_reason": "net_removal",
        }
        if subtype:
            row["subtype"] = subtype
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Duplicate attribution via chronological count transitions
# ---------------------------------------------------------------------------


def chronological_credit_decisions(
    *,
    char_name: str,
    item_id: str,
    proposed_count: int,
    restoration_date: str,
    last_reliable_count: int,
    restored_count: int,
    gear_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Decide how many of a proposed recovered add to credit for display.

    Credits the gap net gain unless a same-day ordinary (non-v) add already
    represents that gain in the acquisition stream. Later removals and
    reacquisitions must not suppress the restoration-date credit.
    """
    proposed_count = int(proposed_count or 0)
    if proposed_count <= 0:
        return {"credit": False, "credited_count": 0, "reason": "no_proposed_gain"}

    net_gap_gain = max(int(restored_count) - int(last_reliable_count), 0)
    if net_gap_gain <= 0:
        return {
            "credit": False,
            "credited_count": 0,
            "reason": "restore_did_not_increase_holding",
        }

    same_day_ordinary_adds = 0
    for ev in gear_events:
        if (ev.get("c") or "") != char_name:
            continue
        if str(ev.get("i") or "") != str(item_id):
            continue
        if (ev.get("d") or "") != restoration_date:
            continue
        if ev.get("v"):
            continue
        if int(ev.get("s") or 0) > 0:
            same_day_ordinary_adds += int(ev.get("n") or 0)

    # Only same-day ordinary adds can double-represent the restoration gain.
    already_display_credited = min(same_day_ordinary_adds, net_gap_gain, proposed_count)
    credited = max(0, min(proposed_count, net_gap_gain) - already_display_credited)
    if credited <= 0:
        return {
            "credit": False,
            "credited_count": 0,
            "reason": "already_represented_in_ordinary_events",
            "suppressed": already_display_credited,
        }
    reason = "net_gain_after_visibility_gap"
    if already_display_credited:
        reason = "partial_credit_after_ordinary_overlap"
    return {
        "credit": True,
        "credited_count": credited,
        "reason": reason,
        "suppressed": already_display_credited,
    }


def credit_decisions_for_net_added(
    *,
    char_name: str,
    net_added: dict[str, int],
    last_reliable_inventory: dict[str, int],
    restored_inventory: dict[str, int],
    restoration_date: str,
    gear_events: list[dict[str, Any]],
    char_gear_index: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if char_gear_index is not None:
        char_events = char_gear_index.get(char_name, [])
    else:
        char_events = [e for e in gear_events if (e.get("c") or "") == char_name]
    # Narrow further per item when many items
    by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)
    needed = set(normalize_item_map(net_added))
    if not needed:
        return out
    for e in char_events:
        iid = str(e.get("i") or "")
        if iid in needed:
            by_item[iid].append(e)
    for item_id, count in normalize_item_map(net_added).items():
        out[item_id] = chronological_credit_decisions(
            char_name=char_name,
            item_id=item_id,
            proposed_count=count,
            restoration_date=restoration_date,
            last_reliable_count=int(last_reliable_inventory.get(item_id, 0) or 0),
            restored_count=int(restored_inventory.get(item_id, 0) or 0),
            gear_events=by_item.get(item_id, []),
        )
    return out


# ---------------------------------------------------------------------------
# Classification helpers
# ---------------------------------------------------------------------------


def is_sparse_restore(prior: dict[str, int], restored: dict[str, int]) -> bool:
    prior_n = total_items(prior)
    rest_n = total_items(restored)
    if prior_n < SPARSE_RESTORE_MIN_PRIOR:
        return False
    return rest_n < prior_n * SPARSE_RESTORE_RATIO


def classify_gap_reappearance(
    prior_inventory: dict[str, int] | None,
    restored_inventory: dict[str, int],
    *,
    identity_breakpoint: bool = False,
) -> tuple[str, dict[str, int], dict[str, int], str | None]:
    if identity_breakpoint:
        added, removed = diff_counts(prior_inventory or {}, restored_inventory)
        return "quarantined", added, removed, "identity_breakpoint_del_or_new"
    if prior_inventory is None:
        added, removed = diff_counts({}, restored_inventory)
        return "initial_observation", added, removed, "no_prior_gap_boundary"
    if is_sparse_restore(prior_inventory, restored_inventory):
        added, removed = diff_counts(prior_inventory, restored_inventory)
        return "quarantined", added, removed, "incomplete_or_sparse_restore"
    added, removed = diff_counts(prior_inventory, restored_inventory)
    if added or removed:
        return "recovered_change", added, removed, None
    return "visibility_only", added, removed, None


@dataclass
class OpenGap:
    char_name: str
    disappearance_date: str
    previous_date: str | None
    baseline_date: str
    last_reliable_inventory: dict[str, int]
    last_reliable_char: dict[str, Any]
    episode_id: str
    identity_breakpoint: bool = False
    breakpoint_events: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class ReplayResult:
    episodes: list[dict[str, Any]]
    open_gaps: dict[str, OpenGap]
    ledger_events: list[dict[str, Any]]
    visibility_state: dict[str, Any]
    quarantined: list[dict[str, Any]]
    metrics: dict[str, Any]
    aa_interval_events: list[dict[str, Any]]


def _char_del_new_index(
    char_events: list[dict[str, Any]],
) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ev in char_events:
        field = ev.get("f") or ""
        if field not in ("del", "new"):
            continue
        out[ev.get("c") or ""].append((ev.get("d") or "", field))
    return out


def _gap_has_identity_break(
    index: dict[str, list[tuple[str, str]]],
    char_name: str,
    disappearance_date: str,
    visibility_date: str | None,
) -> tuple[bool, list[tuple[str, str]]]:
    hits: list[tuple[str, str]] = []
    for d, f in index.get(char_name, []):
        if visibility_date:
            if disappearance_date <= d <= visibility_date:
                hits.append((d, f))
        else:
            if d >= disappearance_date:
                hits.append((d, f))
    # Also treat del on disappearance day
    return (bool(hits), hits)


def replay_visibility_history(
    base_dir: str = "delta_snapshots",
    *,
    era_baseline_dates: set[str] | None = None,
    tracked_ids: set[str] | frozenset | None = None,
) -> ReplayResult:
    """Chronological shard replay with corrected mixed/delete/duplicate handling."""
    from delta_storage import load_baseline_for_date
    from gear_event_storage import (
        events_to_delta_shape,
        load_char_events,
        load_gear_events,
        load_item_id_to_name_map,
    )

    era_baseline_dates = era_baseline_dates or {"2026-02-09"}
    tracked_ids = {str(i) for i in (tracked_ids or set())}

    manifest_path = os.path.join(base_dir, "gear_events", "manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    days = sorted((manifest.get("days") or {}).keys())
    abandoned = load_abandoned_dates(base_dir)

    gear_events = load_gear_events(base_dir)
    char_events = load_char_events(base_dir)
    gear_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    char_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in gear_events:
        gear_by_date[ev.get("d") or ""].append(ev)
    for ev in char_events:
        char_by_date[ev.get("d") or ""].append(ev)

    identity_index = _char_del_new_index(char_events)
    item_name_map = load_item_id_to_name_map()
    char_gear_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in gear_events:
        char_gear_index[ev.get("c") or ""].append(ev)

    open_gaps: dict[str, OpenGap] = {}
    episodes: list[dict[str, Any]] = []
    ledger_events: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    aa_interval_events: list[dict[str, Any]] = []

    current_baseline_date = ""
    baseline: dict[str, Any] | None = None
    holdings_state: dict[str, dict[str, int]] = {}
    char_state: dict[str, dict[str, Any]] = {}
    era_skipped_days = 0

    def reset_states(new_baseline_date: str) -> None:
        nonlocal current_baseline_date, baseline, holdings_state, char_state
        current_baseline_date = new_baseline_date
        baseline = (
            load_baseline_for_date(new_baseline_date, base_dir) if new_baseline_date else None
        )
        holdings_state = {}
        char_state = {}
        open_gaps.clear()
        if not baseline:
            return
        holdings_state.update(inventories_to_counts(baseline.get("inventories") or {}))
        for char_name, row in (baseline.get("characters") or {}).items():
            char_state[char_name] = {
                "id": str(row.get("id") or ""),
                "level": int(row.get("level") or 0),
                "aa_total": int(row.get("aa_unspent") or 0) + int(row.get("aa_spent") or 0),
                "hp": int(row.get("hp_max_total") or 0),
            }

    def apply_day_gear(day_gear: list[dict[str, Any]]) -> None:
        for ev in day_gear:
            char_name = ev.get("c") or ""
            item_id = str(ev.get("i") or "")
            sign = int(ev.get("s") or 0)
            count = int(ev.get("n") or 0)
            if not char_name or not item_id or sign not in (1, -1) or count <= 0:
                continue
            row = holdings_state.setdefault(char_name, {})
            row[item_id] = int(row.get(item_id, 0) or 0) + (count if sign > 0 else -count)
            if row[item_id] <= 0:
                row.pop(item_id, None)
            if not row:
                holdings_state.pop(char_name, None)

    def apply_day_char(day_char: list[dict[str, Any]]) -> None:
        for ev in day_char:
            char_name = ev.get("c") or ""
            if not char_name:
                continue
            field = ev.get("f") or ""
            if field == "del":
                char_state.pop(char_name, None)
                continue
            row = char_state.setdefault(char_name, {"id": "", "level": 0, "aa_total": 0, "hp": 0})
            if field == "new":
                if ev.get("lv") is not None:
                    row["level"] = int(ev["lv"])
                if ev.get("aa") is not None:
                    row["aa_total"] = int(ev["aa"])
                if ev.get("hp") is not None:
                    row["hp"] = int(ev["hp"])
                continue
            n = int(ev.get("n") or 0)
            if field == "lvl":
                row["level"] = int(ev["lv"]) if ev.get("lv") is not None else int(row.get("level", 0)) + n
            elif field == "aa":
                row["aa_total"] = int(ev["aa"]) if ev.get("aa") is not None else int(row.get("aa_total", 0)) + n
            elif field == "hp":
                row["hp"] = int(ev["hp"]) if ev.get("hp") is not None else int(row.get("hp", 0)) + n

    for idx, date_str in enumerate(days):
        if date_str in abandoned:
            continue
        prev_date = days[idx - 1] if idx > 0 else None
        baseline_date = str(((manifest.get("days") or {}).get(date_str) or {}).get("baseline_date") or "")
        if baseline_date != current_baseline_date:
            reset_states(baseline_date)
        if baseline_date and baseline_date not in era_baseline_dates:
            era_skipped_days += 1
            # Still advance holdings within unsupported eras? No — skip entirely.
            continue
        if not baseline:
            continue
        if baseline and date_str < baseline_date:
            continue

        day_gear = gear_by_date.get(date_str, [])
        day_char = char_by_date.get(date_str, [])
        day_delta = events_to_delta_shape(day_gear, day_char, item_names=item_name_map)
        inv_deltas = day_delta.get("inv_deltas") or {}

        # Capture pre-apply holdings for mixed recovery
        pre_holdings = {k: dict(v) for k, v in holdings_state.items()}

        disappearances: list[str] = []
        reappearances: list[str] = []
        mixed_chars: list[str] = []

        for char_name, row in sorted(inv_deltas.items()):
            if not row.get("is_visibility_change"):
                continue
            added = normalize_item_map(row.get("added"))
            removed = normalize_item_map(row.get("removed"))
            if added and not removed:
                reappearances.append(char_name)
            elif removed and not added:
                disappearances.append(char_name)
            else:
                mixed_chars.append(char_name)

        for char_name in disappearances:
            prev_holdings = dict(holdings_state.get(char_name, {}))
            prev_char = dict(char_state.get(char_name, {}))
            has_break, hits = _gap_has_identity_break(
                identity_index, char_name, date_str, None
            )
            # del on this day counts
            day_hits = [(d, f) for d, f in identity_index.get(char_name, []) if d == date_str]
            if day_hits:
                has_break = True
                hits = day_hits
            ep_id = make_episode_id(char_name, date_str, baseline_date)
            open_gaps[char_name] = OpenGap(
                char_name=char_name,
                disappearance_date=date_str,
                previous_date=prev_date,
                baseline_date=baseline_date,
                last_reliable_inventory=prev_holdings,
                last_reliable_char=prev_char,
                episode_id=ep_id,
                identity_breakpoint=has_break,
                breakpoint_events=hits,
            )

        apply_day_gear(day_gear)
        apply_day_char(day_char)

        # Mixed: recover absolute pre→post when complete
        for char_name in mixed_chars:
            before = dict(pre_holdings.get(char_name, {}))
            after = dict(holdings_state.get(char_name, {}))
            added, removed = diff_counts(before, after)
            ep_id = make_episode_id(char_name, f"mixed:{date_str}", baseline_date)
            # Presence both sides of absolute map ⇒ mis-tagged ordinary churn
            present_before = char_name in pre_holdings or bool(before)
            present_after = char_name in holdings_state or bool(after)
            if present_before and present_after and (added or removed):
                decisions = credit_decisions_for_net_added(
                    char_name=char_name,
                    net_added=added,
                    last_reliable_inventory=before,
                    restored_inventory=after,
                    restoration_date=date_str,
                    gear_events=gear_events,
                    char_gear_index=char_gear_index,
                )
                rows = build_ledger_rows_from_net(
                    char_name=char_name,
                    episode_id=ep_id,
                    first_observed_date=date_str,
                    last_reliable_date=prev_date,
                    visibility_gap_start=None,
                    net_added=added,
                    net_removed=removed,
                    provenance="historical_mixed_mistagged_v1",
                    subtype="mis_tagged_v1",
                    interval_start=prev_date,
                    interval_end=date_str,
                    credit_decisions=decisions,
                )
                ledger_events.extend(rows)
                ep = {
                    "character": char_name,
                    "classification": "recovered_change",
                    "subtype": "mis_tagged_v1",
                    "visibility_date": date_str,
                    "disappearance_date": None,
                    "last_reliable_date": prev_date,
                    "baseline_date": baseline_date,
                    "visibility_episode_id": ep_id,
                    "net_added": added,
                    "net_removed": removed,
                    "credit_decisions": decisions,
                    "reason": None,
                }
                episodes.append(ep)
            else:
                q = {
                    "character": char_name,
                    "classification": "quarantined",
                    "reason": "ambiguous_mixed_visibility",
                    "visibility_date": date_str,
                    "baseline_date": baseline_date,
                    "added": added,
                    "removed": removed,
                }
                quarantined.append(q)
                episodes.append(q)

        for char_name in reappearances:
            current_holdings = dict(holdings_state.get(char_name, {}))
            prior = open_gaps.pop(char_name, None)
            if prior is None:
                ep = {
                    "character": char_name,
                    "classification": "initial_observation",
                    "visibility_date": date_str,
                    "disappearance_date": None,
                    "last_reliable_date": None,
                    "baseline_date": baseline_date,
                    "reason": "no_prior_gap_boundary",
                    "restored_inventory": current_holdings,
                    "net_added": normalize_item_map(
                        (inv_deltas.get(char_name) or {}).get("added")
                    ),
                    "net_removed": {},
                }
                episodes.append(ep)
                continue

            has_break, hits = _gap_has_identity_break(
                identity_index,
                char_name,
                prior.disappearance_date,
                date_str,
            )
            identity_breakpoint = prior.identity_breakpoint or has_break
            classification, recovered_added, recovered_removed, reason = classify_gap_reappearance(
                prior.last_reliable_inventory,
                current_holdings,
                identity_breakpoint=identity_breakpoint,
            )
            decisions = credit_decisions_for_net_added(
                char_name=char_name,
                net_added=recovered_added,
                last_reliable_inventory=prior.last_reliable_inventory,
                restored_inventory=current_holdings,
                restoration_date=date_str,
                gear_events=gear_events,
                char_gear_index=char_gear_index,
            )
            last_aa = reliable_aa_total(prior.last_reliable_char)
            restored_aa = int(char_state.get(char_name, {}).get("aa_total") or 0)
            ep = {
                "character": char_name,
                "classification": classification,
                "visibility_date": date_str,
                "disappearance_date": prior.disappearance_date,
                "last_reliable_date": prior.previous_date,
                "baseline_date": baseline_date,
                "visibility_episode_id": prior.episode_id,
                "gap_days": (
                    datetime.strptime(date_str, "%Y-%m-%d")
                    - datetime.strptime(prior.disappearance_date, "%Y-%m-%d")
                ).days,
                "possible_acquisition_interval_start": prior.disappearance_date,
                "possible_acquisition_interval_end": date_str,
                "last_reliable_inventory": prior.last_reliable_inventory,
                "restored_inventory": current_holdings,
                "net_added": recovered_added,
                "net_removed": recovered_removed,
                "credit_decisions": decisions,
                "last_reliable_aa": last_aa,
                "restored_aa": restored_aa,
                "net_aa_change": (restored_aa - last_aa) if last_aa is not None else None,
                "identity_breakpoint": identity_breakpoint,
                "breakpoint_events": hits or prior.breakpoint_events,
                "reason": reason,
                "tracked_added": {
                    iid: n for iid, n in recovered_added.items() if iid in tracked_ids
                },
                "item_names": {
                    iid: item_name_map.get(iid) or f"Item {iid}"
                    for iid in set(recovered_added) | set(recovered_removed)
                },
            }
            episodes.append(ep)
            if classification == "recovered_change":
                rows = build_ledger_rows_from_net(
                    char_name=char_name,
                    episode_id=prior.episode_id,
                    first_observed_date=date_str,
                    last_reliable_date=prior.previous_date,
                    visibility_gap_start=prior.disappearance_date,
                    net_added=recovered_added,
                    net_removed=recovered_removed,
                    provenance="historical_visibility_gap_restore",
                    interval_start=prior.disappearance_date,
                    interval_end=date_str,
                    credit_decisions=decisions,
                )
                ledger_events.extend(rows)
            elif classification == "quarantined":
                quarantined.append(ep)
            # AA interval (non-leaderboard) recorded separately; no historical AA backfill credit
            if (
                classification in ("recovered_change", "visibility_only")
                and last_aa is not None
                and restored_aa > last_aa
            ):
                aa_interval_events.append(
                    {
                        "character": char_name,
                        "first_observed_date": date_str,
                        "last_reliable_date": prior.previous_date,
                        "visibility_gap_start": prior.disappearance_date,
                        "visibility_episode_id": prior.episode_id,
                        "aa_gain": restored_aa - last_aa,
                        "leaderboard_eligible": False,
                        "provenance": "interval_aa_across_inventory_gap",
                    }
                )

    # Seed visibility state from final holdings + open gaps
    vis_state = empty_visibility_state()
    for char_name, counts in holdings_state.items():
        if char_name in open_gaps:
            continue
        row = default_char_visibility(
            char_name,
            observation_state="visible",
            char_id=str((char_state.get(char_name) or {}).get("id") or ""),
        )
        last_day = days[-1] if days else None
        row["last_reliable_dump_date"] = last_day
        row["last_reliable_inventory"] = dict(counts)
        row["last_reliable_aa"] = reliable_aa_total(char_state.get(char_name))
        row["source_provenance"] = f"replay:{current_baseline_date}"
        vis_state["characters"][char_name] = row

    for char_name, gap in open_gaps.items():
        row = default_char_visibility(
            char_name,
            observation_state="hidden",
            char_id=str((gap.last_reliable_char or {}).get("id") or ""),
        )
        row["last_reliable_dump_date"] = gap.previous_date
        row["last_reliable_inventory"] = dict(gap.last_reliable_inventory)
        row["visibility_gap_start"] = gap.disappearance_date
        row["visibility_episode_id"] = gap.episode_id
        row["last_reliable_aa"] = reliable_aa_total(gap.last_reliable_char)
        row["absence_kind"] = "confirmed_missing"
        row["identity_breakpoint"] = gap.identity_breakpoint
        row["source_provenance"] = f"open_gap:{gap.baseline_date}"
        vis_state["characters"][char_name] = row

    recovered = [e for e in episodes if e.get("classification") == "recovered_change"]
    metrics = {
        "total_visibility_episodes": len(episodes),
        "unique_affected_characters": len({e["character"] for e in episodes if e.get("character")}),
        "recovered_change_episodes": len(recovered),
        "visibility_only_episodes": sum(
            1 for e in episodes if e.get("classification") == "visibility_only"
        ),
        "initial_observation_episodes": sum(
            1 for e in episodes if e.get("classification") == "initial_observation"
        ),
        "quarantined_episodes": len(quarantined),
        "mixed_recovered": sum(1 for e in recovered if e.get("subtype") == "mis_tagged_v1"),
        "identity_breakpoint_quarantines": sum(
            1 for e in quarantined if e.get("reason") == "identity_breakpoint_del_or_new"
        ),
        "sparse_restore_quarantines": sum(
            1 for e in quarantined if e.get("reason") == "incomplete_or_sparse_restore"
        ),
        "recoverable_net_gear_acquisitions": sum(
            sum(
                int((e.get("credit_decisions") or {}).get(iid, {}).get("credited_count") or n)
                for iid, n in (e.get("net_added") or {}).items()
                if (e.get("credit_decisions") or {}).get(iid, {}).get("credit", True)
            )
            for e in recovered
        ),
        "recoverable_gear_removals": sum(
            sum((e.get("net_removed") or {}).values()) for e in recovered
        ),
        "recoverable_tracked_loot_acquisitions": sum(
            sum(
                int((e.get("credit_decisions") or {}).get(iid, {}).get("credited_count") or n)
                for iid, n in (e.get("tracked_added") or e.get("net_added") or {}).items()
                if iid in tracked_ids
                and (e.get("credit_decisions") or {}).get(iid, {}).get("credit", True)
            )
            for e in recovered
        ),
        "open_visibility_gaps_seeded": len(open_gaps),
        "ledger_event_count": len(ledger_events),
        "era_skipped_days": era_skipped_days,
        "aa_interval_events": len(aa_interval_events),
    }
    return ReplayResult(
        episodes=episodes,
        open_gaps=open_gaps,
        ledger_events=ledger_events,
        visibility_state=vis_state,
        quarantined=quarantined,
        metrics=metrics,
        aa_interval_events=aa_interval_events,
    )


# ---------------------------------------------------------------------------
# Forward-looking day processing
# ---------------------------------------------------------------------------


def dump_looks_incomplete(
    current_inventories: dict[str, list[dict[str, Any]]] | None,
    previous_inventories: dict[str, list[dict[str, Any]]] | None,
    *,
    min_chars: int = 100,
    collapse_ratio: float = 0.5,
) -> tuple[bool, str | None]:
    cur_n = len(current_inventories or {})
    prev_n = len(previous_inventories or {})
    if prev_n >= min_chars and cur_n < prev_n * collapse_ratio:
        return True, f"inventory_char_collapse:{cur_n}/{prev_n}"
    if prev_n >= min_chars and cur_n == 0:
        return True, "empty_current_inventory"
    return False, None


def process_visibility_day(
    *,
    date_str: str,
    previous_inventories: dict[str, list[dict[str, Any]]],
    current_inventories: dict[str, list[dict[str, Any]]],
    previous_char_data: dict[str, dict[str, Any]] | None = None,
    current_char_data: dict[str, dict[str, Any]] | None = None,
    inv_deltas: dict[str, Any] | None = None,
    char_deltas: dict[str, Any] | None = None,
    base_dir: str = "delta_snapshots",
    baseline_date: str | None = None,
    source_provenance: str | None = None,
    gear_events_for_credit: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Update visibility state and append recovery ledger rows for one dump day.

    Does not modify gear_events shards. Fail-closed on incomplete dumps.
    """
    if not recovery_enabled():
        return {"skipped": True, "reason": "recovery_disabled"}

    incomplete, reason = dump_looks_incomplete(current_inventories, previous_inventories)
    if incomplete:
        return {
            "skipped": True,
            "reason": reason,
            "fail_closed": True,
            "ledger_events": [],
            "aa_interval_events": [],
        }

    from generate_spell_page import compare_inventories

    if inv_deltas is None:
        inv_deltas = compare_inventories(current_inventories, previous_inventories, None)

    prev_counts = inventories_to_counts(previous_inventories)
    curr_counts = inventories_to_counts(current_inventories)
    state = load_visibility_state(base_dir)
    chars = state.setdefault("characters", {})
    ledger_rows: list[dict[str, Any]] = []
    aa_rows: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    episode_ids_touched: set[str] = set()

    prev_names = set(prev_counts) | set(previous_inventories or {})
    curr_names = set(curr_counts) | set(current_inventories or {})

    # Characters observed today
    for char_name in sorted(curr_names | prev_names | set(chars)):
        in_prev = char_name in prev_names
        in_curr = char_name in curr_names
        row = chars.get(char_name) or default_char_visibility(char_name)
        cur_id = ""
        if current_char_data and char_name in current_char_data:
            cur_id = str((current_char_data[char_name] or {}).get("id") or "")
        if cur_id:
            row["id"] = cur_id

        prev_aa = reliable_aa_total((previous_char_data or {}).get(char_name))
        curr_aa = reliable_aa_total((current_char_data or {}).get(char_name))

        # Identity breakpoint: deleted in char deltas
        deleted = False
        if char_deltas and char_name in char_deltas:
            deleted = bool((char_deltas[char_name] or {}).get("is_deleted"))

        if in_prev and not in_curr:
            # visible → hidden (or stay hidden)
            if row.get("observation_state") != "hidden":
                frozen = dict(prev_counts.get(char_name) or row.get("last_reliable_inventory") or {})
                gap_start = date_str
                ep_id = make_episode_id(char_name, gap_start, baseline_date or "")
                row["observation_state"] = "hidden"
                row["last_reliable_dump_date"] = (
                    row.get("last_reliable_dump_date")
                    or _previous_date_hint(date_str)
                )
                # Prefer previous dump inventory as last reliable
                row["last_reliable_inventory"] = frozen
                row["last_reliable_dump_date"] = _infer_previous_dump_date(
                    date_str, base_dir
                )
                row["visibility_gap_start"] = gap_start
                row["visibility_episode_id"] = ep_id
                row["absence_kind"] = "confirmed_missing"
                row["identity_breakpoint"] = deleted
                row["source_provenance"] = source_provenance or f"dump:{date_str}"
                if prev_aa is not None and prev_aa > 0:
                    row["last_reliable_aa"] = prev_aa
                    row["aa_last_reliable_date"] = row["last_reliable_dump_date"]
                    row["aa_gap_start"] = date_str
                transitions.append(
                    {"character": char_name, "transition": "visible_to_hidden", "episode_id": ep_id}
                )
            # hidden → hidden: keep freeze
            chars[char_name] = row
            continue

        if not in_prev and in_curr:
            restored = dict(curr_counts.get(char_name) or {})
            if row.get("observation_state") == "hidden" and row.get("last_reliable_inventory") is not None:
                prior_inv = normalize_item_map(row.get("last_reliable_inventory"))
                identity_breakpoint = bool(row.get("identity_breakpoint"))
                classification, added, removed, qreason = classify_gap_reappearance(
                    prior_inv,
                    restored,
                    identity_breakpoint=identity_breakpoint,
                )
                ep_id = row.get("visibility_episode_id") or make_episode_id(
                    char_name, row.get("visibility_gap_start") or date_str, baseline_date or ""
                )
                episode_ids_touched.add(ep_id)
                decisions = credit_decisions_for_net_added(
                    char_name=char_name,
                    net_added=added,
                    last_reliable_inventory=prior_inv,
                    restored_inventory=restored,
                    restoration_date=date_str,
                    gear_events=gear_events_for_credit or [],
                )
                if classification == "recovered_change":
                    ledger_rows.extend(
                        build_ledger_rows_from_net(
                            char_name=char_name,
                            episode_id=ep_id,
                            first_observed_date=date_str,
                            last_reliable_date=row.get("last_reliable_dump_date"),
                            visibility_gap_start=row.get("visibility_gap_start"),
                            net_added=added,
                            net_removed=removed,
                            provenance="forward_visibility_gap_restore",
                            credit_decisions=decisions,
                        )
                    )
                elif classification == "quarantined":
                    transitions.append(
                        {
                            "character": char_name,
                            "transition": "hidden_to_visible_quarantined",
                            "reason": qreason,
                        }
                    )
                # AA interval
                last_aa = row.get("last_reliable_aa")
                if (
                    last_aa is not None
                    and curr_aa is not None
                    and curr_aa > int(last_aa)
                    and not _aa_looks_placeholder_restore(int(last_aa), curr_aa)
                ):
                    aa_rows.append(
                        {
                            "character": char_name,
                            "first_observed_date": date_str,
                            "last_reliable_date": row.get("aa_last_reliable_date")
                            or row.get("last_reliable_dump_date"),
                            "visibility_gap_start": row.get("aa_gap_start")
                            or row.get("visibility_gap_start"),
                            "visibility_episode_id": ep_id,
                            "aa_gain": curr_aa - int(last_aa),
                            "leaderboard_eligible": False,
                            "provenance": "forward_interval_aa",
                        }
                    )
                row["observation_state"] = "visible"
                row["last_reliable_dump_date"] = date_str
                row["last_reliable_inventory"] = restored
                row["visibility_gap_start"] = None
                row["visibility_episode_id"] = None
                row["absence_kind"] = None
                row["identity_breakpoint"] = False
                if curr_aa is not None:
                    row["last_reliable_aa"] = curr_aa
                    row["aa_gap_start"] = None
                    row["aa_last_reliable_date"] = date_str
                row["source_provenance"] = source_provenance or f"dump:{date_str}"
                transitions.append(
                    {
                        "character": char_name,
                        "transition": "hidden_to_visible",
                        "classification": classification,
                        "episode_id": ep_id,
                    }
                )
            else:
                # unknown / initial → visible
                row["observation_state"] = (
                    "initial_observation"
                    if row.get("observation_state") in (None, "unknown")
                    else "visible"
                )
                if row["observation_state"] == "initial_observation":
                    transitions.append(
                        {"character": char_name, "transition": "unknown_to_visible_initial"}
                    )
                    row["observation_state"] = "visible"
                row["last_reliable_dump_date"] = date_str
                row["last_reliable_inventory"] = restored
                row["visibility_gap_start"] = None
                row["visibility_episode_id"] = None
                if curr_aa is not None:
                    row["last_reliable_aa"] = curr_aa
                    row["aa_last_reliable_date"] = date_str
                row["source_provenance"] = source_provenance or f"dump:{date_str}"
            chars[char_name] = row
            continue

        if in_prev and in_curr:
            # visible → visible (or was unknown)
            restored = dict(curr_counts.get(char_name) or {})
            # AA hide/show while still present in both dumps
            if prev_aa is not None and curr_aa is not None:
                if prev_aa >= 50 and curr_aa == 0:
                    row["last_reliable_aa"] = prev_aa
                    row["aa_last_reliable_date"] = row.get("last_reliable_dump_date") or date_str
                    row["aa_gap_start"] = date_str
                elif (
                    row.get("aa_gap_start")
                    and curr_aa > 0
                    and row.get("last_reliable_aa") is not None
                ):
                    last_aa = int(row["last_reliable_aa"])
                    if curr_aa > last_aa and not _aa_looks_placeholder_restore(last_aa, curr_aa):
                        aa_rows.append(
                            {
                                "character": char_name,
                                "first_observed_date": date_str,
                                "last_reliable_date": row.get("aa_last_reliable_date"),
                                "visibility_gap_start": row.get("aa_gap_start"),
                                "aa_gain": curr_aa - last_aa,
                                "leaderboard_eligible": False,
                                "provenance": "forward_aa_stat_visibility",
                            }
                        )
                    row["aa_gap_start"] = None
                    row["last_reliable_aa"] = curr_aa
                    row["aa_last_reliable_date"] = date_str
                elif curr_aa > 0:
                    row["last_reliable_aa"] = curr_aa
                    row["aa_last_reliable_date"] = date_str

            row["observation_state"] = "visible"
            row["last_reliable_dump_date"] = date_str
            row["last_reliable_inventory"] = restored
            row["visibility_gap_start"] = None
            row["visibility_episode_id"] = None
            row["absence_kind"] = None
            row["source_provenance"] = source_provenance or f"dump:{date_str}"
            chars[char_name] = row

    # Durability: persist recovery ledger BEFORE clearing gap state is visible on
    # disk as the sole authority. We write ledger first, then state (which already
    # has gaps cleared in-memory). On crash after ledger / before state, restart
    # re-emits the same episode ids (idempotent). On crash after state / before
    # ledger, credit would be lost — so ledger must come first.
    if ledger_rows:
        append_ledger_events(
            ledger_rows, base_dir, replace_episode_ids=episode_ids_touched or None
        )

    # Persist AA interval sidecar lightly inside visibility state before save
    if aa_rows:
        bucket = state.setdefault("aa_interval_events", [])
        existing = {
            (r.get("character"), r.get("first_observed_date")) for r in bucket if isinstance(r, dict)
        }
        for r in aa_rows:
            key = (r.get("character"), r.get("first_observed_date"))
            if key not in existing:
                bucket.append(r)
                existing.add(key)
        if len(bucket) > 5000:
            state["aa_interval_events"] = bucket[-5000:]

    save_visibility_state(state, base_dir)

    return {
        "skipped": False,
        "transitions": transitions,
        "ledger_events": ledger_rows,
        "aa_interval_events": aa_rows,
        "visibility_characters": len(chars),
    }


def _aa_looks_placeholder_restore(last_aa: int, curr_aa: int) -> bool:
    """Detect suspicious resets (large prior → tiny) rather than real progression."""
    if last_aa >= 50 and curr_aa == 0:
        return True
    if last_aa >= 100 and curr_aa < last_aa * 0.1:
        return True
    return False


def _infer_previous_dump_date(date_str: str, base_dir: str) -> str:
    from gear_event_storage import list_available_event_dates

    days = [d for d in list_available_event_dates(base_dir) if d < date_str]
    if days:
        return days[-1]
    # Fallback: calendar previous day string without claiming existence
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return datetime.fromordinal(dt.toordinal() - 1).strftime("%Y-%m-%d")


def _previous_date_hint(date_str: str) -> str:
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return datetime.fromordinal(dt.toordinal() - 1).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Unified acquisition API
# ---------------------------------------------------------------------------


def ledger_events_for_char(
    ledger_events: list[dict[str, Any]], char_name: str
) -> list[dict[str, Any]]:
    return [e for e in ledger_events if (e.get("c") or "") == char_name]


def recovery_attribution_tooltip(ev: dict[str, Any]) -> str:
    """Human tooltip distinguishing visibility-gap recovery from mistagged-delta correction."""
    fod = ev.get("first_observed_date") or "?"
    prov = ev.get("provenance") or ""
    subtype = ev.get("subtype") or ""
    if subtype == "mis_tagged_v1" or prov == "historical_mixed_mistagged_v1":
        return (
            "Corrected historically misclassified cumulative delta "
            f"(observed {fod}). Attribution is the original observed change date, "
            "not a confirmed raid kill day."
        )
    gap = ev.get("visibility_gap_start") or "?"
    return (
        f"Recovered after Magelo visibility gap ({gap} → {fod}). "
        "Attribution is the restoration export date, not a confirmed raid kill day."
    )


def build_unified_acquisition_rows(
    *,
    ordinary_rows: list[dict[str, Any]],
    ledger_events: list[dict[str, Any]] | None = None,
    char_name: str | None = None,
    tracked_ids: set[str] | frozenset | None = None,
    acquisitions_only: bool = True,
    name_map: dict[str, str] | None = None,
    source_label: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Merge ordinary acquisition rows with validated recovery-ledger adds.

    Ordinary rows are unchanged. Ledger adds are marked recovered_after_visibility_gap.
    """
    if not recovery_enabled():
        return list(ordinary_rows)

    name_map = name_map or {}
    source_label = source_label or {}
    tracked_ids = {str(i) for i in tracked_ids} if tracked_ids is not None else None
    out = []
    for row in ordinary_rows:
        r = dict(row)
        r.setdefault("recovered_after_visibility_gap", False)
        r.setdefault("kind", "ordinary")
        out.append(r)

    events = ledger_events if ledger_events is not None else load_ledger_events()
    for ev in events:
        if char_name and (ev.get("c") or "") != char_name:
            continue
        sign = int(ev.get("s") or 0)
        if acquisitions_only and sign <= 0:
            continue
        iid = str(ev.get("i") or "")
        if tracked_ids is not None and iid not in tracked_ids:
            continue
        out.append(
            {
                "date": ev.get("first_observed_date") or ev.get("d"),
                "sign": sign,
                "count": int(ev.get("n") or 0),
                "item_id": iid,
                "item_name": name_map.get(iid) or f"Item {iid}",
                "source": source_label.get(iid, ""),
                "recovered_after_visibility_gap": True,
                "kind": "recovered",
                "first_observed_date": ev.get("first_observed_date"),
                "last_reliable_date": ev.get("last_reliable_date"),
                "visibility_gap_start": ev.get("visibility_gap_start"),
                "visibility_episode_id": ev.get("visibility_episode_id"),
                "provenance": ev.get("provenance"),
                "subtype": ev.get("subtype"),
                "tooltip": recovery_attribution_tooltip(ev),
            }
        )

    out.sort(key=lambda r: (r.get("date") or "", int(r.get("sign") or 0), r.get("item_id") or ""))
    return out


def build_tracked_acquisition_rows_with_recovery(
    gear_events: list[dict],
    char_name: str,
    tracked_ids: set[str] | frozenset,
    name_map: dict | None = None,
    **kwargs,
) -> list[dict]:
    """Wrapper: ordinary tracked rows + recovery ledger tracked adds."""
    from gear_event_storage import build_tracked_gear_event_log_rows

    ordinary = build_tracked_gear_event_log_rows(
        gear_events, char_name, tracked_ids, name_map=name_map, **kwargs
    )
    base_dir = kwargs.get("base_dir") or "delta_snapshots"
    ledger = load_ledger_events(base_dir)
    return build_unified_acquisition_rows(
        ordinary_rows=ordinary,
        ledger_events=ledger,
        char_name=char_name,
        tracked_ids=tracked_ids,
        acquisitions_only=True,
        name_map=name_map or {},
        source_label=kwargs.get("source_label") or {},
    )


def recovered_adds_by_date(
    base_dir: str = "delta_snapshots",
    date_str: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Map character → recovered acquisition ledger rows for a date (for delta HTML)."""
    events = load_ledger_events(
        base_dir,
        start_date=date_str,
        end_date=date_str,
    )
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in events:
        if int(ev.get("s") or 0) <= 0:
            continue
        out[ev.get("c") or ""].append(ev)
    return dict(out)
