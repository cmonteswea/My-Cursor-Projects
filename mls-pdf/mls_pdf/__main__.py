"""Command line entry. No network."""

from __future__ import annotations

import sys
from pathlib import Path

from mls_pdf.mapping import combine_packets, map_document
from mls_pdf.read import PdfLimitError, read_pdf
from mls_pdf.render import write_export

USAGE = (
    "usage: python3 mls-pdf/extract.py OUTPUT_DIR PDF_OR_DIRECTORY [PDF_OR_DIRECTORY ...]\n"
    "Writes one mls-application-export.md and one mls-application-export.json.\n"
    "Each PDF keeps its own rows. A directory adds the PDF files in that directory."
)


def collect_pdfs(inputs: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            files = [item for item in path.iterdir() if item.is_file() and item.suffix.lower() == ".pdf"]
            found.extend(sorted(files, key=lambda item: item.name.lower()))
        elif path.is_file() and path.suffix.lower() == ".pdf":
            found.append(path)
        else:
            raise PdfLimitError(f"Not a PDF file or a directory of PDFs: {path}")
    return found


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print(USAGE, file=sys.stderr)
        return 0 if args and args[0] in {"-h", "--help"} else 2
    if len(args) < 2:
        print(USAGE, file=sys.stderr)
        return 2
    output_dir = Path(args[0])
    try:
        sources = collect_pdfs(args[1:])
        if not sources:
            print(f"No PDF files in {args[1:]}", file=sys.stderr)
            return 1
        packets = []
        for source in sources:
            extracted = read_pdf(source)
            packets.append(map_document(extracted))
        document = combine_packets(packets)
        markdown_path, json_path = write_export(document, output_dir)
    except PdfLimitError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    counts = document["counts"]
    print(
        f"Wrote {markdown_path} and {json_path}. "
        f"{len(document['packets'])} PDF packet(s), {counts['rows']} rows, "
        f"{counts['columns_filled']}/{counts['columns']} columns filled, "
        f"{counts['cells_filled']} cells filled, {counts['cells_missing']} not in source."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
