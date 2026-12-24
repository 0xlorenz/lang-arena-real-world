# Results

Benchmark scores are persisted directly in this repository so individual language runs can be committed, shared, and displayed in the web dashboard (`web/`):

- `scores/<entry>.json` — Raw throughput, latency, resource usage, and SLOC metrics for each language entry (updated whenever you run `--entries <entry>` or `run-all`).
- `latest.json` — Merged and normalized leaderboard recomputed across all stored `scores/*.json` files.
- `latest.md` — Markdown leaderboard report generated from `latest.json`.
