# Remediation / validation diff summary (local only — not pushed)

## Code

- `visibility_recovery.py`
  - Persist recovery ledger **before** visibility_state save (interrupt durability).
  - `recovery_attribution_tooltip()` distinguishes gap vs mistag; unified merge uses it.
- `generate_spell_page.py`
  - Visibility update failures `sys.exit(1)` (no silent gear commit without recovery).
  - Daily delta: suppress double-count of visibility dump adds vs recovered ‡; provenance tooltips.
  - `char.html`: provenance tooltips; By Zone ‡ markers.
  - `item.html`: load recovery ledger; ownership log merges recovered adds with ‡.
  - `delta-history.html`: embed/load recovery; `buildRangeTrackedRows` merges range recovery.
- `.github/workflows/daily-update.yml`
  - Do **not** copy `visibility_state` to Pages deploy.
- `scripts/validate_visibility_recovery_live.py`
  - Removed `utcnow` attribution fallback when export stamp unknown.

## New validation scripts / tests

- `scripts/audit_recovery_attribution.py`
- `scripts/reconcile_visibility_backfill.py` (`--dual-replay`)
- `scripts/validate_recovery_consumers.py`
- `tests/test_visibility_lifecycle_multiprocess.py`

## Artifacts

See this directory and `review_packet.zip`.
