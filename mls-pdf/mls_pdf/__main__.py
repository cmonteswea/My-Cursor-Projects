"""Command line entry. No network."""

from __future__ import annotations

import sys
from pathlib import Path

from mls_pdf.mapping import map_document
from mls_pdf.read import PdfLimitError, read_pdf
from mls_pdf.render import write_export


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] in {"-h", "--help"}:
        print(
            "usage: python3 mls-pdf/extract.py INPUT.pdf OUTPUT_DIR",
            file=sys.stderr,
        )
        return 2 if len(args) != 2 else 0
    source = Path(args[0])
    output_dir = Path(args[1])
    if not source.is_file():
        print(f"No PDF at {source}", file=sys.stderr)
        return 1
    try:
        extracted = read_pdf(source)
        document = map_document(extracted)
        markdown_path, json_path = write_export(document, output_dir)
    except PdfLimitError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    counts = document["counts"]
    print(
        f"Wrote {markdown_path} and {json_path}. "
        f"{counts['columns_filled']}/{counts['columns']} columns filled, "
        f"{counts['cells_filled']} cells filled, {counts['cells_missing']} not in source."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
