# Tape inventory

Web app for photographing audio and video assets, issuing one primary file number and one primary barcode, reviewing the queue, and exporting a Master Library Search workbook.

Airtable is not used. Meet Alert is a separate project in this repository.

## Run

```bash
python3 server.py
```

Open http://127.0.0.1:8765

`PORT` chooses the port. `TAPE_DATA` chooses where the database and photos are stored. The default is `tape-inventory/data`, which is not committed.

## What it does

- Accepts any number of photos per asset. Roles may repeat.
- Issues `FILE_NUMBER` and a barcode in one database transaction. File numbers are plain integers. Before the first barcode, Settings takes a letter prefix and a first number. Issued barcodes are the letters plus that number, and a barcode is never reused.
- Keeps file numbers and barcodes already on the asset as legacy values. The MLS T row gets the issued values.
- Holds a review queue. A machine score cannot clear a row until a confidence threshold is saved. A person can accept or correct a row. Export includes only cleared assets.
- Writes `Sheet1` with columns A–AK. One T row per cleared asset. An R row only when the legend lists a separate recording.

## Check

```bash
python3 tests/test_flow.py
```
