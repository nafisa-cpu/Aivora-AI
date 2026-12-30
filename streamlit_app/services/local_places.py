"""Real-time local place & restaurant discovery powered by live web search, JSON-LD, and Nominatim."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from bs4 import BeautifulSoup
import httpx

from app.services.web_research import _is_safe_public_url, fetch_webpage_excerpt, run_web_research

logger = logging.getLogger("aivora.streamlit.local_places")

_USER_AGENT = "Mozilla/5.0 (compatible; AIVORA/1.0; +https://github.com/nafisa-cpu/Aivora-AI)"
_BROWSER_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "cafe",
        re.compile(
            r"\b(?:caf[eé]s?|coffee\s*shops?|coffee\s*houses?|baker(?:y|ies)|espresso|tea\s*houses?|study\s*caf[eé]s?|work\s*caf[eé]s?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "restaurant",
        re.compile(
            r"\b(?:restaurants?|dining|eater(?:y|ies)|food\s*(?:places?|spots?)|lunch|dinner|breakfast|brunch|bistro|pizzeria|biryani|ramen|sushi|diner|buffet|street\s*food)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tourist_attraction",
        re.compile(
            r"\b(?:tourist\s*(?:attractions?|places?|spots?)|attractions?|landmarks?|museums?|monuments?|sightseeing|things\s+to\s+do|places\s+to\s+visit|viewpoints?|temples?|palaces?|forts?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "shopping",
        re.compile(
            r"\b(?:shopping(?:\s*(?:malls?|places?|centers?|centres?|streets?|areas?))?|malls?|markets?|bazaars?|bookstores?|boutiques?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "park",
        re.compile(
            r"\b(?:parks?|botanical\s*gardens?|gardens?|nature\s*trails?|picnic\s*spots?|lakes?)\b",
            re.IGNORECASE,
        ),
    ),
)

_LOCAL_GENERAL_CUE_RE = re.compile(
    r"\b(?:places?\s+(?:to\s+(?:eat|visit|hang\s*out|go|shop|study|explore)|near\s+me|nearby|in\s+)|"
    r"spots?\s+(?:near\s+me|nearby|in\s+)|hangout\s+spots?|where\s+(?:can\s+i|to)\s+(?:eat|grab\s+coffee|visit|shop|hang\s*out|study))\b",
    re.IGNORECASE,
)

_NEAR_ME_RE = re.compile(
    r"\b(?:near\s+me|nearby|around\s+me|around\s+here|close\s+(?:by|to\s+me)|near\s+my\s+(?:location|current\s+location)|walking\s+distance)\b",
    re.IGNORECASE,
)

_FILTER_PATTERNS = {
    "vegetarian": re.compile(r"\b(?:vegetarian|pure\s*veg|veg(?:an)?|plant[-\s]+based|veg[-\s]+friendly)\b", re.IGNORECASE),
    "study_cafe": re.compile(r"\b(?:study(?:\s+caf[eé]s?)?|studying|work\s*caf[eé]s?|wifi|wi-fi|laptop|quiet\s+caf[eé]s?)\b", re.IGNORECASE),
    "family_friendly": re.compile(r"\b(?:family[-\s]*friendly|for\s+families|with\s+family|kid[-\s]*friendly|for\s+kids|children)\b", re.IGNORECASE),
    "high_rated": re.compile(r"\b(?:top[-\s]*rated|best|highest[-\s]*rated|highly\s*rated|4(?:\.\d)?\s*\+?\s*stars?|good\s*rating)\b", re.IGNORECASE),
    "budget_cheap": re.compile(r"\b(?:budget(?:[-\s]*friendly)?|cheap(?:est)?|affordable|inexpensive|low[-\s]*cost|under\s*[₹$€£]\s*\d+)\b", re.IGNORECASE),
    "budget_luxury": re.compile(r"\b(?:fine\s*dining|upscale|luxury|high[-\s]*end)\b", re.IGNORECASE),
    "budget_mid": re.compile(r"\b(?:mid[-\s]*range|moderate(?:\s+price)?)\b", re.IGNORECASE),
    "tourist_attraction": re.compile(r"\b(?:tourist|sightseeing|attraction|landmark|must[-\s]*visit)\b", re.IGNORECASE),
}

_FILTER_FOLLOWUP_CUE_RE = re.compile(
    r"\b(?:filter|narrow|only|instead|budget|cheap|affordable|vegetarian|veg|vegan|study|wifi|wi-fi|family|kids?|rating|rated|cheaper|closer|more\s+options?|show\s+more|another|open\s+now|opening\s+hours|which\s+(?:one|place|of\s+(?:those|them))|first\s+one|second\s+one|third\s+one|maps?\s+link|address\s+of|price\s+of|tell\s+me\s+more\s+about)\b",
    re.IGNORECASE,
)

_DETAIL_ONLY_FOLLOWUP_RE = re.compile(
    r"\b(?:which\s+(?:one|of\s+(?:those|them))|tell\s+me\s+more\s+about\s+(?:the\s+)?(?:first|second|third|\d+)|compare\s+(?:those|them|these)|address\s+of\s+(?:the\s+)?(?:first|second|third)|opening\s+hours\s+of|maps?\s+link\s+for)\b",
    re.IGNORECASE,
)

_NON_PLACE_GUARD_RE = re.compile(
    r"\b(?:python|javascript|sql|algorithm|flowchart|diagram|"
    r"(?:uploaded|attached|selected|this|the)\s+(?:pdf|doc|docx|pptx|ppt|presentation|slides?|file)|"
    r"from\s+(?:the|this|my)\s+(?:pdf|pptx|ppt|presentation|slides?|document|file)|"
    r"in\s+(?:the|this|my)\s+(?:pdf|pptx|ppt|presentation|slides?|document|file)|"
    r"on\s+page\s+\d+)\b",
    re.IGNORECASE,
)

_TRAILING_STOP_PHRASES_RE = re.compile(
    r"\b(?:with\s+(?:ratings?|reviews?|prices?|hours?|opening\s+hours|wifi|good\s+ratings?|links?)|"
    r"that\s+(?:are|have)\s+.*|for\s+(?:studying|families|kids|lunch|dinner|breakfast)|"
    r"open\s+now|please|in\s+chat(?:\s+only)?|do\s+not\s+generate\s+(?:a\s+)?(?:pdf|pptx))\b.*$",
    re.IGNORECASE,
)

_FILTER_WORDS = {
    "budget", "cheap", "affordable", "vegetarian", "vegan", "veg", "family", "kids",
    "detail", "details", "chat", "town", "the", "a", "an", "city", "area", "good",
    "great", "best", "top", "rated", "quiet", "wifi", "study", "morning", "evening",
}


def extract_place_filters(prompt: str, base_filters: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Parse structured discovery filters from prompt, merging onto prior filters if given."""
    filters: dict[str, Any] = dict(base_filters or {})
    text = (prompt or "").strip()
    if not text:
        return filters

    if _FILTER_PATTERNS["vegetarian"].search(text):
        filters["vegetarian"] = True
    if _FILTER_PATTERNS["study_cafe"].search(text):
        filters["study_cafe"] = True
    if _FILTER_PATTERNS["family_friendly"].search(text):
        filters["family_friendly"] = True
    if _FILTER_PATTERNS["high_rated"].search(text):
        filters["high_rated"] = True
    if _FILTER_PATTERNS["tourist_attraction"].search(text):
        filters["tourist_attraction"] = True
    if _NEAR_ME_RE.search(text):
        filters["nearby"] = True

    under_match = re.search(r"\bunder\s*([₹$€£]?\s*\d[\d,]*)\b", text, re.IGNORECASE)
    if under_match:
        filters["budget"] = f"under {under_match.group(1).strip()}"
    elif _FILTER_PATTERNS["budget_cheap"].search(text):
        filters["budget"] = "budget-friendly"
    elif _FILTER_PATTERNS["budget_luxury"].search(text):
        filters["budget"] = "upscale"
    elif _FILTER_PATTERNS["budget_mid"].search(text):
        filters["budget"] = "mid-range"

    return filters


