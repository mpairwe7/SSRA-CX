"""Starts `reader.pages` with `python -I`, which ignores the folder of the caller and its settings."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from reader.pages import main

main()
