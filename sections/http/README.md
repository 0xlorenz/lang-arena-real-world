# HTTP Section Specification — Real-World Mixed Production Website

A realistic e-commerce storefront and API server backed by PostgreSQL (~128,420 rows across 7 normalized tables), benchmarked under **unified mixed production traffic** — HTML layout pages, complex 6-table DB queries, JWT-authenticated customer endpoints, multi-table ACID transactions, REST JSON pricing, security headers, Request ID propagation, and `gzip` response compression all running **concurrently**, just like a real server.

See [RULES.md](RULES.md) for the rules every entry must uphold.

## Mixed Production Traffic Profile (Single Unified Run)

Instead of isolated synthetic micro-tests, `wrk` drives all 5 real-world traffic classes **simultaneously** (64 concurrent connections, 4s warmup + 15s measured):

| Share | Endpoint | Features Exercised Simultaneously |
| ---: | :--- | :--- |
| **45%** | `GET /categories/:slug` | Live 6-table indexed + `LATERAL` PostgreSQL query → real `.html` layout + partials + auto-escaping + security headers + `gzip` compression |
| **20%** | `GET /api/categories/:slug/report` | Live 6-table indexed + `LATERAL` PostgreSQL query → JSON serialization + `gzip` compression |
| **15%** | `POST /api/cart/quote/:region` | Path/query routing + JSON body deserialization + validation + pricing math → JSON |
| **10%** | `GET /api/account/orders` | **HS256 JWT Bearer auth** + 5-table customer order history query → JSON + `gzip` |
| **10%** | `POST /api/orders` | **HS256 JWT Bearer auth** + JSON body + 4-table **ACID transaction** (`products` lookup + `orders` + `order_items` + `reviews`) |

## Scoring Formula (0–100)

| Component | Weight | Metric & Normalization |
| :--- | ---: | :--- |
| **Throughput** | **55%** | Mixed production traffic RPS (`100 × entry_rps / max_rps`; invalidated if error rate > 0.1%) |
| **Tail Latency** | **15%** | `p95` latency in ms (`100 × min_p95 / entry_p95`, lower is better) |
| **Gzip Compression Size** | **15%** | Compressed HTML + JSON byte size using server default level (`100 × min_gzip_bytes / entry_gzip_bytes`, lower is better) |
| **Peak Memory** | **10%** | Peak container RSS in MB (`100 × min_peak_rss / entry_peak_rss`, lower is better) |
| **Code Conciseness** | **5%** | SLOC excluding libraries, empty lines, comments, and bracket-only lines (`100 × min_sloc / entry_sloc`) |

## Environment Variables

Every entry container receives:
- `PORT` — HTTPS listening port (default `8443`, bind `0.0.0.0:$PORT`)
- `TLS_CERT` — Path to PEM TLS certificate (mounted at `/certs/cert.pem`)
- `TLS_KEY` — Path to PEM TLS private key (mounted at `/certs/key.pem`)
- `DATABASE_URL` — PostgreSQL connection string
- `JWT_SECRET` — HS256 signing secret (default `arena-real-world-jwt-secret-key-2026`)
- `WORKERS` — Container CPU count hint

Every entry must negotiate **HTTP/2 (`h2`) or HTTP/3 (`h3`) over TLS** (either natively in the app server, or via a TLS/HTTP/2 reverse proxy like `nginx` inside the container).

## Middleware Contract (All Routes)

- **Security headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`
- **Request ID**: echoes incoming `X-Request-Id` header if present, else generates one
- **Compression**: compresses HTML/JSON responses ≥ 512 bytes with `gzip` when `Accept-Encoding: gzip` is present
- **JWT Auth** (`GET /api/account/orders`, `POST /api/orders`): verifies `Authorization: Bearer <HS256 JWT>` using `JWT_SECRET`, validating signature, HS256 algorithm, and `exp` timestamp. Claim `sub` holds the string customer ID (e.g. `"42"`). Missing/invalid/expired tokens return `401 Unauthorized`.

## Endpoints

1. `GET /health` → `200 {"status":"ok"}`
2. `POST /api/cart/quote/:region?coupon=...&currency=...` → `200` JSON quote (`400` on invalid region/items)
3. `POST /api/orders` (JWT required) → `201` JSON order created atomically across `orders`, `order_items`, and optional `reviews` (`401` unauthorized, `400` invalid input, `404` missing product/customer with full rollback)
4. `GET /api/account/orders?limit=10` (JWT required) → `200` JSON with authenticated customer info and their recent orders joined with `order_items`, `products`, and `merchants`
5. `GET /api/categories/:slug/report?min_price=0&sort=price&page=1&limit=25` → `200` JSON category info, total matching count, pagination, and 25 products enriched via live `LATERAL` joins across `merchants`, `order_items`, `orders`, and `reviews` (`404` unknown category)
6. `GET /categories/:slug?min_price=0&sort=price&page=1&limit=25` → `200` `text/html; charset=utf-8` rendered via real `.html` base layout + header/footer partials + auto-escaping (`404` unknown category)
