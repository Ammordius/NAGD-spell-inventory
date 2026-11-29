# Regression test results

Command:

```bash
python -m unittest tests.test_visibility_recovery tests.test_visibility_lifecycle_multiprocess tests.test_gear_event_storage tests.test_char_timeline_reconstruction tests.test_item_timeline_reconstruction tests.test_delta_history_gear_path tests.test_unique_loot_reacquire tests.test_delta_baseline_transition
```

Result: **117 tests OK (1 skipped)**

## Skipped test

`tests.test_gear_event_storage.TestBackfillParity.test_backfill_parity_sample` skips when legacy `delta_daily_*.json.gz` files are absent from the repo (archived offline; `gear_events` is the canonical history store).

## New coverage

- `tests.test_visibility_lifecycle_multiprocess` — multi-process Day1–7 lifecycle, incomplete dump, missing calendar date, interrupt durability.

## Ordinary stream / inventory equivalence

See `ordinary_stream_equivalence.json`: gear_events load identical with recovery enabled vs disabled; recovery ledger is attribution-only and does not rewrite shards.
