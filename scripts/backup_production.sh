#!/usr/bin/env bash
# Create a timestamped PostgreSQL + local-storage backup bundle.
set -Eeuo pipefail

: "${BANKPROPENSITY_DATABASE_URL:?Set BANKPROPENSITY_DATABASE_URL to the backup PostgreSQL DSN}"
: "${BANKPROPENSITY_INSTANCE:?Set BANKPROPENSITY_INSTANCE to the application storage directory}"
: "${BANKPROPENSITY_BACKUP_DIR:?Set BANKPROPENSITY_BACKUP_DIR to the backup parent directory}"

for command in pg_dump tar sha256sum realpath date; do
  command -v "$command" >/dev/null 2>&1 || {
    echo "Required command not found: $command" >&2
    exit 127
  }
done

storage_root="$(realpath "$BANKPROPENSITY_INSTANCE")"
[[ -d "$storage_root" && ! -L "$BANKPROPENSITY_INSTANCE" ]] || {
  echo "Application storage root must be an existing, non-symlink directory." >&2
  exit 1
}
mkdir -p "$BANKPROPENSITY_BACKUP_DIR"
backup_root="$(realpath "$BANKPROPENSITY_BACKUP_DIR")"
backup_id="$(date -u +%Y%m%dT%H%M%SZ)"
destination="$backup_root/$backup_id"
mkdir -m 0700 "$destination"

cleanup() {
  if [[ -n "${tmp_db:-}" && -f "$tmp_db" ]]; then rm -f "$tmp_db"; fi
  if [[ -n "${tmp_storage:-}" && -f "$tmp_storage" ]]; then rm -f "$tmp_storage"; fi
}
trap cleanup EXIT

tmp_db="$destination/database.dump.partial"
tmp_storage="$destination/storage.tar.partial"

pg_dump --format=custom --no-owner --no-acl \
  --file="$tmp_db" "$BANKPROPENSITY_DATABASE_URL"
tar --create --file="$tmp_storage" --directory="$storage_root" .

mv "$tmp_db" "$destination/database.dump"
mv "$tmp_storage" "$destination/storage.tar"
(
  cd "$destination"
  sha256sum database.dump storage.tar > SHA256SUMS
)
chmod 0600 "$destination/database.dump" "$destination/storage.tar" "$destination/SHA256SUMS"
printf 'Backup created: %s\n' "$destination"
