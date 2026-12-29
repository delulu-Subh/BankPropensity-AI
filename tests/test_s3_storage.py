"""S3-compatible artifact storage contract tests using a deterministic fake client."""

from __future__ import annotations

# isort: skip_file
import shutil
from pathlib import Path

import pandas as pd
import pytest

from bankpropensity.artifacts import ArtifactIntegrityError
from bankpropensity.storage import S3Storage, Storage, create_storage, new_id


class MissingS3Object(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "NoSuchKey"}}


class FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.upload_options: dict[tuple[str, str], dict[str, str]] = {}
        self.fail_download = False

    def head_bucket(self, *, Bucket):
        if not Bucket:
            raise ValueError("bucket required")

    def upload_file(self, filename, bucket, key, *, ExtraArgs):
        self.objects[(bucket, key)] = Path(filename).read_bytes()
        self.upload_options[(bucket, key)] = dict(ExtraArgs)

    def download_file(self, bucket, key, filename):
        if self.fail_download:
            raise OSError("simulated object-store read failure")
        try:
            payload = self.objects[(bucket, key)]
        except KeyError as exc:
            raise MissingS3Object() from exc
        Path(filename).write_bytes(payload)

    def list_objects_v2(
        self,
        *,
        Bucket,
        Prefix,
        ContinuationToken=None,
        MaxKeys=1000,
    ):
        keys = sorted(
            key for bucket, key in self.objects if bucket == Bucket and key.startswith(Prefix)
        )
        if ContinuationToken:
            keys = [key for key in keys if key > ContinuationToken]
        page = keys[:MaxKeys]
        truncated = len(keys) > len(page)
        return {
            "Contents": [{"Key": key} for key in page],
            "IsTruncated": truncated,
            "NextContinuationToken": page[-1] if truncated else None,
        }

    def delete_objects(self, *, Bucket, Delete):
        errors = []
        for item in Delete["Objects"]:
            key = item["Key"]
            self.objects.pop((Bucket, key), None)
        return {"Deleted": Delete["Objects"], "Errors": errors}


def build_store(tmp_path, client=None):
    return S3Storage(
        tmp_path / "cache",
        bucket="bankpropensity-test",
        region="ap-southeast-1",
        prefix="integration-tests/bankpropensity",
        signing_key="s3-test-signing-key-with-more-than-32-characters",
        encryption_key="s3-test-encryption-key-with-more-than-32-characters",
        s3_client=client or FakeS3Client(),
    )


def test_s3_dataset_round_trip_listing_and_remote_delete(tmp_path):
    client = FakeS3Client()
    store = build_store(tmp_path, client)
    frame = pd.DataFrame(
        {
            "customer_id": ["00123", "00456"],
            "age": [21, 35],
            "subscribed": ["yes", "no"],
        }
    )

    dataset_id = store.save_dataset(
        frame,
        {"filename": "customers.csv", "created_at": "2026-12-29T00:00:00Z"},
    )
    prefix = "integration-tests/bankpropensity/datasets/" + dataset_id + "/"
    remote = {
        key: value
        for (bucket, key), value in client.objects.items()
        if bucket == "bankpropensity-test" and key.startswith(prefix)
    }
    assert set(remote) == {prefix + "data.csv", prefix + "metadata.json"}
    assert all(value.startswith(b"BPSTOR1:") for value in remote.values())
    assert all(
        options.get("ServerSideEncryption") == "AES256"
        for options in client.upload_options.values()
    )

    shutil.rmtree(store.dataset_dir(dataset_id))
    assert store.load_dataset(dataset_id).equals(frame)
    assert store.list_datasets()[0]["id"] == dataset_id

    store.delete_dataset_files(dataset_id)
    assert not any(key.startswith(prefix) for _, key in client.objects)


def test_s3_model_manifest_is_published_and_model_can_be_loaded(tmp_path):
    client = FakeS3Client()
    store = build_store(tmp_path / "web", client)
    worker_store = build_store(tmp_path / "worker", client)
    run_id = new_id()
    organization_id = "s3-tenant-001"
    manifest = store.save_model(
        run_id,
        {"estimator": {"kind": "test", "weights": [0.25, 0.75]}},
        {"model_type": "test", "created_at": "2026-12-29T00:00:00Z"},
        organization_id=organization_id,
    )
    assert manifest is not None
    prefix = "integration-tests/bankpropensity/models/" + run_id + "/"
    keys = [
        key
        for bucket, key in client.objects
        if bucket == "bankpropensity-test" and key.startswith(prefix)
    ]
    assert set(keys) == {
        prefix + "model.joblib",
        prefix + "metadata.json",
        prefix + "manifest.json",
    }

    assert not worker_store.model_dir(run_id).exists()
    assert worker_store.list_models()[0]["id"] == run_id
    shutil.rmtree(worker_store.model_dir(run_id))
    assert not worker_store.model_dir(run_id).exists()
    bundle = worker_store.load_model(
        run_id,
        organization_id=organization_id,
        require_signature=True,
    )
    assert bundle == {"estimator": {"kind": "test", "weights": [0.25, 0.75]}}


