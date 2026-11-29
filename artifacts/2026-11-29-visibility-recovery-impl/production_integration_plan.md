# Production integration plan (post-review)

1. Independent review of this artifact packet and GO/NO-GO below.
2. Commit code + initial `visibility_state/` + `recovery_ledger/` on a review branch (not force-push; no Pages deploy until approved).
3. Confirm CI `daily-update.yml` stages visibility_state and recovery_ledger with gear_events.
4. Confirm Pages deploy copies both directories.
5. First production CI run: verify `process_visibility_day` logs transitions; confirm incomplete-dump fail-closed.
6. Spot-check char.html tracked timeline for `‡` markers on known restoration dates.
7. Do **not** enable era-1 recovery until `baseline_master_2024-01-14.json.gz` is independently verified against Magelo.
8. Keep historical AA leaderboard backfill disabled.
