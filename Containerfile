# Worker, dispatcher and test caller image. No models inside: the fake profile needs none.
#   podman build -t fsva-app:0.1.0 -f Containerfile .
#   podman build --build-arg EXTRAS=local -t fsva-app-local:0.1.0 -f Containerfile .   # real models
# Bases are pinned by tag and multi-arch index digest. To refresh one, pick the new tag, then read its digest with
#   podman manifest inspect <image>:<tag>   (or: docker buildx imagetools inspect <image>:<tag>)
# Both stages start from base: the venv links to its interpreter.
FROM docker.io/library/python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base

# Installs exactly what uv.lock pins, without the dev group, into /app/.venv.
FROM base AS build
ARG EXTRAS=
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-editable --no-install-project ${EXTRAS:+--extra "$EXTRAS"}
COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable ${EXTRAS:+--extra "$EXTRAS"}

FROM base
RUN useradd --uid 10001 --create-home fsva \
 && mkdir -p /home/fsva/hf && chown 10001:10001 /home/fsva/hf
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY tools ./tools
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 HF_HOME=/home/fsva/hf
LABEL org.opencontainers.image.title="fs-voice-agent" \
      org.opencontainers.image.description="Voice agent worker, dispatcher and test caller for FreeSWITCH" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.licenses="Apache-2.0"
USER 10001:10001
