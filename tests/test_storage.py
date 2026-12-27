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
