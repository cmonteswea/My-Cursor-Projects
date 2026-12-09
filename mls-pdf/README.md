# MLS PDF export

Offline tool. It reads an archive-log PDF and writes a Master Library Search workbook as markdown and JSON. After the one-time install below, it does not use the network, an API key, or OCR.

## Run

From the repository root, once, while online:

```bash
python3 -m pip install -r mls-pdf/requirements.txt
```

Then, with no network:

```bash
python3 mls-pdf/extract.py path/to/source.pdf path/to/output-dir
```

That writes `mls-application-export.md` and `mls-application-export.json` in the output directory. Every Sheet1 column A–AK is present. A value is copied from the PDF when the form states it. Otherwise the cell is `not in source`.

## What it maps

The source it knows is the WEA-style archive log (AcroForm or the same labels as text): artist, title, label, engineer, tape speed, source format, and numbered track titles.

- One **T** row for the asset.
- One **R** row for each numbered track title.
- `SPEED` comes from `TAPE SPEED`. `FORMAT` comes from `SOURCE TYPE/FORMAT`.
- Selection numbers, source-file numbers, the archive number, and the log date are copied into `COMMENTS`. They are not written to `FILE_NUMBER`, `ASSET_BARCODE`, or `REL_REC_DATE`.
- `TAPE_REC_FLAG` is the row role (`T` or `R`). The PDF does not print those letters. The mapping note says so.

## Size limit

The tool opens the PDF as a binary file and passes that file object through. Giving pypdf a path would buffer the entire file; this tool never does that. The parser seeks to the cross-reference table and reads objects in chunks.

A single read larger than **32 MiB** is rejected. That is the practical limit: one PDF object (a page content stream, an object stream, or an embedded image) must be 32 MiB or smaller. Page count is not capped. A broken cross-reference table is rejected instead of repaired by scanning the whole file. Encrypted PDFs are rejected.

Pages that are only images have no text layer and are not OCR'd. AcroForm values are still read.

## Field list

`mls_fields.json` is the 37 Master Library Search columns A–AK. The Google Drive spec (`1Peg5-fl6fWwYNCttbMfemKGnmPuzWBen`) is not anonymously downloadable (sign-in redirect, HTTP 401 on export). The names are the Sheet1 header row of that MLS upload template.

## Tests

```bash
python3 mls-pdf/tests/test_export.py
```
