"""Read explicit map pins without confusing the map camera with a delivery point.

Full coordinate links work offline. Short map links are expanded using
redirect headers only; a place name or opaque place ID is never geocoded/guessed.
"""

import asyncio
import math
import re
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit

import httpx

NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
PAIR = re.compile(rf"\s*({NUMBER})\s*[,;]\s*({NUMBER})\s*")
PIN = re.compile(rf"!3d({NUMBER})!4d({NUMBER})(?=!|/|$)")
GOOGLE_HOSTS = {"google.com", "www.google.com", "maps.google.com"}
MAX_URL_LENGTH = 4096
MAX_REDIRECTS = 4
RESOLVE_TIMEOUT = 6.0


def _coordinates(value: str) -> tuple[float, float] | None:
    match = PAIR.fullmatch(value)
    if not match:
        return None
    latitude, longitude = map(float, match.groups())
    if (math.isfinite(latitude) and math.isfinite(longitude)
            and -90 <= latitude <= 90 and -180 <= longitude <= 180):
        return latitude, longitude
    return None


def _url(text: str) -> str | None:
    """Accept a pasted link, including the optional label from a share sheet."""
    if not text or len(text) > MAX_URL_LENGTH:
        return None
    matches = re.findall(r'https?://[^\s<>"\x00-\x1f]+', text.strip(), re.IGNORECASE)
    if len(matches) != 1:
        return None
    return matches[0].rstrip(".,);]}")


def _parts(url: str):
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.port not in {None, 80 if parts.scheme == "http" else 443}
                or "\\" in url or len(url) > MAX_URL_LENGTH):
            return None
        return parts
    except ValueError:
        return None


def _google_map(parts) -> bool:
    return parts.hostname in GOOGLE_HOSTS and (
        parts.path == "/maps" or parts.path.startswith("/maps/")
        or (parts.hostname == "maps.google.com" and parts.path in {"", "/"})
    )


YANDEX_HOSTS = {"yandex.uz", "yandex.ru", "yandex.com", "yandex.kz", "yandex.by"}


def _yandex_map(parts) -> bool:
    return (parts.hostname.removeprefix("www.") in YANDEX_HOSTS
            and (parts.path.rstrip("/") == "/navi" or parts.path == "/maps" or parts.path.startswith("/maps/")))


def yandex_url(latitude, longitude, address=None):
    if latitude is not None and longitude is not None:
        pin = f"{longitude:.7f},{latitude:.7f}"
        params = {"text": f"{latitude:.7f}, {longitude:.7f}", "ll": pin, "z": 17}
    elif address:
        params = {"text": address}
    else:
        return None
    url = "https://yandex.uz/maps/?" + urlencode(params)
    return url if len(url) <= 2048 else None


def _yandex_point(params):
    if "rtext" in params:
        route = _one(params, "rtext")
        if not route or "~" not in route:
            return None
        return _coordinates(route.rsplit("~", 1)[1])
    points = set()
    for key in ("whatshere[point]", "pt"):
        if key in params:
            pair = (_one(params, key) or "").split(",")
            if key == "pt" and len(pair) == 3 and re.fullmatch(r"pm[a-zA-Z0-9]+", pair[2]):
                pair = pair[:2]
            if len(pair) != 2:
                return None
            point = _coordinates(f"{pair[1]},{pair[0]}")
            if point is None:
                return None
            points.add(point)
    if points:
        return points.pop() if len(points) == 1 else None
    return _coordinates(_one(params, "text") or "")


def _short_map(parts) -> bool:
    host = parts.hostname
    return (
        (_yandex_map(parts) and re.fullmatch(r"/maps/-/[A-Za-z0-9_-]+/?", parts.path) is not None)
        or (host == "maps.app.goo.gl" and bool(parts.path.strip("/")))
        or (host == "goo.gl" and parts.path.startswith("/maps/"))
        or ((host == "maps.apple" or host.endswith(".maps.apple"))
            and bool(parts.path.strip("/")))
    )


def _one(params, name: str) -> str | None:
    values = params.get(name, [])
    return values[0] if len(values) == 1 else None