def _extract_explicit_location(prompt: str) -> str:
    cleaned = re.sub(r"\s+", " ", (prompt or "").strip())
    if not cleaned:
        return ""

    # Preserve road/honorific periods temporarily so sentence splitting stops at real sentence boundaries
    sentinel = "\x00"
    protected = re.sub(r"\b(St|Mt|Dr|Mr|Mrs|Ms|Rd|Ave)\.\s+", rf"\1{sentinel} ", cleaned, flags=re.IGNORECASE)

    # Stop matches cleanly at sentence boundaries (. ; ? ! \n —) or trailing instructions
    clauses = re.split(r"(?:\.(?:\s+|$)|[;?!\n—]+)", protected)
    directive_tail_re = re.compile(
        r"\s+\b(?:show|list|include|display|give|provide|tell|return|find|with|and\s+show|and\s+include|available\s+ratings?|source\s+links?|google\s+maps)\b.*$",
        re.IGNORECASE,
    )

    for clause in reversed(clauses):
        loc_matches = re.findall(
            r"\b(?:in|around|at|near)\s+([A-Za-z][A-Za-z0-9\s,'" + sentinel + r"-]{1,60})",
            clause,
            re.IGNORECASE,
        )
        for raw_loc in reversed(loc_matches):
            restored = raw_loc.replace(sentinel, ".")
            cand = _TRAILING_STOP_PHRASES_RE.sub("", restored)
            cand = directive_tail_re.sub("", cand).strip(" ,.?!;:")
            low = cand.lower()
            if not cand or low in ("me", "here", "my location", "current location"):
                continue
            first_word = low.split()[0]
            if first_word in _FILTER_WORDS:
                continue
            cand = re.sub(r"^(?:the)\s+", "", cand, flags=re.IGNORECASE).strip()
            if cand and len(cand) >= 2:
                return cand[:80]
    return ""


def _detect_category(prompt: str) -> Optional[str]:
    for cat, pat in _CATEGORY_PATTERNS:
        if pat.search(prompt):
            return cat
    if _LOCAL_GENERAL_CUE_RE.search(prompt):
        return "general_place"
    return None


