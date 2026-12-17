FROM node:26-slim AS frontend-builder

WORKDIR /build/frontend

RUN npm install -g pnpm@12.29.0

COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
RUN pnpm build

FROM python:3.14-slim AS production

# APT_REFRESH 由 CI 按 ISO 周传入，值变化时本层缓存失效，保证系统包定期刷新
ARG APT_REFRESH=unset
RUN echo "apt refresh: ${APT_REFRESH}" \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    libatomic1 \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python*/ensurepip /root/.cache/pip

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

ENV PATH="$PATH:/root/.local/bin"

RUN mkdir -p /root/.local/bin /root/.claude /root/.codex /root/.gemini /root/.pi /app/projects/runtime/managed-cli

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

CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "1241", "--timeout-graceful-shutdown", "10"]
