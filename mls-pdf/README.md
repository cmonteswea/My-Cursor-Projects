# MLS PDF export

Offline tool. It reads an archive-log PDF and writes a Master Library Search workbook as markdown and JSON. After the one-time install below, it does not use the network, an API key, or OCR.

## Run

From the repository root, once, while online:

```bash
python3 -m pip install -r mls-pdf/requirements.txt
```

Then, with no network:

```bash
python3 mls-pdf/extract.py path/to/output-dir path/to/one.pdf path/to/another.pdf
python3 mls-pdf/extract.py path/to/output-dir path/to/pdf-directory
```

The first argument is the output directory. Everything after it is a PDF or a directory of PDFs. A directory adds the `.pdf` files in that directory, sorted by name, not files in subdirectories.

One run writes one `mls-application-export.md` and one `mls-application-export.json`. Each PDF keeps its own T row and its own track R rows. Values are not merged across PDFs. Every row names the source PDF. Every Sheet1 column A–AK is present. A value is copied from that PDF when the form states it. Otherwise the cell is `not in source`.

## What it maps

The source it knows is the WEA-style archive log (AcroForm or the same labels as text): artist, title, label, engineer, tape speed, source format, and numbered track titles.

- One **T** row for the asset.
- One **R** row for each numbered track title.
- `SPEED` comes from `TAPE SPEED`. `FORMAT` comes from `SOURCE TYPE/FORMAT`.
- Selection numbers, source-file numbers, the archive number, and the log date are copied into `COMMENTS`. They are not written to `FILE_NUMBER`, `ASSET_BARCODE`, or `REL_REC_DATE`.
- `TAPE_REC_FLAG` is the row role (`T` or `R`). The PDF does not print those letters. The mapping note says so.

## Size limit

The tool opens each PDF as a binary file and passes that file object through. Giving pypdf a path would buffer the entire file; this tool never does that. The parser seeks to the cross-reference table and reads objects in chunks.

Only **pages 1 and 2** are opened. The page-tree walk stops after those two leaves, so later page dictionaries and their content streams are not resolved. That is cheaper on a large file when the unread pages hold big content streams (scans or images). A one-page or two-page file does not get cheaper. The cross-reference table is still read, because that is how any page is found. There is no OCR.

A single read larger than **32 MiB** is rejected. That is the practical limit: one PDF object that is actually opened (a page content stream on page 1 or 2, or an embedded image on those pages) must be 32 MiB or smaller. A broken cross-reference table is rejected instead of repaired by scanning the whole file. Encrypted PDFs are rejected.

Pages that are only images have no text layer and are not OCR'd. AcroForm values are read from the widgets on pages 1 and 2.

## Field list

`mls_fields.json` is the 37 Master Library Search columns A–AK. The Google Drive spec (`1Peg5-fl6fWwYNCttbMfemKGnmPuzWBen`) is not anonymously downloadable (sign-in redirect, HTTP 401 on export). The names are the Sheet1 header row of that MLS upload template.

## Tests

```bash
python3 mls-pdf/tests/test_export.py
```
