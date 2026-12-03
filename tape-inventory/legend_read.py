"""Read a legend photo into existing staging fields.

The reader never invents a file number. A spine token such as P14578 is a
legacy file number. A barcode already printed on the asset is a legacy barcode.
"""

from __future__ import annotations

import base64
import io
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps

SPINE_RE = re.compile(r"^[A-Za-z]\d{4,8}$")
FULL_DATE_RE = re.compile(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}")
SHORT_DATE_RE = re.compile(r"^\d{1,2}[./-]\d{2,4}$")
AKA_RE = re.compile(r"(?i)^AKA[\.\s:]+(.+)$")
NOTE_RE = re.compile(r"(?i)align|tones")
ARTIST_RE = re.compile(r"(?i)^(?:artiste|artist|artie|arti|ari)\s*[:\-]?\s*(.*)$")
PRODUCER_RE = re.compile(r"(?i)^(?:producer|produor|prducer)\s*[:\-]?\s*(.*)$")
ENGINEER_RE = re.compile(r"(?i)^(?:engineer|enginer|engin|engn)\.?\s*[:\-]?\s*(.*)$")
LABEL_HINT_RE = re.compile(r"(?i)produ|prduc|engin|engn|engef|artie|artiste|artist\b|\bclient\b|\b2nd\b")
HEADER_WORD_RE = re.compile(r"(?i)^(above|titles?|times?|comments?|nb|m|time)$")
BLOCK_END_RE = re.compile(
    r"(?i)GP\s*-?\s*9|grand\s*master|digitally|archi|aichiv|analogue|analog|emphasis|sampling|dolby|\bNAB\b|CCIR"
)
SPEED_OPTION_RE = re.compile(r"(?i)\d+(?:\.\d+)?\s*I?P[S5]")

READ_FIELDS = (
    "title",
    "artist",
    "rel_rec_date",
    "studio",
    "producer",
    "engineer",
    "format",
    "speed",
    "comments",
)
_ENGINE = None
_ENGINE_LOCK = threading.Lock()


def empty_read() -> dict:
    return {
        "artist": "",
        "title": "",
        "rel_rec_date": "",
        "studio": "",
        "producer": "",
        "engineer": "",
        "format": "",
        "speed": "",
        "comments": "",
        "recordings": [],
        "legacy_file_numbers": [],
        "legacy_barcodes": [],
        "transcript": [],
        "unread": [],
    }


def photo_bytes(photo: dict) -> bytes:
    raw = photo.get("data") or ""
    if isinstance(raw, str) and raw.strip().startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    if isinstance(raw, str):
        return base64.b64decode(raw, validate=False)
    return bytes(raw)


def clean_value(text: str) -> str:
    text = (text or "").strip(" :.|")
    text = re.sub(r"^[^A-Za-z0-9\"']+", "", text)
    text = re.sub(r"[^A-Za-z0-9\"')\]]+$", "", text)
    return re.sub(r"\s+", " ", text).strip()


def strict_spine(texts: list[str]) -> list[str]:
    found = []
    for text in texts:
        compact = re.sub(r"[^A-Za-z0-9]", "", text or "")
        if not SPINE_RE.fullmatch(compact):
            continue
        value = compact[0].upper() + compact[1:]
        if value not in found:
            found.append(value)
    return found


def group_rows(items: list[dict], y_tol: float) -> list[dict]:
    ordered = sorted(items, key=lambda item: (item["y"], item["x"]))
    rows: list[dict] = []
    for item in ordered:
        if rows and abs(item["y"] - rows[-1]["y"]) <= y_tol:
            rows[-1]["parts"].append(item)
            rows[-1]["y"] = sum(part["y"] for part in rows[-1]["parts"]) / len(rows[-1]["parts"])
        else:
            rows.append({"y": item["y"], "parts": [item]})
    for row in rows:
        row["parts"].sort(key=lambda part: part["x"])
        row["text"] = " ".join(part["text"].strip() for part in row["parts"] if part["text"].strip())
        row["x"] = row["parts"][0]["x"]
    return rows


def usable(text: str) -> bool:
    return len(re.findall(r"[A-Za-z0-9]", text or "")) >= 2


def take_labeled(rows: list[dict], pattern: re.Pattern) -> str:
    for row in rows:
        for index, part in enumerate(row["parts"]):
            match = pattern.match(part["text"].strip())
            if not match:
                continue
            glued = clean_value(match.group(1))
            if usable(glued):
                return glued
            if index + 1 < len(row["parts"]):
                nxt = clean_value(row["parts"][index + 1]["text"])
                if usable(nxt):
                    return nxt
    return ""


