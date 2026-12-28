#!/usr/bin/env bash
# Encrypted PostgreSQL + S3 object-store backup bundle.
set -Eeuo pipefail
umask 077

: "${BANKPROPENSITY_DATABASE_URL:?Set BANKPROPENSITY_DATABASE_URL to the backup PostgreSQL DSN}"
: "${BANKPROPENSITY_INSTANCE:?Set BANKPROPENSITY_INSTANCE to the application cache directory}"
: "${BANKPROPENSITY_OBJECT_STORAGE_BUCKET:?Set BANKPROPENSITY_OBJECT_STORAGE_BUCKET}"
: "${BANKPROPENSITY_BACKUP_DIR:?Set BANKPROPENSITY_BACKUP_DIR}"
: "${BANKPROPENSITY_BACKUP_AGE_RECIPIENT:?Set an age recipient for encrypting backup artifacts}"
: "${BANKPROPENSITY_BACKUP_QUIESCED:?Pause web writes and workers, then set BANKPROPENSITY_BACKUP_QUIESCED=1}"
[[ "$BANKPROPENSITY_BACKUP_QUIESCED" == "1" ]] || {
  echo "Refusing a cross-system backup while application writes may still be active." >&2
  exit 1
}

for command in pg_dump tar sha256sum realpath date age aws mktemp; do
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
work="$(mktemp -d "$destination/.work.XXXXXX")"
chmod 0700 "$work"

cleanup() {
  rm -rf "$work"
}
trap cleanup EXIT

object_prefix="${BANKPROPENSITY_OBJECT_STORAGE_PREFIX:-bankpropensity}"
object_prefix="${object_prefix#/}"
object_prefix="${object_prefix%/}"
source="s3://${BANKPROPENSITY_OBJECT_STORAGE_BUCKET}/${object_prefix}"
aws_args=()
if [[ -n "${BANKPROPENSITY_OBJECT_STORAGE_ENDPOINT_URL:-}" ]]; then
  aws_args+=(--endpoint-url "$BANKPROPENSITY_OBJECT_STORAGE_ENDPOINT_URL")
fi
export AWS_DEFAULT_REGION="${BANKPROPENSITY_OBJECT_STORAGE_REGION:-${AWS_REGION:-ap-southeast-1}}"
mkdir -m 0700 "$work/object-storage"
aws "${aws_args[@]}" s3 sync --only-show-errors "$source/" "$work/object-storage/"

pg_dump --format=custom --no-owner --no-acl \
  --file="$work/database.dump" "$BANKPROPENSITY_DATABASE_URL"
tar --create --file="$work/storage-cache.tar" --directory="$storage_root" .
tar --create --file="$work/object-storage.tar" --directory="$work/object-storage" .
printf 'bucket=%s\nprefix=%s\nregion=%s\n' \
  "$BANKPROPENSITY_OBJECT_STORAGE_BUCKET" \
  "$object_prefix" \
  "${BANKPROPENSITY_OBJECT_STORAGE_REGION:-${AWS_REGION:-}}" \
  > "$work/object-storage-source.txt"

for artifact in database.dump storage-cache.tar object-storage.tar object-storage-source.txt; do
  age --encrypt --recipient "$BANKPROPENSITY_BACKUP_AGE_RECIPIENT" \
    --output "$destination/$artifact.age" "$work/$artifact"
done

(
  cd "$destination"
  sha256sum database.dump.age storage-cache.tar.age object-storage.tar.age \
    object-storage-source.txt.age > SHA256SUMS
)
chmod 0600 "$destination"/*.age "$destination/SHA256SUMS"
printf 'Encrypted backup created: %s\n' "$destination"
