#!/usr/bin/env bash
# Provision only the restricted web and worker login roles after PostgreSQL migrations.
set -Eeuo pipefail
umask 077

: "${BANKPROPENSITY_ADMIN_DATABASE_URL:?Set an administrative PostgreSQL DSN for one-off provisioning}"
: "${BANKPROPENSITY_WEB_RUNTIME_ROLE_PASSWORD:?Set a unique web-role password (at least 32 characters)}"
: "${BANKPROPENSITY_WORKER_RUNTIME_ROLE_PASSWORD:?Set a different worker-role password (at least 32 characters)}"

WEB_ROLE="${BANKPROPENSITY_WEB_RUNTIME_ROLE_NAME:-bp_web}"
WORKER_ROLE="${BANKPROPENSITY_WORKER_RUNTIME_ROLE_NAME:-bp_worker}"

for name in "$WEB_ROLE" "$WORKER_ROLE"; do
  [[ "$name" =~ ^[A-Za-z_][A-Za-z0-9_]{0,62}$ ]] || {
    echo "Runtime role names must be valid PostgreSQL identifiers." >&2
    exit 1
  }
done
[[ "$WEB_ROLE" != "$WORKER_ROLE" ]] || {
  echo "Web and worker login roles must be different." >&2
  exit 1
}
[[ ${#BANKPROPENSITY_WEB_RUNTIME_ROLE_PASSWORD} -ge 32 ]] || {
  echo "Web role password must contain at least 32 characters." >&2
  exit 1
}
[[ ${#BANKPROPENSITY_WORKER_RUNTIME_ROLE_PASSWORD} -ge 32 ]] || {
  echo "Worker role password must contain at least 32 characters." >&2
  exit 1
}
[[ "$BANKPROPENSITY_WEB_RUNTIME_ROLE_PASSWORD" != "$BANKPROPENSITY_WORKER_RUNTIME_ROLE_PASSWORD" ]] || {
  echo "Use separate passwords for the web and worker roles." >&2
  exit 1
}
command -v psql >/dev/null 2>&1 || {
  echo "Required command not found: psql" >&2
  exit 127
}

export BP_WEB_ROLE="$WEB_ROLE"
export BP_WORKER_ROLE="$WORKER_ROLE"
export BP_WEB_PASSWORD="$BANKPROPENSITY_WEB_RUNTIME_ROLE_PASSWORD"
export BP_WORKER_PASSWORD="$BANKPROPENSITY_WORKER_RUNTIME_ROLE_PASSWORD"

psql --no-psqlrc --set ON_ERROR_STOP=1 "$BANKPROPENSITY_ADMIN_DATABASE_URL" <<'SQL'
\getenv web_role BP_WEB_ROLE
\getenv worker_role BP_WORKER_ROLE
\getenv web_password BP_WEB_PASSWORD
\getenv worker_password BP_WORKER_PASSWORD

DO $provision$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'web_role') THEN
        EXECUTE format(
            'CREATE ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
            :'web_role',
            :'web_password'
        );
    ELSE
        EXECUTE format(
            'ALTER ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
            :'web_role',
            :'web_password'
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'worker_role') THEN
        EXECUTE format(
            'CREATE ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
            :'worker_role',
            :'worker_password'
        );
    ELSE
        EXECUTE format(
            'ALTER ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
            :'worker_role',
            :'worker_password'
        );
    END IF;
END
$provision$;

SELECT format('GRANT bankpropensity_web_runtime TO %I', :'web_role') \gexec
SELECT format('REVOKE bankpropensity_worker_runtime FROM %I', :'web_role') \gexec
SELECT format('GRANT bankpropensity_worker_runtime TO %I', :'worker_role') \gexec
SELECT format('REVOKE bankpropensity_web_runtime FROM %I', :'worker_role') \gexec
SELECT format('REVOKE bankpropensity_definer FROM %I', :'web_role') \gexec
SELECT format('REVOKE bankpropensity_definer FROM %I', :'worker_role') \gexec

SELECT rolname, rolsuper, rolbypassrls, rolinherit, rolcanlogin
FROM pg_roles
WHERE rolname IN (:'web_role', :'worker_role')
ORDER BY rolname;
SQL

unset BP_WEB_PASSWORD BP_WORKER_PASSWORD
printf 'Restricted PostgreSQL web and worker roles provisioned. Remove the admin DSN from all application services.\n'
