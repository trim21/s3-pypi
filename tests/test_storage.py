from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from s3_pypi.parser import WheelInfo, parse_key
from s3_pypi.storage import WHEELS_PREFIX, Storage


@pytest.fixture
def store(tmp_path: Path) -> Storage:
    return Storage.from_uri(str(tmp_path))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path


def _make_wheel_at(
    root: Path,
    filename: str,
    sha256: str | None = None,
    upload_time: datetime | None = None,
    requires_python: str | None = None,
    dist_info_metadata: str | None = None,
) -> WheelInfo:
    path = root / WHEELS_PREFIX / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake wheel")
    info = parse_key(filename)
    assert info is not None
    return WheelInfo(
        name=info.name,
        version=info.version,
        filename=info.filename,
        sha256=sha256,
        upload_time=upload_time,
        requires_python=requires_python,
        dist_info_metadata=dist_info_metadata,
    )


class TestScanWheels:
    def test_empty(self, store: Storage):
        assert store.scan_wheels() == []

    def test_with_wheels(self, store: Storage, root: Path):
        _make_wheel_at(root, "numpy-1.26.0-cp311-cp311-manylinux_2_17_x86_64.whl")
        _make_wheel_at(root, "requests-2.31.0-py3-none-any.whl")
        wheels = store.scan_wheels()
        names = {w.name for w in wheels}
        assert names == {"numpy", "requests"}

    def test_ignores_non_wheels(self, store: Storage, root: Path):
        (root / WHEELS_PREFIX / "readme.md").parent.mkdir(parents=True, exist_ok=True)
        (root / WHEELS_PREFIX / "readme.md").write_text("hello")
        assert store.scan_wheels() == []