def find_date(items: list[dict]) -> str:
    short = ""
    for item in items:
        text = item["text"].strip()
        if re.search(r"\d{5,}", text):
            continue
        full = FULL_DATE_RE.search(text)
        if full:
            return full.group(0)
        if not short and SHORT_DATE_RE.fullmatch(text):
            short = text
    return short


def find_studio(items: list[dict], image_height: float) -> str:
    blob = " ".join(item["text"] for item in items)
    westlake = re.search(r"(?i)westlake\s*audio", blob)
    if westlake:
        return re.sub(r"(?i)westlake\s*audio", "Westlake Audio", westlake.group(0))
    limit = image_height * 0.30 if image_height else 160
    olympic = ""
    studios = ""
    for item in items:
        if item["y"] > limit:
            continue
        letters = re.sub(r"[^A-Za-z]", "", item["text"])
        if re.fullmatch(r"(?i)olympic", letters):
            olympic = item["text"].strip()
        if re.search(r"(?i)studios|stvdios", item["text"]):
            studios = item["text"].strip()
    if olympic and studios:
        return f"{olympic} {studios}"
    return olympic


def find_format(items: list[dict]) -> str:
    for item in items:
        if re.search(r"(?i)GP\s*-?\s*9", item["text"]):
            return "GP9"
    return ""


def find_speed(items: list[dict]) -> str:
    options = []
    for item in items:
        options.extend(SPEED_OPTION_RE.findall(item["text"]))
    if len(options) != 1:
        return ""
    match = re.search(r"(?i)(30|15|7\.5|3\.75)", options[0])
    if not match:
        return ""
    return f"{match.group(1)} IPS"


def is_column_header(text: str) -> bool:
    words = re.findall(r"[A-Za-z]+", text or "")
    return bool(words) and all(HEADER_WORD_RE.match(word) for word in words)


def title_from_row(row: dict) -> str:
    kept = []
    for part in row["parts"]:
        token = part["text"].strip()
        if re.fullmatch(r"(?i)\d+\s*Tk", token):
            continue
        if re.fullmatch(r"(?i)above(?:\s+nb/m)?|titles?|times?|comments?|nb/m", token):
            continue
        kept.append(token)
    text = re.sub(r"(?i)\s+above\b.*$", "", " ".join(kept)).strip()
    aka = AKA_RE.match(text)
    if aka:
        return clean_value(aka.group(1))
    return clean_value(text)


def content_rows(rows: list[dict], image_height: float) -> list[dict]:
    limit = (image_height or 560) * 0.62
    label_y = 0.0
    for row in rows:
        if row["y"] > limit:
            continue
        if LABEL_HINT_RE.search(row["text"]):
            label_y = max(label_y, row["y"])
    block = []
    for row in rows:
        if row["y"] <= label_y + 6:
            continue
        if BLOCK_END_RE.search(row["text"]):
            break
        block.append(row)
    return block


def fields_from_ocr(
    items: list[dict],
    spine_texts: list[str],
    barcodes: list[str],
    image_width: float = 0,
    image_height: float = 0,
) -> dict:
    result = empty_read()
    y_tol = max(11.0, (image_height or 560) * 0.02)
    rows = group_rows(items, y_tol)
    result["transcript"] = [row["text"] for row in rows if row["text"]]
    result["artist"] = take_labeled(rows, ARTIST_RE)
    result["producer"] = take_labeled(rows, PRODUCER_RE)
    result["engineer"] = take_labeled(rows, ENGINEER_RE)
    result["rel_rec_date"] = find_date(items)
    result["studio"] = find_studio(items, image_height)
    result["format"] = find_format(items)
    result["speed"] = find_speed(items)

    left_limit = (image_width or 0) * 0.22
    left_texts = [item["text"] for item in items if left_limit and item["x"] <= left_limit]
    spines = strict_spine(list(spine_texts) + left_texts)
    result["legacy_file_numbers"] = spines

    codes = []
    for code in barcodes:
        text = str(code).strip()
        compact = re.sub(r"\s+", "", text)
        if len(compact) < 4 or SPINE_RE.fullmatch(compact):
            continue
        if text not in codes:
            codes.append(text)
    result["legacy_barcodes"] = codes

    notes = []
    recordings = []
    title = ""
    for row in content_rows(rows, image_height):
        text = row["text"].strip()
        if not text or text == "/" or is_column_header(text):
            continue
        if NOTE_RE.search(text):
            note = clean_value(text)
            if note and note not in notes:
                notes.append(note)
            continue
        candidate = title_from_row(row)
        if not usable(candidate):
            continue
        if not title:
            title = candidate
            continue
        candidate = clean_value(re.sub(r"^\d{1,2}[\.\)\-\s]+", "", candidate))
        if candidate and candidate != title and candidate not in recordings:
            recordings.append(candidate)
    result["comments"] = "; ".join(notes)
    result["title"] = title
    result["recordings"] = [
        {"title": item, "isrc": "", "comments": ""} for item in recordings if item and item != title
    ]

    unread = []
    labels = {
        "artist": "artist",
        "title": "title",
        "rel_rec_date": "date",
        "studio": "studio",
        "producer": "producer",
        "engineer": "engineer",
        "format": "format",
        "speed": "speed",
    }
    for key, label in labels.items():
        if not result[key]:
            unread.append(label)
    if not result["legacy_file_numbers"]:
        unread.append("spine")
    if not result["legacy_barcodes"]:
        unread.append("barcode")
    result["unread"] = unread
    return result


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _ENGINE = RapidOCR()
    return _ENGINE


