# Performance and storage

| Artifact | Approx size |
|----------|-------------|
| visibility_state | 3.9 MB |
| recovery_ledger | 0.22 MB |
| gear_events (unchanged) | 3.9 MB |

Historical replay runtime (local): ~30s.
Backfill write: ~30s.
Live validation (fetch+compare): ~60–120s.
Expected CI overhead: one gzip read/write of visibility_state + append ledger month shard per run (small vs gear shards).
