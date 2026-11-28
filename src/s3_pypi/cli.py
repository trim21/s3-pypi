"""CLI entry point."""

from __future__ import annotations

import hashlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import click

from .indexer import (
    _sorted_packages,
    build_full_reindex,
    rebuild_package_pages,
    rebuild_root_page,
)
from .parser import WheelInfo, extract_wheel_metadata, parse_key
from .storage import WHEELS_PREFIX, Storage


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


def _mtime(path: str) -> datetime:
    return datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)


@click.group()
def main() -> None:
    """Manage a PyPI registry backed by S3 or local filesystem via OpenDAL.

    All index pages use relative links — no base URL configuration needed.

    The STORAGE argument is an OpenDAL URI. Examples:

        s3://my-bucket?region=us-east-1
        ./local-registry
    """


@main.command()
@click.argument("storage_uri", metavar="STORAGE")
@click.option(
    "--full/--no-full",
    "full_reindex",
    default=False,
    help="Force a full bucket scan and rebuild cache (default: use cache).",
)
def reindex(storage_uri: str, full_reindex: bool) -> None:
    """Regenerate all index pages (HTML + JSON) from cache.

    Use ``--full`` to scan the bucket and rebuild the cache first.
    """
    store = Storage.from_uri(storage_uri)

    if full_reindex:
        click.echo("Full reindex: scanning bucket...")
        store.rebuild_cache()

    cache = store.load_cache()
    wheels = cache.to_wheel_infos()
    if not wheels:
        click.echo("No wheels found.", err=True)
        return

    indexes = build_full_reindex(wheels, cache.serial)

    for key, html in indexes.items():
        click.echo(f"Writing {key}")
        store.put_index(key, html)

    orphans = store.cleanup_orphan_pages({w.normalized_name for w in wheels})
    if orphans:
        click.echo(f"Removed {len(orphans)} orphaned index page(s).")

    click.echo(
        f"Done. {len(indexes)} index pages written for "
        f"{len({w.normalized_name for w in wheels})} packages."
    )


@main.command()
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.argument("storage_uri", metavar="STORAGE")
def upload(path: Path, storage_uri: str) -> None:
    """Upload a single .whl file and incrementally update index pages.

    Computes SHA256 hash, upload time, and extracts wheel metadata
    (Requires-Python) automatically.  Only the affected package's pages and
    the root index are rebuilt from cache.
    """
    if path.suffix != ".whl":
        click.echo(f"Not a .whl file: {path}", err=True)
        sys.exit(1)

    filename = path.name
    info = parse_key(filename)
    if info is None:
        click.echo(f"Could not parse wheel filename: {filename}", err=True)
        sys.exit(1)

    sha = _sha256(str(path))
    upload_time = _mtime(str(path))
    requires_python, dist_info_metadata = extract_wheel_metadata(str(path))

    store = Storage.from_uri(storage_uri)

    # 1. Upload
    s3_key = f"{WHEELS_PREFIX}{filename}"
    click.echo(f"Uploading {path} → {s3_key}  (sha256={sha[:12]}…)")
    store.upload_file(str(path), s3_key)

    wheel = WheelInfo(
        name=info.name,
        version=info.version,
        filename=info.filename,
        sha256=sha,
        upload_time=upload_time,
        requires_python=requires_python,
        dist_info_metadata=dist_info_metadata,
    )

    # 2. Add to cache; roll back the upload if the cache write fails so the
    #    bucket and cache don't diverge.
    try:
        store.cache_add_wheel(wheel)
    except Exception:
        try:
            store.delete(s3_key)
        except Exception:
            pass
        raise

    # 3. Rebuild only this package's pages from cache
    cache = store.load_cache()
    all_wheels = cache.to_wheel_infos()
    pkg_name = wheel.normalized_name
    pkg_wheels = [w for w in all_wheels if w.normalized_name == pkg_name]

    for key, html in rebuild_package_pages(pkg_name, pkg_wheels, cache.serial).items():
        click.echo(f"Writing {key}")
        store.put_index(key, html)

    # 4. Rebuild root index
    packages = _sorted_packages(all_wheels)
    for key, html in rebuild_root_page(packages).items():
        click.echo(f"Writing {key}")
        store.put_index(key, html)

    click.echo(f"Uploaded and indexed {filename}")


@main.command()
@click.argument("path")
@click.argument("storage_uri", metavar="STORAGE")
def delete(path: str, storage_uri: str) -> None:
    """Delete a wheel and reindex from cache.

    PATH can be just a filename (e.g. ``requests-2.31.0-py3-none-any.whl``)
    or a full S3 key.
    """
    store = Storage.from_uri(storage_uri)

    if "/" not in path:
        s3_key = f"{WHEELS_PREFIX}{path}"
        filename = path
    else:
        s3_key = path
        filename = path.rsplit("/", 1)[-1]

    if not filename.endswith(".whl"):
        click.echo(f"Not a .whl file: {filename}", err=True)
        sys.exit(1)

    info = parse_key(filename)
    if info is None:
        click.echo(f"Could not parse wheel filename: {filename}", err=True)
        sys.exit(1)

    click.echo(f"Deleting {s3_key}")
    store.delete(s3_key)

    store.cache_remove_wheel(info.filename, info.normalized_name)

    cache = store.load_cache()
    wheels = cache.to_wheel_infos()
    indexes = build_full_reindex(wheels, cache.serial)

    for key, html in indexes.items():
        click.echo(f"Writing {key}")
        store.put_index(key, html)

    orphans = store.cleanup_orphan_pages({w.normalized_name for w in wheels})
    if orphans:
        click.echo(f"Removed {len(orphans)} orphaned index page(s).")

    click.echo("Done.")


if __name__ == "__main__":
    main()
