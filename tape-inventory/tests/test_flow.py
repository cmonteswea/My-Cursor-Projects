import base64
import json
import os
import sys
import tempfile
import threading
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server

JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wCEAAkGBxISEhUQEhIVFhUVFRUVFRUVFRUWFxUVFRUYHSggGBolGxUVITEhJSkrLi4uFx8zODMtNygtLisBCgoKDg0OGhAQGy0lHyUtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLf/AABEIAAEAAQMBIgACEQEDEQH/xAAbAAABBQEBAAAAAAAAAAAAAAADAAIEBQYBB//EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIQAxAAAAGf/9k="
)
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
TEMPLATE = Path("/cursor/stores/bc-8b6f9e21-f126-416d-b80f-5d07baff9e7f/docs/mls-upload-template.xlsx")


def use_temp_db():
    folder = Path(tempfile.mkdtemp())
    os.environ["TAPE_DATA"] = str(folder)
    server.DATA = folder
    server.DB_PATH = folder / "inventory.db"
    server.PHOTO_DIR = folder / "photos"
    if server.CONN is not None:
        server.CONN.close()
    server.CONN = server.connect()
    server.lookup_release = lambda artist, title: None
    server.read_legend_photos = lambda photos: {}
    return folder


def photo(role, name):
    return {"role": role, "name": name, "data": base64.b64encode(JPEG).decode()}


def payload(**extra):
    body = {
        "photos": [photo("overview", "a.jpg"), photo("legend", "b.jpg"), photo("legend", "c.jpg")],
        "asset_kind": "media_carrier",
        "title": "Night Take",
        "artist": "House Band",
        "file_number": "FN-1",
        "legacy_file_numbers": ["OLD-44"],
        "legacy_barcodes": ["LEG-100", "LEG-100"],
        "machine_confidence": 0.99,
    }
    body.update(extra)
    return body


def sheet_rows(blob: bytes):
    with zipfile.ZipFile(__import__("io").BytesIO(blob)) as archive:
        shared = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        strings = [
            "".join((node.text or "") for node in item.findall(".//m:t", NS))
            for item in shared.findall("m:si", NS)
        ]
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        name = ET.fromstring(archive.read("xl/workbook.xml")).find("m:sheets/m:sheet", NS).attrib["name"]
        rows = []
        for row in sheet.findall("m:sheetData/m:row", NS):
            values = []
            for cell in row.findall("m:c", NS):
                ref = cell.attrib["r"]
                column = "".join(ch for ch in ref if ch.isalpha())
                raw = cell.find("m:v", NS)
                text = "" if raw is None else strings[int(raw.text)]
                values.append((column, text))
            rows.append(values)
        return name, rows


def headers_of(rows):
    return [value for _, value in rows[0]]


def test_issue_keep_legacy_and_photos():
    use_temp_db()
    first = server.create_asset(payload(file_number="FN-1"))
    second = server.create_asset(payload(title="Second", file_number="FN-2", legacy_file_numbers=["OLD-45"], legacy_barcodes=[]))
    assert first["file_number"] == "FN-1"
    assert first["issued_barcode"] == "1"
    assert second["file_number"] == "FN-2"
    assert second["issued_barcode"] == "2"
    assert second["sheet_barcode"] == ""
    assert first["legacy_file_numbers"] == ["OLD-44"]
    assert first["legacy_barcodes"] == ["LEG-100"]
    assert len(first["photos"]) == 3
    assert [item["role"] for item in first["photos"]].count("legend") == 2
    again = server.add_photos(first["id"], [photo("barcode", "d.jpg"), photo("legend", "e.jpg")])
    assert again["file_number"] == "FN-1"
    assert again["issued_barcode"] == "1"
    assert len(again["photos"]) == 5
    assert not first["export_ready"]


def test_machine_score_cannot_clear_without_threshold():
    use_temp_db()
    asset = server.create_asset(payload())
    assert asset["review_state"] == "pending"
    assert asset["machine_cleared"] is False
    rows = server.export_rows()
    assert rows == []


