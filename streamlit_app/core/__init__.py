"""Core infrastructure modules for AIVORA Streamlit."""

from __future__ import annotations

from pathlib import Path
import sys

_BACKEND_DIR = str(Path(__file__).resolve().parent.parent.parent / "backend")
if _BACKEND_DIR in sys.path:
    sys.path.remove(_BACKEND_DIR)
sys.path.insert(0, _BACKEND_DIR)
