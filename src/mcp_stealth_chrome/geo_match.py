"""Where a proxy's exit IP is, and the identity fields that agree with it (identity_pin geo_match).

One HTTPS request to an IP-geolocation service, sent through the same proxy the browser uses, so
the answer describes the address sites see. The service is a third party: the tool result names
it. Nothing here guesses: a lookup that fails, or answers without a valid timezone, sets nothing.
"""

from __future__ import annotations

import json
import os
import re
import time
import functools
from typing import Any, Optional
from zoneinfo import ZoneInfo, available_timezones

from .helpers import mask_url

# The service, named in every result. MCP_STEALTH_GEOIP_URL points the tests at a local server.
SERVICE = "ipinfo.io"
_DEFAULT_URL = "https://ipinfo.io/json"
TIMEOUT = 15.0

# The language a browser in that country most often asks for first. A country missing here
# gets no language change, and the result says so: a wrong guess is worse than none.
_COUNTRY_LANGUAGE = {
    "AE": "ar-AE", "AR": "es-AR", "AT": "de-AT", "AU": "en-AU", "BD": "bn-BD", "BE": "nl-BE",
    "BG": "bg-BG", "BR": "pt-BR", "CA": "en-CA", "CH": "de-CH", "CL": "es-CL", "CN": "zh-CN",
    "CO": "es-CO", "CZ": "cs-CZ", "DE": "de-DE", "DK": "da-DK", "EG": "ar-EG", "ES": "es-ES",
    "FI": "fi-FI", "FR": "fr-FR", "GB": "en-GB", "GR": "el-GR", "HK": "zh-HK", "HU": "hu-HU",
    "ID": "id-ID", "IE": "en-IE", "IL": "he-IL", "IN": "en-IN", "IT": "it-IT", "JP": "ja-JP",
    "KR": "ko-KR", "MX": "es-MX", "MY": "ms-MY", "NG": "en-NG", "NL": "nl-NL", "NO": "nb-NO",
    "NZ": "en-NZ", "PE": "es-PE", "PH": "en-PH", "PK": "en-PK", "PL": "pl-PL", "PT": "pt-PT",
    "RO": "ro-RO", "RU": "ru-RU", "SA": "ar-SA", "SE": "sv-SE", "SG": "en-SG", "TH": "th-TH",
    "TR": "tr-TR", "TW": "zh-TW", "UA": "uk-UA", "US": "en-US", "VN": "vi-VN", "ZA": "en-ZA",
}

# Geolocation fields as identity_pin stores them: "lat,lon" or "lat,lon,accuracy_m".
_GEO = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*(?:,\s*(\d+(?:\.\d+)?)\s*)?$")
DEFAULT_ACCURACY = 100.0


_ZONE_SHAPE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")


@functools.lru_cache(maxsize=1)
def _have_zone_database() -> bool:
    return bool(available_timezones())


def valid_timezone(name: str) -> bool:
    """An IANA zone name. Where Python has no zone database (Windows without the tzdata package,
    which the Windows install depends on) only the shape of the name can be checked."""
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return not _have_zone_database() and bool(_ZONE_SHAPE.match(name or ""))


class GeoLookupFailed(RuntimeError):
    """The lookup did not give an answer that can be used; nothing was set."""


def parse_geolocation(value: str) -> tuple[float, float, float]:
    """(latitude, longitude, accuracy) from "lat,lon[,accuracy]". Raises ValueError."""
    found = _GEO.match(str(value or ""))
    if not found:
        raise ValueError(f"geolocation must read 'lat,lon' or 'lat,lon,accuracy_m', not {value!r}")
    lat, lon = float(found.group(1)), float(found.group(2))
    accuracy = float(found.group(3)) if found.group(3) else DEFAULT_ACCURACY
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"geolocation {value!r} is outside -90..90, -180..180")
    if accuracy <= 0:
        raise ValueError("geolocation accuracy must be more than 0 metres")
    return lat, lon, accuracy