def test_s3_export_round_trip_and_delete(tmp_path):
    client = FakeS3Client()
    store = build_store(tmp_path / "web", client)
    worker_store = build_store(tmp_path / "worker", client)
    export_id = new_id()
    payload = b"encrypted export payload"
    store.save_export(export_id, ".csv", payload)

    assert worker_store.load_export(export_id, ".csv") == payload
    key = "integration-tests/bankpropensity/exports/" + export_id + ".csv"
    assert (("bankpropensity-test", key) in client.objects)
    store.delete_export_file(export_id, ".csv")
    assert ("bankpropensity-test", key) not in client.objects


def test_s3_storage_requires_a_bucket_when_selected(tmp_path, monkeypatch):
    monkeypatch.setenv("BANKPROPENSITY_STORAGE_BACKEND", "s3")
    monkeypatch.delenv("BANKPROPENSITY_S3_BUCKET", raising=False)
    with pytest.raises(ArtifactIntegrityError, match="BANKPROPENSITY_S3_BUCKET"):
        create_storage(
            tmp_path / "cache",
            signing_key="s3-test-signing-key-with-more-than-32-characters",
            encryption_key="s3-test-encryption-key-with-more-than-32-characters",
        )


def test_s3_production_rejects_plain_http_custom_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("BANKPROPENSITY_ENV", "production")
    with pytest.raises(ArtifactIntegrityError, match="must use HTTPS"):
        S3Storage(
            tmp_path / "cache",
            bucket="bankpropensity-test",
            region="ap-southeast-1",
            endpoint_url="http://object-store.internal",
            signing_key="s3-test-signing-key-with-more-than-32-characters",
            encryption_key="s3-test-encryption-key-with-more-than-32-characters",
            s3_client=FakeS3Client(),
        )


def test_s3_cache_refuses_symlinked_ancestor_before_writing(tmp_path):
    client = FakeS3Client()
    store = build_store(tmp_path, client)
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = store.root / "linked"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not available on this platform.")

    with pytest.raises(ArtifactIntegrityError, match="symlinked path component"):
        store.write_secure_file(linked / "stolen.bin", b"must not be written")
    assert list(outside.iterdir()) == []
    assert not client.objects


def test_s3_dataset_is_readable_from_a_second_instance_cache(tmp_path):
    client = FakeS3Client()
    web_store = build_store(tmp_path / "web", client)
    worker_store = build_store(tmp_path / "worker", client)
    frame = pd.DataFrame(
        {
            "customer_id": ["00123", "00456"],
            "balance": [1200, 850],
            "subscribed": ["yes", "no"],
        }
    )

    dataset_id = web_store.save_dataset(
        frame,
        {"filename": "cross-instance.csv", "created_at": "2026-12-29T00:00:00Z"},
    )
    assert not worker_store.dataset_dir(dataset_id).exists()
    loaded = worker_store.load_dataset(dataset_id)

    assert loaded.equals(frame)
    assert worker_store.dataset_metadata(dataset_id)["filename"] == "cross-instance.csv"
    assert worker_store.dataset_dir(dataset_id).is_dir()


def test_s3_backup_snapshot_exports_complete_prefix(tmp_path):
    client = FakeS3Client()
    web_store = build_store(tmp_path / "web", client)
    frame = pd.DataFrame({"customer_id": ["001", "002"], "balance": [100, 200]})
    dataset_id = web_store.save_dataset(
        frame,
        {"filename": "snapshot.csv", "created_at": "2026-12-29T00:00:00Z"},
    )
    model_id = new_id()
    web_store.save_model(
        model_id,
        {"estimator": {"weights": [0.1, 0.9]}},
        {"model_type": "snapshot", "created_at": "2026-12-29T00:00:00Z"},
        organization_id="s3-tenant-snapshot",
    )
    export_id = new_id()
    web_store.save_export(export_id, ".csv", b"snapshot export")

    snapshot = tmp_path / "backup-snapshot"
    file_count = web_store.materialize_backup_snapshot(snapshot)
    assert file_count == 6
    assert (snapshot / "datasets" / dataset_id / "data.csv").is_file()
    assert (snapshot / "models" / model_id / "manifest.json").is_file()
    assert (snapshot / "exports" / f"{export_id}.csv").is_file()

    restored_local = Storage(
        snapshot,
        signing_key="s3-test-signing-key-with-more-than-32-characters",
        encryption_key="s3-test-encryption-key-with-more-than-32-characters",
    )
    assert restored_local.load_dataset(dataset_id).equals(frame)
    assert restored_local.load_model(
        model_id,
        organization_id="s3-tenant-snapshot",
        require_signature=True,
    ) == {"estimator": {"weights": [0.1, 0.9]}}
    assert restored_local.load_export(export_id, ".csv") == b"snapshot export"


