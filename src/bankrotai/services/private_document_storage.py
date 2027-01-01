"""Explicit private immutable document bytes; no collector, DB or serving code."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
from contextlib import contextmanager
from typing import Iterator

MAX_BYTES = 8 * 1024 * 1024
_KEY = re.compile(r"sha256:([0-9a-f]{64})")
_PUBLIC_PARTS = {"public", "web", "www", "wwwroot", "static", "assets", "html"}


class DocumentStorageError(ValueError):
    """Sanitized error; no document values or storage paths."""


def _absolute(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
        raise DocumentStorageError("invalid_root")
    return path


def _name(key: str) -> str:
    match = _KEY.fullmatch(key) if isinstance(key, str) else None
    if match is None:
        raise DocumentStorageError("invalid_key")
    return match[1]


def _verify_file(fd: int, size: int) -> None:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != size):
        raise DocumentStorageError("unsafe_or_changed_file")


class PrivateDocumentStorage:
    """Opt-in POSIX storage for a service-owned 0700 pre-existing directory.

    Never accepts an arbitrary pathname as a key. No Windows fallback that
    could follow reparse points. Operator supplies every served/public root.
    """

    def __init__(self, root: Path, *, public_roots: tuple[Path, ...]):
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            raise DocumentStorageError("secure_storage_unsupported")
        self.root = _absolute(Path(root))
        if not public_roots or _PUBLIC_PARTS.intersection(x.casefold() for x in self.root.parts):
            raise DocumentStorageError("public_root_not_excluded")
        for raw in public_roots:
            public = _absolute(Path(raw))
            # A served path may be a symlink; compare its resolved target too.
            for candidate in (public, public.resolve()):
                if (candidate == self.root or self.root.is_relative_to(candidate)
                        or candidate.is_relative_to(self.root)):
                    raise DocumentStorageError("public_root_not_excluded")
        with self._root_fd():
            pass

    @contextmanager
    def _root_fd(self) -> Iterator[int]:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.root.anchor, flags)
        try:
            for part in self.root.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                info = os.fstat(fd)
                # Writable shared ancestors are unsafe unless sticky (e.g. /tmp).
                if info.st_uid not in (0, os.geteuid()) or (
                        info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                    raise DocumentStorageError("unsafe_root_ancestor")
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise DocumentStorageError("root_not_private")
            yield fd
        except OSError:
            raise DocumentStorageError("storage_io_failed") from None
        finally:
            os.close(fd)

    def _read(self, root_fd: int, name: str, size: int) -> bytes:
        if type(size) is not int or not 0 < size <= MAX_BYTES:
            raise DocumentStorageError("size_limit")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
        with os.fdopen(fd, "rb") as handle:
            _verify_file(handle.fileno(), size)
            data = handle.read(size + 1)
            _verify_file(handle.fileno(), size)
        if len(data) != size or hashlib.sha256(data).hexdigest() != name:
            raise DocumentStorageError("content_integrity")
        return data

    def read(self, key: str, *, size: int) -> bytes:
        name = _name(key)
        with self._root_fd() as root_fd:
            return self._read(root_fd, name, size)

    def put(self, content: bytes) -> str:
        if not isinstance(content, bytes) or not 0 < len(content) <= MAX_BYTES:
            raise DocumentStorageError("size_limit")
        name = hashlib.sha256(content).hexdigest()
        key = "sha256:" + name
        with self._root_fd() as root_fd:
            temp = ".tmp-" + secrets.token_hex(16)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=root_fd)
            try:
                with os.fdopen(fd, "wb") as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    # Atomic no-replace publication; concurrent writers converge.
                    os.link(temp, name, src_dir_fd=root_fd, dst_dir_fd=root_fd,
                            follow_symlinks=False)
                    os.fsync(root_fd)
                except FileExistsError:
                    pass
                if self._read(root_fd, name, len(content)) != content:
                    raise DocumentStorageError("content_collision")
            finally:
                os.unlink(temp, dir_fd=root_fd)
                os.fsync(root_fd)
        return key
