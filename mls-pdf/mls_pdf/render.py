"""Write the MLS export as markdown and JSON."""

from __future__ import annotations

import json
from pathlib import Path

from mls_pdf.fields import MISSING, mls_fields


def mapping_note(document: dict) -> str:
    source = document["source"]
    mls = document["mls"]
    counts = document["counts"]
    kind = source["kind"]
    title = source["title"] or "untitled"
    pages = source["pages"]
    page_word = "page" if pages == 1 else "pages"
    lines = [
        f"The source PDF is an {kind} ({pages} {page_word}, title `{title}`).",
        (
            f"The MLS document is a {mls['name']} workbook: {mls['sheet']}, "
            f"columns {mls['column_span']} ({counts['columns']} fields). "
            "One T row is the archive asset. Each numbered track title is an R row."
        ),
        mls["provenance"],
        (
            "A cell is filled only when the PDF states that value. "
            f"Every other cell is `{MISSING}`. "
            "DIGITALLY_ARCHIVED is not inferred from a WAV count. "
            "FILE_NUMBER is left blank unless the PDF has that label; "
            "selection numbers and source-file numbers are not file numbers."
        ),
        (
            f"{counts['columns_filled']} of {counts['columns']} columns have a value on at least one row. "
            f"{counts['columns_missing']} columns are `{MISSING}` on every row. "
            f"{counts['cells_filled']} cells are filled and {counts['cells_missing']} cells are `{MISSING}` "
            f"across {counts['rows']} row(s)."
        ),
    ]
    if counts["missing_columns"]:
        lines.append("Columns with no value: " + ", ".join(counts["missing_columns"]) + ".")
    if document["uncertain"]:
        lines.append("Uncertain mappings were not written into the coded column. The source text is in COMMENTS:")
        for item in document["uncertain"]:
            quoted = "; ".join(f"`{snippet}`" for snippet in item["snippets"])
            lines.append(f"- {item['mls_field']}: {item['reason']} Source: {quoted}")
    else:
        lines.append("No extra source values were left unused beside a coded column.")
    return "\n\n".join(lines)


def to_markdown(document: dict) -> str:
    parts = ["# MLS application export", "", "## Mapping note", "", mapping_note(document), ""]
    for index, row in enumerate(document["rows"], start=1):
        flag = row["tape_rec_flag"]
        if flag == "R":
            number = row["fields"]["TRACK_NUMBER"]["value"]
            heading = f"### Row {index} — R track {number}"
        elif flag == "T":
            heading = f"### Row {index} — T asset"
        else:
            heading = f"### Row {index}"
        parts.append(heading)
        parts.append("")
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
