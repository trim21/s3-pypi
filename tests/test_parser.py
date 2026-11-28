from __future__ import annotations

from packaging.version import Version

from s3_pypi.parser import extract_wheel_metadata, parse_key


class TestExtractWheelMetadata:
    def test_extracts_from_real_wheel(self, tmp_path):
        """Extract metadata from a realistic wheel archive."""
        import zipfile

        whl = tmp_path / "hello_s3pypi-0.1.0-py3-none-any.whl"
        metadata = (
            "Metadata-Version: 2.1\nName: hello-s3pypi\nVersion: 0.1.0\n"
        )
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr("hello_s3pypi-0.1.0.dist-info/METADATA", metadata)
            zf.writestr("hello_s3pypi/__init__.py", "")

        requires_python, meta_hash = extract_wheel_metadata(str(whl))
        # No Requires-Python in this package, but the METADATA hash must exist
        assert requires_python is None
        assert meta_hash is not None
        assert len(meta_hash) == 64

    def test_requires_python_parsing(self, tmp_path):
        """Build a minimal wheel with Requires-Python to verify parsing."""
        import zipfile

        whl = tmp_path / "testpkg-1.0.0-py3-none-any.whl"
        metadata = (
            "Metadata-Version: 2.1\nName: testpkg\nVersion: 1.0.0\n"
            "Requires-Python: >=3.10, <4.0\n"
        )
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr("testpkg-1.0.0.dist-info/METADATA", metadata)

        requires_python, meta_hash = extract_wheel_metadata(str(whl))
        assert requires_python == ">=3.10,<4.0"
        assert meta_hash is not None
        assert len(meta_hash) == 64

    def test_non_wheel_returns_none(self, tmp_path):
        f = tmp_path / "not-a-wheel.txt"
        f.write_text("hello")
        requires_python, meta_hash = extract_wheel_metadata(str(f))
        assert requires_python is None
        assert meta_hash is None


class TestParseKey:
    def test_valid_wheel(self):
        info = parse_key("wheels/numpy-1.26.0-cp311-cp311-manylinux_2_17_x86_64.whl")
        assert info is not None
        assert info.name == "numpy"
        assert info.version == Version("1.26.0")
        assert info.filename == "numpy-1.26.0-cp311-cp311-manylinux_2_17_x86_64.whl"
        assert info.normalized_name == "numpy"

    def test_valid_wheel_deep_prefix(self):
        info = parse_key("some/deep/prefix/requests-2.31.0-py3-none-any.whl")
        assert info is not None
        assert info.name == "requests"
        assert info.filename == "requests-2.31.0-py3-none-any.whl"

    def test_normalize_name(self):
        info = parse_key("wheels/My_Package-1.0.0-py3-none-any.whl")
        assert info is not None
        assert info.normalized_name == "my-package"

    def test_non_wheel(self):
        assert parse_key("wheels/something.tar.gz") is None
        assert parse_key("readme.md") is None
        assert parse_key("wheels/") is None

    def test_invalid_wheel_name(self):
        assert parse_key("wheels/not-a-valid-wheel.whl") is None