def _ocr_image(image: Image.Image) -> list[dict]:
    import numpy as np

    array = np.array(image.convert("RGB"))
    with _ENGINE_LOCK:
        recognized, _elapsed = _engine()(array)
    items = []
    for box, text, score in recognized or []:
        xs = [point[0] for point in box]
        ys = [point[1] for point in box]
        items.append(
            {
                "text": str(text).strip(),
                "x": float(min(xs)),
                "y": float(min(ys)),
                "score": float(score),
            }
        )
    return [item for item in items if item["text"]]


def _spine_texts(image: Image.Image) -> list[str]:
    width, height = image.size
    crop = image.crop((0, 0, max(1, int(width * 0.18)), height))
    gray = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
    big = gray.resize((max(1, gray.width * 3), max(1, gray.height * 3)), Image.Resampling.LANCZOS)
    texts = []
    for angle in (90, -90):
        turned = big.rotate(angle, expand=True, fillcolor="white")
        texts.extend(item["text"] for item in _ocr_image(turned))
    return texts


def _barcodes(image: Image.Image) -> list[str]:
    if shutil.which("zbarimg") is None:
        return []
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
        path = Path(handle.name)
    try:
        image.save(path, format="PNG")
        completed = subprocess.run(
            ["zbarimg", "--quiet", "--raw", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        path.unlink(missing_ok=True)
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def read_image(image: Image.Image) -> dict:
    items = _ocr_image(image)
    spines = _spine_texts(image)
    codes = _barcodes(image)
    return fields_from_ocr(items, spines, codes, image.width, image.height)


def read_bytes(blob: bytes) -> dict:
    if not blob:
        return empty_read()
    image = Image.open(io.BytesIO(blob))
    image.load()
    return read_image(image.convert("RGB"))


def merge_reads(reads: list[dict]) -> dict:
    merged = empty_read()
    transcripts = []
    unread_sets = []
    for read in reads:
        for key in READ_FIELDS:
            if not merged[key] and read.get(key):
                merged[key] = read[key]
        for key in ("legacy_file_numbers", "legacy_barcodes"):
            for value in read.get(key) or []:
                if value not in merged[key]:
                    merged[key].append(value)
        seen = {item["title"] for item in merged["recordings"]}
        for item in read.get("recordings") or []:
            title = str(item.get("title") or "").strip()
            if title and title not in seen:
                merged["recordings"].append(
                    {
                        "title": title,
                        "isrc": str(item.get("isrc") or "").strip(),
                        "comments": str(item.get("comments") or "").strip(),
                    }
                )
                seen.add(title)
        transcripts.extend(read.get("transcript") or [])
        unread_sets.append(set(read.get("unread") or []))
    merged["transcript"] = transcripts
    if unread_sets:
        shared = set.intersection(*unread_sets) if len(unread_sets) > 1 else unread_sets[0]
        merged["unread"] = [label for label in (
            "artist", "title", "date", "studio", "producer", "engineer", "format", "speed", "spine", "barcode"
        ) if label in shared or (label == "date" and "date" in shared)]
        # A field filled from any photo is no longer unread.
        filled = {
            "artist": merged["artist"],
            "title": merged["title"],
            "date": merged["rel_rec_date"],
            "studio": merged["studio"],
            "producer": merged["producer"],
            "engineer": merged["engineer"],
            "format": merged["format"],
            "speed": merged["speed"],
            "spine": merged["legacy_file_numbers"],
            "barcode": merged["legacy_barcodes"],
        }
        merged["unread"] = [label for label, value in filled.items() if not value]
    return merged


def read_photos(photos: list[dict]) -> dict:
    if not photos:
        return empty_read()
    priority = {"legend": 0, "secondary_label": 1, "barcode": 2, "other": 3, "overview": 4}
    ordered = sorted(photos, key=lambda photo: priority.get(str(photo.get("role") or "legend"), 5))
    reads = []
    for photo in ordered:
        blob = photo_bytes(photo)
        if not blob:
            continue
        reads.append(read_bytes(blob))
    if not reads:
        return empty_read()
    return merge_reads(reads)
