# Historical backfill summary

Command:

```bash
python scripts/backfill_visibility_recovery.py --write --artifact-dir artifacts/2026-11-29-visibility-recovery-impl/backfill
```

- Era baselines recovered: `2026-02-09` only
- Era-1 (`2024-01-14`) skipped — no verified `baseline_master_2024-01-14.json.gz` in git
- Abandoned dates skipped per `ABANDONED_DATES.txt`
- Visibility state characters: 38746 (1090 hidden open gaps)
- Ledger months written: 2026-02 … 2026-07, 2026-10
- Ledger events: 8660 (deterministic ids; re-run replaces by episode id)
- AA interval sidecar events: 29 (not leaderboard-eligible)

Quarantine reasons recorded in `backfill/quarantined_episodes.json`.
Open gaps: `backfill/open_gaps_seeded.json`.
