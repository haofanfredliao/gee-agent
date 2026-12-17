"""Geocoding helpers backed by Nominatim, with local fallbacks.

The same Nominatim search endpoint can return either ordinary geocoding
results or polygon GeoJSON boundaries via ``polygon_geojson=1``. Boundary
caching lives in ``tools.geo.osm_boundary``; this module only performs the
network search and bbox/center extraction.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from http.client import IncompleteRead
from threading import Lock
from time import monotonic, sleep
from typing import Any, Dict, List, Tuple
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    import httpx
except ImportError:  # pragma: no cover - optional dependency
    httpx = None


NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
_public_search_lock = Lock()
_next_public_search = 0.0


def osm_user_agent() -> str:
    """Return a policy-friendly User-Agent for OSM/Nominatim requests."""
    return os.environ.get(
        "OSM_USER_AGENT",
        "gee-agent-hku-geog7310/1.0 (educational boundary cache; set OSM_USER_AGENT for contact)",
    )


def nominatim_search(
    place_name: str,
    *,
    polygon_geojson: bool = False,
    limit: int = 10,
    endpoint: str = NOMINATIM_SEARCH_URL,
    timeout: float = 30,
    include_names: bool = False,
) -> List[Dict[str, Any]]:
    """Search Nominatim and return raw JSON results.

    ``polygon_geojson=True`` asks Nominatim to include the OSM boundary
    geometry when available. Callers must cache polygon responses and avoid
    repeated high-frequency requests.
    """
    place_name = (place_name or "").strip()
    if not place_name:
        return []

    params = {
        "q": place_name,
        "format": "jsonv2",
        "addressdetails": "1",
        "extratags": "1",
        "limit": str(max(1, min(int(limit), 50))),
        "dedupe": "1",
    }
    if polygon_geojson:
        params["polygon_geojson"] = "1"
    if include_names:
        params["namedetails"] = "1"

    req = Request(
        endpoint + "?" + urlencode(params),
        headers={
            "User-Agent": osm_user_agent(),
            "Accept": "application/json",
        },
    )
    if endpoint.rstrip("/") == NOMINATIM_SEARCH_URL:
        global _next_public_search
        with _public_search_lock:
            sleep(max(0.0, _next_public_search - monotonic()))
            _next_public_search = monotonic() + 1.05
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fallback_places() -> Dict[str, Tuple[float, float, List[float]]]:
    return {
        "香港": (22.3193, 114.1694, [114.0, 22.2, 114.4, 22.5]),
        "hong kong": (22.3193, 114.1694, [114.0, 22.2, 114.4, 22.5]),
        "香港岛": (22.2470, 114.1730, [114.104, 22.212, 114.261, 22.285]),
        "hong kong island": (22.2470, 114.1730, [114.104, 22.212, 114.261, 22.285]),
        "九龙": (22.3120, 114.1740, [114.15, 22.28, 114.25, 22.35]),
        "kowloon": (22.3120, 114.1740, [114.15, 22.28, 114.25, 22.35]),
        "中国": (35.8617, 104.1954, [73.5, 18.0, 134.8, 53.6]),
        "china": (35.8617, 104.1954, [73.5, 18.0, 134.8, 53.6]),
        "北京": (39.9042, 116.4074, [116.2, 39.8, 116.6, 40.0]),
        "beijing": (39.9042, 116.4074, [116.2, 39.8, 116.6, 40.0]),
        "上海": (31.2304, 121.4737, [121.3, 31.1, 121.6, 31.4]),
        "shanghai": (31.2304, 121.4737, [121.3, 31.1, 121.6, 31.4]),
        "深圳": (22.5431, 114.0579, [113.75, 22.4, 114.65, 22.9]),
        "shenzhen": (22.5431, 114.0579, [113.75, 22.4, 114.65, 22.9]),
        "广州": (23.1291, 113.2644, [112.9, 22.9, 113.8, 23.6]),
        "guangzhou": (23.1291, 113.2644, [112.9, 22.9, 113.8, 23.6]),
    }


def _match_fallback_place(place_name: str) -> Tuple[float, float, List[float]] | None:
    place_lower = (place_name or "").strip().lower()
    for name, value in sorted(_fallback_places().items(), key=lambda item: len(item[0]), reverse=True):
        if name in place_lower or place_lower in name:
            return value
    return None


def _bbox_from_nominatim(item: Dict[str, Any], lon: float, lat: float) -> List[float]:
    # Nominatim boundingbox order is [south, north, west, east].
    raw = item.get("boundingbox") or []
    if len(raw) == 4:
        try:
            south, north, west, east = [float(v) for v in raw]
            return [west, south, east, north]
        except (TypeError, ValueError):
            pass
    return [lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01]


def _geocode_with_nominatim(place_name: str) -> Tuple[float, float, List[float]] | None:
    try:
        results = nominatim_search(place_name, polygon_geojson=False, limit=5)
    except Exception:
        return None
    if not results:
        return None
    best = results[0]
    try:
        lat = float(best["lat"])
        lon = float(best["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return lat, lon, _bbox_from_nominatim(best, lon, lat)


def _geocode_with_google(place_name: str) -> Tuple[float, float, List[float]] | None:
    api_key = os.environ.get("GEOCODING_API_KEY")
    if not api_key or not httpx:
        return None
    try:
        url = "https://maps.googleapis.com/maps/api/geocode/json"
        with httpx.Client(timeout=10.0) as client:
            r = client.get(url, params={"address": place_name, "key": api_key})
        data = r.json()
        if data.get("status") != "OK" or not data.get("results"):
            return None
        loc = data["results"][0]["geometry"]["location"]
        lat, lon = loc["lat"], loc["lng"]
        bounds = data["results"][0].get("geometry", {}).get("viewport") or {}
        sw = bounds.get("southwest", {})
        ne = bounds.get("northeast", {})
        bbox = [
            sw.get("lng", lon - 0.01),
            sw.get("lat", lat - 0.01),
            ne.get("lng", lon + 0.01),
            ne.get("lat", lat + 0.01),
        ]
        return lat, lon, bbox
    except Exception:
        return None


def geocode_place_name(place_name: str) -> Tuple[float, float, List[float]]:
    """Resolve a place name to center ``lat/lon`` and bbox.

    Fast local fallbacks are used for common class/demo places. Other places
    try Nominatim first, then Google Geocoding if configured, and finally fall
    back to Hong Kong so the UI never crashes.
    """
    place_name = (place_name or "").strip()
    if not place_name:
        return (22.3193, 114.1694, [114.0, 22.2, 114.4, 22.5])

    fallback = _match_fallback_place(place_name)
    if fallback:
        return fallback

    resolved = _geocode_with_nominatim(place_name)
    if resolved:
        return resolved

    resolved = _geocode_with_google(place_name)
    if resolved:
        return resolved

    return (22.3193, 114.1694, [114.0, 22.2, 114.4, 22.5])


def resolve_map_place(place_name: str) -> Tuple[float, float, List[float]] | None:
    """Resolve a named place without silently substituting another location."""
    return (_fallback_places().get(place_name.strip().casefold())
            or _geocode_with_nominatim(place_name) or _geocode_with_google(place_name))


@lru_cache(maxsize=256)
def _search_map_locations(query: str, endpoint: str, _window: int) -> tuple[tuple[str, tuple[float, ...]], ...]:
    """Use the configured OSM-compatible endpoint for end-user place lookups."""
    for attempt in range(2):
        try:
            results = nominatim_search(query, limit=10, endpoint=endpoint, timeout=6, include_names=True)
            break
        except HTTPError as exc:
            if attempt or exc.code not in {502, 503, 504}:
                raise
        except (IncompleteRead, TimeoutError, URLError):
            if attempt:
                raise
        if endpoint.rstrip("/") != NOMINATIM_SEARCH_URL:
            sleep(.4)
    choices = []
    pattern = query.replace("，", ",").split(",", 1)[0].strip().casefold()
    for item in results:
        try:
            bounds = tuple(_bbox_from_nominatim(item, float(item["lon"]), float(item["lat"])))
            label = item["display_name"]
            rank = int(item["place_rank"])
        except (ValueError, KeyError, TypeError):
            continue
        names = [item.get("name") or label.split(",", 1)[0], *(
            value for key, value in (item.get("namedetails") or {}).items() if key.startswith("name:")
        )]
        exact = any(pattern == name.strip().casefold() for name in names)
        choices.append((label, bounds, rank, exact))
    exact = [item for item in choices if item[3]]
    # A named area can contain a station or address carrying the same primary name.
    # Keep candidates in different places so the user can disambiguate them.
    matches = exact or choices
    selected = {}
    for label, bounds, rank, _ in matches:
        west, south, east, north = bounds
        if exact and rank >= 26 and any(
            other_rank < 26 and w <= west <= east <= e and s <= south <= north <= n
            for _, (w, s, e, n), other_rank, _ in matches
        ):
            continue
        selected.setdefault(bounds, label)
    return tuple((label, bounds) for bounds, label in selected.items())[:3]


def search_map_locations(place: str) -> list[tuple[str, tuple[float, ...], str]]:
    endpoint = os.getenv("WORKBENCH_PLACE_SEARCH_URL", NOMINATIM_SEARCH_URL).strip()
    if not endpoint:
        return []
    return [(label, bounds, "© OpenStreetMap contributors")
            for label, bounds in _search_map_locations(place.strip(), endpoint, int(monotonic() // 86400))]
