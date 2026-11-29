"""Regression tests for visibility_state and recovery ledger."""

from __future__ import annotations

import gzip
import json
import os
import sys
import tempfile
import unittest

_MAGELO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _MAGELO_ROOT not in sys.path:
    sys.path.insert(0, _MAGELO_ROOT)

from visibility_recovery import (  # noqa: E402
    append_ledger_events,
    build_ledger_rows_from_net,
    build_unified_acquisition_rows,
    chronological_credit_decisions,
    classify_gap_reappearance,
    diff_counts,
    disable_recovery_ledger,
    enable_recovery_ledger,
    load_ledger_events,
    load_visibility_state,
    make_episode_id,
    make_ledger_event_id,
    normalize_item_map,
    process_visibility_day,
    recovery_enabled,
    save_visibility_state,
)


def _inv(rows):
    return [{"slot_id": str(i), "item_id": str(iid), "item_name": f"Item {iid}"} for i, iid in enumerate(rows, 1)]


class TestNormalizeAndDiff(unittest.TestCase):
    def test_slot_move_invisible(self):
        before = {"100": 1, "200": 1}
        after = {"100": 1, "200": 1}
        added, removed = diff_counts(before, after)
        self.assertEqual(added, {})
        self.assertEqual(removed, {})

    def test_multi_copy(self):
        added, removed = diff_counts({"100": 1}, {"100": 3})
        self.assertEqual(added, {"100": 2})
        self.assertEqual(removed, {})


class TestClassify(unittest.TestCase):
    def test_unchanged_gap(self):
        inv = {"100": 2, "200": 1}
        cls, added, removed, reason = classify_gap_reappearance(inv, inv)
        self.assertEqual(cls, "visibility_only")
        self.assertEqual(added, {})
        self.assertEqual(removed, {})
        self.assertIsNone(reason)

    def test_recovered_adds(self):
        cls, added, removed, _ = classify_gap_reappearance({"100": 1}, {"100": 1, "200": 2})
        self.assertEqual(cls, "recovered_change")
        self.assertEqual(added, {"200": 2})
        self.assertEqual(removed, {})

    def test_mixed_adds_removes(self):
        cls, added, removed, _ = classify_gap_reappearance(
            {"100": 1, "200": 1}, {"100": 1, "300": 1}
        )
        self.assertEqual(cls, "recovered_change")
        self.assertEqual(added, {"300": 1})
        self.assertEqual(removed, {"200": 1})

    def test_identity_breakpoint_quarantine(self):
        cls, _, _, reason = classify_gap_reappearance(
            {"100": 50},
            {"100": 1},
            identity_breakpoint=True,
        )
        self.assertEqual(cls, "quarantined")
        self.assertEqual(reason, "identity_breakpoint_del_or_new")

    def test_sparse_restore_quarantine(self):
        prior = {str(i): 1 for i in range(50)}
        restored = {"1": 1, "2": 1}
        cls, _, _, reason = classify_gap_reappearance(prior, restored)
        self.assertEqual(cls, "quarantined")
        self.assertEqual(reason, "incomplete_or_sparse_restore")

    def test_initial_observation(self):
        cls, added, removed, reason = classify_gap_reappearance(None, {"100": 1})
        self.assertEqual(cls, "initial_observation")
        self.assertEqual(added, {"100": 1})


class TestDuplicateCredit(unittest.TestCase):
    def test_reacquire_after_removal_allowed(self):
        # Holding left then returned via ordinary add after restore — recovery still credits gap gain
        events = [
            {"c": "Alice", "i": "100", "d": "2026-03-01", "s": 1, "n": 1, "v": 1},
            {"c": "Alice", "i": "100", "d": "2026-03-10", "s": -1, "n": 1, "v": 0},
            {"c": "Alice", "i": "100", "d": "2026-03-20", "s": 1, "n": 1, "v": 0},
        ]
        decision = chronological_credit_decisions(
            char_name="Alice",
            item_id="100",
            proposed_count=1,
            restoration_date="2026-03-01",
            last_reliable_count=0,
            restored_count=1,
            gear_events=events,
        )
        self.assertTrue(decision["credit"])
        self.assertEqual(decision["credited_count"], 1)

    def test_restore_without_gain_suppressed(self):
        decision = chronological_credit_decisions(
            char_name="Alice",
            item_id="100",
            proposed_count=1,
            restoration_date="2026-03-01",
            last_reliable_count=1,
            restored_count=1,
            gear_events=[],
        )
        self.assertFalse(decision["credit"])


