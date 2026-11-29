# Phase 0 — Audit correction

Prior Nov 29 audit counts are **not** ground truth. Corrected era-2 replay (`scripts/backfill_visibility_recovery.py --dry-run`) produced:

| Metric | Prior audit | Corrected |
|--------|-------------|-----------|
| Visibility episodes | 1874 | 1874 |
| Recovered-change episodes | 127 | 571 (86 gap + 485 mixed) |
| Pure visibility restorations | 0 | 0 |
| Quarantined | (mixed+open) | 41 |
| Identity-breakpoint quarantines | 0 (missed) | 31 |
| Sparse-restore quarantines | 0 | 10 |
| Mixed recovered | 0 (rejected) | 485 |
| Open gaps seeded | 1090 | 1090 |
| Recoverable add units (credited) | 2331 | 5285 |
| Recoverable remove units | 6478 | 5643 |
| Tracked loot add units | 399 | 478 |

## Root causes (evidence)

1. **Delete/recreate misclassified as visibility recovery.** Vivacious `f:del` on `2026-02-24` then 168→6 items; 31/127 prior closed gaps had `del`/`new` in-window. Now quarantined as `identity_breakpoint_del_or_new`.
2. **Zero identical restorations** remain real for this cohort: composition always drifts; classifier requires exact count maps.
3. **Mixed `v:1` rows** cannot come from live `compare_inventories` (presence XOR). They match cumulative-delta tagging. Absolute pre→post holdings recover them as `mis_tagged_v1` attribution-only (inventory already applied via shards).
4. **Era-1 baseline** still missing from git; local `character/1_14_24.txt` + `inventory/1_14_24.txt` exist for candidate materialization only. Recovery scoped to `2026-02-09`.
5. **Duplicate policy** replaced “later ordinary add ⇒ suppress” with chronological count-transition credit.

## Magelo export

Character TSV has no anonymous flag; absence is inferred from inventory/character presence XOR.
