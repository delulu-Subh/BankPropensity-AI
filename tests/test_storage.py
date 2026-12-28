import json

import pandas as pd
import pytest

from bankpropensity.artifacts import ArtifactIntegrityError
from bankpropensity.storage import Storage, new_id, validate_id


def test_storage_dataset_round_trip(tmp_path):
    store = Storage(tmp_path)
    frame = pd.DataFrame({"age": [21, 35], "subscribed": ["yes", "no"]})
    dataset_id = store.save_dataset(
        frame,
        {
            "filename": "sample.csv",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
    )
    loaded = store.load_dataset(dataset_id)
    assert loaded.equals(frame)
    assert store.dataset_metadata(dataset_id)["filename"] == "sample.csv"
    assert store.list_datasets()[0]["id"] == dataset_id


def test_resource_ids_are_strictly_validated():
    identifier = new_id()
    assert validate_id(identifier) == identifier
    with pytest.raises(ValueError):
        validate_id("../secrets")


def test_json_metadata_is_written_atomically(tmp_path):
    store = Storage(tmp_path)
    destination = tmp_path / "meta.json"
    store.atomic_json(destination, {"count": 12})
    assert json.loads(destination.read_text()) == {"count": 12}
    assert not list(tmp_path.glob("tmp*"))


def test_storage_rejects_symlinked_dataset_parent(tmp_path):
    store = Storage(tmp_path / "instance")
    outside = tmp_path / "outside"
    outside.mkdir()
    original = store.datasets
    original.rmdir()
    try:
        original.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not available on this platform.")

    with pytest.raises(ArtifactIntegrityError):
        store.load_dataset("a" * 32)


def test_storage_rejects_parent_traversal_in_root_path(tmp_path):
    from bankpropensity.storage import _assert_no_symlink_ancestors

    with pytest.raises(ArtifactIntegrityError, match="parent traversal"):
        _assert_no_symlink_ancestors(tmp_path / "safe" / ".." / "outside")



def test_storage_encrypts_dataset_metadata_models_and_exports(tmp_path):
    from bankpropensity.storage import STORAGE_ENCRYPTION_MAGIC

    key = "storage-encryption-test-secret-0123456789"
    signing_key = "model-signing-test-secret-0123456789"
    store = Storage(tmp_path, signing_key=signing_key, encryption_key=key)
    private_marker = "CUSTOMER-PRIVATE-MARKER-93726"
    frame = pd.DataFrame({"customer_note": [private_marker], "subscribed": ["yes"]})
    dataset_id = store.save_dataset(
        frame, {"filename": "private.csv", "created_at": "2026-12-27T00:00:00Z"}
    )
    dataset_path = store.dataset_dir(dataset_id) / "data.csv"
    metadata_path = store.dataset_dir(dataset_id) / "metadata.json"

    assert dataset_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert metadata_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert private_marker.encode() not in dataset_path.read_bytes()
    assert store.load_dataset(dataset_id).equals(frame)
    assert store.dataset_metadata(dataset_id)["filename"] == "private.csv"

    run_id = new_id()
    manifest = store.save_model(
        run_id,
        {"sensitive_training_marker": private_marker},
        {"target_column": "subscribed", "private_marker": private_marker},
        organization_id="tenant-test",
    )
    assert manifest is not None
    model_path = store.model_dir(run_id) / "model.joblib"
    model_metadata_path = store.model_dir(run_id) / "metadata.json"
    assert model_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert model_metadata_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert private_marker.encode() not in model_path.read_bytes()
    assert store.load_model(run_id, organization_id="tenant-test") == {
        "sensitive_training_marker": private_marker
    }
    assert store.model_metadata(run_id)["private_marker"] == private_marker

    export_id = new_id()
    export = f"private-export,{private_marker}\\n".encode()
    export_path = store.save_export(export_id, ".csv", export)
    assert export_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert private_marker.encode() not in export_path.read_bytes()
    assert store.load_export(export_id, ".csv") == export


def test_storage_rejects_wrong_encryption_key_and_modified_ciphertext(tmp_path):
    from bankpropensity.artifacts import ArtifactIntegrityError

    first = Storage(tmp_path, encryption_key="first-encryption-key-01234567890")
    dataset_id = first.save_dataset(
        pd.DataFrame({"customer": ["private"], "target": ["yes"]}),
        {"filename": "private.csv"},
    )
    path = first.dataset_dir(dataset_id) / "data.csv"
    second = Storage(tmp_path, encryption_key="second-encryption-key-01234567890")
    with pytest.raises(ArtifactIntegrityError, match="authentication failed"):
        second.load_dataset(dataset_id)

    encrypted = bytearray(path.read_bytes())
    encrypted[-1] ^= 0x01
    path.write_bytes(encrypted)
    with pytest.raises(ArtifactIntegrityError, match="authentication failed"):
        first.load_dataset(dataset_id)


def test_legacy_plaintext_dataset_is_migrated_on_read(tmp_path):
    from bankpropensity.storage import STORAGE_ENCRYPTION_MAGIC

    legacy = Storage(tmp_path)
    dataset_id = legacy.save_dataset(
        pd.DataFrame({"customer": ["legacy-private"], "target": ["yes"]}),
        {"filename": "legacy.csv"},
    )
    data_path = legacy.dataset_dir(dataset_id) / "data.csv"
    assert not data_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)

    encrypted = Storage(tmp_path, encryption_key="migration-encryption-key-0123456789")
    loaded = encrypted.load_dataset(dataset_id)

    assert loaded.loc[0, "customer"] == "legacy-private"
    assert data_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)