class TestVisibilityStateTransitions(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.base = os.path.join(self.td, "delta_snapshots")
        os.makedirs(self.base)
        os.makedirs(os.path.join(self.base, "gear_events"))
        with open(os.path.join(self.base, "gear_events", "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "days": {}, "eras": []}, f)

    def test_visible_to_hidden_to_visible_recovery(self):
        prev = {"Alice": _inv(["100", "200"])}
        # Day 1: disappear
        r1 = process_visibility_day(
            date_str="2026-06-02",
            previous_inventories=prev,
            current_inventories={},
            previous_char_data={"Alice": {"id": "1", "aa_unspent": 10, "aa_spent": 0}},
            current_char_data={},
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        self.assertFalse(r1.get("skipped"))
        state = load_visibility_state(self.base)
        self.assertEqual(state["characters"]["Alice"]["observation_state"], "hidden")
        self.assertEqual(
            normalize_item_map(state["characters"]["Alice"]["last_reliable_inventory"]),
            {"100": 1, "200": 1},
        )

        # Day 2: still hidden — freeze preserved
        r2 = process_visibility_day(
            date_str="2026-06-03",
            previous_inventories={},
            current_inventories={},
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        state = load_visibility_state(self.base)
        self.assertEqual(state["characters"]["Alice"]["observation_state"], "hidden")
        self.assertEqual(
            normalize_item_map(state["characters"]["Alice"]["last_reliable_inventory"]),
            {"100": 1, "200": 1},
        )

        # Day 3: restore with new item
        curr = {"Alice": _inv(["100", "200", "300"])}
        r3 = process_visibility_day(
            date_str="2026-06-04",
            previous_inventories={},
            current_inventories=curr,
            previous_char_data={},
            current_char_data={"Alice": {"id": "1", "aa_unspent": 12, "aa_spent": 0}},
            base_dir=self.base,
            baseline_date="2026-02-09",
            gear_events_for_credit=[],
        )
        self.assertTrue(any(e.get("i") == "300" and e.get("s") == 1 for e in r3["ledger_events"]))
        state = load_visibility_state(self.base)
        self.assertEqual(state["characters"]["Alice"]["observation_state"], "visible")
        ledger = load_ledger_events(self.base)
        self.assertTrue(any(e.get("i") == "300" for e in ledger))

    def test_incomplete_dump_fail_closed(self):
        prev = {f"C{i}": _inv(["100"]) for i in range(120)}
        r = process_visibility_day(
            date_str="2026-06-02",
            previous_inventories=prev,
            current_inventories={"C0": _inv(["100"])},
            base_dir=self.base,
        )
        self.assertTrue(r.get("fail_closed"))
        state = load_visibility_state(self.base)
        self.assertEqual(state.get("characters"), {})

    def test_ordinary_visible_to_visible(self):
        prev = {"Alice": _inv(["100"])}
        curr = {"Alice": _inv(["100", "200"])}
        process_visibility_day(
            date_str="2026-06-02",
            previous_inventories=prev,
            current_inventories=curr,
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        state = load_visibility_state(self.base)
        self.assertEqual(state["characters"]["Alice"]["observation_state"], "visible")
        self.assertEqual(load_ledger_events(self.base), [])

    def test_first_observation(self):
        process_visibility_day(
            date_str="2026-06-02",
            previous_inventories={},
            current_inventories={"NewToon": _inv(["100"])},
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        state = load_visibility_state(self.base)
        self.assertEqual(state["characters"]["NewToon"]["observation_state"], "visible")
        self.assertEqual(load_ledger_events(self.base), [])


class TestLedgerIdempotency(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.base = os.path.join(self.td, "delta_snapshots")
        os.makedirs(self.base)

    def test_deterministic_ids_and_rerun(self):
        ep = make_episode_id("Alice", "2026-06-01", "2026-02-09")
        rows = build_ledger_rows_from_net(
            char_name="Alice",
            episode_id=ep,
            first_observed_date="2026-06-05",
            last_reliable_date="2026-05-31",
            visibility_gap_start="2026-06-01",
            net_added={"100": 1},
            net_removed={},
            provenance="test",
        )
        self.assertEqual(len(rows), 1)
        eid = make_ledger_event_id(ep, "Alice", "100", 1, 1, "2026-06-05")
        self.assertEqual(rows[0]["id"], eid)
        append_ledger_events(rows, self.base, replace_episode_ids={ep})
        append_ledger_events(rows, self.base, replace_episode_ids={ep})
        loaded = load_ledger_events(self.base)
        self.assertEqual(len(loaded), 1)

    def test_rollback_disable(self):
        ep = make_episode_id("Alice", "2026-06-01", "2026-02-09")
        rows = build_ledger_rows_from_net(
            char_name="Alice",
            episode_id=ep,
            first_observed_date="2026-06-05",
            last_reliable_date="2026-05-31",
            visibility_gap_start="2026-06-01",
            net_added={"100": 1},
            net_removed={},
            provenance="test",
        )
        append_ledger_events(rows, self.base)
        disable_recovery_ledger(self.base)
        self.assertEqual(load_ledger_events(self.base), [])
        enable_recovery_ledger(self.base)
        self.assertEqual(len(load_ledger_events(self.base)), 1)


class TestUnifiedAcquisition(unittest.TestCase):
    def test_merge_preserves_ordinary(self):
        ordinary = [
            {"date": "2026-06-01", "sign": 1, "count": 1, "item_id": "100", "item_name": "A"}
        ]
        ledger = [
            {
                "c": "Alice",
                "i": "200",
                "s": 1,
                "n": 1,
                "first_observed_date": "2026-06-05",
                "visibility_gap_start": "2026-06-02",
                "provenance": "test",
            }
        ]
        merged = build_unified_acquisition_rows(
            ordinary_rows=ordinary,
            ledger_events=ledger,
            char_name="Alice",
            tracked_ids={"100", "200"},
        )
        self.assertEqual(len(merged), 2)
        self.assertFalse(merged[0]["recovered_after_visibility_gap"])
        self.assertTrue(merged[1]["recovered_after_visibility_gap"])


class TestAaPlaceholder(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.base = os.path.join(self.td, "delta_snapshots")
        os.makedirs(self.base)
        os.makedirs(os.path.join(self.base, "gear_events"))
        with open(os.path.join(self.base, "gear_events", "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "days": {"2026-06-01": {}}, "eras": []}, f)

    def test_aa_gap_while_present(self):
        inv = {"Alice": _inv(["100"])}
        process_visibility_day(
            date_str="2026-06-01",
            previous_inventories=inv,
            current_inventories=inv,
            previous_char_data={"Alice": {"aa_unspent": 100, "aa_spent": 0}},
            current_char_data={"Alice": {"aa_unspent": 0, "aa_spent": 0}},
            base_dir=self.base,
        )
        state = load_visibility_state(self.base)
        self.assertEqual(state["characters"]["Alice"]["last_reliable_aa"], 100)
        self.assertEqual(state["characters"]["Alice"]["aa_gap_start"], "2026-06-01")


class TestEnvDisable(unittest.TestCase):
    def test_env_flag(self):
        old = os.environ.get("MAGELO_VISIBILITY_RECOVERY")
        try:
            os.environ["MAGELO_VISIBILITY_RECOVERY"] = "0"
            self.assertFalse(recovery_enabled())
            os.environ["MAGELO_VISIBILITY_RECOVERY"] = "1"
            self.assertTrue(recovery_enabled())
        finally:
            if old is None:
                os.environ.pop("MAGELO_VISIBILITY_RECOVERY", None)
            else:
                os.environ["MAGELO_VISIBILITY_RECOVERY"] = old


if __name__ == "__main__":
    unittest.main()
