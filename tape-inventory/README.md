# Tape inventory

Web app for photographing audio and video assets, recording the file number a person enters, and exporting a Master Library Search workbook.

Airtable is not used. Meet Alert is a separate project in this repository.

## Run

The legend read uses RapidOCR and Pillow. Barcodes on the photo are read with `zbarimg` when it is installed.

```bash
python3 -m pip install -r requirements.txt
python3 server.py
```

Open http://127.0.0.1:8765

`PORT` chooses the port. `TAPE_DATA` chooses where the database and photos are stored. The default is `tape-inventory/data`, which is not committed.

## What it does

- Accepts any number of photos per asset. Roles may repeat.
- Reads a legend when a photo is attached, before a file number is required. The read does not invent a file number.
- Takes the file number a person types for each asset. There is no file-number counter and the app does not fill in the next integer. Saving with the file number still blank is allowed.
- Puts a spine number such as P14578 in `COMMENTS`, not in `FILE_NUMBER`. Puts barcodes already on the asset in `ASSET_BARCODE`.
- Still issues a barcode from the letter prefix and first number on Settings. That issued barcode stays on the asset and is not written to the sheet.
- Holds a review queue. A machine score cannot clear a row until a confidence threshold is saved. A person can accept or correct a row. Export includes only cleared assets.
- Writes `Sheet1` with columns A–AK. One T row per cleared asset. An R row only when the legend lists a separate recording.
- When artist and title are present, looks up a public release. Discogs is used when `DISCOGS_TOKEN` is already set. Otherwise the public MusicBrainz catalog is used. Suggestions sit beside the legend and are written only when a person accepts each one. A later asset that carries a song the earlier release is missing is flagged as a possible match. Confirming a match does not merge the two assets.

## Check

```bash
python3 tests/test_flow.py
```
