# Rollback instructions

Recovery is supplemental. Gear shards are never rewritten by this feature.

## Disable without deleting files

```bash
python scripts/backfill_visibility_recovery.py --disable-ledger
# or
set MAGELO_VISIBILITY_RECOVERY=0
```

HTML generators skip ledger merges when disabled.

## Re-enable

```bash
python scripts/backfill_visibility_recovery.py --enable-ledger
```

## Remove persisted recovery artifacts

```bash
# PowerShell
Remove-Item -Recurse -Force delta_snapshots/recovery_ledger
Remove-Item -Recurse -Force delta_snapshots/visibility_state
```

Ordinary acquisition displays revert to pre-feature behavior. Inventory reconstruction is unaffected.
