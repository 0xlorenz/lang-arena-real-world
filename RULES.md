# Global Arena Rules

Every section and every language entry in `lang-arena-real-world` must uphold these rules. Entries that violate them will be rejected or disqualified.

## 1. No Custom Benchmaxxed Libraries

- **You cannot write custom libraries for core infrastructure.** You must use pre-existing, feature-complete libraries (from the language's standard library or public package ecosystem) for networking, HTTP parsing/routing, serialization (JSON, etc.), database drivers/pooling, and template rendering.
- Hand-rolling raw socket parsers, bespoke byte-array JSON builders, manual string-concatenated HTML instead of a template engine, or single-purpose protocol shortcuts is strictly forbidden.
- Using the **fastest pre-existing, feature-complete library** in a language's ecosystem is encouraged — as long as it is a genuine, general-purpose library you would use in production.

## 2. Real-World, Idiomatic Code & Fair LOC Scoring

- Entries should be written cleanly and idiomatically, the way a strong engineering team would write a production service.
- **No code golf or line-packing.** Format every entry with the language's standard formatter (e.g., `rustfmt`, `gofmt`, `valk fmt`). Do not minify multi-line SQL queries, templates, or statements onto single lines to game Lines of Code (SLOC) scoring.
- **SLOC measurement** excludes empty lines, comment-only lines, bracket/punctuation-only lines (`{}`, `()`, `[]`, `});`, etc.), config/manifest files, and external libraries.
- Do not hardcode benchmark inputs, precompute answers for known test queries, or branch on benchmark-specific constants.
- Do not bypass validation, error handling, or security defaults (such as HTML auto-escaping or parameterized SQL queries).

## 3. Reproducible Docker Packaging

- Every entry must include a self-contained `Dockerfile` and `meta.json` in its entry directory.
- The `Dockerfile` must build from public, pinned (or standard versioned) base images and packages without relying on local host artifacts.
- Containers must respect environment variables defined by the section specification (e.g., `PORT`, `DATABASE_URL`) and run cleanly under the harness's fixed CPU and memory limits.

## 4. Correctness Before Speed

- Every entry must pass 100% of the section's automated correctness suite before benchmark measurements are recorded.
- Any entry with a non-trivial error rate (> 0.1% failed requests) during a benchmark phase fails that phase.

## 5. Fair Resource Limits

- All entries in a benchmark run execute on the same machine, under identical Docker CPU/RAM limits, against the exact same database instance and dataset state.
- Between entries, mutable state (such as rows inserted during write benchmarks) is reset so every entry runs against identical data.
