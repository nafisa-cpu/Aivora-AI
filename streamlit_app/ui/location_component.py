"""Browser geolocation component wrapper for 'near me' local place recommendations."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import streamlit.components.v1 as components

_GEO_DIR = Path(__file__).resolve().parent / "geo_widget"
_GEO_COMPONENT = components.declare_component("aivora_browser_geo", path=str(_GEO_DIR))


def render_browser_location_requester(
    *,
    request_id: str,
    auto_request: bool = True,
) -> Optional[dict[str, Any]]:
    """Render the browser geolocation permission prompt and return location state when decided."""
    try:
        res = _GEO_COMPONENT(
            request_id=request_id,
            auto_request=auto_request,
            key=f"aivora_geo_{request_id}",
            default=None,
        )
        return res if isinstance(res, dict) else None
    except Exception:
        return None
