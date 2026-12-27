#!/usr/bin/env bash
# Free Render portfolio deployment: ephemeral SQLite + local worker.
# This profile is for demos only. Render's free filesystem is ephemeral.
set -Eeuo pipefail

: "${BANKPROPENSITY_DEMO_ADMIN_EMAIL:?Set BANKPROPENSITY_DEMO_ADMIN_EMAIL in Render}"
: "${BANKPROPENSITY_DEMO_ADMIN_PASSWORD:?Set BANKPROPENSITY_DEMO_ADMIN_PASSWORD in Render}"
: "${BANKPROPENSITY_SECRET_KEY:?Render must generate BANKPROPENSITY_SECRET_KEY}"
: "${BANKPROPENSITY_ARTIFACT_SIGNING_KEY:?Render must generate BANKPROPENSITY_ARTIFACT_SIGNING_KEY}"

if [[ "${#BANKPROPENSITY_DEMO_ADMIN_PASSWORD}" -lt 12 ]]; then
  echo "BANKPROPENSITY_DEMO_ADMIN_PASSWORD must be at least 12 characters." >&2
  exit 1
fi

export BANKPROPENSITY_ENV=demo
export BANKPROPENSITY_INSTANCE="${BANKPROPENSITY_INSTANCE:-/var/lib/bankpropensity}"
export BANKPROPENSITY_DATABASE_URL="sqlite:///${BANKPROPENSITY_INSTANCE}/bankpropensity.db"
export BANKPROPENSITY_RATE_LIMIT_STORAGE_URI="${BANKPROPENSITY_RATE_LIMIT_STORAGE_URI:-memory://}"
export BANKPROPENSITY_COOKIE_SECURE=1
export BANKPROPENSITY_TRUSTED_PROXIES="${BANKPROPENSITY_TRUSTED_PROXIES:-1}"

mkdir -p "$BANKPROPENSITY_INSTANCE"

echo "Initializing the demo workspace and owner account..."
bankpropensity-cli bootstrap-dev \
  --org-name "BankPropensity AI Demo" \
  --email "$BANKPROPENSITY_DEMO_ADMIN_EMAIL" \
  --name "${BANKPROPENSITY_DEMO_ADMIN_NAME:-Demo Owner}" \
  --password-env BANKPROPENSITY_DEMO_ADMIN_PASSWORD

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