def parse_local_place_intent(
    prompt: str,
    previous_context: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """
    Detect restaurant, cafe, attraction, shopping, park, or nearby local recommendation requests
    plus multi-turn follow-up refinements without breaking normal Q&A or coding chats.
    """
    cleaned = (prompt or "").strip()
    if not cleaned:
        return None
    if _NON_PLACE_GUARD_RE.search(cleaned):
        return None

    direct_category = _detect_category(cleaned)
    near_me = bool(_NEAR_ME_RE.search(cleaned))
    explicit_location = _extract_explicit_location(cleaned)

    has_prev = isinstance(previous_context, dict) and bool(previous_context.get("category") or previous_context.get("places") or previous_context.get("awaiting_location"))

    # Case 1: Previous turn explicitly asked for city/area because geolocation was unavailable/denied
    if has_prev and previous_context.get("awaiting_location") and direct_category is None and not near_me:
        # Treat concise city/area reply (1-6 words, not a totally unrelated technical prompt) as location answer
        words = cleaned.split()
        if 1 <= len(words) <= 8 and not cleaned.endswith("?"):
            loc_ans = explicit_location or cleaned.strip(" .,!?")
            merged_filters = extract_place_filters(cleaned, previous_context.get("filters"))
            merged_filters["nearby"] = False
            return {
                "is_local_request": True,
                "is_followup": True,
                "detail_only_followup": False,
                "category": previous_context.get("category") or "general_place",
                "location": loc_ans[:80],
                "near_me": False,
                "filters": merged_filters,
                "previous_places": previous_context.get("places") or [],
                "previous_web_sources": previous_context.get("web_sources") or [],
                "query_text": cleaned,
            }

    if direct_category is not None:
        is_followup = bool(has_prev and not explicit_location and not near_me and _FILTER_FOLLOWUP_CUE_RE.search(cleaned))
        prior_filters = previous_context.get("filters") if is_followup and previous_context else None
        filters = extract_place_filters(cleaned, prior_filters)
        if direct_category == "tourist_attraction":
            filters["tourist_attraction"] = True
        location = explicit_location or (
            previous_context.get("location", "") if (has_prev and not near_me and previous_context) else ""
        )
        return {
            "is_local_request": True,
            "is_followup": is_followup,
            "detail_only_followup": False,
            "category": direct_category,
            "location": location,
            "near_me": near_me,
            "filters": filters,
            "previous_places": (previous_context.get("places") or []) if has_prev and previous_context else [],
            "previous_web_sources": (previous_context.get("web_sources") or []) if has_prev and previous_context else [],
            "query_text": cleaned,
        }

    # Case 2: Multi-turn follow-up on preserved search context
    if has_prev and previous_context is not None and _FILTER_FOLLOWUP_CUE_RE.search(cleaned):
        detail_only = bool(_DETAIL_ONLY_FOLLOWUP_RE.search(cleaned)) and not any(
            pat.search(cleaned) for pat in _FILTER_PATTERNS.values()
        ) and not near_me and not explicit_location
        merged_filters = extract_place_filters(cleaned, previous_context.get("filters"))
        location = explicit_location or ("" if near_me else str(previous_context.get("location") or ""))
        return {
            "is_local_request": True,
            "is_followup": True,
            "detail_only_followup": detail_only,
            "category": previous_context.get("category") or "general_place",
            "location": location,
            "near_me": near_me or bool(merged_filters.get("nearby") and not location),
            "filters": merged_filters,
            "previous_places": previous_context.get("places") or [],
            "previous_web_sources": previous_context.get("web_sources") or [],
            "query_text": cleaned,
        }

    return None


def _sanitize_http_url(raw_url: str) -> str:
    cleaned = (raw_url or "").strip().replace(" ", "%20").replace("\n", "").replace("\r", "")
    if not cleaned.startswith(("http://", "https://")):
        return ""
    return cleaned.replace("(", "%28").replace(")", "%29")


def _build_google_maps_link(
    name: str,
    location_or_address: str = "",
    lat: Optional[float] = None,
    lon: Optional[float] = None,
) -> str:
    clean_name = (name or "").strip()
    clean_loc = (location_or_address or "").strip()
    if clean_name:
        query = (
            clean_name
            if (not clean_loc or clean_loc.lower() in clean_name.lower())
            else f"{clean_name} {clean_loc}"
        )
        return f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"
    if lat is not None and lon is not None:
        return f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lon:.6f}"
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(clean_loc)}" if clean_loc else ""


async def reverse_geocode_coordinates(lat: float, lon: float) -> str:
    """Resolve approximate city/area label from browser coordinates using free Nominatim."""
    url = "https://nominatim.openstreetmap.org/reverse"
    params = {"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": 14}
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": _USER_AGENT}) as client:
            resp = await client.get(url, params=params)
            if resp.status_code != 200:
                return ""
            data = resp.json()
        addr = data.get("address") if isinstance(data.get("address"), dict) else {}
        parts = [
            addr.get("suburb") or addr.get("neighbourhood") or addr.get("quarter") or addr.get("road"),
            addr.get("city") or addr.get("town") or addr.get("village") or addr.get("state_district"),
            addr.get("country"),
        ]
        label = ", ".join(str(p).strip() for p in parts if p)
        return label[:100]
    except Exception as exc:
        logger.debug("Reverse geocode fallback triggered: %s", type(exc).__name__)
        return ""


def _unwrap_ddg_href(href: str) -> str:
    if "duckduckgo.com/l/?" in href or href.startswith("//duckduckgo.com/l/?"):
        parsed = urlparse("https:" + href if href.startswith("//") else href)
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return href


