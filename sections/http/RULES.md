# HTTP Section Rules

In addition to the [Global Arena Rules](../../RULES.md), all entries in `sections/http` must follow these rules:

## 1. Required Pre-Existing, Feature-Complete Libraries

Every entry must use pre-existing, feature-complete libraries (stdlib or public packages) for all core pillars:

1. **HTTP Server, Router, TLS/HTTP/2+ & Middleware** — Must use a real HTTP server and router with method dispatch, path/query parameters, headers, request bodies, security headers, Request ID propagation, and `gzip` response compression (e.g. `ntex`, `actix-web`, `axum`, `net/http`, `fiber` + `nginx`, `valk:http` + `valk-web`). No custom raw-TCP HTTP parsers.
   - **Transport Rule (No Plaintext HTTP/1.1):** Every entry **must serve HTTPS using HTTP/2 or HTTP/3** (native TLS with ALPN `h2`/`h3`), **or** run an HTTP/1.1 framework behind a real TLS/HTTP/2 reverse proxy (such as `nginx` or `caddy`) inside the same container and resource budget. Plaintext HTTP/1.1 is not allowed.
2. **JSON Serialization & Deserialization** — Must parse JSON request bodies and serialize JSON responses via a real JSON library (e.g. `serde_json`, `goccy/go-json`, `encoding/json`, `valk:json`). No manual string-concatenated JSON responses or hand-rolled JSON parsers.
3. **Authentication (JWT)** — Must verify HS256 Bearer JWTs (signature, algorithm enforcement, and expiration `exp`) using a real, pre-existing JWT library (e.g. `jsonwebtoken`, `golang-jwt/jwt`, `valk-jwt`).
4. **PostgreSQL Driver & Connection Pooling** — Must use a real PostgreSQL client library with connection pooling / pipelining and parameterized queries / prepared statements (e.g. `tokio-postgres` + `deadpool-postgres`, `pgx/v5/pgxpool`, `valk-postgres` + `valk-sql`). No raw SQL string interpolation of user inputs.
5. **HTML Template Engine with Layouts (Real HTML Template Files Only)** — Must use a real template engine that loads **actual HTML template files** (e.g. `.html`, `.jinja`, `.hbs`, `.twig`, `.tmpl`) containing template syntax for **layouts / template inheritance** (base layout + child page + partials), loops, conditionals, and **automatic HTML escaping** (e.g. `askama`, `minijinja`, `tera`, `CloudyKit/jet`, `html/template`, `pongo2`, `valk:template`).
   - Templates **may be embedded at compile time by file or directory path** (e.g. `#[template(path = "...")]`, `//go:embed templates`, `#embed_dir("views")`), or loaded from disk at startup.
   - **You cannot paste or inline template markup directly inside your application source code** as string literals.
   - Host-language UI DSLs or code-generated component languages (such as `a-h/templ`, JSX/TSX, `maud`, or builder DSLs) are **not allowed**.
   - Manually concatenating HTML strings in code is strictly forbidden.

## 2. Database & State Integrity

- **No application-level query caching.** Every request to storefront, catalog, and account endpoints must execute live SQL queries against PostgreSQL.
- **No pre-rendered HTML caching.** Every request to `GET /categories/:slug` must render dynamically through the template engine.
- **Real ACID transactions on inserts.** `POST /api/orders` must execute atomically in PostgreSQL: look up canonical product prices from `products`, insert into `orders`, `order_items`, and (when present) `reviews`. If any product or customer does not exist, the entire transaction must roll back with zero partial rows committed.
- **Parameterized queries only** and **equivalent, readable multi-line SQL formatting** (no single-line SQL minification to game SLOC).

## 3. Security & Correctness

- **HTML auto-escaping is mandatory** and verified against `<script>`, `<USB-C>`, `&`, and `"` payloads.
- **JWT enforcement is mandatory:** missing, tampered, expired, or `alg: none` tokens on protected routes must return `401 Unauthorized`.
- **Standard security headers** (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`) and `X-Request-Id` echo must be present on responses.
- **Gzip compression** must return valid gzip-compressed responses when `Accept-Encoding: gzip` is sent on compressible HTML/JSON payloads, using the HTTP server/library's **default compression level** (do not hand-tune compression levels to trade compression ratio for speed; compressed gzip byte size is measured and scored directly).
- **Input validation is mandatory** (`400` / `404` on invalid inputs or missing foreign keys).
