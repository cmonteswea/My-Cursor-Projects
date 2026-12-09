"""Map archive-log fields onto Master Library Search columns.

A column is filled only when the PDF states that value under a matching
label. Numbers that merely look related (selection number, source-file
number, archive number, log date) stay out of the coded columns and are
quoted in the mapping note. Leftover source text is copied into COMMENTS.
"""

from __future__ import annotations

from mls_pdf.fields import MISSING, load_spec, mls_fields
from mls_pdf.read import parse_tracks

# Form field name -> MLS column. The source label is the same fact.
DIRECT = {
    "ARTIST": "ARTIST",
    "TITLE": "TITLE",
    "LABEL": "LABEL",
    "ENGINEER": "ENGINEER",
    "SOURCE TYPE/FORMAT": "FORMAT",
    "TAPE SPEED": "SPEED",
}

# Printed on the archive log, with no MLS column of the same meaning.
# Order is the order they are copied into COMMENTS.
COMMENT_FIELDS = (
    "DATE",
    "SELECTION #",
    "ARC #",
    "TYPE",
    "SOURCE FILE #",
    "TOTAL # SOURCES",
    "SOURCE TYPE",
    "# OF TRACKS",
    "SOURCE SAMPLING RATE",
    "SOURCE BIT DEPTH",
    "TAPE FORMULATION",
    "EQ",
    "NOISE REDUCTION",
    "BAKING REQUIRED",
    "BAKING DURATION",
    "BAKING TEMP",
    "PLAYBACK MACHINE",
    "NOISE REDUCTION UNIT",
    "A/D CONVERTER",
    "0 V.U",
    "DAW",
    "PLATFORM",
    "TRANSFER SAMPLING RATE",
    "TRANSFER BIT DEPTH",
    "NOTES",
    "FILE TYPES/NAMES",
    "TEXT TYPES/NAMES",
    "IMAGE TYPES/NAMES",
    "QC REPORT",
)

DISPLAY = {
    "SELECTION #": "SEL. #",
    "TOTAL # SOURCES": "TOTAL # OF SOURCE TAPES",
    "0 V.U": "0 V.U.",
    "FILE TYPES/NAMES": "AUDIO FILE TYPES/# OF FILES",
    "TEXT TYPES/NAMES": "TEXT FILE TYPES/# OF FILES",
    "IMAGE TYPES/NAMES": "IMAGE FILE TYPES/# OF FILES",
    "BAKING REQUIRED": "BAKING REQUIRED?",
}

# Candidates that were not written into the coded column.
UNCERTAIN = (
    {
        "mls_field": "REL_REC_DATE",
        "sources": ("DATE",),
        "reason": "DATE is the archive-log date beside the engineer, not a release or recording date.",
    },
    {
        "mls_field": "FILE_NUMBER",
        "sources": ("SELECTION #", "SOURCE FILE #"),
        "reason": "SEL. # and SOURCE FILE # are numbers already printed on the asset. They are not FILE_NUMBER.",
    },
    {
        "mls_field": "ASSET_BARCODE",
        "sources": ("ARC #",),
        "reason": "ARC # is an archive number, not a barcode.",
    },
    {
        "mls_field": "CHANNEL",
        "sources": ("# OF TRACKS",),
        "reason": "# OF TRACKS is the tape track count, not a channel code.",
    },
    {
        "mls_field": "MASTER_TYPE_CODE",
        "sources": ("SOURCE TYPE",),
        "reason": "SOURCE TYPE is a words value (for example Flat Master). MASTER_TYPE_CODE is a code, and the code is not on the form.",
    },
    {
        "mls_field": "CONTENT_TYPE_CODE",
        "sources": ("TYPE",),
        "reason": "TYPE is the archive category (Masters, Unreleased, Instrumentals, Multitracks). CONTENT_TYPE_CODE is a code, and the code is not on the form.",
    },
)


def _display(name: str) -> str:
    return DISPLAY.get(name, name)


def _snippet(name: str, value: str, limit: int = 160) -> str:
    flat = " ".join(value.split())
    if len(flat) > limit:
        flat = flat[: limit - 1].rstrip() + "…"
    return f"{_display(name)}: {flat}"


