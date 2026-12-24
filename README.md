# lang-arena-real-world

A multi-language benchmark arena focused on **real-world application code** rather than micro-benchmarks or heavily "benchmaxxed" synthetic implementations.

Every entry is Dockerized, runs under fixed CPU and memory limits, passes an automated correctness & security test suite before being timed, and must follow strict section rules (such as using pre-existing, feature-complete libraries rather than hand-rolled protocol parsers). Entries are scored on **throughput, tail latency, memory, gzip compression size (95%)** and **lines of code / conciseness (5%, excluding external libraries)**.

## Philosophy

Traditional language benchmarks often reward tricks you would never ship in production: custom raw-socket HTTP parsers, hardcoded byte-slice responses, skipping HTML escaping, or caching database queries in memory.

**lang-arena-real-world** measures how languages and their real ecosystems perform when building realistic services:

- **Pre-existing, feature-complete libraries only** — real HTTP servers, routers, JSON libraries, database drivers/pools, and template engines with layouts & auto-escaping.
- **Correctness first** — every entry must pass a strict functional, transactional rollback, and XSS-escaping test suite before benchmarking begins.
- **Reproducible isolation** — every entry runs inside Docker with fixed CPU/memory limits against the same PostgreSQL dataset.
- **Weighted composite scoring** — unified mixed HTTP/2+TLS traffic scored across throughput (50%), gzip compression size (25%), p95 tail latency (10%), peak RSS memory (10%), and conciseness / SLOC (5%, libraries excluded).

## HTTP Benchmark Scores

<!-- SCORES:HTTP:START -->
_Updated 2026-12-24 — Unified mixed production traffic over **HTTPS / HTTP/2** (`4` CPUs, `1g` RAM, 64 concurrent VUs, 15s via `k6`): 45% Storefront HTML+DB+gzip, 20% Catalog JSON+DB+gzip, 15% Cart Quote, 10% JWT Account Orders, 10% JWT ACID Checkout._

| Rank | Entry | Stack | **Final** | **Mixed RPS (50%)** | p50 | **p95 (10%)** | p99 | **Peak RSS (10%)** | **SLOC (5%)** | **Gzip (25%)** | CPU | Startup |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | **valk** | valk:http (HTTP/2+TLS) + valk-web + valk-jwt + valk-postgres + valk:template | **93.5** | **6948/s** | 8.75 ms | **19.01 ms** | 24.68 ms | **48.5 MB** | 812 | 3,130 B | 44% | 6 ms |
| 2 | **rust** | ntex 4 (HTTP/2+TLS) + jsonwebtoken + tokio-postgres + askama | **91.2** | **6733/s** | 8.58 ms | **21.19 ms** | 29.07 ms | **22.6 MB** | 907 | 3,858 B | 58% | 35 ms |
| 3 | **go** | net/http (HTTP/2+TLS) + golang-jwt/v5 + pgx/v5 + jet/v6 | **84.8** | **6089/s** | 9.77 ms | **22.08 ms** | 28.39 ms | **95.1 MB** | 816 | 2,985 B | 128% | 7 ms |

_Note: **Gzip** — lower byte size is better (compressed HTML + JSON using each server's default compression level)._
<!-- SCORES:HTTP:END -->

Full telemetry (latency p50/p95/p99, RSS memory, CPU, SLOC breakdown, and per-entry JSON) is stored in [`sections/http/results/`](sections/http/results/latest.md).

## Web Score Viewer

This repository includes a built-in web server to explore scores, scenario bar charts, SLOC breakdowns, and latency/memory telemetry in your browser:

```bash
python3 web/server.py
# Open http://localhost:3000
```

Scores are read live from `sections/*/results/latest.json` and `sections/*/results/scores/*.json`.

## Sections

| Section | Status | Description |
| :--- | :--- | :--- |
| [`sections/http`](sections/http/README.md) | Active | Full-stack HTTP server: REST routing, JSON request parsing, multi-table PostgreSQL transactions, complex 6-table analytical queries, and HTML template rendering with layouts. |
| [`sections/game-server`](sections/game-server/README.md) | Planned | Real-time multiplayer game server tick loop, networking, state synchronization, and spatial queries. |

## Initial Entries (`sections/http`)

| Language | HTTP / Middleware / Gzip | JSON | Auth (JWT) | Database | Templates |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Rust** | `ntex 4` (HTTP/2+TLS + `Compress` + `DefaultHeaders`) | `serde_json` | `jsonwebtoken` | `tokio-postgres` (pipelined) + `deadpool-postgres` | `askama` |
| **Go** | `net/http` (native HTTP/2+TLS + `compress/gzip`) | `goccy/go-json` | `golang-jwt/jwt/v5` | `pgx/v5/pgxpool` | `CloudyKit/jet/v6` |
| **Valk** | `valk:http` (native HTTP/2+TLS + `compress`) + `valk-web` | `valk:json` | `valk-jwt` | `valk-postgres` (`PipelinePool`) + `valk-sql` | `valk:template` |

## Languages Not Yet Included

Some languages we are tracking are not included yet because they are not feature-complete enough (in language/stdlib/ecosystem libraries such as HTTP servers, PostgreSQL drivers, JSON, and layout templates) to uphold the real-world rules:

- **[Goose](https://aardappel.github.io/goose/)** — Not yet feature-complete for full-stack real-world server benchmarks (missing production HTTP/Postgres/template library ecosystem).
- **[Blood](https://blood-lang.org)** — Not yet feature-complete for full-stack real-world server benchmarks (missing production HTTP/Postgres/template library ecosystem).

## Running Benchmarks & Persisting Scores

Prerequisites:
- Docker (runs PostgreSQL 17, entries, and `grafana/k6` HTTP/2 load generator)
- Python 3.10+ (stdlib only — zero `pip` packages needed)
- `openssl` & `curl` (for local TLS cert generation & HTTP/2 ALPN check)

```bash
# Verify + benchmark all entries, persist per-entry scores, and update latest.json + README.md
python3 sections/http/harness/arena.py run-all

# Benchmark a single language and merge its saved score into the repo leaderboard
python3 sections/http/harness/arena.py run-all --entries valk

# Quick run with shorter benchmark windows
python3 sections/http/harness/arena.py run-all --duration 5 --warmup 2

# Only run the correctness & XSS verification suite
python3 sections/http/harness/arena.py verify --entries rust,go,valk

# Re-measure SLOC and recompute merged leaderboard from stored results/scores/*.json
python3 sections/http/harness/arena.py recompute
```

Per-language scores are persisted to `sections/http/results/scores/<entry>.json`, and the merged leaderboard is saved to `sections/http/results/latest.json` and `sections/http/results/latest.md` so results can be committed and pushed directly to the repo.

## Rules

See [RULES.md](RULES.md) for global arena rules and each section's `RULES.md` (e.g., [sections/http/RULES.md](sections/http/RULES.md)) for section-specific constraints.

## License

[MIT](LICENSE)
