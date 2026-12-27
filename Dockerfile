# syntax=docker/dockerfile:1.7

# Optional local dependency cache for offline Deno/Python bootstrapping.
# The final image always installs and checks requirements-web.txt.
ARG UMD_TOOLS=downloaded-tools

# Stage 1: Build upstream Go pan-engine (Baidu/Quark/UC/Xunlei/123/Mega/PikPak + BT/Magnet + Telegram)
FROM golang:bookworm AS pan-builder
WORKDIR /src/pan

ARG TARGETOS=linux
ARG TARGETARCH=""
ARG GOPROXY=https://proxy.golang.org,direct

ENV GOPROXY=${GOPROXY} \
    GOTOOLCHAIN=auto \
    CGO_ENABLED=0

COPY pan/go.mod pan/go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod go mod download

COPY pan/ ./
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build if [ -n "$TARGETARCH" ]; then export GOOS="${TARGETOS}" GOARCH="${TARGETARCH}"; fi \
    && go build -tags nowebtorrent,purego_utp -trimpath -ldflags="-s -w" \
    -o /out/pan-engine ./cmd/pan-engine

# Stage 2: Build Vue 3 + TypeScript responsive Web UI
FROM node:22-slim AS web-builder
WORKDIR /src/web_frontend

COPY web_frontend/package.json web_frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit

COPY web_frontend/ ./
RUN npm run build

# Stage 3: Runtime image (Linux AMD64 & ARM64, non-root UID 1000)
FROM python:3.13-slim AS runtime-base

ARG UMD_VERSION=0.2.0
ARG UPSTREAM_VERSION=2.9.7
ARG APT_MIRROR=""
ARG PIP_INDEX_URL=""

LABEL org.opencontainers.image.title="UMD-Web" \
      org.opencontainers.image.description="Self-hosted Docker Web media & cloud-drive downloader based on link-downloader" \
      org.opencontainers.image.url="https://github.com/RiSASic/umd-web" \
      org.opencontainers.image.source="https://github.com/RiSASic/umd-web" \
      org.opencontainers.image.version="${UMD_VERSION}" \
      org.opencontainers.image.licenses="GPL-3.0-only" \
      io.umd.upstream="https://github.com/MoyerZhang-Claude/link-downloader" \
      io.umd.upstream.version="${UPSTREAM_VERSION}"

WORKDIR /app

RUN if [ -n "$APT_MIRROR" ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg ca-certificates curl unzip fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

FROM runtime-base AS downloaded-tools
# Install Deno for yt-dlp / yt-dlp-ejs YouTube signature solving (amd64 & arm64)
RUN arch="$(dpkg --print-architecture)" \
    && case "$arch" in \
        amd64) DENO_ARCH="x86_64-unknown-linux-gnu" ;; \
        arm64) DENO_ARCH="aarch64-unknown-linux-gnu" ;; \
        *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; \
       esac \
    && curl --retry 4 --retry-all-errors -fsSL -o /tmp/deno.zip "https://github.com/denoland/deno/releases/latest/download/deno-${DENO_ARCH}.zip" \
    && unzip -q /tmp/deno.zip -d /usr/local/bin \
    && chmod +x /usr/local/bin/deno \
    && rm -f /tmp/deno.zip

FROM ${UMD_TOOLS} AS tools-cache
FROM runtime-base
COPY --from=tools-cache /usr/local/bin/deno /usr/local/bin/deno
COPY --from=tools-cache /usr/local/lib/python3.13/site-packages/ /usr/local/lib/python3.13/site-packages/
COPY web_backend/requirements-web.txt /app/web_backend/requirements-web.txt
RUN pip_args="--no-cache-dir" \
    && if [ -n "$PIP_INDEX_URL" ]; then pip_args="$pip_args -i $PIP_INDEX_URL"; fi \
    && pip install $pip_args -r /app/web_backend/requirements-web.txt \
    && pip check && deno --version

RUN apt-get update && apt-get install -y --no-install-recommends chromium-headless-shell && rm -rf /var/lib/apt/lists/*

COPY LICENSE /app/LICENSE
COPY app /app/app
COPY web_backend /app/web_backend
COPY --from=pan-builder /out/pan-engine /app/bin/pan-engine
COPY --from=web-builder /src/web_frontend/dist /app/web_frontend/dist

RUN useradd -u 1000 -m -s /usr/sbin/nologin umd \
    && mkdir -p /work /data /data/downloads /downloads /app/bin \
    && chmod +x /app/bin/pan-engine \
    && chown -R umd:umd /work /data /downloads /app

USER umd

ENV TMPDIR=/work \
    TEMP=/work \
    TMP=/work \
    UMD_PORT=8090 \
    UMD_DATA_DIR=/data \
    UMD_DOWNLOAD_DIR=/downloads \
    UMD_ALLOWED_DOWNLOAD_ROOTS=/downloads,/data/downloads \
    PAN_ENGINE_BIN=/app/bin/pan-engine \
    PYTHONUNBUFFERED=1

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD sh -c 'curl -fs "http://127.0.0.1:${UMD_PORT:-8090}/api/health" >/dev/null || exit 1'

CMD ["sh", "-c", "exec python -m uvicorn web_backend.main:app --host 0.0.0.0 --port ${UMD_PORT:-8090} --workers 1"]