def test_s3_restore_imports_complete_snapshot_into_empty_prefix(tmp_path):
    client = FakeS3Client()
    source = Storage(
        tmp_path / "local-snapshot",
        signing_key="s3-test-signing-key-with-more-than-32-characters",
        encryption_key="s3-test-encryption-key-with-more-than-32-characters",
    )
    frame = pd.DataFrame({"customer_id": ["0007", "0008"], "balance": [7, 8]})
    dataset_id = source.save_dataset(
        frame,
        {"filename": "import.csv", "created_at": "2026-12-29T00:00:00Z"},
    )
    model_id = new_id()
    source.save_model(
        model_id,
        {"estimator": {"weights": [0.3, 0.7]}},
        {"model_type": "import", "created_at": "2026-12-29T00:00:00Z"},
        organization_id="s3-tenant-import",
    )
    export_id = new_id()
    source.save_export(export_id, ".pdf", b"restored report")

    web_store = build_store(tmp_path / "web", client)
    assert web_store.require_empty_prefix() is None
    imported = web_store.import_backup_snapshot(source.root)
    assert imported == 6

    worker_store = build_store(tmp_path / "worker", client)
    assert worker_store.load_dataset(dataset_id).equals(frame)
    assert worker_store.load_model(
        model_id,
        organization_id="s3-tenant-import",
        require_signature=True,
    ) == {"estimator": {"weights": [0.3, 0.7]}}
    assert worker_store.load_export(export_id, ".pdf") == b"restored report"


def test_s3_restore_refuses_non_empty_prefix_without_mutating_it(tmp_path):
    client = FakeS3Client()
    client.objects[
        ("bankpropensity-test", "integration-tests/bankpropensity/old/object.bin")
    ] = b"existing"
    store = build_store(tmp_path / "store", client)
    source = tmp_path / "source"
    source.mkdir()
    (source / "artifact.enc").write_bytes(b"snapshot")

    with pytest.raises(ArtifactIntegrityError, match="prefix must be empty"):
        store.import_backup_snapshot(source)
    assert client.objects[
        ("bankpropensity-test", "integration-tests/bankpropensity/old/object.bin")
    ] == b"existing"


def test_s3_backup_materialization_rejects_unsafe_remote_keys(tmp_path):
    client = FakeS3Client()
    client.objects[
        ("bankpropensity-test", "integration-tests/bankpropensity/../escape.bin")
    ] = b"unsafe"
    store = build_store(tmp_path / "store", client)
    snapshot = tmp_path / "snapshot"

    with pytest.raises(ArtifactIntegrityError, match="unsafe object key"):
        store.materialize_backup_snapshot(snapshot)
    assert not (tmp_path / "escape.bin").exists()


def test_s3_backup_snapshot_accepts_empty_artifact_prefix(tmp_path):
    store = build_store(tmp_path / "empty", FakeS3Client())
    snapshot = tmp_path / "empty-snapshot"

    assert store.materialize_backup_snapshot(snapshot) == 0
    assert snapshot.is_dir()
    assert list(snapshot.iterdir()) == []


def test_s3_backup_rejects_single_backslash_windows_traversal(tmp_path):
    client = FakeS3Client()
    unsafe_key = (
        "integration-tests/bankpropensity/"
        "..\\..\\outside.txt"
    )
    client.objects[("bankpropensity-test", unsafe_key)] = b"must-not-escape"
    store = build_store(tmp_path / "cache", client)
    snapshot = tmp_path / "snapshot"

    with pytest.raises(ArtifactIntegrityError, match="unsafe object key"):
        store.materialize_backup_snapshot(snapshot)
    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path.parent / "outside.txt").exists()


def test_s3_model_refresh_failure_preserves_existing_reader_cache(tmp_path):
    client = FakeS3Client()
    store = build_store(tmp_path / "cache", client)
    model_id = new_id()
    model_directory = store.model_dir(model_id)
    model_directory.mkdir(parents=True)
    cached_model = model_directory / "model.joblib"
    cached_model.write_bytes(b"old-reader-still-has-this-file")
    remote_key = (
        "integration-tests/bankpropensity/models/"
        + model_id
        + "/model.joblib"
    )
    client.objects[("bankpropensity-test", remote_key)] = b"new-model-bytes"

    client.fail_download = True
    with pytest.raises(ArtifactIntegrityError, match="Could not retrieve"):
        store._download_directory(model_directory)

    assert cached_model.read_bytes() == b"old-reader-still-has-this-file"

def test_s3_missing_remote_object_preserves_existing_cache_but_fails_closed(tmp_path):
    store = build_store(tmp_path / "cache", FakeS3Client())
    run_id = new_id()
    cached_path = store.model_dir(run_id) / "model.joblib"
    cached_path.parent.mkdir(parents=True)
    cached_path.write_bytes(b"previously-published-model")

    assert store._download_remote_file(cached_path) is False
    assert cached_path.read_bytes() == b"previously-published-model"

    with pytest.raises(FileNotFoundError, match="Stored artifact was not found"):
        store.read_secure_file(cached_path)
    # A concurrent in-flight reader that already opened the cache is not disrupted,
    # but a new request cannot load an artifact whose remote object is missing.
    assert cached_path.read_bytes() == b"previously-published-model"
