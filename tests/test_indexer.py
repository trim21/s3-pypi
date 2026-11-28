from __future__ import annotations

from packaging.version import Version

from s3_pypi.indexer import (
    _sorted_packages,
    build_full_reindex,
    rebuild_package_pages,
    rebuild_root_page,
)
from s3_pypi.parser import WheelInfo


def _make_wheel(
    name: str,
    version: str,
    sha256: str | None = None,
    requires_python: str | None = None,
    dist_info_metadata: str | None = None,
) -> WheelInfo:
    return WheelInfo(
        name=name,
        version=Version(version),
        filename=f"{name}-{version}-py3-none-any.whl",
        sha256=sha256,
        requires_python=requires_python,
        dist_info_metadata=dist_info_metadata,
    )


class TestFullReindexHTML:
    def test_empty(self):
        indexes = build_full_reindex([])
        assert "simple/index.html" in indexes
        assert "<a " not in indexes["simple/index.html"]

    def test_html_has_proper_structure(self):
        wheel = _make_wheel("requests", "2.31.0", sha256="abc", requires_python=">=3.8")
        indexes = build_full_reindex([wheel], serial=1)
        html = indexes["simple/requests/index.html"]

        assert '<html lang="en">' in html
        assert '<meta name="pypi:repository-version" content="1.4">' in html
        assert '<h1>Links for requests</h1>' in html
        assert 'data-requires-python=">=3.8"' in html
        assert '<br />' in html
        assert '<!--SERIAL 1-->' in html

    def test_sha256_omitted_when_none(self):
        wheel = _make_wheel("x", "1.0", sha256=None)
        indexes = build_full_reindex([wheel])
        pkg = indexes["simple/x/index.html"]
        assert "#sha256=" not in pkg

    def test_no_data_attrs_when_none(self):
        wheel = _make_wheel("x", "1.0")
        indexes = build_full_reindex([wheel])
        pkg = indexes["simple/x/index.html"]
        assert "data-requires-python" not in pkg

    def test_version_sorting(self):
        wheels = [
            _make_wheel("numpy", "1.24.0"),
            _make_wheel("numpy", "1.26.0"),
            _make_wheel("numpy", "1.25.2"),
        ]
        indexes = build_full_reindex(wheels)
        pkg = indexes["simple/numpy/index.html"]
        lines = pkg.split("\n")
        link_lines = [line for line in lines if '<a href=' in line]
        assert "1.26.0" in link_lines[0]
        assert "1.25.2" in link_lines[1]
        assert "1.24.0" in link_lines[2]

    def test_multiple_packages(self):
        wheels = [_make_wheel("click", "8.1.7"), _make_wheel("requests", "2.31.0")]
        indexes = build_full_reindex(wheels)
        assert "simple/click/index.html" in indexes
        assert "simple/requests/index.html" in indexes

    def test_name_normalization(self):
        w1 = WheelInfo(name="My-Package", version=Version("1.0.0"),
                       filename="My-Package-1.0.0-py3-none-any.whl")
        w2 = WheelInfo(name="my_package", version=Version("2.0.0"),
                       filename="my_package-2.0.0-py3-none-any.whl")
        indexes = build_full_reindex([w1, w2])
        assert "simple/my-package/index.html" in indexes


class TestFullReindexJSON:
    def test_json_structure(self):
        import json

        wheel = _make_wheel("flask", "3.0.0", sha256="deadbeef",
                            requires_python=">=3.10")
        indexes = build_full_reindex([wheel])

        data = json.loads(indexes["simple/flask/index.json"])
        assert data["meta"]["api-version"] == "1.0"
        assert len(data["files"]) == 1
        f = data["files"][0]
        assert f["hashes"]["sha256"] == "deadbeef"
        assert f["requires-python"] == ">=3.10"
        # We don't serve the .metadata endpoint, so PEP 658 fields must be
        # absent in both HTML and JSON (otherwise pip would 404 on fetch).
        assert "dist-info-metadata" not in f


class TestRebuildPackagePages:
    def test_single_wheel(self):
        w = _make_wheel("flask", "3.0.0", sha256="abc", requires_python=">=3.9")
        pages = rebuild_package_pages("flask", [w])
        assert "simple/flask/index.html" in pages
        assert "simple/flask/index.json" in pages
        assert "flask-3.0.0-py3-none-any.whl" in pages["simple/flask/index.html"]
        assert 'data-requires-python=">=3.9"' in pages["simple/flask/index.html"]

    def test_serial_from_repository_counter(self):
        wheel = _make_wheel("x", "1.0")
        indexes = build_full_reindex([wheel], serial=42)
        assert "<!--SERIAL 42-->" in indexes["simple/x/index.html"]
        pages = rebuild_package_pages("x", [wheel], serial=42)
        assert "<!--SERIAL 42-->" in pages["simple/x/index.html"]

    def test_multiple_wheels_sorted(self):
        wheels = [
            _make_wheel("numpy", "1.24.0"),
            _make_wheel("numpy", "1.26.0"),
        ]
        pages = rebuild_package_pages("numpy", wheels)
        html = pages["simple/numpy/index.html"]
        lines = html.split("\n")
        link_lines = [line for line in lines if '<a href=' in line]
        assert "1.26.0" in link_lines[0]
        assert "1.24.0" in link_lines[1]

    def test_empty_wheels(self):
        pages = rebuild_package_pages("empty", [])
        assert "simple/empty/index.html" in pages


class TestRebuildRootPage:
    def test_single_package(self):
        wheels = [_make_wheel("flask", "3.0.0")]
        packages = _sorted_packages(wheels)
        pages = rebuild_root_page(packages)
        assert './flask/">flask</a>' in pages["simple/index.html"]

    def test_multiple_packages_sorted(self):
        wheels = [_make_wheel("zlib", "1.0"), _make_wheel("alpha", "1.0")]
        packages = _sorted_packages(wheels)
        pages = rebuild_root_page(packages)
        html = pages["simple/index.html"]
        # Should be sorted alphabetically
        assert html.index("alpha") < html.index("zlib")
