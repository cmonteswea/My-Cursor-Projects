#!/usr/bin/env python3
"""Tape inventory web app.

Capture photos, read a legend when a photo is attached, and export a Master
Library Search workbook. The reader does not invent a file number. A spine
number is a legacy file number in COMMENTS. A barcode already on the asset
is ASSET_BARCODE. A new barcode is still issued and stored on the asset. It
is not a sheet column. Airtable is not used.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlparse
from zipfile import ZIP_DEFLATED, ZipFile
from xml.sax.saxutils import escape

import legend_read

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("TAPE_DATA", ROOT / "data"))
STATIC = ROOT / "static"
DB_PATH = DATA / "inventory.db"
PHOTO_DIR = DATA / "photos"

# Sheet1 columns A–AK from the MLS upload template. Do not add columns.
HEADERS = [
    "CIRC_STATUS",
    "CHECK_OUT_DESTINATION",
    "AUTHORIZED_BY",
    "CHECK_OUT_COMMENTS",
    "REPERTOIRE_ID",
    "ISRC",
    "ARTIST",
    "TITLE",
    "VERSION",
    "SPEED",
    "CHANNEL",
    "FORMAT",
    "SAFETY",
    "DURATION",
    "SIDE",
    "TRACK_NUMBER",
    "COMMENTS",
    "FILE_NUMBER",
    "ASSET_BARCODE",
    "BOX_BARCODE",
    "SHELF_LOCATION",
    "LOCATION",
    "REL_REC_DATE",
    "LABEL",
    "UNRELEASED",
    "STUDIO",
    "PRODUCER",
    "ENGINEER",
    "REP_FORMAT_TYPE",
    "WBR_MODE",
    "CONTENT_TYPE_CODE",
    "MASTER_TYPE_CODE",
    "SOURCE",
    "FILENAME",
    "TAPE_REC_FLAG",
    "UPC",
    "DIGITALLY_ARCHIVED",
]

MAPPED_FIELDS = [
    "title",
    "artist",
    "rel_rec_date",
    "duration",
    "speed",
    "channel",
    "format",
    "label",
    "studio",
    "producer",
    "engineer",
    "content_type_code",
    "upc",
    "isrc",
    "location",
    "repertoire_id",
    "comments",
    "filename",
    "box_barcode",
]

def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="microseconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS counter (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          next_file INTEGER NOT NULL,
          next_barcode INTEGER NOT NULL,
          confidence_threshold REAL,
          barcode_prefix TEXT NOT NULL DEFAULT '',
          barcodes_issued INTEGER NOT NULL DEFAULT 0,
          file_numbers_issued INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS blocks (
          id INTEGER PRIMARY KEY,
          operator TEXT NOT NULL,
          start_n INTEGER NOT NULL,
          end_n INTEGER NOT NULL,
          next_n INTEGER NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS assets (
          id TEXT PRIMARY KEY,
          created_at TEXT NOT NULL,
          file_number TEXT NOT NULL,
          asset_barcode TEXT NOT NULL,
          legacy_file_numbers TEXT NOT NULL,
          legacy_barcodes TEXT NOT NULL,
          asset_kind TEXT NOT NULL,
          pallet_id TEXT,
          layer TEXT,
          position TEXT,
          review_state TEXT NOT NULL,
          in_question INTEGER NOT NULL,
          illegible INTEGER NOT NULL,
          disagreement INTEGER NOT NULL,
          needs_recapture INTEGER NOT NULL,
          machine_confidence REAL,
          machine_cleared INTEGER NOT NULL,
          title TEXT,
          artist TEXT,
          rel_rec_date TEXT,
          duration TEXT,
          speed TEXT,
          channel TEXT,
          format TEXT,
          label TEXT,
          studio TEXT,
          producer TEXT,
          engineer TEXT,
          content_type_code TEXT,
          upc TEXT,
          isrc TEXT,
          location TEXT,
          repertoire_id TEXT,
          comments TEXT,
          filename TEXT,
          box_barcode TEXT,
          recordings_json TEXT NOT NULL,
          original_json TEXT NOT NULL,
          known_tracks_json TEXT NOT NULL DEFAULT '[]',
          missing_titles_json TEXT NOT NULL DEFAULT '[]',
          suggestions_json TEXT NOT NULL DEFAULT '[]',
          lookup_source TEXT,
          lookup_url TEXT,
          legend_read_json TEXT NOT NULL DEFAULT '',
          reviewer TEXT,
          reviewed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS release_cache (
          cache_key TEXT PRIMARY KEY,
          payload TEXT NOT NULL,
          looked_up_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS asset_matches (
          id INTEGER PRIMARY KEY,
          earlier_id TEXT NOT NULL REFERENCES assets(id),
          later_id TEXT NOT NULL REFERENCES assets(id),
          shared_titles_json TEXT NOT NULL,
          status TEXT NOT NULL,
          created_at TEXT NOT NULL,
          UNIQUE (earlier_id, later_id)
        );
        CREATE TABLE IF NOT EXISTS photos (
          id INTEGER PRIMARY KEY,
          asset_id TEXT NOT NULL REFERENCES assets(id),
          role TEXT NOT NULL,
          ordinal INTEGER NOT NULL,
          stored_name TEXT NOT NULL,
          original_name TEXT,
          created_at TEXT NOT NULL
        );
        """
    )
    columns = {info[1] for info in conn.execute("PRAGMA table_info(counter)")}
    for name, definition in (
        ("barcode_prefix", "TEXT NOT NULL DEFAULT ''"),
        ("barcodes_issued", "INTEGER NOT NULL DEFAULT 0"),
        ("file_numbers_issued", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE counter ADD COLUMN {name} {definition}")
    asset_columns = {info[1] for info in conn.execute("PRAGMA table_info(assets)")}
    for name, definition in (
        ("known_tracks_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("missing_titles_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("suggestions_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("lookup_source", "TEXT"),
        ("lookup_url", "TEXT"),
        ("legend_read_json", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in asset_columns:
            conn.execute(f"ALTER TABLE assets ADD COLUMN {name} {definition}")
    if file_number_needs_rebuild(conn):
        rebuild_assets(conn)
    row = conn.execute("SELECT id FROM counter WHERE id = 1").fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO counter (
              id, next_file, next_barcode, confidence_threshold, barcode_prefix, barcodes_issued, file_numbers_issued
            ) VALUES (1, 1, 1, NULL, '', 0, 0)
            """
        )
    if conn.execute("SELECT 1 FROM assets LIMIT 1").fetchone():
        conn.execute("UPDATE counter SET barcodes_issued = 1 WHERE id = 1")
    conn.commit()
    return conn


def file_number_needs_rebuild(conn: sqlite3.Connection) -> bool:
    declared = ""
    for col in conn.execute("PRAGMA table_info(assets)"):
        if col["name"] == "file_number":
            declared = (col["type"] or "").upper()
    if declared != "TEXT":
        return True
    for index in conn.execute("PRAGMA index_list(assets)"):
        if not index["unique"]:
            continue
        info = conn.execute(f"PRAGMA index_info('{index['name']}')").fetchall()
        if [row["name"] for row in info] == ["file_number"]:
            return True
    return False


def rebuild_assets(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("DROP TABLE IF EXISTS assets_next")
    conn.executescript(
        """
        CREATE TABLE assets_next (
          id TEXT PRIMARY KEY,
          created_at TEXT NOT NULL,
          file_number TEXT NOT NULL,
          asset_barcode TEXT NOT NULL,
          legacy_file_numbers TEXT NOT NULL,
          legacy_barcodes TEXT NOT NULL,
          asset_kind TEXT NOT NULL,
          pallet_id TEXT,
          layer TEXT,
          position TEXT,
          review_state TEXT NOT NULL,
          in_question INTEGER NOT NULL,
          illegible INTEGER NOT NULL,
          disagreement INTEGER NOT NULL,
          needs_recapture INTEGER NOT NULL,
          machine_confidence REAL,
          machine_cleared INTEGER NOT NULL,
          title TEXT,
          artist TEXT,
          rel_rec_date TEXT,
          duration TEXT,
          speed TEXT,
          channel TEXT,
          format TEXT,
          label TEXT,
          studio TEXT,
          producer TEXT,
          engineer TEXT,
          content_type_code TEXT,
          upc TEXT,
          isrc TEXT,
          location TEXT,
          repertoire_id TEXT,
          comments TEXT,
          filename TEXT,
          box_barcode TEXT,
          recordings_json TEXT NOT NULL,
          original_json TEXT NOT NULL,
          known_tracks_json TEXT NOT NULL DEFAULT '[]',
          missing_titles_json TEXT NOT NULL DEFAULT '[]',
          suggestions_json TEXT NOT NULL DEFAULT '[]',
          lookup_source TEXT,
          lookup_url TEXT,
          legend_read_json TEXT NOT NULL DEFAULT '',
          reviewer TEXT,
          reviewed_at TEXT
        );
        """
    )
    old_cols = {col["name"] for col in conn.execute("PRAGMA table_info(assets)")}
    new_cols = [col["name"] for col in conn.execute("PRAGMA table_info(assets_next)")]
    shared = [name for name in new_cols if name in old_cols]
    listed = ", ".join(shared)
    conn.execute(f"INSERT INTO assets_next ({listed}) SELECT {listed} FROM assets")
    conn.execute("DROP TABLE assets")
    conn.execute("ALTER TABLE assets_next RENAME TO assets")
    conn.execute("PRAGMA foreign_keys=ON")


CONN = connect()
LOCK = threading.Lock()


class Tx:
    def __enter__(self):
        LOCK.acquire()
        CONN.execute("BEGIN IMMEDIATE")
        return CONN

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            CONN.commit()
        else:
            CONN.rollback()
        LOCK.release()
        return False


def clean_list(values) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    out = []
    for value in values:
        text = str(value).strip()
        if text and text not in out:
            out.append(text)
    return out


def asset_dict(row: sqlite3.Row, photos: list[dict] | None = None) -> dict:
    data = {key: row[key] for key in row.keys()}
    data["file_number"] = str(data["file_number"])
    data["legacy_file_numbers"] = json.loads(data["legacy_file_numbers"])
    data["legacy_barcodes"] = json.loads(data["legacy_barcodes"])
    data["issued_barcode"] = data["asset_barcode"]
    data["sheet_barcode"] = ", ".join(data["legacy_barcodes"])
    data["sheet_comments"] = t_row_comments(data.get("comments") or "", data["legacy_file_numbers"])
    data["recordings"] = json.loads(data["recordings_json"])
    data["known_tracks"] = json.loads(data.get("known_tracks_json") or "[]")
    data["missing_titles"] = json.loads(data.get("missing_titles_json") or "[]")
    data["suggestions"] = json.loads(data.get("suggestions_json") or "[]")
    raw_read = data.get("legend_read_json") or ""
    try:
        data["legend_read"] = json.loads(raw_read) if raw_read else {}
    except json.JSONDecodeError:
        data["legend_read"] = {}
    data["matches"] = matches_for(data["id"])
    data["in_question"] = bool(data["in_question"])
    data["illegible"] = bool(data["illegible"])
    data["disagreement"] = bool(data["disagreement"])
    data["needs_recapture"] = bool(data["needs_recapture"])
    data["machine_cleared"] = bool(data["machine_cleared"])
    data["photos"] = photos if photos is not None else photos_for(data["id"])
    data["export_ready"] = export_ready(data)
    return data


def photos_for(asset_id: str) -> list[dict]:
    rows = CONN.execute(
        "SELECT id, role, ordinal, original_name, created_at FROM photos WHERE asset_id = ? ORDER BY id",
        (asset_id,),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "role": row["role"],
            "ordinal": row["ordinal"],
            "original_name": row["original_name"],
            "created_at": row["created_at"],
            "url": f"/api/photos/{row['id']}",
        }
        for row in rows
    ]


def threshold() -> float | None:
    row = CONN.execute("SELECT confidence_threshold FROM counter WHERE id = 1").fetchone()
    return None if row["confidence_threshold"] is None else float(row["confidence_threshold"])


def flags_block(payload: dict) -> bool:
    kind = (payload.get("asset_kind") or "unknown").strip() or "unknown"
    return bool(
        payload.get("illegible")
        or payload.get("disagreement")
        or payload.get("needs_recapture")
        or kind == "unknown"
    )


def export_ready(data: dict) -> bool:
    if data["needs_recapture"] or data["illegible"] or data["disagreement"] or data["asset_kind"] == "unknown":
        return False
    if data["in_question"] and data["review_state"] == "pending":
        return False
    return data["review_state"] in ("accepted", "corrected")


def maybe_machine_clear(asset_id: str) -> None:
    """A machine score clears a row only after a threshold is saved, and only when nothing else is in question."""
    limit = threshold()
    row = CONN.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if row is None or row["review_state"] != "pending":
        return
    blocked = row["illegible"] or row["disagreement"] or row["needs_recapture"] or row["asset_kind"] == "unknown"
    score = row["machine_confidence"]
    if limit is None or score is None or blocked or float(score) < limit:
        return
    CONN.execute(
        """
        UPDATE assets
        SET review_state = 'accepted', in_question = 0, machine_cleared = 1,
            reviewer = 'machine', reviewed_at = ?
        WHERE id = ? AND review_state = 'pending'
        """,
        (now_iso(), asset_id),
    )


def save_photos(conn: sqlite3.Connection, asset_id: str, photos: list[dict]) -> None:
    if not photos:
        raise ValueError("Add at least one photo. Every photo sent is kept.")
    folder = PHOTO_DIR / asset_id
    folder.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    existing = conn.execute(
        "SELECT role, ordinal FROM photos WHERE asset_id = ?",
        (asset_id,),
    ).fetchall()
    for row in existing:
        counts[row["role"]] = max(counts.get(row["role"], 0), row["ordinal"])
    for photo in photos:
        role = str(photo.get("role") or "other").strip().lower()
        role = "".join(ch for ch in role if ch.isalnum() or ch == "_") or "other"
        raw = photo.get("data") or ""
        if "," in raw and raw.strip().startswith("data:"):
            raw = raw.split(",", 1)[1]
        try:
            blob = __import__("base64").b64decode(raw, validate=False)
        except Exception as exc:
            raise ValueError("A photo could not be read.") from exc
        if not blob:
            raise ValueError("A photo was empty.")
        counts[role] = counts.get(role, 0) + 1
        ordinal = counts[role]
        name = f"{role}_{ordinal}{photo_suffix(blob)}"
        (folder / name).write_bytes(blob)
        conn.execute(
            """
            INSERT INTO photos (asset_id, role, ordinal, stored_name, original_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (asset_id, role, ordinal, name, photo.get("name") or name, now_iso()),
        )


def field_snapshot(payload: dict) -> dict:
    return {key: (payload.get(key) or "").strip() for key in MAPPED_FIELDS}


def format_barcode(prefix: str, number: int) -> str:
    return f"{prefix}{number}"


def given_file_number(payload: dict) -> str:
    return str(payload.get("file_number") or "").strip()


def photo_suffix(blob: bytes) -> str:
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if blob.startswith(b"GIF87a") or blob.startswith(b"GIF89a"):
        return ".gif"
    if blob.startswith(b"RIFF") and blob[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


def photo_content_type(name: str) -> str:
    return {
        ".png": "image/png",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }.get(Path(name).suffix.lower(), "image/jpeg")


def read_legend_photos(photos: list[dict]) -> dict:
    return legend_read.read_photos(photos)


def apply_legend_read(payload: dict) -> dict:
    photos = payload.get("photos") or []
    if not photos:
        return {}
    try:
        read = read_legend_photos(photos) or {}
    except Exception:
        return {}
    if not isinstance(read, dict):
        return {}
    for key in (
        "title",
        "artist",
        "rel_rec_date",
        "duration",
        "speed",
        "channel",
        "format",
        "label",
        "studio",
        "producer",
        "engineer",
        "comments",
    ):
        if not str(payload.get(key) or "").strip() and str(read.get(key) or "").strip():
            payload[key] = str(read[key]).strip()
    if not payload.get("recordings"):
        payload["recordings"] = read.get("recordings") or []
    payload["legacy_file_numbers"] = clean_list(
        list(payload.get("legacy_file_numbers") or []) + list(read.get("legacy_file_numbers") or [])
    )
    payload["legacy_barcodes"] = clean_list(
        list(payload.get("legacy_barcodes") or []) + list(read.get("legacy_barcodes") or [])
    )
    return read


def t_row_comments(comments: str, legacy_file_numbers: list[str]) -> str:
    note = (comments or "").strip()
    legacy = ", ".join(legacy_file_numbers)
    if note and legacy:
        return f"{note}; {legacy}"
    return note or legacy


def issue_barcode(conn: sqlite3.Connection) -> str:
    counter = conn.execute(
        "SELECT next_barcode, barcode_prefix FROM counter WHERE id = 1"
    ).fetchone()
    barcode = format_barcode(counter["barcode_prefix"], counter["next_barcode"])
    conn.execute(
        "UPDATE counter SET next_barcode = ?, barcodes_issued = 1 WHERE id = 1",
        (counter["next_barcode"] + 1,),
    )
    return barcode


def saved_before(left: sqlite3.Row, right: sqlite3.Row) -> bool:
    if left["created_at"] != right["created_at"]:
        return left["created_at"] < right["created_at"]
    return left["id"] < right["id"]


CATALOG_UA = "TapeInventory/1.0 (https://github.com/cmonteswea/My-Cursor-Projects)"
# Suggestion keys are staging fields that already map to MLS columns.
SUGGESTION_FIELDS = (
    ("artist", "Artist", "artist"),
    ("title", "Title", "title"),
    ("label", "Label", "label"),
    ("rel_rec_date", "Date", "date"),
    ("format", "Format", "format"),
    ("upc", "UPC", "upc"),
)


def norm_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text.lower() if ch.isalnum() or ch.isspace())
    return " ".join(text.split())


def http_json(url: str, headers: dict | None = None) -> dict:
    head = {"User-Agent": CATALOG_UA, "Accept": "application/json"}
    if headers:
        head.update(headers)
    request = urllib.request.Request(url, headers=head)
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


def discogs_release(artist: str, title: str) -> dict | None:
    token = os.environ.get("DISCOGS_TOKEN", "").strip()
    headers = {"Authorization": f"Discogs token={token}"} if token else {}
    query = urlencode(
        {"artist": artist, "release_title": title, "type": "release", "per_page": "1"}
    )
    try:
        data = http_json(f"https://api.discogs.com/database/search?{query}", headers)
        results = data.get("results") or []
        if not results or not results[0].get("id"):
            return None
        release_id = results[0]["id"]
        release = http_json(f"https://api.discogs.com/releases/{release_id}", headers)
    except Exception:
        return None
    tracks = []
    for item in release.get("tracklist") or []:
        name = (item.get("title") or "").strip()
        if name and item.get("type_") != "heading":
            tracks.append(name)
    artists = release.get("artists") or []
    artist_name = ""
    if artists:
        artist_name = re.sub(r"\s*\(\d+\)$", "", artists[0].get("name") or "").strip()
    labels = release.get("labels") or []
    label = (labels[0].get("name") or "").strip() if labels else ""
    date = (release.get("released") or "").strip()
    if not date and release.get("year"):
        date = str(release["year"])
    formats = release.get("formats") or []
    audio_format = (formats[0].get("name") or "").strip() if formats else ""
    upc = ""
    for identifier in release.get("identifiers") or []:
        if (identifier.get("type") or "").lower() != "barcode":
            continue
        digits = re.sub(r"\D", "", identifier.get("value") or "")
        if len(digits) in (12, 13, 14):
            upc = digits
            break
    return {
        "source": "Discogs",
        "url": release.get("uri") or f"https://www.discogs.com/release/{release_id}",
        "artist": artist_name,
        "title": (release.get("title") or "").strip(),
        "label": label,
        "date": date,
        "format": audio_format,
        "upc": upc,
        "tracks": tracks,
    }


def musicbrainz_release(artist: str, title: str) -> dict | None:
    query = f'artist:"{artist.replace(chr(34), " ")}" AND release:"{title.replace(chr(34), " ")}"'
    search = http_json(
        "https://musicbrainz.org/ws/2/release/?"
        + urlencode({"query": query, "fmt": "json", "limit": "1"})
    )
    releases = search.get("releases") or []
    if not releases:
        return None
    mbid = releases[0]["id"]
    time.sleep(1.1)
    release = http_json(
        f"https://musicbrainz.org/ws/2/release/{mbid}?inc=artists+labels+recordings&fmt=json"
    )
    parts = []
    for credit in release.get("artist-credit") or []:
        if isinstance(credit, str):
            parts.append(credit)
        else:
            parts.append(credit.get("name") or "")
    label = ""
    for info in release.get("label-info") or []:
        label = ((info.get("label") or {}).get("name") or "").strip()
        if label:
            break
    audio_format = ""
    tracks = []
    for medium in release.get("media") or []:
        if not audio_format and medium.get("format"):
            audio_format = medium["format"]
        for track in medium.get("tracks") or []:
            name = (track.get("title") or "").strip()
            if name:
                tracks.append(name)
    digits = re.sub(r"\D", "", release.get("barcode") or "")
    return {
        "source": "MusicBrainz",
        "url": f"https://musicbrainz.org/release/{mbid}",
        "artist": "".join(parts).strip(),
        "title": (release.get("title") or "").strip(),
        "label": label,
        "date": (release.get("date") or "").strip(),
        "format": audio_format,
        "upc": digits if len(digits) in (12, 13, 14) else "",
        "tracks": tracks,
    }


def lookup_release(artist: str, title: str) -> dict | None:
    key = norm_text(artist) + "\n" + norm_text(title)
    cached = CONN.execute(
        "SELECT payload FROM release_cache WHERE cache_key = ?", (key,)
    ).fetchone()
    if cached:
        payload = json.loads(cached["payload"])
        return None if payload.get("miss") else payload
    found = discogs_release(artist, title)
    if not found:
        found = musicbrainz_release(artist, title)
    with Tx() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO release_cache (cache_key, payload, looked_up_at)
            VALUES (?, ?, ?)
            """,
            (key, json.dumps({"miss": True} if not found else found), now_iso()),
        )
    return found


def suggestion_list(found: dict) -> list[dict]:
    items = []
    for key, label, source_key in SUGGESTION_FIELDS:
        value = (found.get(source_key) or "").strip()
        if value:
            items.append({"key": key, "label": label, "value": value, "status": "pending"})
    seen = set()
    for track in found.get("tracks") or []:
        name = str(track).strip()
        token = norm_text(name)
        if name and token not in seen:
            seen.add(token)
            items.append({"key": "track", "label": "Track", "value": name, "status": "pending"})
    return items


def carried_norms(row: sqlite3.Row) -> set[str]:
    names = []
    if (row["title"] or "").strip():
        names.append(row["title"])
    for recording in json.loads(row["recordings_json"] or "[]"):
        if recording.get("title"):
            names.append(recording["title"])
    return {norm_text(name) for name in names if norm_text(name)}


def refresh_release(asset_id: str) -> None:
    row = CONN.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if row is None:
        return
    artist = (row["artist"] or "").strip()
    title = (row["title"] or "").strip()
    if not artist or not title:
        with Tx() as conn:
            conn.execute(
                """
                UPDATE assets SET known_tracks_json = '[]', missing_titles_json = '[]',
                  suggestions_json = '[]', lookup_source = NULL, lookup_url = NULL
                WHERE id = ?
                """,
                (asset_id,),
            )
        link_matches(asset_id)
        return
    try:
        found = lookup_release(artist, title)
    except Exception:
        return
    if not found:
        with Tx() as conn:
            conn.execute(
                """
                UPDATE assets SET known_tracks_json = '[]', missing_titles_json = '[]',
                  suggestions_json = '[]', lookup_source = NULL, lookup_url = NULL
                WHERE id = ?
                """,
                (asset_id,),
            )
        link_matches(asset_id)
        return
    previous = {
        (item["key"], item["value"]): item["status"]
        for item in json.loads(row["suggestions_json"] or "[]")
    }
    suggestions = suggestion_list(found)
    for item in suggestions:
        item["status"] = previous.get((item["key"], item["value"]), "pending")
    present = set()
    for recording in json.loads(row["recordings_json"] or "[]"):
        token = norm_text(recording.get("title") or "")
        if token:
            present.add(token)
    if norm_text(title) in {norm_text(track) for track in found.get("tracks") or []}:
        present.add(norm_text(title))
    missing = []
    for track in found.get("tracks") or []:
        token = norm_text(track)
        if token and token not in present and token not in {norm_text(item) for item in missing}:
            missing.append(track)
    with Tx() as conn:
        conn.execute(
            """
            UPDATE assets SET known_tracks_json = ?, missing_titles_json = ?,
              suggestions_json = ?, lookup_source = ?, lookup_url = ?
            WHERE id = ?
            """,
            (
                json.dumps(found.get("tracks") or []),
                json.dumps(missing),
                json.dumps(suggestions),
                found.get("source") or "",
                found.get("url") or "",
                asset_id,
            ),
        )
    link_matches(asset_id)


def link_matches(asset_id: str) -> None:
    with Tx() as conn:
        me = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if me is None:
            return
        others = conn.execute("SELECT * FROM assets WHERE id != ?", (asset_id,)).fetchall()
        for other in others:
            earlier, later = (me, other) if saved_before(me, other) else (other, me)
            missing = json.loads(earlier["missing_titles_json"] or "[]")
            carried = carried_norms(later)
            overlap = []
            seen = set()
            for name in missing:
                token = norm_text(name)
                if token in carried and token not in seen:
                    seen.add(token)
                    overlap.append(name)
            existing = conn.execute(
                "SELECT * FROM asset_matches WHERE earlier_id = ? AND later_id = ?",
                (earlier["id"], later["id"]),
            ).fetchone()
            if not overlap:
                if existing and existing["status"] == "pending":
                    conn.execute("DELETE FROM asset_matches WHERE id = ?", (existing["id"],))
                continue
            if existing:
                if existing["status"] == "pending":
                    conn.execute(
                        "UPDATE asset_matches SET shared_titles_json = ? WHERE id = ?",
                        (json.dumps(overlap), existing["id"]),
                    )
                continue
            conn.execute(
                """
                INSERT INTO asset_matches (
                  earlier_id, later_id, shared_titles_json, status, created_at
                ) VALUES (?, ?, ?, 'pending', ?)
                """,
                (earlier["id"], later["id"], json.dumps(overlap), now_iso()),
            )


def matches_for(asset_id: str) -> list[dict]:
    rows = CONN.execute(
        """
        SELECT m.id, m.earlier_id, m.later_id, m.shared_titles_json, m.status,
               e.file_number AS earlier_file, e.title AS earlier_title, e.artist AS earlier_artist,
               l.file_number AS later_file, l.title AS later_title, l.artist AS later_artist
        FROM asset_matches m
        JOIN assets e ON e.id = m.earlier_id
        JOIN assets l ON l.id = m.later_id
        WHERE m.earlier_id = ? OR m.later_id = ?
        ORDER BY m.id
        """,
        (asset_id, asset_id),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "earlier_id": row["earlier_id"],
            "later_id": row["later_id"],
            "status": row["status"],
            "shared_titles": json.loads(row["shared_titles_json"]),
            "earlier_file": row["earlier_file"],
            "earlier_title": row["earlier_title"],
            "earlier_artist": row["earlier_artist"],
            "later_file": row["later_file"],
            "later_title": row["later_title"],
            "later_artist": row["later_artist"],
        }
        for row in rows
    ]


def decide_suggestion(asset_id: str, index: int, action: str) -> dict:
    if action not in ("accept", "dismiss"):
        raise ValueError("Choose accept or dismiss.")
    with Tx() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if row is None:
            raise KeyError(asset_id)
        items = json.loads(row["suggestions_json"] or "[]")
        try:
            item = items[int(index)]
        except (IndexError, TypeError, ValueError) as exc:
            raise ValueError("That suggestion is not on this asset.") from exc
        if item.get("status") != "pending":
            raise ValueError("That suggestion is already decided.")
        if action == "dismiss":
            item["status"] = "dismissed"
        elif item["key"] == "track":
            recordings = json.loads(row["recordings_json"] or "[]")
            if any(norm_text(recording.get("title") or "") == norm_text(item["value"]) for recording in recordings):
                raise ValueError("That title is already on the legend.")
            recordings.append({"title": item["value"], "isrc": "", "comments": ""})
            conn.execute(
                "UPDATE assets SET recordings_json = ? WHERE id = ?",
                (json.dumps(recordings), asset_id),
            )
            item["status"] = "accepted"
        else:
            statements = {
                "artist": "UPDATE assets SET artist = ? WHERE id = ?",
                "title": "UPDATE assets SET title = ? WHERE id = ?",
                "label": "UPDATE assets SET label = ? WHERE id = ?",
                "rel_rec_date": "UPDATE assets SET rel_rec_date = ? WHERE id = ?",
                "format": "UPDATE assets SET format = ? WHERE id = ?",
                "upc": "UPDATE assets SET upc = ? WHERE id = ?",
            }
            statement = statements.get(item["key"])
            if statement is None:
                raise ValueError("That suggestion does not map to a sheet column.")
            if (row[item["key"]] or "").strip():
                raise ValueError("The legend already has this. It was not overwritten.")
            conn.execute(statement, (item["value"], asset_id))
            item["status"] = "accepted"
        conn.execute(
            "UPDATE assets SET suggestions_json = ? WHERE id = ?",
            (json.dumps(items), asset_id),
        )
    refresh_release(asset_id)
    return get_asset(asset_id)


def decide_match(match_id: int, action: str) -> dict:
    if action not in ("confirm", "dismiss"):
        raise ValueError("Choose confirm or dismiss.")
    status = "confirmed" if action == "confirm" else "dismissed"
    with Tx() as conn:
        row = conn.execute("SELECT * FROM asset_matches WHERE id = ?", (int(match_id),)).fetchone()
        if row is None:
            raise KeyError(match_id)
        conn.execute("UPDATE asset_matches SET status = ? WHERE id = ?", (status, row["id"]))
    return {
        "id": row["id"],
        "earlier_id": row["earlier_id"],
        "later_id": row["later_id"],
        "status": status,
        "shared_titles": json.loads(row["shared_titles_json"]),
    }


def create_asset(payload: dict) -> dict:
    read = apply_legend_read(payload)
    photos = payload.get("photos") or []
    kind = (payload.get("asset_kind") or "unknown").strip() or "unknown"
    illegible = bool(payload.get("illegible"))
    disagreement = bool(payload.get("disagreement"))
    needs_recapture = bool(payload.get("needs_recapture"))
    in_question = True
    score = payload.get("machine_confidence")
    if score is not None and score != "":
        score = float(score)
    else:
        score = None
    recordings = payload.get("recordings") or []
    clean_recordings = []
    for item in recordings:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        clean_recordings.append(
            {
                "title": title,
                "isrc": str(item.get("isrc") or "").strip(),
                "comments": str(item.get("comments") or "").strip(),
            }
        )
    snapshot = field_snapshot(payload)
    asset_id = uuid.uuid4().hex
    file_number = given_file_number(payload)
    with Tx() as conn:
        barcode = issue_barcode(conn)
        conn.execute(
            """
            INSERT INTO assets (
              id, created_at, file_number, asset_barcode, legacy_file_numbers, legacy_barcodes,
              asset_kind, pallet_id, layer, position, review_state, in_question, illegible,
              disagreement, needs_recapture, machine_confidence, machine_cleared,
              title, artist, rel_rec_date, duration, speed, channel, format, label, studio,
              producer, engineer, content_type_code, upc, isrc, location, repertoire_id,
              comments, filename, box_barcode, recordings_json, original_json
            ) VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, 0,
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                asset_id,
                now_iso(),
                file_number,
                barcode,
                json.dumps(clean_list(payload.get("legacy_file_numbers"))),
                json.dumps(clean_list(payload.get("legacy_barcodes"))),
                kind,
                (payload.get("pallet_id") or "").strip(),
                (payload.get("layer") or "").strip(),
                (payload.get("position") or "").strip(),
                1 if in_question else 0,
                1 if illegible else 0,
                1 if disagreement else 0,
                1 if needs_recapture else 0,
                score,
                snapshot["title"],
                snapshot["artist"],
                snapshot["rel_rec_date"],
                snapshot["duration"],
                snapshot["speed"],
                snapshot["channel"],
                snapshot["format"],
                snapshot["label"],
                snapshot["studio"],
                snapshot["producer"],
                snapshot["engineer"],
                snapshot["content_type_code"],
                snapshot["upc"],
                snapshot["isrc"],
                snapshot["location"],
                snapshot["repertoire_id"],
                snapshot["comments"],
                snapshot["filename"],
                snapshot["box_barcode"],
                json.dumps(clean_recordings),
                json.dumps(snapshot),
            ),
        )
        save_photos(conn, asset_id, photos)
        conn.execute(
            "UPDATE assets SET legend_read_json = ? WHERE id = ?",
            (json.dumps(read), asset_id),
        )
        maybe_machine_clear(asset_id)
    refresh_release(asset_id)
    return get_asset(asset_id)


def get_asset(asset_id: str) -> dict:
    row = CONN.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if row is None:
        raise KeyError(asset_id)
    return asset_dict(row)


def list_assets() -> list[dict]:
    rows = CONN.execute("SELECT * FROM assets ORDER BY created_at, id").fetchall()
    return [asset_dict(row) for row in rows]


def add_photos(asset_id: str, photos: list[dict]) -> dict:
    with Tx() as conn:
        if conn.execute("SELECT id FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
            raise KeyError(asset_id)
        save_photos(conn, asset_id, photos)
    return get_asset(asset_id)


def review_asset(asset_id: str, payload: dict) -> dict:
    action = payload.get("action")
    if action not in ("accept", "correct", "recapture", "question"):
        raise ValueError("Choose accept, correct, recapture, or question.")
    with Tx() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if row is None:
            raise KeyError(asset_id)
        snapshot = field_snapshot(payload)
        if "recordings" in payload:
            recordings = []
            for item in payload.get("recordings") or []:
                title = str(item.get("title") or "").strip()
                if title:
                    recordings.append(
                        {
                            "title": title,
                            "isrc": str(item.get("isrc") or "").strip(),
                            "comments": str(item.get("comments") or "").strip(),
                        }
                    )
        else:
            recordings = json.loads(row["recordings_json"])
        kind = (payload.get("asset_kind") or row["asset_kind"]).strip() or "unknown"
        file_number = str(row["file_number"])
        if "file_number" in payload:
            file_number = given_file_number(payload)
        illegible = bool(payload.get("illegible"))
        disagreement = bool(payload.get("disagreement"))
        needs_recapture = action == "recapture" or bool(payload.get("needs_recapture"))
        original = json.loads(row["original_json"])
        changed = (
            snapshot != original
            or json.loads(row["recordings_json"]) != recordings
            or kind != row["asset_kind"]
            or file_number != str(row["file_number"])
        )
        if action == "recapture":
            state = "needs_recapture"
            in_question = 1
        elif action == "question" or illegible or disagreement or kind == "unknown" or needs_recapture:
            state = "pending"
            in_question = 1
        elif action in ("accept", "correct"):
            if illegible or disagreement or kind == "unknown" or needs_recapture:
                state = "pending"
                in_question = 1
            else:
                state = "corrected" if changed or action == "correct" else "accepted"
                in_question = 0
                needs_recapture = False
        else:
            state = "pending"
            in_question = 1
        conn.execute(
            """
            UPDATE assets SET
              file_number = ?, asset_kind = ?, review_state = ?, in_question = ?, illegible = ?, disagreement = ?,
              needs_recapture = ?, machine_cleared = 0, title = ?, artist = ?, rel_rec_date = ?,
              duration = ?, speed = ?, channel = ?, format = ?, label = ?, studio = ?, producer = ?,
              engineer = ?, content_type_code = ?, upc = ?, isrc = ?, location = ?, repertoire_id = ?,
              comments = ?, filename = ?, box_barcode = ?, recordings_json = ?,
              legacy_file_numbers = ?, legacy_barcodes = ?, reviewer = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (
                file_number,
                kind,
                state,
                in_question,
                1 if illegible else 0,
                1 if disagreement else 0,
                1 if needs_recapture else 0,
                snapshot["title"],
                snapshot["artist"],
                snapshot["rel_rec_date"],
                snapshot["duration"],
                snapshot["speed"],
                snapshot["channel"],
                snapshot["format"],
                snapshot["label"],
                snapshot["studio"],
                snapshot["producer"],
                snapshot["engineer"],
                snapshot["content_type_code"],
                snapshot["upc"],
                snapshot["isrc"],
                snapshot["location"],
                snapshot["repertoire_id"],
                snapshot["comments"],
                snapshot["filename"],
                snapshot["box_barcode"],
                json.dumps(recordings),
                json.dumps(clean_list(payload.get("legacy_file_numbers"))),
                json.dumps(clean_list(payload.get("legacy_barcodes"))),
                (payload.get("reviewer") or "").strip() or "reviewer",
                now_iso(),
                asset_id,
            ),
        )
        # The issued barcode is not changed during review.
        if state == "pending":
            maybe_machine_clear(asset_id)
    refresh_release(asset_id)
    return get_asset(asset_id)


def settings() -> dict:
    row = CONN.execute(
        """
        SELECT next_barcode, confidence_threshold, barcode_prefix, barcodes_issued
        FROM counter WHERE id = 1
        """
    ).fetchone()
    prefix = row["barcode_prefix"] or ""
    return {
        "next_barcode": row["next_barcode"],
        "barcode_prefix": prefix,
        "next_barcode_value": format_barcode(prefix, row["next_barcode"]),
        "barcodes_issued": bool(row["barcodes_issued"]),
        "confidence_threshold": row["confidence_threshold"],
    }


def positive_int(value, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a whole number.") from exc
    if number < 1:
        raise ValueError(f"{label} starts at 1 or higher.")
    return number


def set_sequence(barcode_prefix=None, barcode_start=None) -> dict:
    with Tx() as conn:
        row = conn.execute(
            "SELECT next_barcode, barcode_prefix, barcodes_issued FROM counter WHERE id = 1"
        ).fetchone()
        next_barcode = row["next_barcode"]
        prefix = row["barcode_prefix"] or ""
        if barcode_prefix is not None or (barcode_start is not None and barcode_start != ""):
            if row["barcodes_issued"]:
                raise ValueError("A barcode has already been issued. The prefix and start stay where they are.")
            if barcode_prefix is not None:
                prefix = str(barcode_prefix).strip().upper()
                if prefix and not prefix.isalpha():
                    raise ValueError("The barcode prefix is letters only.")
            if barcode_start is not None and barcode_start != "":
                next_barcode = positive_int(barcode_start, "The first barcode number")
        conn.execute(
            "UPDATE counter SET next_barcode = ?, barcode_prefix = ? WHERE id = 1",
            (next_barcode, prefix),
        )
    return settings()


def set_threshold(value) -> dict:
    with Tx() as conn:
        if value is None or value == "":
            conn.execute("UPDATE counter SET confidence_threshold = NULL WHERE id = 1")
        else:
            number = float(value)
            if not 0 <= number <= 1:
                raise ValueError("The confidence threshold is a number from 0 to 1.")
            conn.execute("UPDATE counter SET confidence_threshold = ? WHERE id = 1", (number,))
        pending = conn.execute("SELECT id FROM assets WHERE review_state = 'pending'").fetchall()
        for item in pending:
            maybe_machine_clear(item["id"])
    return settings()


def cleared_assets() -> list[dict]:
    return [asset for asset in list_assets() if asset["export_ready"]]


def blank_row() -> dict[str, str]:
    return {header: "" for header in HEADERS}


def t_row(asset: dict) -> dict[str, str]:
    row = blank_row()
    row["REPERTOIRE_ID"] = asset["repertoire_id"] or ""
    row["ISRC"] = asset["isrc"] or ""
    row["ARTIST"] = asset["artist"] or ""
    row["TITLE"] = asset["title"] or ""
    row["SPEED"] = asset["speed"] or ""
    row["CHANNEL"] = asset["channel"] or ""
    row["FORMAT"] = asset["format"] or ""
    row["DURATION"] = asset["duration"] or ""
    row["COMMENTS"] = t_row_comments(asset.get("comments") or "", asset["legacy_file_numbers"])
    row["FILE_NUMBER"] = str(asset["file_number"])
    row["ASSET_BARCODE"] = ", ".join(asset["legacy_barcodes"])
    row["BOX_BARCODE"] = asset["box_barcode"] or ""
    row["LOCATION"] = asset["location"] or ""
    row["REL_REC_DATE"] = asset["rel_rec_date"] or ""
    row["LABEL"] = asset["label"] or ""
    row["STUDIO"] = asset["studio"] or ""
    row["PRODUCER"] = asset["producer"] or ""
    row["ENGINEER"] = asset["engineer"] or ""
    row["CONTENT_TYPE_CODE"] = asset["content_type_code"] or ""
    row["FILENAME"] = asset["filename"] or ""
    row["TAPE_REC_FLAG"] = "T"
    row["UPC"] = asset["upc"] or ""
    return row


def r_row(asset: dict, recording: dict) -> dict[str, str]:
    row = blank_row()
    row["REPERTOIRE_ID"] = asset["repertoire_id"] or ""
    row["ISRC"] = recording.get("isrc") or ""
    row["ARTIST"] = asset["artist"] or ""
    row["TITLE"] = recording.get("title") or ""
    row["COMMENTS"] = recording.get("comments") or ""
    row["FILE_NUMBER"] = str(asset["file_number"])
    row["TAPE_REC_FLAG"] = "R"
    return row


def export_rows() -> list[dict[str, str]]:
    rows = []
    for asset in cleared_assets():
        rows.append(t_row(asset))
        for recording in asset["recordings"]:
            rows.append(r_row(asset, recording))
    return rows


def workbook_bytes(rows: list[dict[str, str]]) -> bytes:
    strings: list[str] = []
    index: dict[str, int] = {}

    def sid(value: str) -> int:
        if value not in index:
            index[value] = len(strings)
            strings.append(value)
        return index[value]

    for header in HEADERS:
        sid(header)
    for row in rows:
        for header in HEADERS:
            sid(row.get(header, "") or "")

    def colname(n: int) -> str:
        name = ""
        while n:
            n, rem = divmod(n - 1, 26)
            name = chr(65 + rem) + name
        return name

    sheet_rows = []
    all_rows = [dict(zip(HEADERS, HEADERS))] + rows
    for r_index, row in enumerate(all_rows, start=1):
        cells = []
        for c_index, header in enumerate(HEADERS, start=1):
            value = header if r_index == 1 else (row.get(header, "") or "")
            ref = f"{colname(c_index)}{r_index}"
            style = ' s="1"' if header == "UPC" else ""
            cells.append(f'<c r="{ref}"{style} t="s"><v>{sid(value)}</v></c>')
        sheet_rows.append(f'<row r="{r_index}">{"".join(cells)}</row>')
    last_ref = f"AK{len(all_rows)}"
    sheet = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<dimension ref="A1:{last_ref}"/>
<sheetFormatPr defaultRowHeight="15"/>
<cols><col min="36" max="36" style="1" width="16" customWidth="1"/></cols>
<sheetData>{"".join(sheet_rows)}</sheetData>
</worksheet>'''
    sst_items = "".join(f"<si><t>{escape(value)}</t></si>" for value in strings)
    shared = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(strings)}" uniqueCount="{len(strings)}">{sst_items}</sst>'''
    styles = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>
<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="2">
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
</cellXfs>
</styleSheet>'''
    workbook = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>
</workbook>'''
    wb_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>'''
    root_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>'''
    ctypes = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>'''
    import io

    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", ctypes)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/sharedStrings.xml", shared)
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        print("[tape-inventory]", self.address_string(), fmt % args)

    def send_json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode())

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                self.serve_file(STATIC / "index.html", "text/html; charset=utf-8")
            elif path.startswith("/static/"):
                name = path.removeprefix("/static/")
                target = (STATIC / name).resolve()
                if STATIC.resolve() not in target.parents and target != STATIC.resolve():
                    self.send_error(404)
                    return
                kind = "text/css" if target.suffix == ".css" else "text/javascript"
                self.serve_file(target, f"{kind}; charset=utf-8")
            elif path == "/api/assets":
                self.send_json({"assets": list_assets(), "settings": settings()})
            elif path.startswith("/api/assets/"):
                self.send_json(get_asset(path.rsplit("/", 1)[-1]))
            elif path.startswith("/api/photos/"):
                self.serve_photo(int(path.rsplit("/", 1)[-1]))
            elif path == "/api/settings":
                self.send_json(settings())
            elif path == "/api/export.xlsx":
                body = workbook_bytes(export_rows())
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                self.send_header("Content-Disposition", 'attachment; filename="mls-upload.xlsx"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)
        except KeyError:
            self.send_json({"error": "Not found."}, 404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            payload = self.read_json()
            if path == "/api/read":
                photos = payload.get("photos")
                if not photos:
                    photo = payload.get("photo")
                    photos = [photo] if photo else []
                self.send_json(read_legend_photos(photos))
            elif path == "/api/assets":
                self.send_json(create_asset(payload), 201)
            elif path.endswith("/photos") and path.startswith("/api/assets/"):
                asset_id = path.split("/")[3]
                self.send_json(add_photos(asset_id, payload.get("photos") or []))
            elif path.endswith("/review") and path.startswith("/api/assets/"):
                asset_id = path.split("/")[3]
                self.send_json(review_asset(asset_id, payload))
            elif path.endswith("/suggestions") and path.startswith("/api/assets/"):
                asset_id = path.split("/")[3]
                self.send_json(decide_suggestion(asset_id, payload.get("index"), payload.get("action")))
            elif path.startswith("/api/matches/"):
                self.send_json(decide_match(path.rsplit("/", 1)[-1], payload.get("action")))
            elif path == "/api/settings/threshold":
                self.send_json(set_threshold(payload.get("confidence_threshold")))
            elif path == "/api/settings/sequence":
                self.send_json(
                    set_sequence(
                        barcode_prefix=payload.get("barcode_prefix"),
                        barcode_start=payload.get("barcode_start"),
                    )
                )
            else:
                self.send_error(404)
        except KeyError:
            self.send_json({"error": "Not found."}, 404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)

    def serve_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_error(404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def serve_photo(self, photo_id: int) -> None:
        row = CONN.execute("SELECT asset_id, stored_name FROM photos WHERE id = ?", (photo_id,)).fetchone()
        if row is None:
            self.send_error(404)
            return
        path = PHOTO_DIR / row["asset_id"] / row["stored_name"]
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", photo_content_type(row["stored_name"]))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Tape inventory listening on http://127.0.0.1:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
