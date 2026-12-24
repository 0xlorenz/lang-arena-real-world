FROM debian:bookworm-slim AS builder

ARG VALK_VERSION=nightly

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git tar libc6-dev \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/valk /opt/vman \
    && curl -fsSL "https://files.valk-cdn.dev/releases/valk/${VALK_VERSION}/valk-${VALK_VERSION}-linux-x64.tar.gz" \
       | tar -xz -C /opt/valk \
    && curl -fsSL "https://files.valk-cdn.dev/releases/vman/vman-linux-x64.tar.gz" \
       | tar -xz -C /opt/vman

ENV PATH="/opt/valk:/opt/vman/bin:${PATH}"

WORKDIR /app
COPY valk.json ./
RUN vman install

COPY views ./views
COPY src ./src
RUN valk build ./src -o /arena-http-valk --release --cpu native

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=builder /arena-http-valk /usr/local/bin/arena-http-valk

EXPOSE 8443
CMD ["/usr/local/bin/arena-http-valk"]
