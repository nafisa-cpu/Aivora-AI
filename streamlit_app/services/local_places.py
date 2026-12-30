"""Real-time local place & restaurant discovery powered by live web search, JSON-LD, and Nominatim."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup
import httpx

from app.services.web_research import _is_safe_public_url, fetch_webpage_excerpt, run_web_research

logger = logging.getLogger("aivora.streamlit.local_places")

_USER_AGENT = "Mozilla/5.0 (compatible; AIVORA/1.0; +https://github.com/nafisa-cpu/Aivora-AI)"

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

    # Patterns such as "in Indiranagar, Bengaluru", "around Times Square", "near MG Road"
    loc_matches = re.findall(
        r"\b(?:in|around|at|near)\s+([A-Za-z][A-Za-z0-9\s,.'-]{1,60})",
        cleaned,
        re.IGNORECASE,
    )
    for raw_loc in reversed(loc_matches):
        cand = _TRAILING_STOP_PHRASES_RE.sub("", raw_loc).strip(" ,.?!;:")
        low = cand.lower()
        if not cand or low in ("me", "here", "my location", "current location"):
            continue
        first_word = low.split()[0]
        if first_word in _FILTER_WORDS:
            continue
        # Remove leading articles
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


async def search_nominatim_places(
    category: str,
    location: str,
    *,
    filters: Optional[dict[str, Any]] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Fetch verified real geographic POIs from OpenStreetMap Nominatim (never fabricates fields)."""
    cat_word = {
        "restaurant": "restaurant",
        "cafe": "cafe",
        "tourist_attraction": "attraction",
        "shopping": "shopping",
        "park": "park",
        "general_place": "restaurant",
    }.get(category, "place")
    filters = filters or {}
    q_parts = [cat_word]
    if location:
        q_parts.append(location)

    params: dict[str, Any] = {
        "q": " ".join(q_parts),
        "format": "jsonv2",
        "addressdetails": 1,
        "extratags": 1,
        "namedetails": 1,
        "limit": limit,
    }
    if lat is not None and lon is not None:
        delta = 0.045  # ~5 km bounding box around live user coordinates
        params["viewbox"] = f"{lon - delta:.5f},{lat + delta:.5f},{lon + delta:.5f},{lat - delta:.5f}"
        params["bounded"] = 1

    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": _USER_AGENT}) as client:
            resp = await client.get("https://nominatim.openstreetmap.org/search", params=params)
            if resp.status_code != 200:
                return []
            rows = resp.json()
    except Exception:
        return []

    if not isinstance(rows, list):
        return []

    places: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in rows:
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
    return places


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
    cat_terms = {
        "restaurant": "best restaurants",
        "cafe": "best cafes",
        "tourist_attraction": "top tourist attractions",
        "shopping": "best shopping malls markets",
        "park": "best parks gardens",
        "general_place": "best places to visit",
    }
    parts = [cat_terms.get(intent.get("category") or "general_place", "best places")]
    filters = intent.get("filters") or {}
    if not concise:
        if filters.get("vegetarian"):
            parts.append("vegetarian")
        if filters.get("study_cafe"):
            parts.append("study wifi")
        if filters.get("family_friendly"):
            parts.append("family friendly")
        if filters.get("budget"):
            parts.append(str(filters["budget"]))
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

    search_query = _build_search_query(intent, location_label, concise=False)
    web_res = await run_web_research(search_query, max_results=5)
    if web_res.get("available") and not web_res.get("results"):
        fallback_q = _build_search_query(intent, location_label, concise=True)
        if fallback_q != search_query:
            search_query = fallback_q
            web_res = await run_web_research(search_query, max_results=5)
    web_available = bool(web_res.get("available"))
    web_sources = []
    for raw_src in list(web_res.get("results") or []):
        safe_u = _sanitize_http_url(str(raw_src.get("url") or ""))
        if not safe_u:
            continue
        item = dict(raw_src)
        item["url"] = safe_u
        web_sources.append(item)

    extracted_places: list[dict[str, Any]] = []
    # 1. Structured JSON-LD extraction from top safe retrieved pages
    for src in web_sources[:3]:
        src_url = str(src.get("url") or "").strip()
        if not src_url:
            continue
        jsonld_items = await _fetch_jsonld_from_url(src_url, default_location=location_label)
        if not jsonld_items and src_url:
            # Compatibility with helpers mocked with single positional argument
            try:
                jsonld_items = await _fetch_jsonld_from_url(src_url)  # type: ignore[misc]
            except TypeError:
                pass
        extracted_places.extend(jsonld_items)
        # Ensure we also grab rich webpage excerpt if not already populated
        if not src.get("excerpt"):
            exc = await fetch_webpage_excerpt(src_url)
            if exc:
                src["excerpt"] = exc

    # 2. Verified OSM Nominatim POI fallback/enrichment when web search is available
    osm_places: list[dict[str, Any]] = []
    if web_available:
        osm_places = await search_nominatim_places(
            category,
            location_label,
            filters=filters,
            lat=lat,
            lon=lon,
            limit=5,
        )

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
    reason = ""
    if not web_available:
        reason = web_res.get("reason") or "Live web search is unavailable right now."
    elif not has_any_evidence:
        reason = f"No verified live results found for {category.replace('_', ' ')} in {location_label}."

    return {
        "available": web_available,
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
