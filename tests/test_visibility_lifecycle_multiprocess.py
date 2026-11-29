"""Multi-process Day1–7 visibility lifecycle + interrupt durability tests.

Uses separate process invocations and persisted files under a temp tree.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_MAGELO_ROOT = Path(__file__).resolve().parents[1]
if str(_MAGELO_ROOT) not in sys.path:
    sys.path.insert(0, str(_MAGELO_ROOT))


WORKER = r'''
import json, os, sys
sys.path.insert(0, os.environ["MAGELO_ROOT"])
from visibility_recovery import (
    load_ledger_events, load_visibility_state, process_visibility_day, save_visibility_state
)

def inv(ids):
    return [{"slot_id": str(i), "item_id": str(x), "item_name": f"Item {x}"} for i, x in enumerate(ids, 1)]

cmd = json.loads(sys.argv[1])
base = cmd["base"]
os.makedirs(os.path.join(base, "gear_events"), exist_ok=True)
mf = os.path.join(base, "gear_events", "manifest.json")
if not os.path.isfile(mf):
    with open(mf, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "days": {}, "eras": []}, f)

mode = cmd.get("mode", "process")
if mode == "process":
    result = process_visibility_day(
        date_str=cmd["date"],
        previous_inventories=cmd.get("prev") or {},
        current_inventories=cmd.get("curr") or {},
        previous_char_data=cmd.get("prev_char") or {},
        current_char_data=cmd.get("curr_char") or {},
        base_dir=base,
        baseline_date=cmd.get("baseline", "2026-02-09"),
        gear_events_for_credit=cmd.get("gear_for_credit") or [],
        source_provenance=cmd.get("source", "test"),
    )
    # Optional interrupt simulation hooks via env
    cut = os.environ.get("VIS_INTERRUPT", "")
    if cut == "after_ledger_before_state":
        # process_visibility_day now writes ledger then state atomically as one call;
        # simulate crash-after-ledger by rewriting state back to pre-call snapshot.
        pre = cmd.get("pre_state")
        if pre is not None:
            save_visibility_state(pre, base)
            print(json.dumps({"interrupted": True, "cut": cut, "ledger_events": result.get("ledger_events")}))
            sys.exit(0)
    print(json.dumps({
        "skipped": result.get("skipped"),
        "fail_closed": result.get("fail_closed"),
        "reason": result.get("reason"),
        "ledger_events": result.get("ledger_events") or [],
        "transitions": result.get("transitions") or [],
    }))
elif mode == "snapshot_state":
    print(json.dumps(load_visibility_state(base)))
elif mode == "read_ledger":
    print(json.dumps(load_ledger_events(base)))
else:
    raise SystemExit(f"unknown mode {mode}")
'''


def _run_worker(base: str, payload: dict, env_extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env["MAGELO_ROOT"] = str(_MAGELO_ROOT)
    if env_extra:
        env.update(env_extra)
    # Convert inventories keys — already plain dicts of lists
    proc = subprocess.run(
        [sys.executable, "-c", WORKER, json.dumps(payload)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_MAGELO_ROOT),
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"worker failed rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
    line = proc.stdout.strip().splitlines()[-1]
    return json.loads(line)


def _inv_map(char: str, items: list[str]) -> dict:
    rows = [
        {"slot_id": str(i), "item_id": str(x), "item_name": f"Item {x}"}
        for i, x in enumerate(items, 1)
    ]
    return {char: rows}


class TestMultiprocessVisibilityLifecycle(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="vis_life_")
        self.base = os.path.join(self.td, "delta_snapshots")
        os.makedirs(self.base)

    def _process(self, date, prev, curr, **kwargs):
        payload = {
            "mode": "process",
            "base": self.base,
            "date": date,
            "prev": prev,
            "curr": curr,
            **kwargs,
        }
        return _run_worker(self.base, payload)

    def test_day1_to_day7_lifecycle(self):
        char = "Alice"
        # Day 1: visible A,B,C
        r1 = self._process(
            "2026-06-01",
            {},
            _inv_map(char, ["A", "B", "C"]),
            curr_char={char: {"id": "1", "aa_unspent": 10, "aa_spent": 0}},
        )
        self.assertFalse(r1.get("fail_closed"))
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        self.assertEqual(st["characters"][char]["observation_state"], "visible")

        # Day 2: hidden
        r2 = self._process(
            "2026-06-02",
            _inv_map(char, ["A", "B", "C"]),
            {},
            prev_char={char: {"id": "1", "aa_unspent": 10, "aa_spent": 0}},
        )
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        self.assertEqual(st["characters"][char]["observation_state"], "hidden")
        frozen = st["characters"][char]["last_reliable_inventory"]
        self.assertEqual(frozen.get("A"), 1)
        self.assertEqual(frozen.get("B"), 1)
        self.assertEqual(frozen.get("C"), 1)

        # Day 3: still hidden — freeze preserved across process restart
        self._process("2026-06-03", {}, {})
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        self.assertEqual(st["characters"][char]["observation_state"], "hidden")
        self.assertEqual(st["characters"][char]["last_reliable_inventory"], frozen)

        # Day 4: visible A,B,D,E — D,E credit once; C removal
        r4 = self._process(
            "2026-06-04",
            {},
            _inv_map(char, ["A", "B", "D", "E"]),
            curr_char={char: {"id": "1", "aa_unspent": 10, "aa_spent": 0}},
        )
        adds = {
            e["i"]: e["n"]
            for e in r4["ledger_events"]
            if e.get("c") == char and int(e.get("s") or 0) > 0
        }
        rems = {
            e["i"]: e["n"]
            for e in r4["ledger_events"]
            if e.get("c") == char and int(e.get("s") or 0) < 0
        }
        self.assertEqual(adds.get("D"), 1)
        self.assertEqual(adds.get("E"), 1)
        self.assertNotIn("A", adds)
        self.assertNotIn("B", adds)
        self.assertEqual(rems.get("C"), 1)

        # Day 5: visible acquire F — ordinary path, no recovery ledger for F
        r5 = self._process(
            "2026-06-05",
            _inv_map(char, ["A", "B", "D", "E"]),
            _inv_map(char, ["A", "B", "D", "E", "F"]),
            curr_char={char: {"id": "1"}},
            prev_char={char: {"id": "1"}},
        )
        self.assertEqual(r5["ledger_events"], [])
        # F is ordinary visible→visible; recovery ledger silent (OK)

        # Day 6: hidden again
        self._process(
            "2026-06-06",
            _inv_map(char, ["A", "B", "D", "E", "F"]),
            {},
        )
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        self.assertEqual(st["characters"][char]["observation_state"], "hidden")

        # Day 7: visible unchanged inventory — no acquisitions
        r7 = self._process(
            "2026-06-07",
            {},
            _inv_map(char, ["A", "B", "D", "E", "F"]),
            curr_char={char: {"id": "1"}},
        )
        self.assertEqual(
            [e for e in r7["ledger_events"] if int(e.get("s") or 0) > 0],
            [],
        )

        # Reprocess Day 4 with same restore inventories should not duplicate
        # (character already visible; simulate by processing 06-04 again while visible
        # with same inventory — should be visible→visible, no new ledger)
        before = _run_worker(self.base, {"mode": "read_ledger", "base": self.base})
        ids_before = {e["id"] for e in before}
        # Force re-run of restore day by temporarily setting state back to hidden
        # with Day-4 episode freeze, then reprocess Day 4
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        row = st["characters"][char]
        row["observation_state"] = "hidden"
        row["last_reliable_inventory"] = {"A": 1, "B": 1, "C": 1}
        row["visibility_gap_start"] = "2026-06-02"
        # Keep same episode id from earlier if present
        from visibility_recovery import save_visibility_state, make_episode_id

        if not row.get("visibility_episode_id"):
            row["visibility_episode_id"] = make_episode_id(char, "2026-06-02", "2026-02-09")
        st["characters"][char] = row
        save_visibility_state(st, self.base)
        r4b = self._process(
            "2026-06-04",
            {},
            _inv_map(char, ["A", "B", "D", "E"]),
            curr_char={char: {"id": "1"}},
        )
        after = _run_worker(self.base, {"mode": "read_ledger", "base": self.base})
        ids_after = {e["id"] for e in after}
        # Idempotent: no new ids beyond the Day4 episode set
        self.assertEqual(ids_after, ids_before | {e["id"] for e in r4b["ledger_events"]})
        # Counts for D/E still exactly once each in ledger for this char
        d_adds = [
            e
            for e in after
            if e.get("c") == char and e.get("i") == "D" and int(e.get("s") or 0) > 0
        ]
        e_adds = [
            e
            for e in after
            if e.get("c") == char and e.get("i") == "E" and int(e.get("s") or 0) > 0
        ]
        self.assertEqual(len(d_adds), 1)
        self.assertEqual(len(e_adds), 1)

    def test_incomplete_dump_fail_closed(self):
        prev = {f"C{i}": _inv_map(f"C{i}", ["100"])[f"C{i}"] for i in range(120)}
        r = self._process("2026-06-02", prev, {"C0": _inv_map("C0", ["100"])["C0"]})
        self.assertTrue(r.get("fail_closed"))
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        self.assertEqual(st.get("characters") or {}, {})

    def test_missing_calendar_date_not_anonymity(self):
        """A gap in calendar dates without dump pair does not flip visibility."""
        char = "Bob"
        self._process("2026-06-01", {}, _inv_map(char, ["A"]))
        # Jump to 06-05 with still-visible same inventory (no dumps for 02-04)
        self._process(
            "2026-06-05",
            _inv_map(char, ["A"]),
            _inv_map(char, ["A"]),
        )
        st = _run_worker(self.base, {"mode": "snapshot_state", "base": self.base})
        self.assertEqual(st["characters"][char]["observation_state"], "visible")
        led = _run_worker(self.base, {"mode": "read_ledger", "base": self.base})
        self.assertEqual(led, [])


class TestInterruptDurability(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="vis_int_")
        self.base = os.path.join(self.td, "delta_snapshots")
        os.makedirs(self.base)

    def test_ledger_before_state_survives_interrupted_state_write(self):
        """If state write is rolled back after ledger persist, restart still credits once."""
        from visibility_recovery import (
            load_ledger_events,
            load_visibility_state,
            process_visibility_day,
            save_visibility_state,
        )

        def inv(ids):
            return [
                {"slot_id": str(i), "item_id": str(x), "item_name": f"Item {x}"}
                for i, x in enumerate(ids, 1)
            ]

        os.makedirs(os.path.join(self.base, "gear_events"))
        with open(
            os.path.join(self.base, "gear_events", "manifest.json"), "w", encoding="utf-8"
        ) as f:
            json.dump({"version": 1, "days": {}, "eras": []}, f)

        # Seed hidden state
        process_visibility_day(
            date_str="2026-06-02",
            previous_inventories={"Alice": inv(["A", "B"])},
            current_inventories={},
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        pre = load_visibility_state(self.base)
        self.assertEqual(pre["characters"]["Alice"]["observation_state"], "hidden")

        # Restore day — then simulate crash by restoring pre-state after successful call
        # (ledger already written first inside process_visibility_day)
        result = process_visibility_day(
            date_str="2026-06-04",
            previous_inventories={},
            current_inventories={"Alice": inv(["A", "B", "D"])},
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        self.assertTrue(any(e.get("i") == "D" for e in result["ledger_events"]))
        # Simulate: state write never landed
        save_visibility_state(pre, self.base)
        self.assertEqual(
            load_visibility_state(self.base)["characters"]["Alice"]["observation_state"],
            "hidden",
        )
        led1 = load_ledger_events(self.base)
        self.assertTrue(any(e.get("i") == "D" for e in led1))

        # Restart: reprocess restore — idempotent, still one D credit
        result2 = process_visibility_day(
            date_str="2026-06-04",
            previous_inventories={},
            current_inventories={"Alice": inv(["A", "B", "D"])},
            base_dir=self.base,
            baseline_date="2026-02-09",
        )
        led2 = load_ledger_events(self.base)
        d_rows = [e for e in led2 if e.get("i") == "D" and int(e.get("s") or 0) > 0]
        self.assertEqual(len(d_rows), 1)
        self.assertEqual(
            load_visibility_state(self.base)["characters"]["Alice"]["observation_state"],
            "visible",
        )


if __name__ == "__main__":
    unittest.main()
