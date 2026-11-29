# Dry-run / write discrepancy reconciliation

## Metrics

| Metric | Phase-0 dry-run | Final `--write` | Fresh replay (now) |
|--------|-----------------|-----------------|--------------------|
| Recoverable acquisitions | 5285 | 5337 | 5337 |
| Tracked acquisitions | 478 | 479 | 479 |
| Ledger events | 8633 | 8660 | 8660 |
| Removals | 5643 | 5643 | 5643 |
| Recovered-change episodes | 571 | 571 | 571 |
| Mixed mistagged episodes | 485 | 485 | 485 |
| Quarantined | 41 | 41 | 41 |

Delta phase0 → final: **+52** acquisition units, **+1** tracked, **+27** ledger events.

## Event-level comparison (current code vs committed ledger)

Fresh `replay_visibility_history` matches the committed ledger **exactly**:

- Canonical ledger hash: `785620e94f5fc2aec5127006e6d0045a25b64dd7f50f5c89fa85101a301a1c6e`
- `only_fresh_count`: 0
- `only_committed_count`: 0
- Foreign episode ids: none

## Why phase0 differed

Phase0 retained **metrics only** (no event-level dry-run dump in the review zip). Episode taxonomy was already identical to final (571 / 485 / 41 / 5643 removals), so the drift is confined to **credited add units** under `credit_decisions` / chronological credit policy — not episode reclassification or unclean write merge.

Documented policy change in `phase0/audit_correction.md`: duplicate policy replaced “later ordinary add ⇒ suppress” with chronological count-transition credit. Phase0 dry-run under-credited relative to the final credit policy that produced the written ledger.

**Differing records:** cannot enumerate the exact 27 phase0-only/missing event rows because phase0 event dumps were not retained. The authoritative ledger is the final 8660-event set, reproduced bit-identically by current replay.

## Determinism

Two independent clean backfills into empty trees:

- Ledger hashes match
- Visibility state hashes match
- See `deterministic_replay_hashes.json`