def test_person_clears_one_t_row_with_issued_ids():
    use_temp_db()
    asset = server.create_asset(
        payload(comments="box note", recordings=[{"title": "Side B", "isrc": "", "comments": "live"}])
    )
    cleared = server.review_asset(asset["id"], {**payload(comments="box note"), "action": "accept", "reviewer": "Ada"})
    assert cleared["review_state"] == "accepted"
    assert cleared["export_ready"] is True
    rows = server.export_rows()
    assert [row["TAPE_REC_FLAG"] for row in rows] == ["T", "R"]
    assert rows[0]["FILE_NUMBER"] == "FN-1"
    assert rows[0]["ASSET_BARCODE"] == "LEG-100"
    assert rows[0]["COMMENTS"] == "box note; OLD-44"
    assert rows[0]["TITLE"] == "Night Take"
    assert rows[1]["TITLE"] == "Side B"
    assert rows[1]["FILE_NUMBER"] == "FN-1"
    assert rows[1]["ASSET_BARCODE"] == ""
    assert rows[1]["COMMENTS"] == "live"
    assert cleared["issued_barcode"] not in rows[0].values()
    assert cleared["issued_barcode"] not in rows[1].values()
    blob = server.workbook_bytes(rows)
    name, sheet = sheet_rows(blob)
    assert name == "Sheet1"
    assert headers_of(sheet) == server.HEADERS
    _, template = sheet_rows(TEMPLATE.read_bytes())
    assert headers_of(template) == headers_of(sheet)
    assert len(headers_of(sheet)) == 37


def test_correction_and_queue_hold():
    use_temp_db()
    asset = server.create_asset(payload(title="Typed", asset_kind="unknown"))
    held = server.review_asset(asset["id"], {**payload(), "action": "accept", "title": "Handwritten", "asset_kind": "unknown"})
    assert held["review_state"] == "pending"
    assert server.export_rows() == []
    fixed = server.review_asset(asset["id"], {**payload(), "action": "correct", "title": "Handwritten", "asset_kind": "media_carrier"})
    assert fixed["review_state"] == "corrected"
    assert fixed["title"] == "Handwritten"
    assert server.export_rows()[0]["TITLE"] == "Handwritten"


def test_threshold_can_clear_and_question_cannot():
    use_temp_db()
    server.set_threshold(0.8)
    high = server.create_asset(payload(machine_confidence=0.91, title="Clean"))
    low = server.create_asset(payload(machine_confidence=0.2, title="Dim"))
    flagged = server.create_asset(payload(machine_confidence=0.95, title="Messy", illegible=True))
    assert high["review_state"] == "accepted"
    assert high["machine_cleared"] is True
    assert low["review_state"] == "pending"
    assert flagged["review_state"] == "pending"
    flags = [row["TITLE"] for row in server.export_rows()]
    assert flags == ["Clean"]


def test_file_number_is_entered_not_issued():
    use_temp_db()
    blank = server.create_asset(payload(file_number="  ", title="Blank"))
    assert blank["file_number"] == ""
    assert blank["issued_barcode"] == "1"
    first = server.create_asset(payload(file_number="FN-9"))
    second = server.create_asset(payload(file_number="FN-9", title="Second"))
    assert first["file_number"] == "FN-9"
    assert second["file_number"] == "FN-9"
    assert first["issued_barcode"] == "2"
    assert second["issued_barcode"] == "3"


def test_legend_read_keeps_spine_out_of_file_number():
    use_temp_db()
    server.read_legend_photos = lambda photos: {
        "artist": "MADONNA",
        "title": "HolluHOOD",
        "studio": "Westlake Audio",
        "format": "GP9",
        "comments": "",
        "recordings": [{"title": "FINALMxReea", "isrc": "", "comments": ""}],
        "legacy_file_numbers": ["P14578"],
        "legacy_barcodes": ["012345678905"],
    }
    asset = server.create_asset(
        payload(
            file_number="",
            artist="",
            title="",
            comments="",
            legacy_file_numbers=[],
            legacy_barcodes=[],
            recordings=[],
        )
    )
    assert asset["file_number"] == ""
    assert asset["artist"] == "MADONNA"
    assert asset["title"] == "HolluHOOD"
    assert asset["sheet_comments"] == "P14578"
    assert asset["sheet_barcode"] == "012345678905"
    assert asset["issued_barcode"] not in asset["legacy_barcodes"]
    assert "P14578" not in asset["file_number"]


