"""Generate PEP 503 (HTML) and PEP 691 (JSON) index pages with relative URLs.

Two strategies:

1. **Full reindex** — scan all wheels, generate every page from scratch.
2. **Incremental** — rebuild only the affected package and root pages
   from cache data (no regex HTML parsing).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .parser import WheelInfo

_HTML_PAGE_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
  <head>
    <meta name="pypi:repository-version" content="1.4">
    <title>Links for {name}</title>
  </head>
  <body>
    <h1>Links for {name}</h1>
{links}
  </body>
</html>
<!--SERIAL {serial}-->
"""

_HTML_ROOT_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
  <head>
    <meta name="pypi:repository-version" content="1.4">
    <title>Simple index</title>
  </head>
  <body>
{links}
  </body>
</html>
"""


def _format_html_link(href: str, text: str, attrs: str = "") -> str:
    if attrs:
        attrs = " " + attrs.strip()
    return f'    <a href="{href}"{attrs}>{text}</a><br />'


# ── relative URLs ───────────────────────────────────────────────────────

_WHEEL_HREF_PREFIX = "../../wheels/"


def _wheel_href(w: WheelInfo) -> str:
    href = f"{_WHEEL_HREF_PREFIX}{w.filename}"
    if w.sha256:
        href += f"#sha256={w.sha256}"
    return href


def _pkg_href(name: str) -> str:
    return f"./{name}/"


def _html_link_attrs(w: WheelInfo) -> str:
    """Build additional HTML attributes for a wheel link.

    Only includes ``data-requires-python`` — we skip both
    ``data-dist-info-metadata`` (HTML) and ``dist-info-metadata`` (JSON)
    because we don't serve the ``.metadata`` endpoint that pip would try to
    fetch (PEP 658).
    """
    parts = []
    if w.requires_python:
        parts.append(f'data-requires-python="{w.requires_python}"')
    return " ".join(parts)


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _sorted_packages(wheels: list[WheelInfo]) -> dict[str, list[WheelInfo]]:
    """Group wheels by normalized name and sort versions descending."""
    packages: dict[str, list[WheelInfo]] = defaultdict(list)
    for w in wheels:
        packages[_normalize_name(w.name)].append(w)
    for pkg_wheels in packages.values():
        pkg_wheels.sort(key=lambda w: w.version, reverse=True)
    return packages


# ── building pages ──────────────────────────────────────────────────────


def _build_package_html(name: str, wheels: list[WheelInfo], serial: int = 0) -> str:
    links = "\n".join(
        _format_html_link(_wheel_href(w), w.filename, _html_link_attrs(w))
        for w in wheels
    )
    return _HTML_PAGE_TEMPLATE.format(name=name, links=links, serial=serial)


def _build_package_json(name: str, wheels: list[WheelInfo]) -> str:
    files: list[dict[str, Any]] = []
    for w in wheels:
        entry: dict[str, Any] = {
            "filename": w.filename,
            "url": _wheel_href(w),
            "hashes": {"sha256": w.sha256} if w.sha256 else {},
            "requires-python": w.requires_python,
            "yanked": False,
        }
        if w.upload_time is not None:
            entry["upload-time"] = w.upload_time.isoformat()
        files.append(entry)
    return json.dumps({
        "meta": {"api-version": "1.0"},
        "name": name,
        "files": files,
    }, indent=2)


def _build_root_html(packages: dict[str, list[WheelInfo]]) -> str:
    links = "\n".join(
        _format_html_link(_pkg_href(name), name) for name in sorted(packages)
    )
    return _HTML_ROOT_TEMPLATE.format(links=links)


# ── full reindex ────────────────────────────────────────────────────────


def build_full_reindex(wheels: list[WheelInfo], serial: int = 0) -> dict[str, str]:
    """Full rebuild from scratch."""
    packages = _sorted_packages(wheels)

    indexes: dict[str, str] = {}
    indexes["simple/index.html"] = _build_root_html(packages)

    for name, pkg_wheels in packages.items():
        indexes[f"simple/{name}/index.html"] = _build_package_html(name, pkg_wheels, serial)
        indexes[f"simple/{name}/index.json"] = _build_package_json(name, pkg_wheels)

    return indexes


# ── incremental: rebuild specific pages from list of wheels ─────────────


def rebuild_package_pages(
    name: str,
    wheels: list[WheelInfo],
    serial: int = 0,
) -> dict[str, str]:
    """Generate HTML + JSON for a single package from its full wheel list.

    Call after adding/removing a wheel to/from the cache for this package.
    *wheels* should be all wheels for this package (sorted already).
    *serial* is the repository-wide change counter (PEP 503 SERIAL).
    """
    sorted_wheels = sorted(wheels, key=lambda w: w.version, reverse=True)
    return {
        f"simple/{name}/index.html": _build_package_html(name, sorted_wheels, serial),
        f"simple/{name}/index.json": _build_package_json(name, sorted_wheels),
    }


def rebuild_root_page(
    packages: dict[str, list[WheelInfo]],
) -> dict[str, str]:
    """Generate root index HTML from a full package→wheels mapping."""
    return {"simple/index.html": _build_root_html(packages)}
