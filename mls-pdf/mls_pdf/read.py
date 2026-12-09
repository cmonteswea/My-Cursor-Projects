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

from pypdf import PageObject, PdfReader
from pypdf.errors import PdfReadError
from pypdf.generic import DictionaryObject, IndirectObject

MAX_OBJECT_READ = 32 * 1024 * 1024
# Archive-log packets only use the first two pages. Later pages are not opened.
PAGES_TO_SCRAPE = 2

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


def _resolve(obj):
    if obj is None:
        return None
    if hasattr(obj, "get_object"):
        try:
            return obj.get_object()
        except Exception:
            return None
    return obj


def _declared_page_count(reader: PdfReader) -> int:
    """Read /Count on the page-tree root. Does not open page objects."""
    try:
        pages = _resolve(reader.root_object["/Pages"])
    except Exception:
        return 0
    if not isinstance(pages, DictionaryObject):
        return 0
    try:
        return int(pages.get("/Count") or 0)
    except (TypeError, ValueError):
        return 0


def _first_leaf_pages(reader: PdfReader, limit: int) -> list[IndirectObject | DictionaryObject]:
    """Open only the first `limit` leaf pages, in document order.

    `reader.pages` flattens the whole page tree first. This walk stops once it
    has enough leaves, so later siblings are never resolved.
    """
    try:
        root = _resolve(reader.root_object["/Pages"])
    except Exception:
        return []
    if not isinstance(root, DictionaryObject):
        return []
    found: list[IndirectObject | DictionaryObject] = []

    def walk(node: DictionaryObject) -> None:
        if len(found) >= limit:
            return
        node_type = str(node.get("/Type") or "")
        if "/Kids" not in node or node_type == "/Page":
            found.append(node)
            return
        kids = _resolve(node["/Kids"])
        if kids is None:
            found.append(node)
            return
        for kid in kids:
            if len(found) >= limit:
                return
            if isinstance(kid, IndirectObject):
                child = _resolve(kid)
                if not isinstance(child, DictionaryObject):
                    continue
                child_type = str(child.get("/Type") or "")
                if "/Kids" not in child or child_type == "/Page":
                    found.append(kid)
                    continue
                walk(child)
            elif isinstance(kid, DictionaryObject):
                walk(kid)

    walk(root)
    return found


def _qualified_name(field: DictionaryObject) -> str:
    """Same parent.child name pypdf uses for AcroForm fields."""
    if "/TM" in field:
        return str(field["/TM"])
    if "/Parent" in field:
        parent = _resolve(field["/Parent"])
        parent_name = _qualified_name(parent) if isinstance(parent, DictionaryObject) else ""
        own = str(field.get("/T") or "")
        return f"{parent_name}.{own}" if parent_name else own
    return str(field.get("/T") or "")


def _field_value(field: DictionaryObject) -> str | None:
    cleaned = _as_text(field.get("/V"))
    if cleaned:
        return cleaned
    parent = _resolve(field.get("/Parent")) if "/Parent" in field else None
    if isinstance(parent, DictionaryObject):
        return _field_value(parent)
    return None


def _fields_on_page(page: PageObject, fields: dict[str, str]) -> None:
    if "/Annots" not in page:
        return
    annots = _resolve(page["/Annots"])
    if annots is None:
        return
    for annot in annots:
        obj = _resolve(annot)
        if not isinstance(obj, DictionaryObject):
            continue
        name = _qualified_name(obj)
        value = _field_value(obj)
        if name and value and name not in fields:
            fields[name] = value


def _page_object(reader: PdfReader, leaf: IndirectObject | DictionaryObject) -> PageObject:
    if isinstance(leaf, IndirectObject):
        return PageObject(reader, leaf)
    page = PageObject(reader, None)
    page.update(leaf)
    return page


def read_stream(handle) -> dict:
    """Read fields from an already-open binary file.

    Only pages 1 and 2 are opened. Later page objects and their content
    streams are not resolved. There is no OCR.
    """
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
    leaves = _first_leaf_pages(reader, PAGES_TO_SCRAPE)
    for leaf in leaves:
        page = _page_object(reader, leaf)
        _fields_on_page(page, fields)
        text = page.extract_text() or ""
        _absorb_page(text, fields)
        del text

    title = ""
    if reader.metadata and reader.metadata.title:
        title = str(reader.metadata.title)
    declared = _declared_page_count(reader)
    if declared < len(leaves):
        declared = len(leaves)
    return {
        "fields": fields,
        "pages": declared,
        "pages_read": len(leaves),
        "title": title,
    }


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
