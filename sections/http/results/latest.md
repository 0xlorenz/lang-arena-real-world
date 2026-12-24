# lang-arena-real-world — HTTP/2+TLS Real-World Website Leaderboard

- **Updated:** 2026-12-24T15:46:24Z
- **Transport:** HTTPS with HTTP/2+ (`h2` ALPN verified on every request)
- **Workload:** Unified mixed production traffic (45% Storefront HTML+DB+gzip, 20% Catalog JSON+DB+gzip, 15% Cart Quote JSON, 10% JWT Account Orders+gzip, 10% JWT ACID Checkout)
- **Load Generator:** `grafana/k6` (64 concurrent VUs, 4s warmup + 15s measured)
- **Container Limits:** `4` CPUs, `1g` RAM (PostgreSQL 17 on tmpfs with `synchronous_commit=on`)
- **Final Score:** `50% Mixed RPS` + `10% p95 Tail Latency` + `25% Gzip Size (HTML+JSON)` + `10% Peak RSS Memory` + `5% Lines of Code (SLOC)`

## Overall Leaderboard

| Rank | Entry | Stack | **Final** | **Mixed RPS (50%)** | p50 | **p95 (10%)** | p99 | **Peak RSS (10%)** | **SLOC (5%)** | **Gzip (25%)** | CPU | Startup |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | **valk** | valk:http (HTTP/2+TLS) + valk-web + valk-jwt + valk-postgres + valk:template | **93.5** | **6948/s** | 8.75 ms | **19.01 ms** | 24.68 ms | **48.5 MB** | 812 | 3,130 B | 44% | 6 ms |
| 2 | **rust** | ntex 4 (HTTP/2+TLS) + jsonwebtoken + tokio-postgres + askama | **91.2** | **6733/s** | 8.58 ms | **21.19 ms** | 29.07 ms | **22.6 MB** | 907 | 3,858 B | 58% | 35 ms |
| 3 | **go** | net/http (HTTP/2+TLS) + golang-jwt/v5 + pgx/v5 + jet/v6 | **84.8** | **6089/s** | 9.77 ms | **22.08 ms** | 28.39 ms | **95.1 MB** | 816 | 2,985 B | 128% | 7 ms |

_Note: **Gzip** — lower byte size is better (compressed HTML + JSON using each server's default compression level)._

## Score Breakdown & Packaging

| Entry | RPS Score | p95 Score | Mem Score | LOC Score | Gzip Score | HTML gz | JSON gz | Code SLOC | Tpl SLOC | Total SLOC | Err % | Transfer | Image Size |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| valk | 100.0 | 100.0 | 46.7 | 100.0 | 95.4 | 1,987 B | 1,143 B | 723 | 89 | **812** | 0.00% | 142.2 MB | 87.3 MB |
| rust | 96.9 | 89.7 | 100.0 | 89.5 | 77.4 | 2,433 B | 1,425 B | 818 | 89 | **907** | 0.00% | 154.0 MB | 86.5 MB |
| go | 87.6 | 86.1 | 23.8 | 99.5 | 100.0 | 1,898 B | 1,087 B | 727 | 89 | **816** | 0.00% | 110.0 MB | 92.8 MB |
