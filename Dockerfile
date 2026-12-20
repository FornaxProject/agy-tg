# Multi-stage hardened OCI image for FornaxProject/agy-tg
# Note: Bubblewrap multi-user guest isolation (`AGY_TG_GUEST_ENABLED=true`) requires a native Linux host.
# Inside Docker, run as an owner bridge (with mounted `agy` CLI and/or remote SSH hosts in hosts.toml).

FROM python:3.13-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.10.12 /uv /usr/local/bin/uv

ARG INSTALL_VOICE=false
ARG AGY_TG_VERSION=0.0.0

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
RUN if [ "${INSTALL_VOICE}" = "true" ]; then \
      uv sync --frozen --no-dev --no-install-project --extra voice; \
    else \
      uv sync --frozen --no-dev --no-install-project; \
    fi

COPY src ./src
RUN VER="${AGY_TG_VERSION#v}" && \
    if [ -n "${VER}" ] && [ "${VER}" != "0.0.0" ]; then \
      sed -i "s/^version = .*/version = \"${VER}\"/" pyproject.toml; \
    fi && \
    uv pip install --python /app/.venv/bin/python --no-deps .

FROM python:3.13-slim-bookworm AS runtime

RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates git openssh-client && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --gid 1000 agy && \
    useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash agy && \
    install -d -m 0700 -o agy -g agy /home/agy/.config/agy-tg /home/agy/.local/share/agy-tg /home/agy/projects

COPY --from=builder --chown=agy:agy /app/.venv /app/.venv

USER agy
WORKDIR /home/agy
ENV PATH="/app/.venv/bin:/home/agy/.local/bin:/usr/local/bin:/usr/bin:/bin" \
    PYTHONUNBUFFERED=1

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import pathlib, sys, time; p = pathlib.Path('/home/agy/.local/share/agy-tg/heartbeat'); sys.exit(0 if p.is_file() and (time.time() - p.stat().st_mtime) < 120 else 1)"]

ENTRYPOINT ["agy-tg"]
CMD ["run"]
