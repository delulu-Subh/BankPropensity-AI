#!/usr/bin/env bash
set -euo pipefail

: "${BP_PG16_DUMP_CONTAINER:?source PostgreSQL 16 container is required}"
output_file=""
args=()
while (($#)); do
  if [[ "$1" == "--file" ]]; then
    if (($# < 2)); then
      echo "pg_dump wrapper received --file without a path" >&2
      exit 2
    fi
    output_file="$2"
    shift 2
  else
    args+=("$1")
    shift
  fi
done
if [[ -z "$output_file" ]]; then
  echo "pg_dump wrapper requires --file" >&2
  exit 2
fi
for ((index = 0; index < ${#args[@]} - 1; index++)); do
  if [[ "${args[index]}" == "--port" ]]; then
    args[index + 1]="5432"
  fi
done

mkdir -p "$(dirname "$output_file")"
container_dump="/tmp/bankpropensity-ci-dump-${GITHUB_RUN_ID:-ci}-${GITHUB_RUN_ATTEMPT:-1}.dump"
cleanup() {
  docker exec "$BP_PG16_DUMP_CONTAINER" rm -f "$container_dump" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker exec \
  -e PGHOST=127.0.0.1 \
  -e PGPORT=5432 \
  -e PGUSER=postgres \
  -e PGPASSWORD=postgres \
  -e PGSSLMODE=verify-full \
  -e PGSSLROOTCERT=/tmp/bankpropensity-ci-ca.crt \
  "$BP_PG16_DUMP_CONTAINER" \
  pg_dump "${args[@]}" --file "$container_dump"
docker cp "$BP_PG16_DUMP_CONTAINER:$container_dump" "$output_file"
