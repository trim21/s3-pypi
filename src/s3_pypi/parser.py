"""Parse wheel filenames according to PEP 427 / PEP 440."""

from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from email.parser import HeaderParser
from pathlib import Path

from packaging.utils import InvalidWheelFilename, parse_wheel_filename
from packaging.version import Version


@dataclass(frozen=True, slots=True)
class WheelInfo:
    """Info extracted from a wheel filename."""

    name: str
    version: Version
    filename: str
    sha256: str | None = None
    upload_time: datetime | None = field(default=None, compare=False)
    requires_python: str | None = None
    """PEP 345 Requires-Python string, e.g. ``>=3.8``."""

    dist_info_metadata: str | None = None
    """SHA256 hash of the METADATA file inside the wheel (PEP 658)."""

    @property
    def normalized_name(self) -> str:
        """PEP 503 normalized name: lowercased, runs of [-_.] become single hyphen."""
        return re.sub(r"[-_.]+", "-", self.name).lower()


def parse_key(key: str) -> WheelInfo | None:
    """Parse an S3 object key into WheelInfo.

    Returns None if the key does not look like a wheel file.
    No hash or upload_time — those come from actual file I/O.
    """
    filename = key.rsplit("/", 1)[-1]
    if not filename.lower().endswith(".whl"):
        return None

    try:
        name, version, _build_tag, _tags = parse_wheel_filename(filename)
    except InvalidWheelFilename:
        return None

    return WheelInfo(name=name, version=version, filename=filename)


def extract_wheel_metadata(path: str | Path) -> tuple[str | None, str | None]:
    """Extract Requires-Python and METADATA SHA256 from a .whl file.

    Returns ``(requires_python, dist_info_metadata_hash)``.
    Both may be None if the metadata cannot be read.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            # Find the METADATA file inside the .dist-info directory
            meta_name = None
            for name in zf.namelist():
                if name.endswith(".dist-info/METADATA"):
                    meta_name = name
                    break
            if meta_name is None:
                return None, None

            raw = zf.read(meta_name)
            meta_hash = hashlib.sha256(raw).hexdigest()
            body = raw.decode("utf-8")

            msg = HeaderParser().parsestr(body)
            requires_python = msg.get("Requires-Python", None)
            if requires_python:
                # Normalize: remove extra whitespace around commas
                requires_python = ",".join(
                    p.strip() for p in requires_python.split(",")
                )

            return requires_python, meta_hash
    except (zipfile.BadZipFile, OSError, UnicodeDecodeError, KeyError):
        return None, None
