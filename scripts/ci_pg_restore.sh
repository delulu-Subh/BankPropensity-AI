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
for ((index = 0; index < ${#args[@]} - 1; index++)); do
  if [[ "${args[index]}" == "--port" ]]; then
    args[index + 1]="5432"
  fi
done

container_dump="/tmp/bankpropensity-ci-restore-${GITHUB_RUN_ID:-ci}-${GITHUB_RUN_ATTEMPT:-1}.dump"
cleanup() {
  docker exec "$BP_PG16_RESTORE_CONTAINER" rm -f "$container_dump" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker cp "$dump_file" "$BP_PG16_RESTORE_CONTAINER:$container_dump"
docker exec \
  -e PGHOST=127.0.0.1 \
  -e PGPORT=5432 \
  -e PGUSER=postgres \
  -e PGPASSWORD=postgres \
  -e PGSSLMODE=verify-full \
  -e PGSSLROOTCERT=/tmp/bankpropensity-ci-ca.crt \
  "$BP_PG16_RESTORE_CONTAINER" \
  pg_restore "${args[@]}" "$container_dump"
