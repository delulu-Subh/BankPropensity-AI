# Production container image for BankPropensity AI (non-root, multi-stage).
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
COPY migrations ./migrations

RUN python -m pip wheel --wheel-dir /wheels ".[prod]"

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BANKPROPENSITY_ENV=production \
    BANKPROPENSITY_INSTANCE=/var/lib/bankpropensity \
    BANKPROPENSITY_MIGRATIONS_DIR=/app/migrations

# Backup and restore operations require PostgreSQL 18 client utilities.
# Keep them in the runtime image so pg_dump/pg_restore are available to operators.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg; \
    install -d /usr/share/postgresql-common/pgdg; \
    curl --fail --silent --show-error --location \
      https://www.postgresql.org/media/keys/ACCC4CF8.asc | \
      gpg --dearmor -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg; \
    . /etc/os-release; \
    printf 'deb [signed-by=%s] %s %s-pgdg main\n' \
      /usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg \
      https://apt.postgresql.org/pub/repos/apt \
      "${VERSION_CODENAME}" > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-client-18; \
    command -v pg_dump; \
    command -v pg_restore; \
    pg_dump --version; \
    pg_restore --version; \
    apt-get purge -y --auto-remove curl gnupg; \
    rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid appgroup --home /app --shell /usr/sbin/nologin appuser && \
    mkdir -p /var/lib/bankpropensity && \
    chown -R appuser:appgroup /var/lib/bankpropensity

WORKDIR /app
COPY --from=builder /wheels /wheels
RUN python -m pip install --no-cache-dir --no-index --find-links=/wheels bankpropensity-ai[prod] && \
    rm -rf /wheels

COPY wsgi.py ./
COPY migrations ./migrations
COPY deploy ./deploy

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)" || exit 1

CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "60", "--access-logfile", "-", "wsgi:app"]