def _tracks_and_notes(fields: dict[str, str]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    tracks: list[tuple[str, str]] = []
    notes: list[tuple[str, str]] = []
    for name, value in fields.items():
        if not str(name).upper().startswith("TRACK TITLES"):
            continue
        parsed = parse_tracks(value)
        if parsed:
            tracks.extend(parsed)
        else:
            notes.append((name, value))
    tracks.sort(key=lambda item: int(item[0]))
    return tracks, notes


def _comment_lines(fields: dict[str, str], notes: list[tuple[str, str]]) -> list[str]:
    used = set(DIRECT) | set(COMMENT_FIELDS)
    lines: list[str] = []
    for name in COMMENT_FIELDS:
        value = fields.get(name)
        if value:
            lines.append(f"{_display(name)}: {value}")
    for name, value in notes:
        lines.append(f"{name}: {value}")
    for name in sorted(fields):
        if name in used or str(name).upper().startswith("TRACK TITLES"):
            continue
        if str(name).upper().startswith("TRACK LISTING OPTION"):
            value = fields[name]
            if value.strip().upper().startswith("UNRELEASED"):
                continue
            if value.strip():
                lines.append(f"{name}: {value}")
            continue
        if fields[name].strip():
            lines.append(f"{name}: {fields[name]}")
    return lines


def _unreleased_value(fields: dict[str, str]) -> str | None:
    for name, value in fields.items():
        if str(name).upper().startswith("TRACK LISTING OPTION") and value.strip().upper().startswith(
            "UNRELEASED"
        ):
            return value.strip()
    return None


def _cell(value: str, source: str | None) -> dict:
    if value == MISSING:
        return {"value": MISSING, "source": None}
    return {"value": value, "source": source}


def _blank_row() -> dict[str, dict]:
    return {name: _cell(MISSING, None) for name in mls_fields()}


def _uncertain(fields: dict[str, str]) -> list[dict]:
    found = []
    for rule in UNCERTAIN:
        snippets = [
            _snippet(name, fields[name])
            for name in rule["sources"]
            if fields.get(name)
        ]
        if not snippets:
            continue
        found.append(
            {
                "mls_field": rule["mls_field"],
                "reason": rule["reason"],
                "snippets": snippets,
                "placed_in": "COMMENTS",
            }
        )
    return found


def _is_archive(fields: dict[str, str], tracks: list) -> bool:
    if tracks:
        return True
    keys = set(DIRECT) | set(COMMENT_FIELDS)
    return any(name in fields for name in keys)


def map_document(extracted: dict) -> dict:
    fields: dict[str, str] = dict(extracted.get("fields") or {})
    tracks, notes = _tracks_and_notes(fields)
    comments = _comment_lines(fields, notes)
    comment_text = "\n".join(comments).strip()
    archive = _is_archive(fields, tracks)
    uncertain = _uncertain(fields) if archive else []
    unreleased = _unreleased_value(fields)

    rows = []
    tape = _blank_row()
    if archive:
        for source_name, mls_name in DIRECT.items():
            if fields.get(source_name):
                tape[mls_name] = _cell(fields[source_name], source_name)
        if comment_text:
            tape["COMMENTS"] = _cell(comment_text, "source fields with no MLS column, copied verbatim")
        if unreleased:
            tape["UNRELEASED"] = _cell(unreleased, "TRACK LISTING OPTION")
        tape["TAPE_REC_FLAG"] = _cell(
            "T",
            "row role for the archive asset; the PDF does not print the letter T",
        )
    source_pdf = str(extracted.get("path") or "")
    rows.append(
        {
            "source_pdf": source_pdf,
            "tape_rec_flag": tape["TAPE_REC_FLAG"]["value"],
            "fields": tape,
        }
    )

    for number, title in tracks:
        row = _blank_row()
        if fields.get("ARTIST"):
            row["ARTIST"] = _cell(fields["ARTIST"], "ARTIST (project-level on the archive log)")
        row["TITLE"] = _cell(title, "TRACK TITLES")
        row["TRACK_NUMBER"] = _cell(number, "TRACK TITLES")
        row["TAPE_REC_FLAG"] = _cell(
            "R",
            "row role for a numbered track title; the PDF does not print the letter R",
        )
        rows.append({"source_pdf": source_pdf, "tape_rec_flag": "R", "fields": row})

    spec = load_spec()
    filled_columns = []
    missing_columns = []
    cells_filled = 0
    cells_missing = 0
    for name in mls_fields():
        any_filled = False
        for row in rows:
            if row["fields"][name]["value"] == MISSING:
                cells_missing += 1
            else:
                cells_filled += 1
                any_filled = True
        (filled_columns if any_filled else missing_columns).append(name)

    return {
        "source": {
            "path": source_pdf,
            "pages": extracted.get("pages", 0),
            "pages_read": extracted.get("pages_read", extracted.get("pages", 0)),
            "title": extracted.get("title", ""),
            "kind": "archive log" if archive else "unrecognized PDF",
            "fields": fields,
        },
        "mls": {
            "name": spec["name"],
            "sheet": spec["sheet"],
            "column_span": spec["column_span"],
            "drive_file_id": spec["drive_file_id"],
            "provenance": spec["provenance"],
            "fields": mls_fields(),
        },
        "uncertain": uncertain,
        "rows": rows,
        "counts": {
            "columns": len(mls_fields()),
            "columns_filled": len(filled_columns),
            "columns_missing": len(missing_columns),
            "filled_columns": filled_columns,
            "missing_columns": missing_columns,
            "rows": len(rows),
            "cells_filled": cells_filled,
            "cells_missing": cells_missing,
        },
    }


def _counts_for(rows: list[dict]) -> dict:
    filled_columns = []
    missing_columns = []
    cells_filled = 0
    cells_missing = 0
    for name in mls_fields():
        any_filled = False
        for row in rows:
            if row["fields"][name]["value"] == MISSING:
                cells_missing += 1
            else:
                cells_filled += 1
                any_filled = True
        (filled_columns if any_filled else missing_columns).append(name)
    return {
        "columns": len(mls_fields()),
        "columns_filled": len(filled_columns),
        "columns_missing": len(missing_columns),
        "filled_columns": filled_columns,
        "missing_columns": missing_columns,
        "rows": len(rows),
        "cells_filled": cells_filled,
        "cells_missing": cells_missing,
    }


def combine_packets(packets: list[dict]) -> dict:
    """One export. Each packet keeps its own rows; fields are not merged."""
    if not packets:
        raise ValueError("No PDF packets to export.")
    rows: list[dict] = []
    summaries = []
    for packet in packets:
        start = len(rows) + 1
        packet_rows = packet["rows"]
        rows.extend(packet_rows)
        summaries.append(
            {
                "source": packet["source"],
                "uncertain": packet["uncertain"],
                "counts": packet["counts"],
                "first_row": start,
                "row_count": len(packet_rows),
            }
        )
    spec = packets[0]["mls"]
    return {
        "packets": summaries,
        "rows": rows,
        "mls": spec,
        "counts": _counts_for(rows),
    }
