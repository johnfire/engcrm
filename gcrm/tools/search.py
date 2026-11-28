"""
Web and geographic search tools.
geo_search uses the Overpass API (OpenStreetMap) — no API key required.
google_maps_search uses Google Places API (New) — requires GOOGLE_MAPS_API_KEY.
web_search uses DuckDuckGo — no API key required.
"""
import ipaddress
import logging
import socket
from urllib.parse import urljoin, urlparse

import httpx
from ddgs import DDGS

logger = logging.getLogger(__name__)

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_TIMEOUT = (10, 60)  # (connect, read)

GOOGLE_PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_PLACES_NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"

# Maps industry names to OpenStreetMap tag queries.
# Each entry is a list of (key, value) pairs tried in a single union query.
INDUSTRY_OSM_TAGS: dict[str, list[tuple[str, str]]] = {
    "gallery":     [("amenity", "gallery"), ("tourism", "gallery"), ("shop", "art")],
    "restaurant":  [("amenity", "restaurant")],
    "hotel":       [("tourism", "hotel")],
    "cafe":        [("amenity", "cafe")],
    "museum":      [("tourism", "museum")],
    "office":      [("office", "company"), ("office", "yes")],
    "coworking":   [("amenity", "coworking_space")],
    "bar":         [("amenity", "bar")],
}


def _build_overpass_query(
    city: str,
    tags: list[tuple[str, str]],
    country: str = "DE",
    lat: float | None = None,
    lon: float | None = None,
    radius_m: int | None = None,
) -> str:
    if lat is not None and lon is not None and radius_m is not None:
        area_filter = ""
        location_filter = f"(around:{radius_m},{lat},{lon})"
    else:
        area_filter = f'area["name"="{city}"]["ISO3166-2"~"^{country}"]->.a;'
        location_filter = "(area.a)"
    node_clauses = "\n".join(
        f'  node["{k}"="{v}"]{location_filter};' for k, v in tags
    )
    return f"""
[out:json][timeout:30];
{area_filter}
(
{node_clauses}
);
out center tags;
""".strip()


def geo_search(
    query: str,
    city: str,
    country: str = "DE",
    lat: float | None = None,
    lon: float | None = None,
    radius_m: int | None = None,
) -> list[dict]:
    """
    Search for venues using OpenStreetMap's Overpass API.
    `query` is used to determine the OSM tag set (matched by keyword).
    When `lat`/`lon`/`radius_m` are given, results are constrained to that
    circle instead of the named city area — used for area/GPS-radius scans.
    Returns list of dicts with: name, address, city, country, website, phone,
    latitude, longitude.
    """
    # Match query to tag set — fall back to generic text search tags
    industry_key = next(
        (industry for industry in INDUSTRY_OSM_TAGS if industry in query.lower()),
        None,
    )
    tags = INDUSTRY_OSM_TAGS.get(industry_key, [("name", "*")])

    overpass_q = _build_overpass_query(city, tags, country, lat=lat, lon=lon, radius_m=radius_m)
    try:
        resp = httpx.post(
            OVERPASS_URL,
            data={"data": overpass_q},
            timeout=OVERPASS_TIMEOUT,
            verify=True,
        )
        resp.raise_for_status()
        elements = resp.json().get("elements", [])
    except Exception as error:
        logger.warning("geo_search failed for %s/%s: %s", city, query, error)
        return []

    results = []
    for el in elements:
        tags_data = el.get("tags", {})
        name = tags_data.get("name", "")
        if not name:
            continue
        center = el.get("center") or {}
        results.append({
            "name": name,
            "address": " ".join(filter(None, [
                tags_data.get("addr:street", ""),
                tags_data.get("addr:housenumber", ""),
            ])),
            "city": city,
            "country": country,
            "website": tags_data.get("website", tags_data.get("contact:website", "")),
            "phone": tags_data.get("phone", tags_data.get("contact:phone", "")),
            "email": tags_data.get("email", tags_data.get("contact:email", "")),
            "latitude": el.get("lat", center.get("lat")),
            "longitude": el.get("lon", center.get("lon")),
        })

    logger.info("geo_search: %d results for '%s' in %s", len(results), query, city)
    return results


