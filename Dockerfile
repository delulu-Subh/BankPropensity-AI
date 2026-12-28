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
COPY scripts ./scripts

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)" || exit 1

CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "60", "--access-logfile", "-", "wsgi:app"]