def test_ocr_fields_do_not_invent_a_file_number():
    from legend_read import fields_from_ocr

    items = [
        {"text": "Westlake Audio", "x": 80, "y": 40, "score": 0.9},
        {"text": "ArtieMADONNA", "x": 80, "y": 80, "score": 0.8},
        {"text": "0IPS", "x": 20, "y": 80, "score": 0.6},
        {"text": "15IPS", "x": 60, "y": 82, "score": 0.6},
        {"text": "ProducerNIRINAIS", "x": 80, "y": 110, "score": 0.8},
        {"text": "EngnMAeKSPkeStNf", "x": 80, "y": 140, "score": 0.7},
        {"text": "HolluHOOD", "x": 80, "y": 200, "score": 0.8},
        {"text": "FINALMxReea", "x": 80, "y": 230, "score": 0.7},
        {"text": "GP9", "x": 80, "y": 360, "score": 0.9},
        {"text": "P14S78", "x": 8, "y": 20, "score": 0.5},
    ]
    result = fields_from_ocr(items, ["P14578", "P14S78"], ["012345678905"], 600, 560)
    assert result["legacy_file_numbers"] == ["P14578"]
    assert result.get("file_number", "") == ""
    assert result["artist"] == "MADONNA"
    assert result["title"] == "HolluHOOD"
    assert result["producer"] == "NIRINAIS"
    assert result["engineer"] == "MAeKSPkeStNf"
    assert result["format"] == "GP9"
    assert result["speed"] == ""
    assert result["legacy_barcodes"] == ["012345678905"]
    assert [item["title"] for item in result["recordings"]] == ["FINALMxReea"]


