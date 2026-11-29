# Era-1 baseline integrity

- `delta_snapshots/baseline_master_2024-01-14.json.gz`: **missing** from git and working tree
- Local dated dumps present: `character/1_14_24.txt`, `inventory/1_14_24.txt` (and later 2024 dumps)
- Historical recovery **does not cross** the unverified era-1 boundary
- Candidate materialization from `1_14_24` is allowed for integrity experiments only; agreement between two reconstructors on the same events is not Magelo validation
