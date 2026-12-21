FROM node:26-slim AS frontend-builder

WORKDIR /build/frontend

RUN npm install -g pnpm@12.29.0

COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
COPY desktop/src/shared/desktop-bridge.ts /build/desktop/src/shared/desktop-bridge.ts
RUN pnpm build

FROM python:3.14-slim AS production

ARG TARGETARCH
# APT_REFRESH 由 CI 按 ISO 周传入，值变化时本层缓存失效，保证系统包定期刷新
ARG APT_REFRESH=unset
RUN echo "apt refresh: ${APT_REFRESH}" \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    bash \
    tar \
    gzip \
    ca-certificates \
    curl \
    git \
    gosu \
    libatomic1 \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python*/ensurepip /root/.cache/pip

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

# 预置独立 Pi CLI 单文件发行包，确保仅配 API Key 的用户开箱即用
ARG PI_RELEASE_URL_BASE=https://github.com/earendil-works/pi/releases/latest/download
RUN case "${TARGETARCH:-amd64}" in \
        arm64) PI_ARCH="arm64" ;; \
        amd64) PI_ARCH="x64" ;; \
        *) echo "Unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "${PI_RELEASE_URL_BASE}/pi-linux-${PI_ARCH}.tar.gz" -o /tmp/pi.tar.gz \
    && mkdir -p /opt \
    && tar -xzf /tmp/pi.tar.gz -C /opt \
    && rm -f /tmp/pi.tar.gz \
    && chmod 0755 /opt/pi/pi \
    && /opt/pi/pi --version

RUN groupadd --gid 1000 arcreel \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash arcreel \
    && mkdir -p /home/arcreel/.local/bin /home/arcreel/.claude /home/arcreel/.codex /home/arcreel/.gemini /home/arcreel/.pi /app/projects \
    && chown -R arcreel:arcreel /home/arcreel /app/projects

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    HOME=/home/arcreel \
    PATH="/app/.venv/bin:/opt/pi:/home/arcreel/.local/bin:$PATH"

ENV TZ=Asia/Shanghai

# 先复制依赖和包元数据文件，利用缓存；workspace 子包作为依赖随这一步安装，源码须先就位
COPY pyproject.toml uv.lock README.md ./
COPY packages/ packages/
RUN uv sync --locked --no-dev --no-install-project

COPY lib/ lib/
COPY server/ server/
RUN uv sync --locked --no-dev
COPY alembic/ alembic/
COPY alembic.ini ./
COPY scripts/ scripts/
RUN chmod 0755 /app/scripts/docker-entrypoint.sh
COPY agent_runtime_profile/ agent_runtime_profile/
COPY public/ public/
# 随包 ffmpeg 的许可证声明（见 NOTICE）随镜像分发
COPY LICENSE NOTICE ./
COPY LICENSES/ LICENSES/

COPY --from=frontend-builder /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend-builder /usr/local/LICENSE /usr/local/share/doc/node/LICENSE
RUN node --version
COPY --from=frontend-builder /build/frontend/dist/ frontend/dist/

ARG BUILD_COMMIT=
ENV ARCREEL_BUILD_COMMIT=${BUILD_COMMIT}

EXPOSE 1241

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -f http://localhost:1241/health || exit 1

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "1241", "--timeout-graceful-shutdown", "10"]