def test_issued_barcodes_are_unique_under_threads():
    use_temp_db()
    found = []

    def work(number):
        asset = server.create_asset(payload(title="Race", file_number=f"T-{number}"))
        found.append((asset["file_number"], asset["issued_barcode"]))

    threads = [threading.Thread(target=work, args=(number,)) for number in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(item[0] for item in found) == [f"T-{number}" for number in range(8)]
    assert sorted(item[1] for item in found) == [str(number) for number in range(1, 9)]


def test_prefix_and_starts_before_first_issue():
    use_temp_db()
    saved = server.set_sequence(barcode_prefix="k", barcode_start=7)
    assert saved["barcode_prefix"] == "K"
    assert saved["next_barcode_value"] == "K7"
    assert "next_file" not in saved
    first = server.create_asset(payload(file_number="FN-40", legacy_barcodes=["LEG-100", "LEG-200"]))
    second = server.create_asset(payload(title="Second", file_number="FN-41", legacy_barcodes=[]))
    assert first["file_number"] == "FN-40"
    assert first["issued_barcode"] == "K7"
    assert first["sheet_barcode"] == "LEG-100, LEG-200"
    assert second["file_number"] == "FN-41"
    assert second["issued_barcode"] == "K8"
    rows = server.export_rows()
    assert rows == []
    cleared = server.review_asset(first["id"], {**payload(file_number="FN-40", legacy_barcodes=["LEG-100", "LEG-200"]), "action": "accept"})
    assert cleared["issued_barcode"] == "K7"
    exported = server.export_rows()[0]
    assert exported["FILE_NUMBER"] == "FN-40"
    assert exported["ASSET_BARCODE"] == "LEG-100, LEG-200"
    assert exported["COMMENTS"] == "OLD-44"
    assert "K7" not in exported.values()
    try:
        server.set_sequence(barcode_prefix="Q", barcode_start=1)
    except ValueError as exc:
        assert "already been issued" in str(exc)
    else:
        raise AssertionError("prefix change should be refused")
    use_temp_db()
    try:
        server.set_sequence(barcode_prefix="K1", barcode_start=9)
    except ValueError as exc:
        assert "letters" in str(exc)
    else:
        raise AssertionError("a prefix may only be letters")


def catalog_release(artist, title):
    return {
        "source": "Discogs",
        "url": "https://www.discogs.com/release/1",
        "artist": artist,
        "title": title,
        "label": "Warner Records",
        "date": "2016-06-03",
        "format": "CD",
        "upc": "093624919391",
        "tracks": ["Night Take", "Road Trippin", "From the Ground Up"],
    }


def test_suggestions_stay_beside_the_legend_until_accepted():
    use_temp_db()
    server.lookup_release = catalog_release
    first = server.create_asset(payload(recordings=[{"title": "Night Take"}]))
    assert first["lookup_source"] == "Discogs"
    assert first["missing_titles"] == ["Road Trippin", "From the Ground Up"]
    assert all(item["status"] == "pending" for item in first["suggestions"])
    title_index = next(index for index, item in enumerate(first["suggestions"]) if item["key"] == "title")
    try:
        server.decide_suggestion(first["id"], title_index, "accept")
    except ValueError as exc:
        assert "not overwritten" in str(exc)
    else:
        raise AssertionError("a legend value should stay")
    untouched = server.get_asset(first["id"])
    assert untouched["title"] == "Night Take"
    assert untouched["label"] == ""
    cleared = server.review_asset(first["id"], {**payload(recordings=[{"title": "Night Take"}]), "action": "accept"})
    assert cleared["review_state"] == "accepted"
    exported = server.export_rows()[0]
    assert exported["TITLE"] == "Night Take"
    assert exported["LABEL"] == ""
    assert "Warner Records" not in json.dumps(server.export_rows())
    label_index = next(index for index, item in enumerate(cleared["suggestions"]) if item["key"] == "label")
    with_label = server.decide_suggestion(first["id"], label_index, "accept")
    assert with_label["label"] == "Warner Records"
    assert with_label["title"] == "Night Take"
    assert server.export_rows()[0]["LABEL"] == "Warner Records"
    track_index = next(
        index for index, item in enumerate(with_label["suggestions"]) if item["key"] == "track" and item["value"] == "Road Trippin"
    )
    with_track = server.decide_suggestion(first["id"], track_index, "accept")
    assert [item["title"] for item in with_track["recordings"]] == ["Night Take", "Road Trippin"]
    assert with_track["missing_titles"] == ["From the Ground Up"]
    second = server.create_asset(payload(title="From the Ground Up", file_number="FN-2", recordings=[]))
    pending = [item for item in second["matches"] if item["status"] == "pending"]
    assert len(pending) == 1
    assert pending[0]["earlier_id"] == first["id"]
    assert pending[0]["shared_titles"] == ["From the Ground Up"]
    confirmed = server.decide_match(pending[0]["id"], "confirm")
    assert confirmed["status"] == "confirmed"
    left = server.get_asset(first["id"])
    right = server.get_asset(second["id"])
    assert left["file_number"] != right["file_number"]
    assert left["title"] == "Night Take"
    assert right["title"] == "From the Ground Up"
    assert left["file_number"] == first["file_number"]
    blank = server.create_asset(payload(artist="", title="Untitled shell"))
    assert blank["suggestions"] == []
    assert blank["missing_titles"] == []
    use_temp_db()
    server.lookup_release = catalog_release
    earlier = server.create_asset(payload(recordings=[]))
    later = server.create_asset(payload(title="Road Trippin", file_number="FN-2", recordings=[]))
    match = [item for item in later["matches"] if item["status"] == "pending"][0]
    server.decide_match(match["id"], "dismiss")
    saved = server.review_asset(
        later["id"],
        {**payload(title="Road Trippin", file_number="FN-2", recordings=[]), "action": "question"},
    )
    assert not [item for item in saved["matches"] if item["status"] == "pending"]
    assert any(item["status"] == "dismissed" for item in saved["matches"])
    assert earlier["file_number"] != later["file_number"]


if __name__ == "__main__":
    test_issue_keep_legacy_and_photos()
    test_machine_score_cannot_clear_without_threshold()
    test_person_clears_one_t_row_with_issued_ids()
    test_correction_and_queue_hold()
    test_threshold_can_clear_and_question_cannot()
    test_file_number_is_entered_not_issued()
    test_legend_read_keeps_spine_out_of_file_number()
    test_ocr_fields_do_not_invent_a_file_number()
    test_issued_barcodes_are_unique_under_threads()
    test_prefix_and_starts_before_first_issue()
    test_suggestions_stay_beside_the_legend_until_accepted()
    print("ok")