async def _search_duckduckgo_lite(query: str, max_results: int = 5) -> dict[str, Any]:
    """Secondary free DuckDuckGo Lite HTML parser when primary DuckDuckGo HTML endpoint fails or returns empty."""
    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": _BROWSER_USER_AGENT},
        ) as client:
            resp = await client.get("https://lite.duckduckgo.com/lite/", params={"q": query})
            if resp.status_code in (202, 403, 429):
                return {"available": False, "provider": "duckduckgo_lite", "reason": f"DuckDuckGo rate-limited ({resp.status_code}).", "results": []}
            resp.raise_for_status()
            html = resp.text
    except Exception as exc:
        return {
            "available": False,
            "provider": "duckduckgo_lite",
            "reason": f"DuckDuckGo Lite unreachable ({type(exc).__name__}).",
            "results": [],
        }

    soup = BeautifulSoup(html, "html.parser")
    raw_items: list[tuple[str, str, str]] = []
    seen_urls: set[str] = set()
    for link in soup.select("a.result-link"):
        raw_href = str(link.get("href") or "")
        url = _sanitize_http_url(_unwrap_ddg_href(raw_href))
        if not url or "duckduckgo.com/y.js" in url or url in seen_urls:
            continue
        seen_urls.add(url)
        title = link.get_text(" ", strip=True) or url
        snippet = ""
        tr = link.find_parent("tr")
        if tr is not None:
            next_tr = tr.find_next_sibling("tr")
            if next_tr is not None:
                snip_el = next_tr.select_one(".result-snippet")
                if snip_el is not None:
                    snippet = snip_el.get_text(" ", strip=True)
        raw_items.append((title, url, snippet))
        if len(raw_items) >= max_results:
            break

    async def _get_exc(u: str) -> str:
        try:
            return await asyncio.wait_for(fetch_webpage_excerpt(u), timeout=4.5)
        except Exception:
            return ""

    excerpts = await asyncio.gather(*[_get_exc(u) for _, u, _ in raw_items[:3]], return_exceptions=True)
    results: list[dict[str, Any]] = []
    for idx, (title, url, snippet) in enumerate(raw_items):
        exc = excerpts[idx] if idx < len(excerpts) and isinstance(excerpts[idx], str) else ""
        results.append(
            {
                "title": title,
                "url": url,
                "snippet": snippet,
                "excerpt": exc or snippet,
            }
        )
    return {
        "available": True,
        "provider": "duckduckgo_lite",
        "reason": "",
        "results": results,
    }


def _overpass_tag_filters(category: str, filters: dict[str, Any]) -> tuple[str, str]:
    cat_map = {
        "restaurant": ('"amenity"="restaurant"', '"amenity"="fast_food"'),
        "cafe": ('"amenity"="cafe"', '"shop"="bakery"'),
        "tourist_attraction": ('"tourism"="attraction"', '"tourism"="museum"'),
        "shopping": ('"shop"="mall"', '"amenity"="marketplace"'),
        "park": ('"leisure"="park"', '"leisure"="garden"'),
        "general_place": ('"amenity"="cafe"', '"amenity"="restaurant"'),
    }
    primary_tag, secondary_tag = cat_map.get(category, ('"amenity"="cafe"', '"amenity"="restaurant"'))
    if filters.get("vegetarian") and category == "cafe":
        return f"[{primary_tag}]", '["amenity"="restaurant"]["diet:vegetarian"="yes"]'
    return f"[{primary_tag}]", f"[{secondary_tag}]"


async def _resolve_city_center(
    client: httpx.AsyncClient,
    location: str,
) -> tuple[Optional[float], Optional[float], Optional[tuple[float, float, float, float]]]:
    if not location:
        return None, None, None
    try:
        resp = await client.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": location, "format": "jsonv2", "limit": 1},
        )
        if resp.status_code != 200:
            return None, None, None
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            return None, None, None
        first = rows[0]
        c_lat = float(first["lat"])
        c_lon = float(first["lon"])
        bb_raw = first.get("boundingbox")
        bbox = None
        if isinstance(bb_raw, list) and len(bb_raw) == 4:
            # Focused ~3.5 km center box so Overpass returns POIs cleanly under 3 seconds
            s, n, w, e = float(bb_raw[0]), float(bb_raw[1]), float(bb_raw[2]), float(bb_raw[3])
            bbox = (max(s, c_lat - 0.032), min(n, c_lat + 0.032), max(w, c_lon - 0.032), min(e, c_lon + 0.032))
        return c_lat, c_lon, bbox
    except Exception:
        return None, None, None


async def _search_overpass_pois(
    client: httpx.AsyncClient,
    category: str,
    location: str,
    filters: dict[str, Any],
    bbox: tuple[float, float, float, float],
    limit: int = 8,
) -> list[dict[str, Any]]:
    s, n, w, e = bbox
    clause1, clause2 = _overpass_tag_filters(category, filters)
    bbox_str = f"({s:.5f},{w:.5f},{n:.5f},{e:.5f})"
    ql = (
        f"[out:json][timeout:6];"
        f"(node{clause1}{bbox_str};way{clause1}{bbox_str};node{clause2}{bbox_str};);"
        f"out center tags {max(limit * 3, 20)};"
    )
    try:
        resp = await client.post("https://overpass-api.de/api/interpreter", data={"data": ql}, timeout=8.0)
        if resp.status_code != 200:
            return []
        elements = resp.json().get("elements") or []
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    want_veg = bool(filters.get("vegetarian"))

    # Prioritize explicit diet:vegetarian / study-wifi / address completeness first
    def _rank_elem(el: dict[str, Any]) -> tuple[int, int]:
        tags = el.get("tags") or {}
        veg_score = 1 if (want_veg and str(tags.get("diet:vegetarian") or "").lower() in ("yes", "only")) else 0
        richness = sum(
            1
            for k in ("addr:street", "addr:full", "opening_hours", "website", "contact:website", "cuisine")
            if tags.get(k)
        )
        return (veg_score, richness)

    sorted_elems = sorted(
        [e for e in elements if isinstance(e, dict) and (e.get("tags") or {}).get("name")],
        key=_rank_elem,
        reverse=True,
    )

    for el in sorted_elems:
        tags = el.get("tags") or {}
        name = str(tags.get("name") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())

        center = el.get("center") if isinstance(el.get("center"), dict) else {}
        p_lat = el.get("lat") if el.get("lat") is not None else center.get("lat")
        p_lon = el.get("lon") if el.get("lon") is not None else center.get("lon")
        try:
            f_lat = float(p_lat) if p_lat is not None else None
            f_lon = float(p_lon) if p_lon is not None else None
        except Exception:
            f_lat, f_lon = None, None

        addr_parts = [
            tags.get("addr:full"),
            tags.get("addr:housenumber"),
            tags.get("addr:street"),
            tags.get("addr:suburb") or tags.get("addr:neighbourhood"),
            tags.get("addr:city") or location,
        ]
        if tags.get("addr:full"):
            address = str(tags["addr:full"]).strip()
        else:
            address = ", ".join(str(x).strip() for x in addr_parts[1:] if x)

        website = _sanitize_http_url(str(tags.get("website") or tags.get("contact:website") or ""))
        opening_hours = str(tags.get("opening_hours") or "").strip()
        maps_url = _build_google_maps_link(name, address or location, f_lat, f_lon)
        osm_type = el.get("type") if el.get("type") in ("node", "way", "relation") else "node"
        osm_url = f"https://www.openstreetmap.org/{osm_type}/{el['id']}" if el.get("id") else maps_url

        out.append(
            {
                "name": name,
                "address": address or "Unavailable",
                "rating": "Not verified",
                "review_count": "Not verified",
                "price": "Unavailable",
                "opening_hours": opening_hours or "Not verified",
                "maps_url": maps_url,
                "website_url": website,
                "source_url": website or osm_url,
                "source_type": "OpenStreetMap Overpass",
                "extra_tags": {
                    k: v
                    for k, v in tags.items()
                    if k in ("cuisine", "diet:vegetarian", "internet_access", "outdoor_seating") and v
                },
            }
        )
        if len(out) >= limit:
            break
    return out


