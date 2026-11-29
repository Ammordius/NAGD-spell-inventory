# CI persistence and privacy audit

Workflow: `.github/workflows/daily-update.yml`

## Persistence across independent Actions runs

- `visibility_state/` and `recovery_ledger/` are `git add`ed with `gear_events/` in the commit step.
- Survives checkout on the next scheduled run via the repository (not Actions cache).
- **Pass** for cross-run survival of state/ledger when the commit+push succeeds.

## Consistency with gear events

- Generator order: append gear events, then `process_visibility_day` (ledger then state).
- Visibility unexpected failures now `sys.exit(1)` so the commit step does not run after a failed recovery update.
- Incomplete dumps fail-closed without advancing visibility state (warning only).
- Single git commit stages gear + visibility_state + recovery_ledger together.

## Concurrency

- `concurrency.group: update-spell-inventory` with `cancel-in-progress: true`.
- Overlapping runs cancel earlier jobs; risk window is mid-push cancel leaving remote without the new commit (workspace-only). Next run re-checkouts HEAD and reprocesses — acceptable if same-day reprocess is idempotent (ledger event ids + episode replace).
- No concurrent writers on the same runner tree.

## Pages publish / privacy

- **Remediated:** `visibility_state` is **not** copied to `deploy/`. Frozen inventories of currently anonymous characters are not a public Pages artifact.
- `recovery_ledger` **is** published (required by char/item/delta-history client views for ‡ attribution). Contains character name, item id, counts, attribution dates, provenance — not full frozen inventories.
- Repo may still contain `visibility_state` in git history if committed; Pages exposure was the acute privacy hole and is closed.

## Verdict

| Check | Result |
|-------|--------|
| State survives independent CI runs | PASS (via git) |
| State/ledger committed with gear | PASS |
| Concurrency overwrite of newer state | PASS with documented cancel window |
| Failed ingestion commits partial recovery | PASS after fail-hard fix |
| visibility_state not on Pages | PASS (remediated) |
| Frozen inventories not a new public endpoint | PASS |
| Public recovery attribution only | PASS |