def test_legacy_signed_model_is_verified_then_migrated_and_resigned(tmp_path):
    from bankpropensity.storage import STORAGE_ENCRYPTION_MAGIC

    signing_key = "legacy-model-signing-key-0123456789"
    legacy = Storage(tmp_path, signing_key=signing_key)
    run_id = new_id()
    legacy.save_model(
        run_id,
        {"value": "legacy-private"},
        {"target_column": "target"},
        organization_id="tenant-test",
    )
    artifact_path = legacy.model_dir(run_id) / "model.joblib"
    metadata_path = legacy.model_dir(run_id) / "metadata.json"
    assert not artifact_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)

    encrypted = Storage(
        tmp_path,
        signing_key=signing_key,
        encryption_key="legacy-model-encryption-key-0123456789",
    )
    assert encrypted.load_model(run_id, organization_id="tenant-test") == {
        "value": "legacy-private"
    }
    assert artifact_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert metadata_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    # The rebuilt HMAC manifest remains verifiable on subsequent loads.
    assert encrypted.load_model(run_id, organization_id="tenant-test") == {
        "value": "legacy-private"
    }



def test_interrupted_legacy_model_encryption_migration_resumes_on_next_load(
    tmp_path, monkeypatch
):
    signing_key = "interrupted-model-signing-key-0123456789"
    encryption_key = "interrupted-model-encryption-key-0123456789"
    legacy = Storage(tmp_path, signing_key=signing_key)
    run_id = new_id()
    expected = {"value": "legacy-model-value"}
    legacy.save_model(
        run_id,
        expected,
        {"target_column": "target"},
        organization_id="tenant-test",
    )

    encrypted = Storage(
        tmp_path,
        signing_key=signing_key,
        encryption_key=encryption_key,
    )
    original_write = encrypted.write_secure_file
    calls = 0

    def simulate_process_crash(path, plaintext):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated interruption between model file replacements")
        return original_write(path, plaintext)

    monkeypatch.setattr(encrypted, "write_secure_file", simulate_process_crash)
    with pytest.raises(OSError, match="simulated interruption"):
        encrypted.load_model(run_id, organization_id="tenant-test")

    marker = encrypted.model_dir(run_id) / ".encryption-migration.json"
    assert marker.is_file()

    resumed = Storage(
        tmp_path,
        signing_key=signing_key,
        encryption_key=encryption_key,
    )
    assert resumed.load_model(run_id, organization_id="tenant-test") == expected
    assert not marker.exists()
    # The re-signed manifest must validate on all later loads.
    assert resumed.load_model(run_id, organization_id="tenant-test") == expected


