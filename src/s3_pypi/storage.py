"""Storage layer backed by OpenDAL — S3, local filesystem, or any supported backend.

Cache file ``.cache/index.json`` keeps track of all known wheels so
incremental uploads don't require a full bucket scan.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import opendal

from .parser import WheelInfo, parse_key

logger = logging.getLogger(__name__)

WHEELS_PREFIX = "wheels/"
SIMPLE_PREFIX = "simple/"
CACHE_KEY = ".cache/index.json"
_CHUNK_SIZE = 8 * 1024 * 1024


@dataclass
class CacheData:
    """In-memory representation of the cache file."""

    packages: dict[str, list[dict[str, Any]]]
    """Normalized package name → list of {filename, sha256?, upload_time?}."""

    serial: int = 0
    """Repository-wide monotonic change counter (PEP 503 ``SERIAL``)."""

    @classmethod
    def empty(cls) -> CacheData:
        return cls(packages={})

    def add_wheel(self, wheel: WheelInfo) -> None:
        """Add or update a wheel entry. Every mutation bumps the serial."""
        name = wheel.normalized_name
        entries = self.packages.setdefault(name, [])
        for entry in entries:
            if entry["filename"] == wheel.filename:
                self._populate_entry(entry, wheel)
                self.serial += 1
                return
        entry: dict[str, Any] = {"filename": wheel.filename}
        self._populate_entry(entry, wheel)
        entries.append(entry)
        self.serial += 1

    @staticmethod
    def _populate_entry(entry: dict[str, Any], wheel: WheelInfo) -> None:
        if wheel.sha256:
            entry["sha256"] = wheel.sha256
        if wheel.upload_time is not None:
            entry["upload_time"] = wheel.upload_time.isoformat()
        if wheel.requires_python:
            entry["requires_python"] = wheel.requires_python
        if wheel.dist_info_metadata:
            entry["dist_info_metadata"] = wheel.dist_info_metadata

    def remove_wheel(self, filename: str, normalized_name: str) -> None:
        """Remove a wheel entry. Bumps the serial only if something changed."""
        entries = self.packages.get(normalized_name, [])
        remaining = [e for e in entries if e["filename"] != filename]
        if len(remaining) != len(entries):
            self.serial += 1
        if remaining:
            self.packages[normalized_name] = remaining
        else:
            self.packages.pop(normalized_name, None)

    def to_wheel_infos(self) -> list[WheelInfo]:
        """Convert all cached entries to WheelInfo objects."""
        wheels: list[WheelInfo] = []
        for _name, entries in self.packages.items():
            for entry in entries:
                info = parse_key(entry["filename"])
                if info is None:
                    continue
                upload_time = None
                if "upload_time" in entry:
                    try:
                        upload_time = datetime.fromisoformat(entry["upload_time"])
                    except (ValueError, TypeError):
                        pass
                wheels.append(WheelInfo(
                    name=info.name,
                    version=info.version,
                    filename=info.filename,
                    sha256=entry.get("sha256"),
                    upload_time=upload_time,
                    requires_python=entry.get("requires_python"),
                    dist_info_metadata=entry.get("dist_info_metadata"),
                ))
        return wheels


class Storage:
    """Unified storage for wheels and index pages."""

    def __init__(self, op: opendal.Operator, local_root: str | None = None):
        self._op = op
        # Local filesystem root, used for cross-process cache locking.
        self._local_root = local_root

    @classmethod
    def from_uri(cls, uri: str) -> Storage:
        """Create a Storage from a URI or local path.

        Examples::

            Storage.from_uri("s3://my-bucket?region=us-east-1")
            Storage.from_uri("./local-dir")
        """
        if "://" in uri:
            op = opendal.Operator.from_uri(uri)
            return cls(op)
        op = opendal.Operator("fs", root=uri)
        return cls(op, local_root=uri)

    # ── raw I/O ──────────────────────────────────────────────────────

    def read(self, path: str) -> bytes | None:
        """Read raw bytes. Returns None if not found."""
        try:
            return self._op.read(path)
        except opendal.exceptions.NotFound:
            return None

    def write(self, path: str, data: bytes) -> None:
        self._op.write(path, data)

    def delete(self, path: str) -> None:
        try:
            self._op.delete(path)
        except opendal.exceptions.NotFound:
            pass

    def upload_file(self, local_path: str, remote_key: str) -> None:
        """Upload a local file to the remote in chunks (bounded memory)."""
        with open(local_path, "rb") as f:
            with self._op.open(remote_key, "wb") as dst:
                while chunk := f.read(_CHUNK_SIZE):
                    dst.write(chunk)

    # ── scan ─────────────────────────────────────────────────────────

    def scan_wheels(self, prefix: str = WHEELS_PREFIX) -> list[WheelInfo]:
        """Full scan: list all wheel files under *prefix*, computing SHA256.

        Computing hashes requires reading every object, so a full scan is
        O(total bytes). The other fields (requires-python, upload time) cannot
        be recovered from a scan and come from the cache instead.
        """
        wheels: list[WheelInfo] = []
        for entry in self._op.scan(prefix):
            info = parse_key(entry.path)
            if info is not None:
                wheels.append(WheelInfo(
                    name=info.name,
                    version=info.version,
                    filename=info.filename,
                    sha256=self._sha256_of(entry.path),
                ))
        return wheels

    def _sha256_of(self, path: str) -> str:
        h = hashlib.sha256()
        with self._op.open(path, "rb") as f:
            while chunk := f.read(_CHUNK_SIZE):
                h.update(chunk)
        return h.hexdigest()

    # ── cache ────────────────────────────────────────────────────────

    @contextlib.contextmanager
    def _cache_lock(self) -> Iterator[None]:
        """Exclusive cross-process lock around cache read-modify-write.

        Only effective for the local ``fs`` backend; other backends have no
        portable cross-process lock, so concurrent writers there can still
        race and lose updates.
        """
        if self._local_root is None:
            yield
            return
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows
            yield
            return
        lock_path = Path(self._local_root, ".cache", ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _load_cache(self) -> CacheData:
        raw = self.read(CACHE_KEY)
        if raw is None:
            return CacheData.empty()
        try:
            data: Any = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning(
                "Cache file %s is corrupt; starting from an empty cache", CACHE_KEY
            )
            return CacheData.empty()
        if not isinstance(data, dict):
            logger.warning(
                "Cache file %s has unexpected shape; starting from an empty cache",
                CACHE_KEY,
            )
            return CacheData.empty()
        packages = data.get("packages", {})
        serial = data.get("serial", 0)
        if not isinstance(packages, dict) or not isinstance(serial, int):
            logger.warning(
                "Cache file %s has unexpected shape; starting from an empty cache",
                CACHE_KEY,
            )
            return CacheData.empty()
        return CacheData(packages=packages, serial=serial)

    def _save_cache(self, cache: CacheData) -> None:
        payload = json.dumps(
            {"serial": cache.serial, "packages": cache.packages}, indent=2
        )
        self._op.write(CACHE_KEY, payload.encode("utf-8"))

    def load_cache(self) -> CacheData:
        """Return the current cache contents."""
        return self._load_cache()

    def list_wheels_from_cache(self) -> list[WheelInfo]:
        """List all wheels from the cache (incremental path)."""
        return self._load_cache().to_wheel_infos()

    def cache_add_wheel(self, wheel: WheelInfo) -> None:
        """Add a wheel to the cache after uploading."""
        with self._cache_lock():
            cache = self._load_cache()
            cache.add_wheel(wheel)
            self._save_cache(cache)

    def cache_remove_wheel(self, filename: str, normalized_name: str) -> None:
        """Remove a wheel entry from the cache."""
        with self._cache_lock():
            cache = self._load_cache()
            cache.remove_wheel(filename, normalized_name)
            self._save_cache(cache)

    def rebuild_cache(self) -> None:
        """Rebuild the cache from a full bucket scan.

        A scan cannot recover requires-python / dist-info-metadata / upload-time
        (that would require downloading each wheel), so entries already present
        in the old cache keep those fields; SHA256 is refreshed from the scan.
        """
        with self._cache_lock():
            old = self._load_cache()
            old_by_filename = {
                entry["filename"]: entry
                for entries in old.packages.values()
                for entry in entries
            }
            wheels = self.scan_wheels()
            cache = CacheData.empty()
            for w in wheels:
                entry: dict[str, Any] = {"filename": w.filename, "sha256": w.sha256}
                old_entry = old_by_filename.get(w.filename)
                if old_entry is not None:
                    for key in ("upload_time", "requires_python", "dist_info_metadata"):
                        if key in old_entry:
                            entry[key] = old_entry[key]
                cache.packages.setdefault(w.normalized_name, []).append(entry)
            cache.serial = old.serial
            self._save_cache(cache)

    # ── index pages ──────────────────────────────────────────────────

    def get_index(self, key: str) -> str | None:
        """Read an index page (HTML or JSON). Returns None if missing."""
        raw = self.read(key)
        return raw.decode("utf-8") if raw else None

    def put_index(self, key: str, content: str) -> None:
        """Write an index page (HTML or JSON) with its PEP 503/691 media type."""
        content_type = (
            "text/html; charset=utf-8"
            if key.endswith(".html")
            else "application/vnd.pypi.simple.v1+json"
        )
        self._op.write(key, content.encode("utf-8"), content_type=content_type)

    def cleanup_orphan_pages(self, active_packages: set[str]) -> list[str]:
        """Delete ``simple/<pkg>/`` pages whose package no longer has wheels.

        Returns the list of deleted keys.
        """
        deleted: list[str] = []
        for entry in self._op.scan(SIMPLE_PREFIX):
            path = entry.path
            if not (path.endswith("/index.html") or path.endswith("/index.json")):
                continue
            rel = path[len(SIMPLE_PREFIX):]
            if "/" not in rel:
                continue  # the root page simple/index.html
            pkg = rel.split("/", 1)[0]
            if pkg not in active_packages:
                self.delete(path)
                deleted.append(path)
        return deleted