def google_maps_search(
    query: str,
    city: str,
    country: str = "DE",
    pages: int = 3,
    lat: float | None = None,
    lon: float | None = None,
    radius_m: int | None = None,
    location_bias: tuple[float, float] | None = None,
) -> list[dict]:
    """
    Search for venues using Google Places API (New).
    Paginates up to 3 pages (max 60 results) via nextPageToken, and extracts the
    neighborhood (sublocality) from each result's address components.
    When `lat`/`lon`/`radius_m` are given, adds a `locationRestriction` circle
    and drops the city name from the text query — the circle constrains
    geography, the query text just picks the business type. Used for
    area/GPS-radius scans; city-wide scans leave these unset.
    Returns dicts: name, place_id, address, city, country, website, phone, email,
    neighborhood. place_id is a Basic-tier field (no extra cost on top of the
    Enterprise fields already requested here).
    Falls back to empty list if the API key is missing or a request fails.
    """
    from gcrm.config import GOOGLE_MAPS_API_KEY
    if not GOOGLE_MAPS_API_KEY:
        logger.warning("google_maps_search: GOOGLE_MAPS_API_KEY not set")
        return []

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": GOOGLE_MAPS_API_KEY,
        # Enterprise tier (the tier we already pay for via website + phone). Adds
        # status/rating/types/hours at no extra tier. No Atmosphere fields
        # (editorialSummary/reviews/photos) which would bump the SKU.
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.formattedAddress,places.addressComponents,"
            "places.websiteUri,places.nationalPhoneNumber,places.internationalPhoneNumber,"
            "places.location,places.businessStatus,places.types,places.primaryType,"
            "places.primaryTypeDisplayName,places.rating,places.userRatingCount,"
            "places.regularOpeningHours,places.googleMapsUri,nextPageToken"
        ),
    }

    geo_restricted = lat is not None and lon is not None and radius_m is not None
    results: list[dict] = []
    page_token = None
    for page in range(pages):  # up to pages × 20 results
        payload = {
            "textQuery": query if geo_restricted else f"{query} {city}",
            "languageCode": "de",
            "regionCode": country,
            "maxResultCount": 20,
        }
        if geo_restricted:
            payload["locationRestriction"] = {
                "circle": {
                    "center": {"latitude": lat, "longitude": lon},
                    "radius": radius_m,
                }
            }
        elif location_bias is not None:
            payload["locationBias"] = {"circle": {
                "center": {"latitude": location_bias[0], "longitude": location_bias[1]},
                "radius": 5000,
            }}
        if page_token:
            payload["pageToken"] = page_token
        try:
            resp = httpx.post(GOOGLE_PLACES_URL, json=payload, headers=headers, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            places = data.get("places", [])
            page_token = data.get("nextPageToken")
        except Exception as error:
            logger.warning("google_maps_search failed for '%s' in %s (page %d): %s", query, city, page + 1, error)
            break

        for place in places:
            name = place.get("displayName", {}).get("text", "")
            if not name:
                continue
            neighborhood = ""
            place_city = city
            place_country = country
            for component in place.get("addressComponents", []):
                types = component.get("types", [])
                if "sublocality_level_1" in types or "neighborhood" in types:
                    neighborhood = component.get("longText", "")
                if not city and any(kind in types for kind in ("locality", "postal_town")):
                    place_city = component.get("longText", "")
                if "country" in types:
                    place_country = component.get("shortText", country)
            location = place.get("location", {})
            results.append({
                "name": name,
                "place_id": place.get("id", ""),
                "address": place.get("formattedAddress", ""),
                "city": place_city,
                "country": place_country,
                "website": place.get("websiteUri", ""),
                "phone": place.get("nationalPhoneNumber", "") or place.get("internationalPhoneNumber", ""),
                "email": "",
                "neighborhood": neighborhood,
                "latitude": location.get("latitude"),
                "longitude": location.get("longitude"),
                "business_status": place.get("businessStatus", ""),
                "rating": place.get("rating"),
                "user_ratings": place.get("userRatingCount"),
                "google_data": place,   # full payload — nothing lost
            })

        if not page_token:
            break

    logger.info("google_maps_search: %d results for '%s' in %s", len(results), query, city)
    return results


class PlacesUnavailable(Exception):
    """Google Places could not be asked (no key, network, quota): not the same as
    "nothing is here", which is an empty list."""


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres (haversine)."""
    from math import asin, cos, radians, sin, sqrt
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 6371000 * 2 * asin(sqrt(a))


def places_nearby(lat: float, lon: float, radius_m: int = 60, max_results: int = 10) -> list[dict]:
    """The businesses at a spot, nearest first: Google Places Nearby Search (New).
    For field mode: "which business am I standing in front of?". Asks only Pro-tier
    fields (name, address, location, type); phone and website would make every call an
    Enterprise one, and the enrichment agent finds those later anyway.
    Returns dicts: name, place_id, address, city, country, type, latitude, longitude,
    distance_m. Raises PlacesUnavailable when Google cannot be asked."""
    from gcrm.config import GOOGLE_MAPS_API_KEY
    if not GOOGLE_MAPS_API_KEY:
        raise PlacesUnavailable("GOOGLE_MAPS_API_KEY is not set")
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": GOOGLE_MAPS_API_KEY,
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.formattedAddress,places.addressComponents,"
            "places.location,places.primaryType,places.primaryTypeDisplayName,places.businessStatus"
        ),
    }
    payload = {
        "locationRestriction": {"circle": {"center": {"latitude": lat, "longitude": lon},
                                           "radius": float(min(max(radius_m, 1), 50000))}},
        "maxResultCount": min(max(max_results, 1), 20),
        "rankPreference": "DISTANCE",
        "languageCode": "de",
    }
    try:
        response = httpx.post(GOOGLE_PLACES_NEARBY_URL, json=payload, headers=headers, timeout=15)
        response.raise_for_status()
        places = response.json().get("places", [])
    except Exception as error:
        # Never log the coordinates: they are where the user stands.
        logger.warning("places_nearby failed: %s", type(error).__name__)
        raise PlacesUnavailable(str(error)) from error

    results = []
    for place in places:
        name = place.get("displayName", {}).get("text", "")
        if not name or place.get("businessStatus") == "CLOSED_PERMANENTLY":
            continue
        city = country = ""
        for component in place.get("addressComponents", []):
            types = component.get("types", [])
            if not city and any(kind in types for kind in ("locality", "postal_town")):
                city = component.get("longText", "")
            if "country" in types:
                country = component.get("shortText", "")
        location = place.get("location", {})
        latitude, longitude = location.get("latitude"), location.get("longitude")
        results.append({
            "name": name,
            "place_id": place.get("id", ""),
            "address": place.get("formattedAddress", ""),
            "city": city,
            "country": country,
            "type": place.get("primaryTypeDisplayName", {}).get("text") or place.get("primaryType", ""),
            "latitude": latitude,
            "longitude": longitude,
            "distance_m": (round(_distance_m(lat, lon, latitude, longitude))
                           if latitude is not None and longitude is not None else None),
        })
    return results


BRIGHTDATA_UNLOCKER_URL = "https://api.brightdata.com/request"
BRIGHTDATA_UNLOCKER_ZONE = "mcp_unlocker"


# Cap on bytes read from one fetched page. The body is streamed and reading stops here, so
# a huge or endless response cannot fill memory; callers slice the text further.
MAX_FETCH_BYTES = 2_000_000
_FETCH_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; research-bot/1.0)"}


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # is_global is False for ranges the other flags miss, such as 100.64.0.0/10 (carrier-grade
    # NAT, used by Tailscale) and 198.18.0.0/15.
    return not (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _public_address(url: str) -> str | None:
    """Resolve an http(s) URL's host once; return one of its addresses when every address is
    public, else None. Blocks SSRF to loopback/private/link-local/reserved ranges, including
    the cloud metadata endpoint at 169.254.169.254."""
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
    except Exception:
        return None
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses or not all(_is_public_ip(ip) for ip in addresses):
        return None
    return str(addresses[0])


def is_public_http_url(url: str) -> bool:
    """True only for http(s) URLs whose host resolves entirely to public IPs."""
    return _public_address(url) is not None


def _client() -> httpx.Client:
    """The HTTP client for page fetches (a seam: tests swap in a mock transport)."""
    return httpx.Client(timeout=10, follow_redirects=False)


def _get_pinned(url: str, headers: dict[str, str] | None = None) -> httpx.Response | None:
    """GET `url` from the address its host resolved to when checked, never a second lookup.

    Checking a name and then letting the HTTP library resolve it again lets a hostile DNS
    server answer "public" first and "127.0.0.1" second (DNS rebinding). Here the URL's host
    is replaced by the checked address; the Host header and the TLS server name keep the real
    name, so virtual hosting and certificate checks work as before. The body is read up to
    MAX_FETCH_BYTES. Returns None when the URL is not public or the fetch fails."""
    address = _public_address(url)
    if address is None:
        return None
    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    literal = f"[{address}]" if ":" in address else address
    port_suffix = f":{parsed.port}" if parsed.port else ""
    pinned_url = parsed._replace(netloc=literal + port_suffix).geturl()
    host_header = (f"[{hostname}]" if ":" in hostname else hostname) + port_suffix
    extensions = {"sni_hostname": hostname} if parsed.scheme == "https" and hostname != address else {}
    with _client() as client:
        request = client.build_request("GET", pinned_url, headers={**_FETCH_HEADERS, **(headers or {}),
                                                                   "Host": host_header}, extensions=extensions)
        response = client.send(request, stream=True)
        try:
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) >= MAX_FETCH_BYTES:
                    break
        finally:
            response.close()
    # iter_bytes already undid any gzip/br encoding, so drop that header from the copy.
    kept = [(k, v) for k, v in response.headers.items() if k.lower() != "content-encoding"]
    return httpx.Response(response.status_code, headers=kept, content=bytes(body[:MAX_FETCH_BYTES]),
                          request=httpx.Request("GET", url))


def fetch_html(url: str, max_bytes: int = 400_000) -> tuple[str, str]:
    """Fetch a page's raw HTML, keeping its links (fetch_page strips them).
    Returns (final_url, html), or ("", "") on any failure — callers treat that as
    "page unavailable", never as an error. Every hop of a redirect chain is
    checked against the same public-URL rule as fetch_page and fetched from the
    address that was checked, so a company site cannot bounce the fetch, or
    rebind its DNS, to an internal address."""
    current = url
    try:
        for _ in range(5):
            resp = _get_pinned(current, {"Accept": "text/html,application/xhtml+xml", "Accept-Language": "de,en;q=0.8"})
            if resp is None:
                logger.warning("fetch_html: refusing non-public or unsafe URL: %s", current)
                return "", ""
            if resp.is_redirect and resp.headers.get("location"):
                current = urljoin(current, resp.headers["location"])
                continue
            if resp.status_code != 200 or "html" not in resp.headers.get("content-type", "text/html"):
                return "", ""
            return current, resp.text[:max_bytes]
    except Exception as error:
        logger.debug("fetch_html failed for %s: %s", url, error)
    return "", ""


def fetch_page(url: str, max_chars: int = 3000) -> str:
    """
    Fetch a web page and return its content as markdown.
    Uses Bright Data Web Unlocker (bot-bypass) when BRIGHTDATA_API_TOKEN is set,
    falls back to plain httpx + HTML stripping.
    """
    if not is_public_http_url(url):
        logger.warning("fetch_page: refusing non-public or unsafe URL: %s", url)
        return ""
    from gcrm.config import BRIGHTDATA_API_TOKEN
    if BRIGHTDATA_API_TOKEN:
        try:
            resp = httpx.post(
                BRIGHTDATA_UNLOCKER_URL,
                headers={
                    "Authorization": f"Bearer {BRIGHTDATA_API_TOKEN}",
                    "Content-Type": "application/json",
                },
                json={
                    "zone": BRIGHTDATA_UNLOCKER_ZONE,
                    "url": url,
                    "format": "raw",
                    "data_format": "markdown",
                },
                timeout=30,
            )
            resp.raise_for_status()
            logger.debug("fetch_page (brightdata): %s — %d chars", url, len(resp.text))
            return resp.text[:max_chars]
        except Exception as error:
            logger.debug("brightdata fetch_page failed for %s: %s — falling back", url, error)

    # Fallback: plain httpx with HTML stripping. Redirects must be followed
    # explicitly so every destination gets the same SSRF validation as the URL
    # supplied by the caller.
    import re
    try:
        current_url = url
        for _ in range(5):
            resp = _get_pinned(current_url)
            if resp is None:
                logger.warning("fetch_page: refusing unsafe URL or redirect target: %s", current_url)
                return ""
            if not resp.is_redirect:
                break
            location = resp.headers.get("location")
            if not location:
                logger.warning("fetch_page: redirect without location from %s", current_url)
                return ""
            current_url = urljoin(current_url, location)
        else:
            logger.warning("fetch_page: too many redirects from %s", url)
            return ""
        resp.raise_for_status()
        html = resp.text
        html = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<[^>]+>', ' ', html)
        text = re.sub(r'\s+', ' ', text).strip()
        return text[:max_chars]
    except Exception as error:
        logger.debug("fetch_page failed for %s: %s", url, error)
        return ""


def web_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search the web using DuckDuckGo. No API key required.
    Returns list of dicts with: title, url, snippet.

    Backed by `ddgs`. Its predecessor `duckduckgo-search` still imports and still
    returns an empty list for every query rather than raising, which made this
    look like "no results on the web" instead of a broken dependency — so the
    agents degraded silently. Keep the failure loud if this is ever swapped again.
    """
    from gcrm.tools.costs import record_search
    record_search(1)
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        logger.info("web_search: %d results for '%s'", len(results), query)
        return [{"title": entry.get("title", ""), "url": entry.get("href", ""), "snippet": entry.get("body", "")} for entry in results]
    except Exception as error:
        logger.warning("web_search failed for '%s': %s", query, error)
        return []


NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_UA = "engcrm-city-normalizer/1.0 (+https://engcrm.christopherrehm.de)"
_PLACE_TYPES = {"city", "town", "village", "municipality", "administrative"}


def normalize_city(name: str, country: str = "DE", limit: int = 4) -> list[dict]:
    """
    Canonicalize a city name via Nominatim (OpenStreetMap) — free, no API key.
    Expands variants ('Landsberg' -> 'Landsberg am Lech'), fixes umlauts
    ('Munchen' -> 'München'), and returns [] for a name it can't place (likely a
    typo). Each candidate is {name, state, type}, best match first.
    """
    name = (name or "").strip()
    if not name:
        return []
    try:
        resp = httpx.get(
            NOMINATIM_URL,
            params={
                "q": name,
                "countrycodes": country.lower(),
                "format": "jsonv2",
                "limit": limit,
                "addressdetails": 1,
            },
            headers={"User-Agent": NOMINATIM_UA},
            timeout=10,
        )
        resp.raise_for_status()
        rows = resp.json()
    except Exception as error:
        logger.warning("normalize_city failed for %r: %s", name, error)
        return []

    candidates: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if row.get("addresstype") not in _PLACE_TYPES:
            continue
        address = row.get("address", {})
        canonical = (
            address.get("city") or address.get("town") or address.get("village")
            or address.get("municipality") or row.get("name", "")
        )
        if not canonical or canonical.lower() in seen:
            continue
        seen.add(canonical.lower())
        candidates.append({
            "name": canonical,
            "state": address.get("state", ""),
            "type": row.get("addresstype", ""),
        })
    return candidates


def reverse_geocode(lat: float, lon: float) -> dict | None:
    """Resolve a lat/lon to the enclosing city via Nominatim reverse geocoding
    (OSM, free, no key). Returns {name, country, state} or None if the point
    doesn't resolve to a city/town/village (e.g. open countryside) — callers
    treat that as "no city association" rather than an error."""
    try:
        resp = httpx.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": lat, "lon": lon, "format": "jsonv2", "addressdetails": 1, "zoom": 10},
            headers={"User-Agent": NOMINATIM_UA},
            timeout=10,
        )
        resp.raise_for_status()
        row = resp.json()
    except Exception as error:
        logger.warning("reverse_geocode failed for %s,%s: %s", lat, lon, error)
        return None
    address = row.get("address", {})
    name = address.get("city") or address.get("town") or address.get("village") or address.get("municipality")
    if not name:
        return None
    return {
        "name": name,
        "country": (address.get("country_code") or "").upper(),
        "state": address.get("state", ""),
    }


def geocode(query: str, country: str = "DE") -> tuple[float, float] | None:
    """Geocode a free-text address (or business name + city) via Nominatim (OSM,
    free, no key). Returns (latitude, longitude), or None if not found. Callers
    must rate-limit to ~1 request/second per Nominatim's usage policy."""
    query = (query or "").strip()
    if not query:
        return None
    try:
        resp = httpx.get(
            NOMINATIM_URL,
            params={"q": query, "countrycodes": country.lower(), "format": "jsonv2", "limit": 1},
            headers={"User-Agent": NOMINATIM_UA},
            timeout=10,
        )
        resp.raise_for_status()
        rows = resp.json()
    except Exception as error:
        logger.warning("geocode failed for %r: %s", query, error)
        return None
    if not rows:
        return None
    try:
        return float(rows[0]["lat"]), float(rows[0]["lon"])
    except (KeyError, ValueError, TypeError):
        return None
