#!/usr/bin/env bash
# Wait until the separate production database/runtime role/object store are ready.
set -Eeuo pipefail

export BANKPROPENSITY_ENV=production
export BANKPROPENSITY_GUEST_ACCESS=0
export BANKPROPENSITY_REQUIRE_WORKER_HEARTBEAT=1

python - <<'PY'
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from bankpropensity.connection_security import secure_postgres_url
from bankpropensity.db import Database, validate_postgres_runtime_role
from bankpropensity.storage import Storage

ca_file = os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE")
raw_url = os.environ.get("BANKPROPENSITY_DATABASE_URL", "").strip()
if not raw_url:
    raise SystemExit("BANKPROPENSITY_DATABASE_URL is required for production web startup.")

last_error = None
deadline = time.monotonic() + 240
while time.monotonic() < deadline:
    db = None
    try:
        db = Database(
            secure_postgres_url(raw_url, ca_file),
            require_tls=True,
            ca_file=ca_file,
        )
        pending = db.check_migrations_applied()
        if pending:
            raise RuntimeError(f"{len(pending)} database migration(s) are pending.")
        validate_postgres_runtime_role(db, worker=False)

        root = Path(os.environ.get("BANKPROPENSITY_INSTANCE", "/tmp/bankpropensity-cache"))
        store = Storage(
            root,
            signing_key=os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
            encryption_key=os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"),
            object_storage_required=True,
        )
        if not store.check_object_storage():
            raise RuntimeError("The configured object-storage bucket is unavailable.")

        print("Production web preflight passed: PostgreSQL, migrations, RLS role, object storage.")
        break
    except Exception as exc:
        last_error = type(exc).__name__
        print(f"Production web preflight waiting: {last_error}", file=sys.stderr)
        time.sleep(5)
    finally:
        if db is not None:
            close = getattr(db, "close", None)
            if callable(close):
                close()
else:
    raise SystemExit(
        "Production web preflight did not pass within four minutes. "
        f"Last error type: {last_error or 'unknown'}. Check migrations, role provisioning, TLS and object storage."
    )
PY

exec gunicorn \
  --no-control-socket \
  --bind "0.0.0.0:${PORT:-8000}" \
  --workers 2 \
  --threads 4 \
  --timeout 60 \
  --graceful-timeout 30 \
  --access-logfile - \
  wsgi:app
