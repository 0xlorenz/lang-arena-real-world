FROM rust:1-bookworm AS builder

WORKDIR /app
COPY Cargo.toml ./
ENV RUSTFLAGS="-C target-cpu=native"

# Cache dependencies before copying full source
RUN mkdir src && echo "fn main() {}" > src/main.rs && cargo build --release && rm -rf src

COPY templates ./templates
COPY src ./src
RUN touch src/main.rs && cargo build --release

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=builder /app/target/release/arena-http-rust /usr/local/bin/arena-http-rust

EXPOSE 8443
CMD ["/usr/local/bin/arena-http-rust"]
