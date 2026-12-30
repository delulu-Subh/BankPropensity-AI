#!/usr/bin/env bash
# Public free Render deployment: anonymous guest workspaces on ephemeral SQLite.
# This profile is for portfolio demos only; Render's free filesystem is ephemeral.
set -Eeuo pipefail

: "${BANKPROPENSITY_SECRET_KEY:?Render must generate BANKPROPENSITY_SECRET_KEY}"
: "${BANKPROPENSITY_ARTIFACT_SIGNING_KEY:?Render must generate BANKPROPENSITY_ARTIFACT_SIGNING_KEY}"

export BANKPROPENSITY_ENV=demo
export BANKPROPENSITY_GUEST_ACCESS=1
export BANKPROPENSITY_INSTANCE="${BANKPROPENSITY_INSTANCE:-/var/lib/bankpropensity}"
export BANKPROPENSITY_DATABASE_URL="sqlite:///${BANKPROPENSITY_INSTANCE}/bankpropensity.db"
export BANKPROPENSITY_RATE_LIMIT_STORAGE_URI="${BANKPROPENSITY_RATE_LIMIT_STORAGE_URI:-memory://}"
export BANKPROPENSITY_COOKIE_SECURE=1
export BANKPROPENSITY_TRUSTED_PROXIES="${BANKPROPENSITY_TRUSTED_PROXIES:-1}"
export PYTHONUNBUFFERED=1
export BANKPROPENSITY_MIGRATION_PROGRESS=1

mkdir -p "$BANKPROPENSITY_INSTANCE"

echo "Applying database migrations for public guest workspaces..."
migration_started=$SECONDS
bankpropensity-cli migrate
echo "Database migrations completed in $((SECONDS - migration_started))s."

worker_pid=""
web_pid=""

shutdown_children() {
  local pid
  for pid in "$web_pid" "$worker_pid"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill -TERM "$pid" 2>/dev/null || true
    fi
  done
  for pid in "$web_pid" "$worker_pid"; do
    if [[ -n "$pid" ]]; then
      wait "$pid" 2>/dev/null || true
    fi
  done
}

trap shutdown_children TERM INT

echo "Starting the BankPropensity background worker..."
python -m bankpropensity.worker &
worker_pid=$!

echo "Starting the BankPropensity web application..."
gunicorn \
  --no-control-socket \
  --bind "0.0.0.0:${PORT:-8000}" \
  --workers 1 \
  --threads 4 \
  --timeout 60 \
  --graceful-timeout 30 \
  --access-logfile - \
  wsgi:app &
web_pid=$!

set +e
wait -n "$worker_pid" "$web_pid"
exit_code=$?
set -e

shutdown_children
trap - TERM INT
exit "$exit_code"
