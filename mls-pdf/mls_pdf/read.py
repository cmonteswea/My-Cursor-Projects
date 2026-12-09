"""Read a PDF one object at a time.

pypdf buffers the whole file when it is given a path. This module always
passes an open binary file, and it refuses a read with no size or a read
larger than MAX_OBJECT_READ. A broken cross-reference table would make the
parser scan the entire file; strict mode raises instead.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

MAX_OBJECT_READ = 32 * 1024 * 1024

# Printed labels on the archive-log form, longest first so "SOURCE TYPE/FORMAT"
# wins over a shorter prefix. Text fallback only fills keys the form left empty.
_LINE_LABELS = (
    "SOURCE TYPE/FORMAT",
    "SOURCE SAMPLING RATE",
    "SOURCE BIT DEPTH",
    "TRANSFER SAMPLING RATE",
    "TRANSFER BIT DEPTH",
    "TOTAL # OF SOURCE TAPES",
    "SOURCE FILE #",
    "TAPE FORMULATION",
    "TAPE SPEED",
    "PLAYBACK MACHINE",
    "NOISE REDUCTION UNIT",
    "NOISE REDUCTION",
    "BAKING REQUIRED?",
    "BAKING REQUIRED",
    "BAKING DURATION",
    "BAKING TEMP",
    "A/D CONVERTER",
    "SELECTION #",
    "SEL. #",
    "# OF TRACKS",
    "SOURCE TYPE",
    "ARC #",
    "ENGINEER",
    "ARTIST",
    "TITLE",
    "LABEL",
    "NOTES",
    "DATE",
    "PLATFORM",
    "EQ",
    "DAW",
)

_LABEL_TO_FIELD = {
    "SEL. #": "SELECTION #",
    "BAKING REQUIRED?": "BAKING REQUIRED",
    "TOTAL # OF SOURCE TAPES": "TOTAL # SOURCES",
}


class PdfLimitError(Exception):
    """The parser asked for more of the file than this tool will load."""


class BoundedBinary:
    """File object that rejects a full-file read."""

    def __init__(self, raw, limit: int = MAX_OBJECT_READ) -> None:
        self.raw = raw
        self.limit = limit
        self.mode = "rb"

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.raw.tell()

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self.raw.seek(offset, whence)

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            raise PdfLimitError(
                "Refusing a read of the rest of the file. "
                f"The per-object limit is {self.limit} bytes."
            )
        if size > self.limit:
            raise PdfLimitError(
                f"Refusing a {size}-byte read. "
                f"One PDF object must be {self.limit} bytes or smaller "
                "so the file is not loaded as one buffer."
            )
        return self.raw.read(size)


def _as_text(value) -> str | None:
    if value is None:
        return None
    if hasattr(value, "get_object"):
        try:
            value = value.get_object()
        except Exception:
            return None
    if isinstance(value, list):
        parts = [part for part in (_as_text(item) for item in value) if part]
        value = " ".join(parts)
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return None
    if text.lower().startswith("select one"):
        return None
    return text


def _absorb_line(line: str, fields: dict[str, str]) -> None:
    stripped = line.strip()
    if not stripped:
        return
    for label in _LINE_LABELS:
        for separator in (":", " "):
            prefix = f"{label}{separator}"
            if not stripped.startswith(prefix):
                continue
            raw = stripped[len(prefix) :].strip()
            if not raw:
                return
            key = _LABEL_TO_FIELD.get(label, label)
            if key not in fields:
                cleaned = _as_text(raw)
                if cleaned:
                    fields[key] = cleaned
            return


def _absorb_page(text: str, fields: dict[str, str]) -> None:
    for line in text.splitlines():
        _absorb_line(line, fields)


def read_stream(handle) -> dict:
    """Read fields from an already-open binary file. Does not read it all at once."""
    bounded = BoundedBinary(handle)
    try:
        reader = PdfReader(bounded, strict=True)
    except PdfReadError as exc:
        raise PdfLimitError(
            "Could not read this PDF without scanning the whole file "
            f"({exc}). A broken cross-reference table is rejected."
        ) from exc
    if reader.is_encrypted:
        raise PdfLimitError("Encrypted PDFs are not supported.")

    fields: dict[str, str] = {}
    for name, field in (reader.get_fields() or {}).items():
        if not isinstance(field, dict):
            continue
        cleaned = _as_text(field.get("/V"))
        if cleaned:
            fields[str(name)] = cleaned

    page_count = 0
    for page in reader.pages:
        page_count += 1
        text = page.extract_text() or ""
        _absorb_page(text, fields)
        del text

    title = ""
    if reader.metadata and reader.metadata.title:
        title = str(reader.metadata.title)
    return {"fields": fields, "pages": page_count, "title": title}


def read_pdf(path: Path) -> dict:
    with path.open("rb") as handle:
        found = read_stream(handle)
    found["path"] = str(path)
    return found


def parse_tracks(blob: str) -> list[tuple[str, str]]:
    """Numbered track lines. Wrapped lines join the current track."""
    tracks: list[tuple[str, str]] = []
    number: str | None = None
    parts: list[str] = []

    def flush() -> None:
        nonlocal number, parts
        if number is not None:
            text = re.sub(r"\s+", " ", " ".join(parts)).strip()
            if text:
                tracks.append((number, text))
        number = None
        parts = []

    for line in blob.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        match = re.match(r"^(\d+)\.\s*(.*)$", stripped)
        if match:
            flush()
            number = str(int(match.group(1)))
            if match.group(2).strip():
                parts.append(match.group(2).strip())
        elif number is not None:
            parts.append(stripped)
    flush()
    return tracks