async def search_nominatim_places(
    category: str,
    location: str,
    *,
    filters: Optional[dict[str, Any]] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Fetch verified real geographic POIs from OpenStreetMap Nominatim + Overpass (never fabricates fields)."""
    cat_word = {
        "restaurant": "restaurant",
        "cafe": "cafe",
        "tourist_attraction": "attraction",
        "shopping": "shopping",
        "park": "park",
        "general_place": "restaurant",
    }.get(category, "place")
    filters = filters or {}

    queries: list[str] = []
    if filters.get("vegetarian"):
        queries.append(f"vegetarian {cat_word} {location}".strip())
    queries.append(f"{cat_word} {location}".strip())

    raw_rows: list[dict[str, Any]] = []
    overpass_places: list[dict[str, Any]] = []

    try:
        async with httpx.AsyncClient(timeout=12.0, headers={"User-Agent": _USER_AGENT}) as client:
            bbox: Optional[tuple[float, float, float, float]] = None
            if lat is not None and lon is not None:
                bbox = (lat - 0.045, lat + 0.045, lon - 0.045, lon + 0.045)
            elif location:
                _c_lat, _c_lon, resolved_bbox = await _resolve_city_center(client, location)
                bbox = resolved_bbox

            async def _nom_query(q_str: str) -> list[dict[str, Any]]:
                params: dict[str, Any] = {
                    "q": q_str,
                    "format": "jsonv2",
                    "addressdetails": 1,
                    "extratags": 1,
                    "namedetails": 1,
                    "limit": limit,
                }
                if lat is not None and lon is not None:
                    delta = 0.045
                    params["viewbox"] = f"{lon - delta:.5f},{lat + delta:.5f},{lon + delta:.5f},{lat - delta:.5f}"
                    params["bounded"] = 1
                try:
                    resp = await client.get("https://nominatim.openstreetmap.org/search", params=params, timeout=8.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        return data if isinstance(data, list) else []
                except Exception:
                    pass
                return []

            # Run Overpass (different host) concurrently with at most one focused Nominatim POI query
            # so we do not trigger Nominatim's 1 req/sec concurrent rate limit.
            nom_task = _nom_query(queries[0]) if queries else asyncio.sleep(0, result=[])
            op_task = (
                _search_overpass_pois(client, category, location, filters, bbox, limit=limit)
                if bbox is not None
                else asyncio.sleep(0, result=[])
            )
            nom_res, op_res = await asyncio.gather(nom_task, op_task, return_exceptions=True)
            if isinstance(nom_res, list):
                raw_rows.extend(nom_res)
            if isinstance(op_res, list):
                overpass_places = op_res

            # If fewer than 3 POIs found and we had a second less-restricted Nominatim query, try it gently
            if (len(raw_rows) + len(overpass_places)) < 3 and len(queries) > 1:
                await asyncio.sleep(0.4)
                extra_nom = await _nom_query(queries[1])
                raw_rows.extend(extra_nom)
    except Exception:
        return []

    places: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        nd = item.get("namedetails") if isinstance(item.get("namedetails"), dict) else {}
        ext = item.get("extratags") if isinstance(item.get("extratags"), dict) else {}
        name = str(nd.get("name") or item.get("name") or "").strip()
        if not name:
            display = str(item.get("display_name") or "").strip()
            name = display.split(",")[0].strip() if display else ""
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())

        try:
            p_lat = float(item["lat"])
            p_lon = float(item["lon"])
        except Exception:
            p_lat, p_lon = None, None

        address = str(item.get("display_name") or "").strip()
        website = _sanitize_http_url(str(ext.get("website") or ext.get("contact:website") or ""))
        opening_hours = str(ext.get("opening_hours") or "").strip()
        maps_url = _build_google_maps_link(name, address or location, p_lat, p_lon)
        osm_place_url = (
            f"https://www.openstreetmap.org/{item.get('osm_type', 'node')}/{item['osm_id']}"
            if item.get("osm_id") and item.get("osm_type") in ("node", "way", "relation")
            else maps_url
        )

        places.append(
            {
                "name": name,
                "address": address or "Unavailable",
                "rating": "Not verified",
                "review_count": "Not verified",
                "price": "Unavailable",
                "opening_hours": opening_hours or "Not verified",
                "maps_url": maps_url,
                "website_url": website,
                "source_url": website or osm_place_url,
                "source_type": "OpenStreetMap Nominatim",
                "extra_tags": {
                    k: v
                    for k, v in ext.items()
                    if k in ("cuisine", "diet:vegetarian", "internet_access", "outdoor_seating") and v
                },
            }
        )

    for op in overpass_places:
        nm = str(op.get("name") or "").strip()
        if not nm or nm.lower() in seen:
            continue
        seen.add(nm.lower())
        places.append(op)
        if len(places) >= limit:
            break

    return places[:limit]


def _extract_jsonld_places_from_html(
    html: str,
    source_url: str,
    default_location: str = "",
) -> list[dict[str, Any]]:
    """Extract genuine Schema.org JSON-LD LocalBusiness/Restaurant/Attraction objects from retrieved HTML."""
    found: list[dict[str, Any]] = []
    if not html:
        return found
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return found

    target_types = {
        "restaurant", "cafeorcoffeeshop", "foodestablishment", "bakery", "barorpub",
        "touristattraction", "park", "shoppingcenter", "store", "localbusiness", "place",
    }

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for el in node:
                _walk(el)
            return
        if not isinstance(node, dict):
            return
        raw_t = node.get("@type")
        types = [str(raw_t).lower()] if isinstance(raw_t, str) else [str(x).lower() for x in (raw_t or [])]
        if any(t.split("/")[-1] in target_types for t in types) and node.get("name"):
            name = str(node.get("name")).strip()
            addr_obj = node.get("address")
            if isinstance(addr_obj, dict):
                addr_parts = [
                    addr_obj.get("streetAddress"),
                    addr_obj.get("addressLocality"),
                    addr_obj.get("addressRegion"),
                    addr_obj.get("postalCode"),
                ]
                address = ", ".join(str(p).strip() for p in addr_parts if p)
            elif isinstance(addr_obj, str):
                address = addr_obj.strip()
            else:
                address = ""

            agg = node.get("aggregateRating") if isinstance(node.get("aggregateRating"), dict) else {}
            rating_val = agg.get("ratingValue")
            rev_cnt = agg.get("reviewCount") or agg.get("ratingCount")
            price = str(node.get("priceRange") or "").strip()
            oh = node.get("openingHours") or node.get("openingHoursSpecification")
            if isinstance(oh, list):
                oh_str = "; ".join(
                    str(x) if isinstance(x, str) else f"{x.get('dayOfWeek', '')} {x.get('opens', '')}-{x.get('closes', '')}"
                    for x in oh[:4]
                ).strip(" ;")
            elif isinstance(oh, str):
                oh_str = oh.strip()
            else:
                oh_str = ""

            official = _sanitize_http_url(str(node.get("url") or ""))
            safe_source = _sanitize_http_url(source_url)
            maps_url = _build_google_maps_link(name, address or default_location)

            found.append(
                {
                    "name": name,
                    "address": address or "Unavailable",
                    "rating": str(rating_val) if rating_val not in (None, "") else "Not verified",
                    "review_count": str(rev_cnt) if rev_cnt not in (None, "") else "Not verified",
                    "price": price or "Unavailable",
                    "opening_hours": oh_str or "Not verified",
                    "maps_url": maps_url,
                    "website_url": official or safe_source,
                    "source_url": safe_source or official or maps_url,
                    "source_type": "Schema.org Live Webpage",
                }
            )
        for v in node.values():
            if isinstance(v, (dict, list)):
                _walk(v)

    for script in soup.select('script[type="application/ld+json"]'):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            _walk(json.loads(raw))
        except Exception:
            continue
    return found[:6]


async def _fetch_jsonld_from_url(url: str, default_location: str = "") -> list[dict[str, Any]]:
    if not _is_safe_public_url(url):
        return []
    try:
        async with httpx.AsyncClient(
            timeout=6.0,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            resp = await client.get(url)
        if resp.status_code != 200 or "html" not in (resp.headers.get("content-type", "").lower()):
            return []
        return _extract_jsonld_places_from_html(resp.text[:160000], url, default_location=default_location)
    except Exception:
        return []


def _build_search_query(intent: dict[str, Any], location_label: str, *, concise: bool = False) -> str:
    cat_words = {
        "restaurant": "restaurants",
        "cafe": "cafes",
        "tourist_attraction": "tourist attractions",
        "shopping": "shopping malls markets",
        "park": "parks gardens",
        "general_place": "places to visit",
    }
    adj: list[str] = ["best"]
    filters = intent.get("filters") or {}
    if not concise:
        if filters.get("vegetarian"):
            adj.append("vegetarian")
        if filters.get("study_cafe"):
            adj.append("study wifi")
        if filters.get("family_friendly"):
            adj.append("family friendly")
        if filters.get("budget"):
            adj.append(str(filters["budget"]))
    cat_phrase = cat_words.get(intent.get("category") or "general_place", "places")
    parts = [*adj, cat_phrase]
    if location_label:
        parts.append(f"in {location_label}")
    return " ".join(parts)


def format_filters_summary(filters: dict[str, Any]) -> str:
    tags: list[str] = []
    if filters.get("budget"):
        tags.append(f"Budget: {filters['budget']}")
    if filters.get("high_rated"):
        tags.append("High Rated")
    if filters.get("vegetarian"):
        tags.append("Vegetarian-Friendly")
    if filters.get("study_cafe"):
        tags.append("Study / Wi-Fi Friendly")
    if filters.get("family_friendly"):
        tags.append("Family-Friendly")
    if filters.get("tourist_attraction"):
        tags.append("Tourist Attraction")
    if filters.get("nearby"):
        tags.append("Nearby")
    return ", ".join(tags) if tags else "General"


async def search_live_local_places(
    intent: dict[str, Any],
    *,
    browser_geo: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Execute real-time place discovery via live web search + Schema.org page metadata + Nominatim.
    Never invents places, ratings, addresses, prices, or opening hours.
    """
    category = intent.get("category") or "general_place"
    filters = dict(intent.get("filters") or {})
    location_label = str(intent.get("location") or "").strip()
    near_me = bool(intent.get("near_me"))

    lat: Optional[float] = None
    lon: Optional[float] = None

    if near_me and not location_label:
        geo = browser_geo if isinstance(browser_geo, dict) else {}
        if geo.get("status") == "granted" and geo.get("lat") is not None and geo.get("lon") is not None:
            lat = float(geo["lat"])
            lon = float(geo["lon"])
            location_label = str(geo.get("resolved_area") or "").strip()
            if not location_label:
                location_label = await reverse_geocode_coordinates(lat, lon)
            if not location_label:
                location_label = f"coordinates ({lat:.4f}, {lon:.4f})"
        else:
            geo_status = geo.get("status") or "missing"
            reason = (
                "Browser location permission was denied or blocked."
                if geo_status == "denied"
                else "Browser location is currently unavailable or not shared yet."
            )
            return {
                "available": True,
                "awaiting_location": True,
                "location_label": "",
                "category": category,
                "filters": filters,
                "places": [],
                "web_sources": [],
                "reason": reason,
            }

    if not location_label:
        return {
            "available": True,
            "awaiting_location": True,
            "location_label": "",
            "category": category,
            "filters": filters,
            "places": [],
            "web_sources": [],
            "reason": "Please specify a city, neighborhood, or area (or share browser location) so I can find real places.",
        }

    async def _run_web_pipeline() -> tuple[str, dict[str, Any]]:
        q_main = _build_search_query(intent, location_label, concise=False)
        try:
            wres = await asyncio.wait_for(run_web_research(q_main, max_results=5), timeout=14.0)
        except Exception as exc:
            wres = {"available": False, "provider": "duckduckgo", "reason": f"Web search timeout ({type(exc).__name__}).", "results": []}

        if not wres.get("results"):
            q_short = _build_search_query(intent, location_label, concise=True)
            if q_short != q_main:
                q_main = q_short
                try:
                    sec = await asyncio.wait_for(run_web_research(q_main, max_results=5), timeout=10.0)
                    if sec.get("results") or sec.get("available"):
                        wres = sec
                except Exception:
                    pass

        if not wres.get("results"):
            lite_res = await _search_duckduckgo_lite(q_main, max_results=5)
            if lite_res.get("results"):
                wres = lite_res
            elif not wres.get("available") and lite_res.get("reason") and not wres.get("reason"):
                wres["reason"] = lite_res["reason"]
        return q_main, wres

    # Execute Web Search pipeline and OpenStreetMap Nominatim+Overpass concurrently
    web_pipe_res, osm_res = await asyncio.gather(
        _run_web_pipeline(),
        search_nominatim_places(
            category,
            location_label,
            filters=filters,
            lat=lat,
            lon=lon,
            limit=8,
        ),
        return_exceptions=True,
    )

    if isinstance(web_pipe_res, tuple):
        search_query, web_res = web_pipe_res
    else:
        search_query = _build_search_query(intent, location_label, concise=False)
        web_res = {"available": False, "reason": "Live web search failed.", "results": []}

    osm_places: list[dict[str, Any]] = osm_res if isinstance(osm_res, list) else []

    web_available = bool(web_res.get("available"))
    web_sources = []
    for raw_src in list(web_res.get("results") or []):
        safe_u = _sanitize_http_url(str(raw_src.get("url") or ""))
        if not safe_u:
            continue
        item = dict(raw_src)
        item["url"] = safe_u
        web_sources.append(item)

    async def _enrich_web_src(src: dict[str, Any]) -> list[dict[str, Any]]:
        src_url = str(src.get("url") or "").strip()
        if not src_url:
            return []
        try:
            items = await asyncio.wait_for(_fetch_jsonld_from_url(src_url, default_location=location_label), timeout=5.0)
        except TypeError:
            items = await asyncio.wait_for(_fetch_jsonld_from_url(src_url), timeout=5.0)  # type: ignore[misc]
        except Exception:
            items = []
        if not src.get("excerpt"):
            try:
                exc = await asyncio.wait_for(fetch_webpage_excerpt(src_url), timeout=4.5)
                if exc:
                    src["excerpt"] = exc
            except Exception:
                pass
        return items

    enrich_tasks = [_enrich_web_src(src) for src in web_sources[:3]]
    gathered_jsonld = await asyncio.gather(*enrich_tasks, return_exceptions=True) if enrich_tasks else []
    extracted_places: list[dict[str, Any]] = []
    for extra in gathered_jsonld:
        if isinstance(extra, list):
            extracted_places.extend(extra)

    merged_places: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for p in [*extracted_places, *osm_places]:
        nm = str(p.get("name") or "").strip()
        if not nm or nm.lower() in seen_names:
            continue
        seen_names.add(nm.lower())
        merged_places.append(p)
        if len(merged_places) >= 8:
            break

    has_any_evidence = bool(merged_places or web_sources)
    overall_available = web_available or bool(merged_places)
    reason = ""
    if not overall_available:
        reason = web_res.get("reason") or "Live web and map providers are currently unreachable."
    elif not has_any_evidence:
        reason = f"No verified live results found for {category.replace('_', ' ')} in {location_label}."
    elif not web_available and merged_places:
        reason = "Live web article search was unavailable or rate-limited; showing verified OpenStreetMap places."

    return {
        "available": overall_available,
        "awaiting_location": False,
        "location_label": location_label,
        "category": category,
        "filters": filters,
        "places": merged_places,
        "web_sources": web_sources,
        "search_query": search_query,
        "reason": reason,
    }


def build_local_places_system_prompt(
    *,
    research: dict[str, Any],
    filters: dict[str, Any],
    previous_places: Optional[list[dict[str, Any]]] = None,
    detail_only_followup: bool = False,
) -> str:
    """Construct strict anti-hallucination system prompt for real-time local recommendations in chat."""
    location_label = research.get("location_label") or ""
    category = (research.get("category") or "general_place").replace("_", " ")
    filter_summary = format_filters_summary(filters)

    if research.get("awaiting_location"):
        reason = research.get("reason") or "Location permission was not granted."
        return (
            "You are AIVORA, an accurate AI local discovery assistant.\n"
            f"The user asked for local {category} recommendations (Filters: {filter_summary}), "
            f"but location could not be resolved ({reason}).\n"
            "INSTRUCTIONS:\n"
            "1. Do NOT invent or guess any restaurant, cafe, or place names.\n"
            "2. Explain politely that browser location is unavailable or denied (if applicable), and ask the user to reply with their city, neighborhood, or area name.\n"
            "3. Keep the response concise and helpful in normal chat. Do NOT generate a PDF or PPTX."
        )

    places = research.get("places") or previous_places or []
    web_sources = research.get("web_sources") or []

    if not research.get("available") or (not places and not web_sources):
        reason = research.get("reason") or "Live web search did not return verified results."
        return (
            "You are AIVORA, an accurate AI local discovery assistant.\n"
            f"Live place discovery status: {reason}\n"
            "INSTRUCTIONS:\n"
            "1. State clearly that real-time local recommendations could not be verified from live search right now.\n"
            "2. NEVER invent restaurants, addresses, ratings, prices, or opening hours.\n"
            "3. Suggest checking Google Maps directly or trying a more specific city/neighborhood name.\n"
            "4. Answer in normal chat only; never offer or generate PDF/PPTX."
        )

    evidence_blocks: list[str] = []
    for idx, p in enumerate(places[:8], start=1):
        lines = [
            f"[Place #{idx}] Name: {p.get('name')}",
            f"Address: {p.get('address') or 'Unavailable'}",
            f"Rating: {p.get('rating') or 'Not verified'} | Review Count: {p.get('review_count') or 'Not verified'}",
            f"Approx. Price: {p.get('price') or 'Unavailable'}",
            f"Verified Opening Hours: {p.get('opening_hours') or 'Not verified'}",
            f"Google Maps Search Link: {p.get('maps_url') or 'Unavailable'}",
            f"Source Used ({p.get('source_type') or 'Live Web'}): {p.get('website_url') or p.get('source_url') or 'Unavailable'}",
        ]
        if p.get("extra_tags"):
            lines.append(f"Tags: {json.dumps(p['extra_tags'])}")
        evidence_blocks.append("\n".join(lines))

    web_blocks: list[str] = []
    for idx, s in enumerate(web_sources[:5], start=1):
        excerpt = str(s.get("excerpt") or s.get("snippet") or "")[:900]
        web_blocks.append(
            f"[Web Source #{idx}] {s.get('title')}\nURL: {s.get('url')}\nDetails: {excerpt}"
        )

    mode_note = (
        "This is a follow-up question about the previously searched places. "
        if detail_only_followup
        else "Present verified local recommendations cleanly in normal chat. "
    )
    return (
        "You are AIVORA, an honest real-time local discovery assistant.\n"
        f"{mode_note}\n"
        f"Category: {category} | Area: {location_label} | Active Filters: {filter_summary}\n\n"
        "STRICT FACTUALITY & CITATION RULES:\n"
        "1. Recommend ONLY real places grounded in the VERIFIED LIVE DATA below. Never invent places.\n"
        "2. Do NOT use or mention any uploaded PDF/PPTX/DOCX documents.\n"
        "3. Never call ratings 'Google Maps averages' or 'Google Maps ratings' unless explicitly sourced from Google Maps.\n"
        "4. For every place recommended, clearly show:\n"
        "   - **Place Name** + brief 1-sentence reason matching active filters\n"
        "   - **Address** (`Unavailable` if not in data)\n"
        "   - **Rating & Review Count** (`Not verified` if missing — NEVER invent stars or review counts)\n"
        "   - **Approximate Price** (`Unavailable` if missing)\n"
        "   - **Opening Hours** (`Not verified` if missing)\n"
        "   - **Source & Links**: cite the actual retrieved source (`source_url` / web source title & URL) and include the Google Maps search link for that exact business name and location.\n"
        "5. Never generate PDF or PPTX output unless explicitly requested.\n\n"
        "=== VERIFIED PLACE RECORDS ===\n"
        + ("\n\n".join(evidence_blocks) if evidence_blocks else "No direct structured place records.")
        + "\n\n=== LIVE WEB SEARCH EXCERPTS ===\n"
        + ("\n\n".join(web_blocks) if web_blocks else "No additional web excerpts.")
    )
