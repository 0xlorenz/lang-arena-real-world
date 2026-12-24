# lang-arena-real-world — HTTP/2+TLS Real-World Website Leaderboard

- **Updated:** 2026-12-24T14:32:52Z
- **Transport:** HTTPS with HTTP/2+ (`h2` ALPN verified on every request)
- **Workload:** Unified mixed production traffic (45% Storefront HTML+DB+gzip, 20% Catalog JSON+DB+gzip, 15% Cart Quote JSON, 10% JWT Account Orders+gzip, 10% JWT ACID Checkout)
- **Load Generator:** `grafana/k6` (64 concurrent VUs, 4s warmup + 15s measured)
- **Container Limits:** `4` CPUs, `1g` RAM (PostgreSQL 17 on tmpfs with `synchronous_commit=on`)
- **Final Score:** `65% Mixed RPS` + `15% p95 Tail Latency` + `10% Peak RSS Memory` + `10% Lines of Code (SLOC)`

## Overall Leaderboard

| Rank | Entry | Stack | **Final** | **Mixed RPS (65%)** | p50 | **p95 (15%)** | p99 | **Peak RSS (10%)** | **SLOC (10%)** | CPU | Startup |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | **rust** | ntex 4 (HTTP/2+TLS) + jsonwebtoken + tokio-postgres + askama | **98.9** | **7329/s** | 8.00 ms | **19.13 ms** | 26.84 ms | **15.6 MB** | 906 | 60% | 30 ms |
| 2 | **valk** | valk:http (HTTP/2+TLS) + valk-web + valk-jwt + valk-postgres + valk:template | **88.3** | **6777/s** | 9.05 ms | **19.12 ms** | 24.16 ms | **48.0 MB** | 808 | 68% | 10 ms |
| 3 | **go** | net/http (HTTP/2+TLS) + golang-jwt/v5 + pgx/v5 + jet/v6 | **74.6** | **5757/s** | 10.19 ms | **23.97 ms** | 31.36 ms | **99.4 MB** | 809 | 110% | 13 ms |

## Score Breakdown & Packaging

| Entry | RPS Score | p95 Score | Memory Score | LOC Score | Code SLOC | Template SLOC | Total SLOC | Err % | Transfer | Image Size |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rust | 100.0 | 100.0 | 100.0 | 89.2 | 817 | 89 | **906** | 0.00% | 167.8 MB | 86.5 MB |
| valk | 92.5 | 100.0 | 32.5 | 100.0 | 719 | 89 | **808** | 0.00% | 133.4 MB | 87.4 MB |
| go | 78.6 | 79.8 | 15.7 | 99.9 | 720 | 89 | **809** | 0.00% | 104.5 MB | 92.4 MB |