class TestCache:
    def test_empty_cache(self, store: Storage):
        assert store.list_wheels_from_cache() == []

    def test_add_and_list(self, store: Storage, root: Path):
        w = _make_wheel_at(root, "click-8.1.7-py3-none-any.whl", sha256="abc")
        store.cache_add_wheel(w)

        wheels = store.list_wheels_from_cache()
        assert len(wheels) == 1
        assert wheels[0].name == "click"
        assert wheels[0].sha256 == "abc"

    def test_add_with_upload_time(self, store: Storage, root: Path):
        ts = datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc)
        w = _make_wheel_at(root, "pkg-1.0.0-py3-none-any.whl", upload_time=ts)
        store.cache_add_wheel(w)

        wheels = store.list_wheels_from_cache()
        assert wheels[0].upload_time == ts

    def test_remove_wheel(self, store: Storage, root: Path):
        w = _make_wheel_at(root, "click-8.1.7-py3-none-any.whl")
        store.cache_add_wheel(w)
        store.cache_remove_wheel("click-8.1.7-py3-none-any.whl", "click")
        assert store.list_wheels_from_cache() == []

    def test_rebuild_cache(self, store: Storage, root: Path):
        _make_wheel_at(root, "a-1.0.0-py3-none-any.whl")
        _make_wheel_at(root, "b-2.0.0-py3-none-any.whl")
        store.rebuild_cache()
        assert len(store.list_wheels_from_cache()) == 2

    def test_no_duplicate_on_re_add(self, store: Storage, root: Path):
        w = _make_wheel_at(root, "c-3.0.0-py3-none-any.whl")
        store.cache_add_wheel(w)
        store.cache_add_wheel(w)
        wheels = store.list_wheels_from_cache()
        assert len(wheels) == 1

    def test_cache_persists_to_disk(self, store: Storage, root: Path):
        w = _make_wheel_at(root, "d-4.0.0-py3-none-any.whl", sha256="deadbeef")
        store.cache_add_wheel(w)

        raw = (root / ".cache/index.json").read_text()
        data = json.loads(raw)
        assert data["packages"]["d"][0]["sha256"] == "deadbeef"

    def test_cache_with_metadata_fields(self, store: Storage, root: Path):
        w = _make_wheel_at(
            root, "pkg-1.0.0-py3-none-any.whl",
            sha256="abc",
            requires_python=">=3.10",
            dist_info_metadata="meta123",
        )
        store.cache_add_wheel(w)

        wheels = store.list_wheels_from_cache()
        assert wheels[0].requires_python == ">=3.10"
        assert wheels[0].dist_info_metadata == "meta123"

    def test_serial_increments_on_mutations(self, store: Storage, root: Path):
        w1 = _make_wheel_at(root, "a-1.0.0-py3-none-any.whl")
        w2 = _make_wheel_at(root, "b-1.0.0-py3-none-any.whl")

        store.cache_add_wheel(w1)
        assert store.load_cache().serial == 1
        store.cache_add_wheel(w2)
        assert store.load_cache().serial == 2
        # Overwriting the same filename is still a change
        store.cache_add_wheel(w1)
        assert store.load_cache().serial == 3
        store.cache_remove_wheel("a-1.0.0-py3-none-any.whl", "a")
        assert store.load_cache().serial == 4
        # Removing a non-existent wheel is not a change
        store.cache_remove_wheel("nope-1.0.0-py3-none-any.whl", "nope")
        assert store.load_cache().serial == 4

    def test_rebuild_cache_refreshes_sha256_and_preserves_metadata(
        self, store: Storage, root: Path
    ):
        import hashlib

        ts = datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc)
        w = _make_wheel_at(
            root, "pkg-1.0.0-py3-none-any.whl",
            sha256="stale", upload_time=ts, requires_python=">=3.10",
        )
        store.cache_add_wheel(w)

        store.rebuild_cache()

        wheels = store.list_wheels_from_cache()
        assert len(wheels) == 1
        # SHA256 is recomputed from the object; other fields are kept from cache
        assert wheels[0].sha256 == hashlib.sha256(b"fake wheel").hexdigest()
        assert wheels[0].upload_time == ts
        assert wheels[0].requires_python == ">=3.10"
        # Serial is not a cache content mutation
        assert store.load_cache().serial == 1

    def test_corrupt_cache_returns_empty(self, store: Storage, root: Path):
        cache_dir = root / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "index.json").write_text("not json{{{")
        assert store.list_wheels_from_cache() == []
        assert store.load_cache().serial == 0

    def test_cache_wrong_shape_returns_empty(self, store: Storage, root: Path):
        cache_dir = root / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "index.json").write_text("[1, 2, 3]")
        assert store.list_wheels_from_cache() == []

    def test_concurrent_cache_adds_no_lost_updates(self, store: Storage, root: Path):
        import threading

        wheels = [
            _make_wheel_at(root, f"pkg{i}-1.0.0-py3-none-any.whl", sha256=f"h{i}")
            for i in range(10)
        ]
        threads = [
            threading.Thread(target=store.cache_add_wheel, args=(w,)) for w in wheels
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        cache = store.load_cache()
        assert len(cache.to_wheel_infos()) == 10
        assert cache.serial == 10


class TestCleanupOrphanPages:
    def _put_pages(self, store: Storage, wheel: WheelInfo) -> None:
        from s3_pypi.indexer import build_full_reindex

        for key, content in build_full_reindex([wheel]).items():
            store.put_index(key, content)

    def test_removes_pages_of_missing_packages(self, store: Storage, root: Path):
        w = _make_wheel_at(root, "a-1.0.0-py3-none-any.whl")
        self._put_pages(store, w)
        # Simulate leftover pages after all wheels of a package were removed
        store.put_index("simple/ghost/index.html", "<html></html>")
        store.put_index("simple/ghost/index.json", "{}")

        deleted = store.cleanup_orphan_pages({"a"})

        assert "simple/ghost/index.html" in deleted
        assert "simple/ghost/index.json" in deleted
        assert store.read("simple/ghost/index.html") is None
        assert store.read("simple/ghost/index.json") is None
        # Active package and the root page are untouched
        assert store.read("simple/a/index.html") is not None
        assert store.read("simple/index.html") is not None

    def test_removes_all_pages_when_no_active_packages(self, store: Storage, root: Path):
        w = _make_wheel_at(root, "a-1.0.0-py3-none-any.whl")
        self._put_pages(store, w)

        deleted = store.cleanup_orphan_pages(set())

        assert "simple/a/index.html" in deleted
        assert "simple/a/index.json" in deleted
        # But never the root page
        assert "simple/index.html" not in deleted
        assert store.read("simple/index.html") is not None


class TestReadWrite:
    def test_read_missing(self, store: Storage):
        assert store.read("nonexistent") is None

    def test_write_and_read(self, store: Storage):
        store.write("hello.txt", b"world")
        assert store.read("hello.txt") == b"world"

    def test_get_index_missing(self, store: Storage):
        assert store.get_index("simple/index.html") is None

    def test_put_and_get_index(self, store: Storage):
        store.put_index("simple/x/index.html", "<html></html>")
        assert store.get_index("simple/x/index.html") == "<html></html>"

    def test_put_index_content_types(self, store: Storage):
        writes: list[tuple[str, str | None]] = []

        class FakeOp:
            def write(self, path: str, data: bytes, *, content_type: str | None = None) -> None:
                writes.append((path, content_type))

        store._op = FakeOp()  # type: ignore[assignment]
        store.put_index("simple/index.html", "<html></html>")
        store.put_index("simple/x/index.html", "<html></html>")
        store.put_index("simple/x/index.json", "{}")

        assert writes == [
            ("simple/index.html", "text/html; charset=utf-8"),
            ("simple/x/index.html", "text/html; charset=utf-8"),
            ("simple/x/index.json", "application/vnd.pypi.simple.v1+json"),
        ]

    def test_from_uri_preserves_query_options(self, tmp_path: Path):
        root = tmp_path / "Keep_Case"
        store = Storage.from_uri(f"fs:///?root={root}")
        store.write("simple/x/index.html", b"hello")
        assert (root / "simple" / "x" / "index.html").read_bytes() == b"hello"

    def test_delete(self, store: Storage):
        store.write("x", b"y")
        store.delete("x")
        assert store.read("x") is None

    def test_upload_file(self, store: Storage, tmp_path: Path):
        local = tmp_path / "test.whl"
        local.write_bytes(b"contents")
        store.upload_file(str(local), "wheels/test.whl")
        assert store.read("wheels/test.whl") == b"contents"
