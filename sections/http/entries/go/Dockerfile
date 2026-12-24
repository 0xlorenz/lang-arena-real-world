FROM golang:1.24-bookworm AS builder

WORKDIR /app
COPY go.mod ./
COPY . .
RUN go mod tidy && \
    GOAMD64=$(grep -q avx512f /proc/cpuinfo && echo v4 || (grep -q avx2 /proc/cpuinfo && echo v3 || echo v1)) \
    CGO_ENABLED=0 GOOS=linux go build -ldflags="-s -w" -o /arena-http-go .

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=builder /arena-http-go /usr/local/bin/arena-http-go

EXPOSE 8443
CMD ["/usr/local/bin/arena-http-go"]
