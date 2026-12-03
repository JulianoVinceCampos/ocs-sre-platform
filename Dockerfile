# syntax=docker/dockerfile:1
#
# Single image for every role; the command selects the role. See
# docs/architecture/interfaces.md, section 1.
#
#   docker build -t ocs-sre-platform:local .
#   docker run --rm -p 8000:8000 ocs-sre-platform:local            # web console (default)
#   docker run --rm ocs-sre-platform:local ocs-server              # one OCS node
#   docker build -t ocs-sre-platform:local-oracle --build-arg EXTRAS=oracle .
#
# The default image has zero third-party runtime packages (stdlib only). EXTRAS=oracle adds
# python-oracledb (thin mode, no Instant Client) for OCS_STORE=oracle.
#
# Only classic Dockerfile instructions are used (no RUN --mount), so the same file builds
# with BuildKit, the legacy builder, Kaniko, Buildah, Cloud Build and the free PaaS builders
# described in docs/deploy/free-hosting.md.

ARG EXTRAS=""

# ---------------------------------------------------------------------------------------
# builder: produces wheels for the project and, when requested, its optional extras.
# ---------------------------------------------------------------------------------------
FROM python:3.12.12-slim-bookworm AS builder

ARG EXTRAS
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_INPUT=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /src

# Build metadata first, sources last: edits under src/ do not invalidate earlier layers.
COPY pyproject.toml README.md LICENSE* ./
COPY src/ ./src/

RUN python -m pip wheel --wheel-dir /wheels ".${EXTRAS:+[${EXTRAS}]}"

# ---------------------------------------------------------------------------------------
# runtime
# ---------------------------------------------------------------------------------------
FROM python:3.12.12-slim-bookworm AS runtime

ARG EXTRAS
ARG VERSION=0.0.0-dev
ARG REVISION=unknown
ARG CREATED=1970-01-01T00:00:00Z

LABEL org.opencontainers.image.title="ocs-sre-platform" \
      org.opencontainers.image.description="Reference Online Charging System (Diameter Gy/Ro, 5G Nchf) with a Diameter Routing Agent, SRE tooling and a web console" \
      org.opencontainers.image.source="https://github.com/JulianoVinceCampos/ocs-sre-platform" \
      org.opencontainers.image.url="https://github.com/JulianoVinceCampos/ocs-sre-platform" \
      org.opencontainers.image.documentation="https://github.com/JulianoVinceCampos/ocs-sre-platform/blob/main/docs/architecture/interfaces.md" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}" \
      org.opencontainers.image.base.name="docker.io/library/python:3.12.12-slim-bookworm"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_INPUT=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    OCS_DEMO_DATA=/app/var/demo \
    OCS_DEMO_EXAMPLES=/app/examples

# Base image tags lag behind Debian security updates; apply them at build time.
RUN apt-get update \
 && apt-get upgrade --yes --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 ocs \
 && useradd --system --uid 10001 --gid 10001 --home-dir /app --no-create-home \
            --shell /usr/sbin/nologin ocs \
 && install -d -o root -g root -m 0755 /app \
 && install -d -o 10001 -g 10001 -m 0750 /app/var

# Install from the builder's wheels only (--no-index): no network access and no build
# toolchain in this stage. pip is removed afterwards, the runtime never installs anything.
COPY --from=builder /wheels /tmp/wheels
RUN python -m pip install --no-index --find-links=/tmp/wheels \
        "ocs-sre-platform${EXTRAS:+[${EXTRAS}]}" \
 && rm -rf /tmp/wheels \
 && python -c "import ocs, ocs.demo.app" \
 && python -m pip uninstall --yes pip

WORKDIR /app

# Read-only data, owned by root: the service user can read but not modify it.
COPY config/ /app/config/
COPY db/oracle/ /app/db/oracle/
COPY examples/ /app/examples/

USER 10001:10001

# 8000 web console ($PORT) | 3868 Diameter (Gy/Ro, DRA) | 8080 Nchf | 9300 metrics and probes
EXPOSE 8000 3868 8080 9300

STOPSIGNAL SIGTERM

# Liveness only. Readiness (/readyz) is evaluated by the orchestrator, not by Docker.
# 9300 is the admin port of ocs-server, ocs-dra and of the DRA inside ocs-demo.
# Roles without an admin port (ocs-loadgen, one-shot tools) disable this in compose.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9300/healthz', timeout=2).status == 200 else 1)"]

# The web console: two OCS nodes, a DRA, traffic, chaos and tooling in one process. Free
# hosts that only run the default command get the whole demo; Helm and compose always name
# their role (ocs-server, ocs-dra, ocs-loadgen) explicitly.
CMD ["ocs-demo"]
