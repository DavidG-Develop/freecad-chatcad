# Created 2026-11-30: optional Ubuntu Codex environment. Original Chat CAD by Vittuu; LGPL-2.1.
# Build/run explicitly; Chat CAD never builds images or creates containers automatically.
FROM node:22-bookworm-slim AS node
FROM ghcr.io/astral-sh/uv:latest AS uv
FROM ubuntu:24.04

ARG CODEX_VERSION=latest
ARG CODEX_UID=1000
ARG CODEX_GID=1000

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git python3 python3-venv bubblewrap util-linux libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
COPY --from=uv /uv /uvx /usr/local/bin/

ENV HOME=/root \
    SHELL=/bin/bash \
    UV_CACHE_DIR=/opt/uv-cache \
    UV_PYTHON_DOWNLOADS=never
RUN npm install --global "@openai/codex@${CODEX_VERSION}" \
    && uvx --python ">=3.12" freecad-mcp --help \
    && mkdir -p /root/.codex /root/.agents /workspace \
    && chown -R "${CODEX_UID}:${CODEX_GID}" /root /opt/uv-cache /workspace

# Match the host user's UID/GID for private bind mounts; do not run FreeCAD as root.
USER ${CODEX_UID}:${CODEX_GID}
WORKDIR /workspace
CMD ["sleep", "infinity"]
