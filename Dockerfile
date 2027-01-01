# The product's image: `fcon`, on Python 3.14 (ADR 0015). Built from the
# checkout: docker build . ; runs `fcon server` by default, `fcon db upgrade`
# when given `db upgrade`. Base images by tag and digest (Dependabot moves the
# digests, never off Python 3.14: ADR 0001).

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# --- build: the virtual environment, in /app/.venv ---------------------------
FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# The dependencies first, from the lock file and the pyproject.toml files
# only: a change to the code reuses this layer. The connector and template
# packages' files are here only so the lock file matches the workspace: they
# are in development's group, which --no-dev leaves out of the image.
COPY pyproject.toml uv.lock ./
COPY packages/fcon-sdk/pyproject.toml packages/fcon-sdk/README.md packages/fcon-sdk/
COPY packages/fcon-server/pyproject.toml packages/fcon-server/README.md packages/fcon-server/
COPY packages/fcon-cli/pyproject.toml packages/fcon-cli/README.md packages/fcon-cli/
COPY packages/connectors/fcon-connector-duckdb/pyproject.toml packages/connectors/fcon-connector-duckdb/README.md packages/connectors/fcon-connector-duckdb/
COPY packages/connectors/fcon-connector-http/pyproject.toml packages/connectors/fcon-connector-http/README.md packages/connectors/fcon-connector-http/
COPY packages/connectors/fcon-connector-postgres/pyproject.toml packages/connectors/fcon-connector-postgres/README.md packages/connectors/fcon-connector-postgres/
COPY packages/templates/fcon-template-erp-materials-to-pos/pyproject.toml packages/templates/fcon-template-erp-materials-to-pos/README.md packages/templates/fcon-template-erp-materials-to-pos/
COPY packages/templates/fcon-template-pos-sales-posting/pyproject.toml packages/templates/fcon-template-pos-sales-posting/README.md packages/templates/fcon-template-pos-sales-posting/
COPY packages/templates/fcon-template-table-to-warehouse/pyproject.toml packages/templates/fcon-template-table-to-warehouse/README.md packages/templates/fcon-template-table-to-warehouse/
COPY packages/templates/fcon-template-api-to-warehouse/pyproject.toml packages/templates/fcon-template-api-to-warehouse/README.md packages/templates/fcon-template-api-to-warehouse/
COPY packages/templates/fcon-template-webhook-to-api/pyproject.toml packages/templates/fcon-template-webhook-to-api/README.md packages/templates/fcon-template-webhook-to-api/
COPY packages/templates/fcon-template-currency-rates/pyproject.toml packages/templates/fcon-template-currency-rates/README.md packages/templates/fcon-template-currency-rates/
RUN uv sync --locked --no-dev --no-editable --no-install-workspace

# Then the three packages, installed as built wheels.
COPY packages/fcon-sdk/src packages/fcon-sdk/src
COPY packages/fcon-server/src packages/fcon-server/src
COPY packages/fcon-cli/src packages/fcon-cli/src
RUN uv sync --locked --no-dev --no-editable

# --- the image: the environment only, run by a user who is not root ---------
# The worker's container alone runs as root (ADR 0046, amending ADR 0015), to start each package
# host as a user of a fixed pool: fcon-host-1 to fcon-host-N, each with a group of its own, no
# shell and no home, made here; N is the build argument FCON_HOST_USERS, and the image says it in
# the setting of the same name (host-isolation, design decisions 2 and 4).
FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

ARG FCON_HOST_USERS=8

LABEL org.opencontainers.image.title="Feather Connect" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/feather-tools/feather-connect"

RUN groupadd --system --gid 10001 fcon \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin fcon \
 && for number in $(seq 1 "$FCON_HOST_USERS"); do \
      { groupadd --system --gid "$((20000 + number))" "fcon-host-$number" \
        && useradd --system --uid "$((20000 + number))" --gid "$((20000 + number))" --no-create-home \
             --home-dir /nonexistent --shell /usr/sbin/nologin "fcon-host-$number"; } || exit 1; \
    done \
 && install -d -m 0755 -o root -g root /var/lib/fcon /var/lib/fcon/hosts /var/cache/fcon \
      /var/cache/fcon/environments

COPY --from=build /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    FCON_HOST=0.0.0.0 \
    FCON_HOST_USERS=$FCON_HOST_USERS \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
USER 10001:10001
EXPOSE 8080

# The port by the server's own rule: FCON_PORT, else PORT, else 8080.
HEALTHCHECK --interval=10s --start-period=30s --start-interval=1s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('FCON_PORT') or os.environ.get('PORT') or '8080'; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % port, timeout=2)"]

ENTRYPOINT ["fcon"]
CMD ["server"]
