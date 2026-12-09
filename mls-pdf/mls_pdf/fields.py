"""Vendored Master Library Search columns."""

from __future__ import annotations

import json
from pathlib import Path

MISSING = "not in source"

_SPEC_PATH = Path(__file__).resolve().parent.parent / "mls_fields.json"


def load_spec() -> dict:
    return json.loads(_SPEC_PATH.read_text(encoding="utf-8"))


def mls_fields() -> list[str]:
    fields = load_spec()["fields"]
    if len(fields) != 37:
        raise RuntimeError(f"MLS field list has {len(fields)} names; Sheet1 A-AK is 37.")
    return list(fields)
