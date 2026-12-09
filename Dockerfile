# Container for running evals (and headless Makker) in isolation.
#
#   docker compose run --rm eval canary
#
# Julia's depot and the Makker state home are volumes (see
# docker-compose.yml): the first simulator run pays the full env instantiate
# and precompile, every run after reuses the caches. Without the volumes each
# run starts cold, which costs many minutes per simulator suite.

FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git \
    xvfb libgl1 libgl1-mesa-dri mesa-utils \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Julia via juliaup, pinned to the same channel CI uses.
RUN curl -fsSL https://install.julialang.org | sh -s -- -y --default-channel 1.13
ENV PATH="/root/.juliaup/bin:${PATH}"

# A Python every dependency has wheels for: the newest one uv would pick can
# lack some, which then have to be built.
ENV UV_PYTHON=">=3.12,<3.15"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project
# The version normally comes from git tags, and .git is not in the build context
# (see .dockerignore), so name it here. Pass the real one to record it in eval
# logs: docker compose build --build-arg MAKKER_VERSION=0.3.0
ARG MAKKER_VERSION=0.0.0+docker
ENV SETUPTOOLS_SCM_PRETEND_VERSION=${MAKKER_VERSION}
COPY . .
RUN uv sync --locked

# Caches live on volumes so they outlive the container.
ENV JULIA_DEPOT_PATH=/depot \
    XDG_DATA_HOME=/state

# The installed program, not `uv run`: that finds Makker only when started in
# /app, and a headless run works in a folder of its own (`-w /work`).
ENTRYPOINT ["/app/.venv/bin/makker"]
CMD ["eval", "--list"]