def test_s3_object_storage_encrypts_and_rehydrates_complete_resources(
    tmp_path, monkeypatch
):
    import io
    import shutil
    import sys
    import types

    objects = {}
    delete_failures = {"enabled": False}

    class FakePaginator:
        def paginate(self, *, Bucket, Prefix):
            contents = [
                {"Key": key}
                for key in sorted(objects)
                if key.startswith(Prefix)
            ]
            yield {"Contents": contents}

    class FakeS3:
        def put_object(self, *, Bucket, Key, Body, **kwargs):
            objects[Key] = bytes(Body)
            self.last_put = kwargs
            return {"ETag": "test-etag"}

        def get_object(self, *, Bucket, Key):
            if Key not in objects:
                raise FileNotFoundError(Key)
            return {"Body": io.BytesIO(objects[Key])}

        def get_paginator(self, operation):
            assert operation == "list_objects_v2"
            return FakePaginator()

        def delete_objects(self, *, Bucket, Delete):
            if delete_failures["enabled"]:
                return {
                    "Errors": [
                        {"Key": item["Key"], "Code": "AccessDenied"}
                        for item in Delete["Objects"]
                    ]
                }
            for item in Delete["Objects"]:
                objects.pop(item["Key"], None)
            return {"Deleted": Delete["Objects"]}

        def delete_object(self, *, Bucket, Key):
            objects.pop(Key, None)

        def head_bucket(self, *, Bucket):
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    client = FakeS3()
    boto3_module = types.ModuleType("boto3")
    boto3_module.client = lambda **kwargs: client
    botocore_module = types.ModuleType("botocore")
    botocore_module.__path__ = []
    config_module = types.ModuleType("botocore.config")

    class FakeConfig:
        def __init__(self, **kwargs):
            self.options = kwargs

    config_module.Config = FakeConfig
    monkeypatch.setitem(sys.modules, "boto3", boto3_module)
    monkeypatch.setitem(sys.modules, "botocore", botocore_module)
    monkeypatch.setitem(sys.modules, "botocore.config", config_module)
    monkeypatch.setenv("BANKPROPENSITY_ENV", "development")
    monkeypatch.setenv("BANKPROPENSITY_OBJECT_STORAGE_BUCKET", "bp-test-bucket")
    monkeypatch.setenv("BANKPROPENSITY_OBJECT_STORAGE_PREFIX", "unit-tests/bankpropensity")
    monkeypatch.setenv("BANKPROPENSITY_OBJECT_STORAGE_SSE", "AES256")
    monkeypatch.delenv("BANKPROPENSITY_OBJECT_STORAGE_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("BANKPROPENSITY_OBJECT_STORAGE_SECRET_ACCESS_KEY", raising=False)

    signing_key = "s3-test-model-signing-key-0123456789"
    encryption_key = "s3-test-storage-encryption-key-0123456789"
    store = Storage(
        tmp_path,
        signing_key=signing_key,
        encryption_key=encryption_key,
    )
    assert store.check_object_storage() is True

    private_marker = "REMOTE-CUSTOMER-DATA-DO-NOT-LEAK"
    frame = pd.DataFrame(
        {"customer_note": [private_marker, "second row"], "subscribed": ["yes", "no"]}
    )
    dataset_id = store.save_dataset(frame, {"filename": "remote.csv"})
    run_id = new_id()
    store.save_model(
        run_id,
        {"private_marker": private_marker},
        {"filename": "remote.csv", "private_marker": private_marker},
        organization_id="tenant-remote-test",
    )
    export_id = new_id()
    export_bytes = f"customer_note\\n{private_marker}\\n".encode()
    store.save_export(export_id, ".csv", export_bytes)

    encrypted_objects = {
        key: value for key, value in objects.items() if not key.endswith("/manifest.json")
    }
    assert encrypted_objects
    assert all(value.startswith(b"BPSTOR1:") for value in encrypted_objects.values())
    assert all(private_marker.encode() not in value for value in encrypted_objects.values())
    assert any(key.endswith("/manifest.json") for key in objects)
    assert client.last_put["ServerSideEncryption"] == "AES256"

    # Simulate another container: no local cache, but the same configured bucket/prefix.
    shutil.rmtree(store.dataset_dir(dataset_id))
    shutil.rmtree(store.model_dir(run_id))
    store.export_path(export_id, ".csv").unlink()

    assert store.load_dataset(dataset_id).equals(frame)
    assert store.dataset_metadata(dataset_id)["filename"] == "remote.csv"
    assert store.load_model(run_id, organization_id="tenant-remote-test") == {
        "private_marker": private_marker
    }
    assert store.model_metadata(run_id)["private_marker"] == private_marker
    assert store.load_export(export_id, ".csv") == export_bytes

    # S3 can return HTTP 200 with per-object deletion errors. Do not remove
    # the local copy or report cleanup as complete in that case.
    dataset_directory = store.dataset_dir(dataset_id)
    delete_failures["enabled"] = True
    with pytest.raises(ArtifactIntegrityError, match="failed deletions"):
        store.delete_dataset_files(dataset_id)
    assert dataset_directory.is_dir()
    assert any(
        key.startswith(f"unit-tests/bankpropensity/datasets/{dataset_id}/")
        for key in objects
    )

    # A retry after permissions recover must remove the remaining remote and local data.
    delete_failures["enabled"] = False
    store.delete_dataset_files(dataset_id)
    store.delete_model_files(run_id)
    store.delete_export_file(export_id, ".csv")
    assert not objects


def test_production_storage_requires_durable_object_bucket(tmp_path, monkeypatch):
    monkeypatch.setenv("BANKPROPENSITY_ENV", "development")
    monkeypatch.delenv("BANKPROPENSITY_OBJECT_STORAGE_BUCKET", raising=False)

    with pytest.raises(ArtifactIntegrityError, match="OBJECT_STORAGE_BUCKET"):
        Storage(
            tmp_path,
            encryption_key="required-storage-encryption-key-0123456789",
            object_storage_required=True,
        )