def parse_location(text: str) -> tuple[float, float] | None:
    """Parse coordinates or an explicit map target (never center)."""
    if not text or len(text) > MAX_URL_LENGTH:
        return None
    pair = _coordinates(text.strip())
    if pair is not None:
        return pair
    url = _url(text)
    parts = _parts(url) if url else None
    if parts is None:
        return None
    params = parse_qs(parts.query, keep_blank_values=True)
    path = unquote(parts.path)
    if _yandex_map(parts):
        return _yandex_point(params)
    if _google_map(parts):
        if path.startswith("/maps/dir") or "destination" in params or "daddr" in params:
            # Never select a route's origin or waypoint from its embedded data.
            if "destination_place_id" in params:
                return None
            value = _one(params, "destination") or _one(params, "daddr")
            return _coordinates(value) if value else None
        if params.get("map_action", [None])[0] in {"map", "pano", "shortlist"}:
            return None
        if "query_place_id" in params:
            return None  # Place ID can override query coordinates in Google Maps.
        for key in ("query", "q"):
            if key in params:
                value = _one(params, key)
                if value is None:
                    return None
                pair = _coordinates(value.removeprefix("loc:"))
                if pair is not None:
                    return pair
        # Shared place URLs commonly contain camera @lat,lon and a separate pin.
        # Only !3d/!4d in a place URL is a target; @lat,lon is deliberately ignored.
        if path.startswith("/maps/place/"):
            pins = {_coordinates(f"{lat},{lon}") for lat, lon in PIN.findall(path)}
            if pins:
                return pins.pop() if len(pins) == 1 else None
        match = re.match(r"^/maps/(?:place|search)/([^/]+)(?:/|$)", path)
        if match:
            return _coordinates(match.group(1).replace("+", " "))
        return None
    if parts.hostname == "maps.apple.com":
        if path.rstrip("/") == "/directions" or "daddr" in params:
            if "destination-place-id" in params:
                return None
            value = _one(params, "destination") or _one(params, "daddr")
            return _coordinates(value) if value else None
        if path.rstrip("/") == "/place":
            if "place-id" in params:
                return None
            value = _one(params, "coordinate")
            return _coordinates(value) if value else None
        if path not in {"", "/"}:
            return None
        # Legacy Apple links: ll alone is a viewport; ll + q labels a dropped pin.
        query = _one(params, "q")
        point = _coordinates(query) if query else None
        if point is not None:
            return point
        value = _one(params, "ll")
        if query and value:
            return _coordinates(value)
    return None


async def _expand(url: str) -> tuple[float, float] | None:
    # Do not use system proxies, cookies, automatic redirects, or response bodies.
    # Every hop is checked before any request is made.
    async with httpx.AsyncClient(
        timeout=3.0, follow_redirects=False, trust_env=False,
        headers={"User-Agent": "Mozilla/5.0 (compatible; AralSuwlariBot/1.0)"},
    ) as client:
        visited = set()
        for _ in range(MAX_REDIRECTS + 1):
            parts = _parts(url)
            if (parts is None or parts.scheme != "https" or url in visited
                    or not (_short_map(parts) or _google_map(parts) or _yandex_map(parts)
                            or parts.hostname == "maps.apple.com")):
                return None
            point = parse_location(url)
            if point is not None:
                return point
            visited.add(url)
            async with client.stream("GET", url) as response:
                if response.status_code not in {301, 302, 303, 307, 308}:
                    return None
                target = response.headers.get("location")
                if not target:
                    return None
                url = urljoin(url, target)
        return None


async def resolve_location(text: str) -> tuple[float, float] | None:
    """Parse locally, then try a short map link with a total six-second limit."""
    point = parse_location(text)
    if point is not None:
        return point
    url = _url(text)
    parts = _parts(url) if url else None
    if parts is None or not _short_map(parts) or parts.scheme != "https":
        return None
    try:
        return await asyncio.wait_for(_expand(url), timeout=RESOLVE_TIMEOUT)
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError):
        return None
