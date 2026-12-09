"""Write the MLS export as markdown and JSON."""

from __future__ import annotations

import json
from pathlib import Path

from mls_pdf.fields import MISSING, mls_fields


def _page_sentence(source: dict) -> str:
    declared = int(source.get("pages") or 0)
    read = int(source.get("pages_read") or 0)
    declared_word = "page" if declared == 1 else "pages"
    read_word = "page" if read == 1 else "pages"
    return (
        f"The PDF declares {declared} {declared_word}. "
        f"{read} {read_word} were opened (only pages 1 and 2; later pages are not read)."
    )


def _packet_note(summary: dict) -> str:
    source = summary["source"]
    kind = source["kind"]
    title = source["title"] or "untitled"
    path = source.get("path") or summary.get("source_pdf") or ""
    lines = [
        f"Source PDF: `{path}`.",
        f"This packet is an {kind}, title `{title}`.",
        _page_sentence(source),
    ]
    counts = summary.get("counts") or {}
    if counts:
        lines.append(
            f"This packet has {counts['rows']} row(s): "
            f"{counts['cells_filled']} cells filled, {counts['cells_missing']} `{MISSING}`."
        )
    uncertain = summary.get("uncertain") or []
    if uncertain:
        lines.append("Uncertain mappings were not written into the coded column. The source text is in COMMENTS:")
        for item in uncertain:
            quoted = "; ".join(f"`{snippet}`" for snippet in item["snippets"])
            lines.append(f"- {item['mls_field']}: {item['reason']} Source: {quoted}")
    return "\n\n".join(lines)


def mapping_note(document: dict) -> str:
    packets = document.get("packets")
    if not packets:
        packets = [
            {
                "source": document["source"],
                "uncertain": document.get("uncertain") or [],
                "counts": document.get("counts") or {},
            }
        ]
    mls = document["mls"]
    counts = document["counts"]
    packet_word = "packet" if len(packets) == 1 else "packets"
    lines = [
        (
            f"This export has {len(packets)} PDF {packet_word} in one file. "
            "Each packet keeps its own T asset row and its own track R rows. "
            "A value from one PDF is not copied onto another PDF."
        ),
        "Only pages 1 and 2 of each PDF are opened. Later pages are not read and are not OCR'd.",
        (
            f"The MLS document is a {mls['name']} workbook: {mls['sheet']}, "
            f"columns {mls['column_span']} ({counts['columns']} fields). "
            "One T row is the archive asset. Each numbered track title is an R row."
        ),
        mls["provenance"],
        (
            "A cell is filled only when that PDF states that value. "
            f"Every other cell is `{MISSING}`. "
            "DIGITALLY_ARCHIVED is not inferred from a WAV count. "
            "FILE_NUMBER is left blank unless that PDF has that label; "
            "selection numbers and source-file numbers are not file numbers."
        ),
        (
            f"Across every packet, {counts['columns_filled']} of {counts['columns']} columns "
            f"have a value on at least one row. "
            f"{counts['columns_missing']} columns are `{MISSING}` on every row. "
            f"{counts['cells_filled']} cells are filled and {counts['cells_missing']} cells are `{MISSING}` "
            f"across {counts['rows']} row(s)."
        ),
    ]
    if counts.get("missing_columns"):
        lines.append("Columns with no value in this export: " + ", ".join(counts["missing_columns"]) + ".")
    for index, summary in enumerate(packets, start=1):
        lines.append(f"### Packet {index}\n\n{_packet_note(summary)}")
    return "\n\n".join(lines)


def _row_heading(index: int, row: dict) -> str:
    flag = row["tape_rec_flag"]
    if flag == "R":
        number = row["fields"]["TRACK_NUMBER"]["value"]
        role = f"R track {number}"
    elif flag == "T":
        role = "T asset"
    else:
        role = "row"
    return f"### Row {index} — {role}"


def to_markdown(document: dict) -> str:
    parts = ["# MLS application export", "", "## Mapping note", "", mapping_note(document), ""]
    packets = document.get("packets")
    if packets:
        cursor = 0
        for packet_index, summary in enumerate(packets, start=1):
            path = summary["source"].get("path") or ""
            parts.append(f"## Packet {packet_index}")
            parts.append("")
            parts.append(f"Source PDF: `{path}`")
            parts.append("")
            for _ in range(summary["row_count"]):
                cursor += 1
                row = document["rows"][cursor - 1]
                parts.append(_row_heading(cursor, row))
                parts.append("")
                parts.append(f"- **source PDF:** `{row.get('source_pdf') or path}`")
                for name in mls_fields():
                    cell = row["fields"][name]
                    parts.append(f"- **{name}:** {cell['value']}")
                    if cell["source"]:
                        parts.append(f"  - source: {cell['source']}")
                parts.append("")
        return "\n".join(parts).rstrip() + "\n"

    for index, row in enumerate(document["rows"], start=1):
        parts.append(_row_heading(index, row))
        parts.append("")
        if row.get("source_pdf"):
            parts.append(f"- **source PDF:** `{row['source_pdf']}`")
        for name in mls_fields():
            cell = row["fields"][name]
            parts.append(f"- **{name}:** {cell['value']}")
            if cell["source"]:
                parts.append(f"  - source: {cell['source']}")
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def to_json(document: dict) -> str:
    payload = dict(document)
    payload["mapping_note"] = mapping_note(document)
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def write_export(document: dict, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    markdown_path = output_dir / "mls-application-export.md"
    json_path = output_dir / "mls-application-export.json"
    markdown_path.write_text(to_markdown(document), encoding="utf-8")
    json_path.write_text(to_json(document), encoding="utf-8")
    return markdown_path, json_path
