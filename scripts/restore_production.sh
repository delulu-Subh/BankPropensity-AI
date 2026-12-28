#!/usr/bin/env bash
# Restore an encrypted backup into a NEW empty database and a DIFFERENT object bucket/prefix.
set -Eeuo pipefail
umask 077
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

: "${BANKPROPENSITY_RESTORE_DATABASE_URL:?Set a dedicated, empty restore database URL}"
: "${BANKPROPENSITY_BACKUP_DIR:?Set BANKPROPENSITY_BACKUP_DIR to one encrypted backup directory}"
: "${BANKPROPENSITY_RESTORE_INSTANCE:?Set a new local restore/cache directory}"
: "${BANKPROPENSITY_RESTORE_OBJECT_STORAGE_BUCKET:?Set a separate restore bucket}"
: "${AGE_IDENTITY_FILE:?Set the protected age identity file for decryption}"

for command in pg_restore pg_dump tar sha256sum realpath psql age aws mktemp python3; do
  command -v "$command" >/dev/null 2>&1 || {
    echo "Required command not found: $command" >&2
    exit 127
  }
done

backup_root="$(realpath "$BANKPROPENSITY_BACKUP_DIR")"
for artifact in database.dump.age storage-cache.tar.age object-storage.tar.age object-storage-source.txt.age SHA256SUMS; do
  [[ -f "$backup_root/$artifact" && ! -L "$backup_root/$artifact" ]] || {
    echo "Encrypted backup bundle is incomplete or contains an unsafe path." >&2
    exit 1
  }
done
(
  cd "$backup_root"
  sha256sum --check --strict SHA256SUMS
)

work="$(mktemp -d)"
chmod 0700 "$work"
cleanup() {
  rm -rf "$work"
}
trap cleanup EXIT

for artifact in database.dump storage-cache.tar object-storage.tar object-storage-source.txt; do
  age --decrypt --identity "$AGE_IDENTITY_FILE" \
    --output "$work/$artifact" "$backup_root/$artifact.age"
done

pg_restore --list "$work/database.dump" >/dev/null

# Confirm the database is empty; this script never drops existing schema objects.
existing_objects="$(psql -X -v ON_ERROR_STOP=1 -At \
  "$BANKPROPENSITY_RESTORE_DATABASE_URL" \
  -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S','f')")"
[[ "$existing_objects" == "0" ]] || {
  echo "Restore database is not empty; refusing to import over existing objects." >&2
  exit 1
}

source_bucket="$(sed -n 's/^bucket=//p' "$work/object-storage-source.txt")"
source_prefix="$(sed -n 's/^prefix=//p' "$work/object-storage-source.txt")"
target_bucket="$BANKPROPENSITY_RESTORE_OBJECT_STORAGE_BUCKET"
target_prefix="${BANKPROPENSITY_RESTORE_OBJECT_STORAGE_PREFIX:-$source_prefix}"
target_prefix="${target_prefix#/}"
target_prefix="${target_prefix%/}"
[[ -n "$source_bucket" && -n "$target_bucket" ]] || {
  echo "Backup or restore object-storage bucket is missing." >&2
  exit 1
}
[[ "$source_bucket" != "$target_bucket" || "$source_prefix" != "$target_prefix" ]] || {
  echo "Restore bucket/prefix must differ from the backup source to prevent overwriting production." >&2
  exit 1
}

target_uri="s3://$target_bucket"
[[ -z "$target_prefix" ]] || target_uri="$target_uri/$target_prefix"
restore_aws_args=()
if [[ -n "${BANKPROPENSITY_RESTORE_OBJECT_STORAGE_ENDPOINT_URL:-}" ]]; then
  restore_aws_args+=(--endpoint-url "$BANKPROPENSITY_RESTORE_OBJECT_STORAGE_ENDPOINT_URL")
fi
export AWS_DEFAULT_REGION="${BANKPROPENSITY_RESTORE_OBJECT_STORAGE_REGION:-${AWS_REGION:-ap-southeast-1}}"
prefix_args=()
if [[ -n "$target_prefix" ]]; then
  prefix_args+=(--prefix "$target_prefix/")
fi
if ! target_versions="$(aws "${restore_aws_args[@]}" s3api list-object-versions \
  --bucket "$target_bucket" "${prefix_args[@]}" --max-items 1 \
  --query 'Versions[0].Key || DeleteMarkers[0].Key' --output text)"; then
  echo "Could not verify all object versions in the restore destination; refusing to continue." >&2
  exit 1
fi
if [[ -n "$target_versions" && "$target_versions" != "None" ]]; then
  echo "Restore object-storage destination contains objects, versions, or delete markers; refusing to overwrite it." >&2
  exit 1
fi

restore_root="$BANKPROPENSITY_RESTORE_INSTANCE"
[[ ! -e "$restore_root" && ! -L "$restore_root" ]] || {
  echo "Restore cache destination must not already exist." >&2
  exit 1
}
mkdir -m 0700 -p "$restore_root"
python3 "$script_dir/safe_extract_tar.py" "$work/storage-cache.tar" "$restore_root"
mkdir -m 0700 "$work/restore-object-storage"
python3 "$script_dir/safe_extract_tar.py" \
  "$work/object-storage.tar" "$work/restore-object-storage"
aws "${restore_aws_args[@]}" s3 sync --only-show-errors "$work/restore-object-storage/" "$target_uri/"

pg_restore --exit-on-error --no-owner --no-acl \
  --dbname="$BANKPROPENSITY_RESTORE_DATABASE_URL" "$work/database.dump"

printf 'Restore completed to isolated database, bucket/prefix %s, and cache %s\n' \
  "$target_uri" "$restore_root"
printf 'Set the restore environment to the restored bucket/prefix, then run migrations and smoke tests.\n'
