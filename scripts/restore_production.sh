#!/usr/bin/env bash
# Restore a backup into a NEW, EMPTY database and a NEW storage directory.
set -Eeuo pipefail

: "${BANKPROPENSITY_RESTORE_DATABASE_URL:?Set a dedicated, empty restore database URL}"
: "${BANKPROPENSITY_BACKUP_DIR:?Set BANKPROPENSITY_BACKUP_DIR to one backup directory}"
: "${BANKPROPENSITY_RESTORE_INSTANCE:?Set a new restore storage directory}"

for command in pg_restore tar sha256sum realpath; do
  command -v "$command" >/dev/null 2>&1 || {
    echo "Required command not found: $command" >&2
    exit 127
  }
done

backup_root="$(realpath "$BANKPROPENSITY_BACKUP_DIR")"
[[ -f "$backup_root/database.dump" && -f "$backup_root/storage.tar" && -f "$backup_root/SHA256SUMS" ]] || {
  echo "Backup bundle is incomplete." >&2
  exit 1
}
(
  cd "$backup_root"
  sha256sum --check --strict SHA256SUMS
)
pg_restore --list "$backup_root/database.dump" >/dev/null

restore_root="$BANKPROPENSITY_RESTORE_INSTANCE"
[[ ! -e "$restore_root" && ! -L "$restore_root" ]] || {
  echo "Restore storage destination must not already exist." >&2
  exit 1
}
mkdir -m 0700 -p "$restore_root"
tar --extract --file="$backup_root/storage.tar" --directory="$restore_root" \
  --no-same-owner --no-same-permissions

# This command intentionally does not drop schemas or objects. The target must be
# a newly created, empty database reserved for this restore drill.
pg_restore --exit-on-error --no-owner --no-acl \
  --dbname="$BANKPROPENSITY_RESTORE_DATABASE_URL" "$backup_root/database.dump"

printf 'Restore completed to the supplied isolated database and %s\n' "$restore_root"
printf 'Run migrations/status checks and an application smoke test before accepting it.\n'
