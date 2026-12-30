#!/usr/bin/env bash
set -euo pipefail

: "${BP_PG16_RESTORE_CONTAINER:?target PostgreSQL 16 container is required}"
if (($# < 2)); then
  echo "pg_restore wrapper requires restore options and a dump path" >&2
  exit 2
fi

args=()
index=1
last_index=$#
dump_file=""
for argument in "$@"; do
  if ((index == last_index)); then
    dump_file="$argument"
  else
    args+=("$argument")
  fi
  index=$((index + 1))
done
if [[ -z "$dump_file" || ! -f "$dump_file" ]]; then
  echo "pg_restore wrapper dump file is missing" >&2
  exit 2
fi

docker exec -i \
  -e PGHOST=127.0.0.1 \
  -e PGPORT=5432 \
  -e PGUSER=postgres \
  -e PGPASSWORD=postgres \
  -e PGSSLMODE=verify-full \
  -e PGSSLROOTCERT=/tmp/bankpropensity-ci-ca.crt \
  "$BP_PG16_RESTORE_CONTAINER" \
  pg_restore "${args[@]}" - < "$dump_file"
