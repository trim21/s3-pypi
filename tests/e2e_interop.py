"""End-to-end client interoperability test against Silo (S3) and Caddy.

Not collected by default unit-test runs (`python_files` matches `test_*.py`).
Run explicitly once Silo and Caddy (examples/Caddyfile) are running:

    pytest tests/e2e_interop.py -v

Environment variables (defaults match .github/workflows/ci.yml):
    S3_ENDPOINT     S3 HTTP endpoint reachable from pytest (http://127.0.0.1:9000)
    S3_BUCKET       bucket name (pypi-interop)
    S3_ACCESS_KEY   S3 access key (s3pypi)
    S3_SECRET_KEY   S3 secret key (s3pypi-ci-secret)
    INDEX_URL       PEP 503 index URL served by Caddy (http://127.0.0.1:8080/simple/)
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename

# Pinned releases kept small (~1 MB total) while covering:
# - transitive dependency resolution (requests + its 4 dependencies)
# - underscore in wheel filename vs PEP 503 normalized name (typing_extensions)
# - platform-specific compiled wheels (markupsafe)
# - multiple versions of one package for version selection (packaging 24.0 + 24.1)
_PINNED_RELEASES: tuple[tuple[str, str], ...] = (
    ("packaging", "24.0"),
    ("packaging", "24.1"),
    ("typing-extensions", "4.12.2"),
    ("markupsafe", "2.1.5"),
    ("requests", "2.32.3"),
    ("charset-normalizer", "3.4.0"),
    ("idna", "3.10"),
    ("urllib3", "2.2.3"),
    ("certifi", "2024.8.30"),
)


@dataclass(frozen=True, kw_only=True)
class DownloadedWheel:
    name: str
    version: str
    filename: str
    path: Path


@dataclass(frozen=True, kw_only=True)
class Registry:
    storage_uri: str
    s3_endpoint: str
    bucket: str
    index_url: str
    work_dir: Path
    wheels: tuple[DownloadedWheel, ...]


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _download_wheel(name: str, version: str, dest_dir: Path) -> DownloadedWheel:
    api_url = f"https://pypi.org/pypi/{name}/{version}/json"
    with urllib.request.urlopen(api_url, timeout=30) as resp:
        metadata: dict[str, Any] = json.loads(resp.read())

    tag_rank = {tag: i for i, tag in enumerate(sys_tags())}
    candidates: list[tuple[int, dict[str, Any]]] = []
    for entry in metadata["urls"]:
        if entry.get("packagetype") != "bdist_wheel":
            continue
        filename = entry["filename"]
        if not filename.endswith(".whl"):
            continue
        try:
            _, _, _, tags = parse_wheel_filename(filename)
        except ValueError:
            continue
        ranks = [tag_rank[t] for t in tags if t in tag_rank]
        if ranks:
            candidates.append((min(ranks), entry))

    if not candidates:
        raise RuntimeError(f"No compatible wheel for {name}=={version} on {sys_tags()[:1]}")
    entry = min(candidates, key=lambda item: item[0])[1]

    with urllib.request.urlopen(entry["url"], timeout=60) as resp:
        body = resp.read()
    digest = hashlib.sha256(body).hexdigest()
    assert digest == entry["digests"]["sha256"], f"PyPI sha256 mismatch for {entry['filename']}"

    dest = dest_dir / entry["filename"]
    dest.write_bytes(body)
    return DownloadedWheel(
        name=name,
        version=version,
        filename=entry["filename"],
        path=dest,
    )


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "UV_NO_CONFIG": "1",
    }
    result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
    if check and result.returncode != 0:
        raise AssertionError(
            f"Command failed (rc={result.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def _s3_uri(s3_endpoint: str, bucket: str, access_key: str, secret_key: str) -> str:
    query = urllib.parse.urlencode({
        "endpoint": s3_endpoint,
        "region": "us-east-1",
        "access_key_id": access_key,
        "secret_access_key": secret_key,
    })
    return f"s3://{bucket}?{query}"


def _cli(storage_uri: str, *args: str) -> None:
    _run([sys.executable, "-m", "s3_pypi.cli", *args, storage_uri])


def _fetch(url: str, accept: str | None = None) -> tuple[int, str, bytes]:
    headers = {"Accept": accept} if accept else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def _new_venv(work_dir: Path, name: str) -> Path:
    venv_dir = work_dir / name
    _run([sys.executable, "-m", "venv", str(venv_dir)])
    return venv_dir / "bin" / "python"


def _install(
    client: str,
    py: Path,
    packages: list[str],
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    if client == "pip":
        cmd = [
            str(py), "-m", "pip", "install",
            "--no-cache-dir", "--index-url", _env("INDEX_URL", "http://127.0.0.1:8080/simple/"),
            *packages,
        ]
    else:
        cmd = [
            "uv", "pip", "install",
            "--no-cache", "--python", str(py),
            "--index-url", _env("INDEX_URL", "http://127.0.0.1:8080/simple/"),
            *packages,
        ]
    return _run(cmd, check=check)


def _installed_versions(py: Path, dist_names: list[str]) -> dict[str, str]:
    script = (
        "import importlib.metadata as m, json, sys; "
        "print(json.dumps({n: m.version(n) for n in sys.argv[1:]}))"
    )
    result = _run([str(py), "-c", script, *dist_names])
    parsed: dict[str, str] = json.loads(result.stdout.strip().splitlines()[-1])
    return parsed


@pytest.fixture(scope="module")
def registry(tmp_path_factory: pytest.TempPathFactory) -> Registry:
    work_dir = tmp_path_factory.mktemp("s3-pypi-e2e")
    dl_dir = work_dir / "downloads"
    dl_dir.mkdir()

    wheels = tuple(
        _download_wheel(name, version, dl_dir) for name, version in _PINNED_RELEASES
    )

    s3_endpoint = _env("S3_ENDPOINT", "http://127.0.0.1:9000")
    bucket = _env("S3_BUCKET", "pypi-interop")
    access_key = _env("S3_ACCESS_KEY", "s3pypi")
    secret_key = _env("S3_SECRET_KEY", "s3pypi-ci-secret")
    storage_uri = _s3_uri(s3_endpoint, bucket, access_key, secret_key)
    index_url = _env("INDEX_URL", "http://127.0.0.1:8080/simple/")

    for wheel in wheels:
        _cli(storage_uri, "upload", str(wheel.path))

    # Exercise the S3 bucket scan + full rebuild path against real object storage.
    _cli(storage_uri, "reindex", "--full")

    return Registry(
        storage_uri=storage_uri,
        s3_endpoint=s3_endpoint,
        bucket=bucket,
        index_url=index_url,
        work_dir=work_dir,
        wheels=wheels,
    )


def test_s3_objects_stored_correctly(registry: Registry) -> None:
    base = f"{registry.s3_endpoint}/{registry.bucket}"

    html_bodies: dict[str, bytes] = {}
    for key, expected_ct_prefix in [
        ("simple/index.html", "text/html"),
        ("simple/typing-extensions/index.html", "text/html"),
        ("simple/requests/index.json", "application/vnd.pypi.simple.v1+json"),
    ]:
        status, content_type, body = _fetch(f"{base}/{key}")
        assert status == 200, f"Missing S3 object {key} (got {status})"
        assert content_type.startswith(expected_ct_prefix), (
            f"{key} served with wrong Content-Type: {content_type!r}"
        )
        if key.endswith(".html"):
            html_bodies[key] = body

    assert 'data-requires-python="' in html_bodies["simple/typing-extensions/index.html"].decode()

    for wheel in registry.wheels:
        status, _, body = _fetch(f"{base}/wheels/{wheel.filename}")
        assert status == 200, f"Missing wheel object {wheel.filename} (got {status})"
        expected_sha = hashlib.sha256(wheel.path.read_bytes()).hexdigest()
        assert hashlib.sha256(body).hexdigest() == expected_sha


def test_caddy_serves_pep503_html(registry: Registry) -> None:
    status, content_type, body = _fetch(registry.index_url)
    assert status == 200
    assert content_type.startswith("text/html")
    text = body.decode("utf-8")
    assert "./requests/" in text
    assert "./typing-extensions/" in text

    # Even when clients advertise PEP 691 JSON in Accept, pure-HTML gateway serves HTML.
    pip_accept = (
        "application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html; q=0.1, "
        "text/html; q=0.01"
    )
    status, content_type, body = _fetch(
        urllib.parse.urljoin(registry.index_url, "typing-extensions/"), accept=pip_accept
    )
    assert status == 200
    assert content_type.startswith("text/html")
    assert "<a href=" in body.decode("utf-8")


@pytest.mark.parametrize("client", ["pip", "uv"])
def test_client_installs_wheels(registry: Registry, client: str) -> None:
    py = _new_venv(registry.work_dir, f"venv-{client}-full")

    _install(client, py, [
        "requests==2.32.3",
        "typing-extensions",
        "markupsafe",
        "packaging",
    ])
    versions = _installed_versions(py, [
        "requests", "typing-extensions", "markupsafe", "packaging",
        "charset-normalizer", "idna", "urllib3", "certifi",
    ])
    assert versions["requests"] == "2.32.3"
    assert versions["typing-extensions"] == "4.12.2"
    assert versions["markupsafe"] == "2.1.5"
    assert versions["packaging"] == "24.1"

    # Import compiled extension (markupsafe._speedups) and resolve dependencies.
    _run([str(py), "-c", "import requests, typing_extensions, markupsafe, packaging"])

    py_old = _new_venv(registry.work_dir, f"venv-{client}-old")
    _install(client, py_old, ["packaging==24.0"])
    assert _installed_versions(py_old, ["packaging"])["packaging"] == "24.0"


def test_delete_updates_registry_and_blocks_install(registry: Registry) -> None:
    by_key = {(w.name, w.version): w for w in registry.wheels}
    deleted_old = by_key[("packaging", "24.0")]
    deleted_pkg = by_key[("markupsafe", "2.1.5")]

    _cli(registry.storage_uri, "delete", deleted_old.filename)
    _cli(registry.storage_uri, "delete", deleted_pkg.filename)

    # Wheel objects are gone from S3, and the orphaned package page is removed.
    base = f"{registry.s3_endpoint}/{registry.bucket}"
    status, _, _ = _fetch(f"{base}/wheels/{deleted_old.filename}")
    assert status == 404
    status, _, _ = _fetch(urllib.parse.urljoin(registry.index_url, "markupsafe/"))
    assert status == 404

    status, _, body = _fetch(urllib.parse.urljoin(registry.index_url, "packaging/"))
    assert status == 200
    page = body.decode("utf-8")
    assert deleted_old.filename not in page
    assert by_key[("packaging", "24.1")].filename in page

    # Packages still exist on real PyPI, so failure here also proves clients
    # resolve exclusively against our registry (no fallback index).
    for client in ("pip", "uv"):
        py = _new_venv(registry.work_dir, f"venv-{client}-deleted")
        assert _install(client, py, ["packaging==24.0"], check=False).returncode != 0
        assert _install(client, py, ["markupsafe"], check=False).returncode != 0

        py_ok = _new_venv(registry.work_dir, f"venv-{client}-surviving")
        _install(client, py_ok, ["packaging"])
        assert _installed_versions(py_ok, ["packaging"])["packaging"] == "24.1"
