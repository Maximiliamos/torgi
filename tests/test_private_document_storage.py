import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from bankrotai.services.private_document_storage import (
    MAX_BYTES,
    DocumentStorageError,
    PrivateDocumentStorage,
)


def test_unsupported_platform_fails_closed(tmp_path):
    if os.name == "posix":
        pytest.skip("POSIX secure storage supported")
    with pytest.raises(DocumentStorageError, match="unsupported"):
        PrivateDocumentStorage(tmp_path, public_roots=(tmp_path / "public",))


@pytest.fixture
def store(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX dir_fd and no-follow required")
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    return PrivateDocumentStorage(root, public_roots=(tmp_path / "public",))


def test_immutable_idempotent_and_version_key(store):
    data = b"synthetic fixture"
    key = store.put(data)
    assert key == "sha256:" + hashlib.sha256(data).hexdigest()
    path = store.root / key.split(":")[1]
    before = path.stat()
    assert store.put(data) == key
    assert path.stat().st_ino == before.st_ino
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert store.read(key, size=len(data)) == data
    assert path.stat().st_mode & 0o777 == 0o600
    assert list(store.root.iterdir()) == [path]


def test_concurrent_writers_converge(store):
    data = b"concurrent synthetic fixture"
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = list(pool.map(store.put, [data] * 32))
    assert len(set(keys)) == 1
    assert len(list(store.root.iterdir())) == 1
    assert store.read(keys[0], size=len(data)) == data


def test_tampered_collision_and_size_rejected(store):
    data = b"abc"
    key = store.put(data)
    path = store.root / key.split(":")[1]
    path.write_bytes(b"xyz")
    with pytest.raises(DocumentStorageError, match="integrity"):
        store.read(key, size=3)
    with pytest.raises(DocumentStorageError, match="integrity"):
        store.put(data)
    assert path.read_bytes() == b"xyz"
    with pytest.raises(DocumentStorageError):
        store.read(key, size=4)
    for blob in [b"", b"x" * (MAX_BYTES+1)]:
        with pytest.raises(DocumentStorageError, match="size_limit"):
            store.put(blob)
    assert list(store.root.iterdir()) == [path]


@pytest.mark.parametrize("key", ["../secret", "/etc/passwd", "sha256:../x", "sha256:"+"A"*64, "sha256:"+"a"*65])
def test_traversal_rejected(store, key):
    with pytest.raises(DocumentStorageError, match="invalid_key"):
        store.read(key, size=1)


def test_symlink_entry_and_root_rejected(store, tmp_path):
    data = b"abc"
    external = tmp_path / "outside"
    external.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    (store.root / expected).symlink_to(external)
    with pytest.raises(DocumentStorageError):
        store.put(data)
    with pytest.raises(DocumentStorageError):
        store.read("sha256:"+expected, size=len(data))
    assert external.read_bytes() == data
    link = tmp_path / "link"
    link.symlink_to(store.root, target_is_directory=True)
    with pytest.raises(DocumentStorageError):
        PrivateDocumentStorage(link, public_roots=(tmp_path / "public",))


def test_public_and_permissions_fail_closed(store, tmp_path):
    with pytest.raises(DocumentStorageError):
        PrivateDocumentStorage(store.root, public_roots=())
    with pytest.raises(DocumentStorageError):
        PrivateDocumentStorage(store.root, public_roots=(tmp_path,))
    public = tmp_path / "web"
    public.mkdir(mode=0o700)
    with pytest.raises(DocumentStorageError):
        PrivateDocumentStorage(public, public_roots=(tmp_path / "another",))
    store.root.chmod(0o755)
    with pytest.raises(DocumentStorageError, match="root_not_private"):
        store.put(b"abc")


def test_unknown_key_and_fifo_fail_without_hang(store):
    key = "sha256:" + "a"*64
    with pytest.raises(DocumentStorageError):
        store.read(key, size=1)
    os.mkfifo(store.root / ("a"*64))
    with pytest.raises(DocumentStorageError):
        store.read(key, size=1)

def test_writer_opaque_key_and_digest_compatible(store):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from bankrotai.db import Base, CanonicalLot, SourceLot
    from bankrotai.documents import record_document_version

    data = b"synthetic fixture only"
    key = store.put(data)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="synthetic-storage", title="Synthetic")
        session.add(canonical)
        session.flush()
        source = SourceLot(canonical_lot_id=canonical.id, source_system="torgi.gov.ru",
                           external_id="synthetic-storage")
        session.add(source)
        session.flush()
        _, version, created = record_document_version(
            session, source_lot_id=source.id, external_document_id="synthetic-doc",
            filename="synthetic.txt", content=data, storage_key=key)
        assert created and version.storage_key == key
        assert version.sha256 == key.split(":")[1]
        assert store.read(version.storage_key, size=version.size_bytes) == data
        session.rollback()