def accept_language_for(country: str) -> Optional[str]:
    """The language list a browser in this country sends, ending in English as most do, or None."""
    tag = _COUNTRY_LANGUAGE.get((country or "").upper())
    if not tag:
        return None
    base = tag.split("-")[0]
    tags = [tag, base] + ([] if base == "en" else ["en-US", "en"])
    return ",".join(dict.fromkeys(tags))


def single_exit(proxy: Optional[str]) -> Optional[str]:
    """Why this proxy has no single exit to look up, or None. A pool (a|b) and a {session} token
    give each launch another address, so one lookup would describe only one of them."""
    if proxy and "|" in proxy:
        return "the proxy is a pool (a|b), so each launch may leave from another address"
    if proxy and "{session}" in proxy:
        return "the proxy carries a {session} token, so each launch gets another address"
    return None


async def lookup(proxy: Optional[str], *, timeout: float = TIMEOUT) -> dict[str, Any]:
    """Ask the service where the exit IP is, through `proxy` (the machine's own address when
    None). Returns {ip, country, city, region, timezone, loc, service, via, looked_up_at}.
    Raises GeoLookupFailed with a reason in which proxy credentials are masked."""
    url = os.environ.get("MCP_STEALTH_GEOIP_URL") or _DEFAULT_URL
    try:
        from curl_cffi.requests import AsyncSession
    except ImportError as e:  # a core dependency; only a broken install lands here
        raise GeoLookupFailed(f"curl_cffi is not importable ({e})") from None
    kw: dict[str, Any] = {"timeout": timeout, "headers": {"Accept": "application/json"}}
    if proxy:
        kw["proxies"] = {"http": proxy, "https": proxy}
    try:
        async with AsyncSession(impersonate="chrome") as session:
            response = await session.get(url, **kw)
    except Exception as e:
        text = str(e)
        if proxy:
            text = text.replace(proxy, mask_url(proxy))
        raise GeoLookupFailed(f"the request to {SERVICE} failed: {_mask_userinfo(text)}") from None
    if response.status_code != 200:
        raise GeoLookupFailed(f"{SERVICE} answered HTTP {response.status_code}")
    try:
        data = json.loads(response.text)
    except ValueError:
        raise GeoLookupFailed(f"{SERVICE} did not answer with JSON") from None
    if not isinstance(data, dict):
        raise GeoLookupFailed(f"{SERVICE} answered with something other than an object")
    zone = str(data.get("timezone") or "").strip()
    if not valid_timezone(zone):
        raise GeoLookupFailed(f"{SERVICE} gave no usable timezone ({zone or 'none'})")
    return {
        "ip": str(data.get("ip") or ""),
        "country": str(data.get("country") or "").upper(),
        "city": str(data.get("city") or ""),
        "region": str(data.get("region") or ""),
        "timezone": zone,
        "loc": str(data.get("loc") or ""),
        "service": SERVICE,
        "via": "proxy" if proxy else "this machine's own connection (no proxy)",
        "looked_up_at": int(time.time()),
    }


def _mask_userinfo(text: str) -> str:
    """Hide user:pass@ in any URL an error message quotes."""
    return re.sub(r"(\b[a-z][a-z0-9+.-]*://)[^/\s@]+@", r"\1***@", text, flags=re.I)


def fields_from(geo: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """The fingerprint fields a lookup supports, and notes on what it could not set."""
    fields = {"timezone": geo["timezone"]}
    notes: list[str] = []
    language = accept_language_for(geo.get("country") or "")
    if language:
        fields["accept_language"] = language
    else:
        notes.append(f"no language is known for country {geo.get('country') or '?'!r}, so the "
                     f"language was left as it was; pass fingerprint={{'accept_language': ...}}")
    try:
        lat, lon, _ = parse_geolocation(geo.get("loc") or "")
        fields["geolocation"] = f"{lat},{lon},{int(DEFAULT_ACCURACY)}"
    except ValueError:
        notes.append(f"{SERVICE} gave no coordinates, so geolocation was left as it was")
    return fields, notes
