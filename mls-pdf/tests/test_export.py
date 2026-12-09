#!/usr/bin/env python3
"""Mapping and streaming tests. No network."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mls_pdf.fields import MISSING, mls_fields
from mls_pdf.mapping import combine_packets, map_document
from mls_pdf.read import MAX_OBJECT_READ, BoundedBinary, PdfLimitError, parse_tracks, read_stream
from mls_pdf.render import to_json, to_markdown

SAMPLE = Path("/cursor/stores/self/uploads/e5e1b070-73ab-451e-bb38-1716290101b9.pdf")


def classic_pdf(lines: list[str]) -> bytes:
    """One-page PDF with a real xref table, so the parser does not rebuild it."""
    return multipage_pdf([lines])


def multipage_pdf(page_lines: list[list[str]], extra_stream: bytes = b"") -> bytes:
    """Multi-page PDF. `extra_stream` is appended to the last page's content."""
    page_count = len(page_lines)
    # objects: 1 catalog, 2 pages, then each page, then each content stream, then font
    # Built after the streams are known so lengths are correct.
    streams = []
    for index, lines in enumerate(page_lines):
        commands = ["BT", "/F1 12 Tf", "72 700 Td"]
        for line_index, line in enumerate(lines):
            if line_index:
                commands.append("0 -16 Td")
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"({escaped}) Tj")
        commands.append("ET")
        stream = ("\n".join(commands) + "\n").encode("latin-1")
        if index == page_count - 1 and extra_stream:
            stream += extra_stream
        streams.append(stream)

    font_id = 3 + page_count * 2
    kids = " ".join(f"{3 + i} 0 R" for i in range(page_count))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode("ascii"),
    ]
    for index, _stream in enumerate(streams):
        contents_id = 3 + page_count + index
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Contents {contents_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"
            ).encode("ascii")
        )
    for stream in streams:
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(sum(len(chunk) for chunk in chunks))
        chunks.append(f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_at = sum(len(chunk) for chunk in chunks)
    xref = [f"xref\n0 {len(objects) + 1}\n".encode("ascii")]
    xref.append(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        xref.append(f"{offset:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode("ascii")
    return b"".join(chunks + xref + [trailer])


class Spy(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.sizes: list[int] = []
        self.payload = bytearray()
        self.ranges: list[tuple[int, int]] = []

    def read(self, size: int = -1) -> bytes:
        self.sizes.append(-1 if size is None or size < 0 else size)
        start = self.tell()
        chunk = super().read(size)
        self.ranges.append((start, len(chunk)))
        self.payload.extend(chunk)
        return chunk


class MappingTests(unittest.TestCase):
    def test_direct_fields_and_refusals(self) -> None:
        extracted = {
            "path": "sample.pdf",
            "pages": 1,
            "title": "archive",
            "fields": {
                "ARTIST": "Ada",
                "TITLE": "Demo",
                "LABEL": "Test Label",
                "ENGINEER": "Pat Lee",
                "TAPE SPEED": "15 ips",
                "SOURCE TYPE/FORMAT": 'analog 1/4"',
                "DATE": "02/20/15",
                "SELECTION #": "48439",
                "SOURCE FILE #": "P-14578-1",
                "ARC #": "ARCM-1",
                "TYPE": "Masters",
                "SOURCE TYPE": "Flat Master",
                "# OF TRACKS": "2",
                "TRACK TITLES 1": "1. First Song (2 mixes)\n2. Second Song",
                "TRACK TITLES 5": "-Split across two discs.",
            },
        }
        document = map_document(extracted)
        self.assertEqual(document["counts"]["columns"], 37)
        tape = document["rows"][0]["fields"]
        self.assertEqual(tape["ARTIST"]["value"], "Ada")
        self.assertEqual(tape["FORMAT"]["value"], 'analog 1/4"')
        self.assertEqual(tape["SPEED"]["value"], "15 ips")
        self.assertEqual(tape["TAPE_REC_FLAG"]["value"], "T")
        self.assertEqual(tape["FILE_NUMBER"]["value"], MISSING)
        self.assertEqual(tape["REL_REC_DATE"]["value"], MISSING)
        self.assertEqual(tape["ASSET_BARCODE"]["value"], MISSING)
        self.assertEqual(tape["CHANNEL"]["value"], MISSING)
        self.assertEqual(tape["MASTER_TYPE_CODE"]["value"], MISSING)
        self.assertEqual(tape["CONTENT_TYPE_CODE"]["value"], MISSING)
        self.assertEqual(tape["DIGITALLY_ARCHIVED"]["value"], MISSING)
        self.assertIn("SEL. #: 48439", tape["COMMENTS"]["value"])
        self.assertIn("P-14578-1", tape["COMMENTS"]["value"])
        self.assertIn("02/20/15", tape["COMMENTS"]["value"])
        self.assertEqual(len(document["rows"]), 3)
        self.assertEqual(document["rows"][1]["fields"]["TRACK_NUMBER"]["value"], "1")
        self.assertEqual(document["rows"][1]["fields"]["TITLE"]["value"], "First Song (2 mixes)")
        self.assertEqual(document["rows"][1]["fields"]["TAPE_REC_FLAG"]["value"], "R")
        self.assertEqual(document["rows"][1]["fields"]["LABEL"]["value"], MISSING)
        self.assertEqual(document["rows"][2]["fields"]["TITLE"]["value"], "Second Song")
        for row in document["rows"]:
            self.assertEqual(list(row["fields"]), mls_fields())
            for cell in row["fields"].values():
                self.assertTrue(cell["value"])
        names = {item["mls_field"] for item in document["uncertain"]}
        self.assertIn("FILE_NUMBER", names)
        self.assertIn("REL_REC_DATE", names)
        markdown = to_markdown(document)
        self.assertTrue(markdown.startswith("# MLS application export\n\n## Mapping note\n"))
        payload = json.loads(to_json(document))
        self.assertEqual(payload["mls"]["fields"], mls_fields())

    def test_parse_tracks_joins_wrapped_lines(self) -> None:
        tracks = parse_tracks("1. American Life (6 mixes & 3 Edit \n    Pieces)\n2. Hollywood (6 mixes)\n")
        self.assertEqual(tracks[0], ("1", "American Life (6 mixes & 3 Edit Pieces)"))
        self.assertEqual(tracks[1][0], "2")

    def test_empty_pdf_fields_stay_missing(self) -> None:
        document = map_document({"path": "x.pdf", "pages": 1, "title": "", "fields": {}})
        self.assertEqual(document["counts"]["cells_filled"], 0)
        self.assertEqual(document["rows"][0]["fields"]["TAPE_REC_FLAG"]["value"], MISSING)

    def test_bounded_read_rejects_the_rest_of_the_file(self) -> None:
        bounded = BoundedBinary(io.BytesIO(b"abcdef"))
        with self.assertRaises(PdfLimitError):
            bounded.read(-1)
        with self.assertRaises(PdfLimitError):
            bounded.read(33 * 1024 * 1024)

    def test_stream_reads_in_chunks(self) -> None:
        data = classic_pdf(["ARTIST: Ada", "TITLE: Demo", "LABEL: Test Label"])
        spy = Spy(data)
        found = read_stream(spy)
        self.assertEqual(found["fields"].get("ARTIST"), "Ada")
        self.assertEqual(found["pages"], 1)
        self.assertTrue(spy.sizes)
        self.assertNotIn(-1, spy.sizes)
        self.assertLessEqual(max(spy.sizes), MAX_OBJECT_READ)

    def test_cli_writes_both_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pdf_path = folder / "in.pdf"
            pdf_path.write_bytes(classic_pdf(["ARTIST: Ada", "TITLE: Demo"]))
            out = folder / "out"
            completed = subprocess.run(
                [sys.executable, str(ROOT / "extract.py"), str(out), str(pdf_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            markdown = (out / "mls-application-export.md").read_text(encoding="utf-8")
            payload = json.loads((out / "mls-application-export.json").read_text(encoding="utf-8"))
            self.assertIn("## Mapping note", markdown)
            self.assertEqual(payload["rows"][0]["fields"]["ARTIST"]["value"], "Ada")
            self.assertEqual(payload["rows"][0]["source_pdf"], str(pdf_path))
            self.assertEqual(len(payload["packets"]), 1)
            self.assertGreater((out / "mls-application-export.md").stat().st_size, 0)
            self.assertGreater((out / "mls-application-export.json").stat().st_size, 0)

    def test_two_pdfs_stay_separate_rows(self) -> None:
        first = map_document(
            {"path": "one.pdf", "pages": 1, "pages_read": 1, "title": "one", "fields": {"ARTIST": "Ada", "TITLE": "One"}}
        )
        second = map_document(
            {
                "path": "two.pdf",
                "pages": 4,
                "pages_read": 2,
                "title": "two",
                "fields": {"ARTIST": "Bea", "TITLE": "Two", "TRACK TITLES 1": "1. Only Bea"},
            }
        )
        document = combine_packets([first, second])
        self.assertEqual(len(document["packets"]), 2)
        self.assertEqual(document["rows"][0]["source_pdf"], "one.pdf")
        self.assertEqual(document["rows"][0]["fields"]["ARTIST"]["value"], "Ada")
        self.assertNotIn("Bea", document["rows"][0]["fields"]["COMMENTS"]["value"])
        self.assertNotIn("Bea", document["rows"][0]["fields"]["TITLE"]["value"])
        bea_rows = [row for row in document["rows"] if row["source_pdf"] == "two.pdf"]
        self.assertEqual(bea_rows[0]["fields"]["ARTIST"]["value"], "Bea")
        self.assertEqual(bea_rows[0]["tape_rec_flag"], "T")
        self.assertEqual(bea_rows[1]["fields"]["TITLE"]["value"], "Only Bea")
        self.assertEqual(bea_rows[1]["fields"]["ARTIST"]["value"], "Bea")
        self.assertNotEqual(bea_rows[0]["fields"]["TITLE"]["value"], "One")
        markdown = to_markdown(document)
        self.assertEqual(sum(1 for line in markdown.splitlines() if line.startswith("## Packet ")), 2)
        self.assertIn("one.pdf", markdown)
        self.assertIn("two.pdf", markdown)

    def test_directory_and_file_make_one_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            packet_dir = folder / "packets"
            packet_dir.mkdir()
            (packet_dir / "b.pdf").write_bytes(classic_pdf(["ARTIST: Bea", "TITLE: Second"]))
            (packet_dir / "a.pdf").write_bytes(classic_pdf(["ARTIST: Ada", "TITLE: First"]))
            extra = folder / "c.pdf"
            extra.write_bytes(classic_pdf(["ARTIST: Cy", "TITLE: Third"]))
            out = folder / "out"
            completed = subprocess.run(
                [sys.executable, str(ROOT / "extract.py"), str(out), str(packet_dir), str(extra)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads((out / "mls-application-export.json").read_text(encoding="utf-8"))
            names = [Path(packet["source"]["path"]).name for packet in payload["packets"]]
            self.assertEqual(names, ["a.pdf", "b.pdf", "c.pdf"])
            artists = [
                next(row["fields"]["ARTIST"]["value"] for row in payload["rows"] if row["source_pdf"].endswith(name) and row["tape_rec_flag"] == "T")
                for name in names
            ]
            self.assertEqual(artists, ["Ada", "Bea", "Cy"])
            self.assertEqual(len(list(out.glob("mls-application-export.*"))), 2)

    def test_later_pages_are_not_opened(self) -> None:
        secret = b"PAGE3SECRET"
        payload = b"\n% " + secret + (b"Z" * 80_000) + b"\n"
        data = multipage_pdf(
            [
                ["ARTIST: Ada", "TITLE: Kept"],
                ["LABEL: Page Two"],
                ["ARTIST: ShouldNotAppear", "TITLE: Page Three"],
            ],
            extra_stream=payload,
        )
        spy = Spy(data)
        found = read_stream(spy)
        self.assertEqual(found["pages"], 3)
        self.assertEqual(found["pages_read"], 2)
        self.assertEqual(found["fields"].get("ARTIST"), "Ada")
        self.assertEqual(found["fields"].get("LABEL"), "Page Two")
        self.assertNotIn("ShouldNotAppear", " ".join(found["fields"].values()))
        self.assertNotIn(secret, bytes(spy.payload))
        secret_at = data.find(secret)
        self.assertGreaterEqual(secret_at, 0)
        self.assertFalse(any(start <= secret_at < start + length for start, length in spy.ranges))
        covered = len({index for start, length in spy.ranges for index in range(start, start + length)})
        self.assertLess(covered, len(data) - 60_000)
        self.assertNotIn(-1, spy.sizes)

    def test_package_does_not_import_network_libraries(self) -> None:
        for path in (ROOT / "mls_pdf").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("urllib", text)
            self.assertNotIn("requests", text)
            self.assertNotIn("socket", text)

    @unittest.skipUnless(SAMPLE.is_file(), "sample PDF is not in this environment")
    def test_sample_archive_log(self) -> None:
        from mls_pdf.read import read_pdf

        document = map_document(read_pdf(SAMPLE))
        tape = document["rows"][0]["fields"]
        self.assertEqual(tape["ARTIST"]["value"], "Madonna")
        self.assertEqual(tape["TITLE"]["value"], "American Life")
        self.assertEqual(tape["LABEL"]["value"], "Maverick")
        self.assertEqual(tape["SPEED"]["value"], "30 ips")
        self.assertEqual(tape["FORMAT"]["value"], 'analog 1/2"')
        self.assertTrue(tape["ENGINEER"]["value"].startswith("Dan Johnson"))
        self.assertEqual(tape["FILE_NUMBER"]["value"], MISSING)
        self.assertEqual(tape["REL_REC_DATE"]["value"], MISSING)
        self.assertEqual(tape["DIGITALLY_ARCHIVED"]["value"], MISSING)
        recordings = [row for row in document["rows"] if row["tape_rec_flag"] == "R"]
        self.assertEqual(len(recordings), 11)
        self.assertTrue(recordings[0]["fields"]["TITLE"]["value"].startswith("American Life"))
        self.assertIn("Die Another Day", recordings[9]["fields"]["TITLE"]["value"])
        self.assertEqual(len(document["rows"][0]["fields"]), 37)
        with SAMPLE.open("rb") as handle:
            spy = Spy(handle.read())
        found = read_stream(spy)
        self.assertNotIn(-1, spy.sizes)
        self.assertLess(max(spy.sizes), SAMPLE.stat().st_size)
        self.assertEqual(found["fields"]["ARTIST"], "Madonna")


if __name__ == "__main__":
    unittest.main()
