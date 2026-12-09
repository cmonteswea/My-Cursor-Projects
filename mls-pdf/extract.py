#!/usr/bin/env python3
"""Offline MLS export. One command: python3 mls-pdf/extract.py INPUT.pdf OUTPUT_DIR"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mls_pdf.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
