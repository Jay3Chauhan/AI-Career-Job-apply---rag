"""Location helpers shared by discovery filtering and form answers."""

from __future__ import annotations

import re

INDIA_PLACES = (
    "india", "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "navi mumbai", "thane",
    "delhi", "new delhi", "ncr", "gurgaon", "gurugram", "noida", "chennai", "kolkata",
    "ahmedabad", "surat", "vadodara", "gandhinagar", "jaipur", "kochi", "cochin",
    "trivandrum", "thiruvananthapuram", "coimbatore", "indore", "chandigarh", "mohali",
    "bhubaneswar", "nagpur", "lucknow", "mysore", "mysuru", "visakhapatnam", "goa",
)
APAC_REMOTE = ("apac", "asia", "anywhere", "worldwide", "global")
FOREIGN_HINTS = (
    "united states", "usa", "u.s.", ", us", "us-", "us remote", "remote - us", "remote, us",
    "canada", "united kingdom", "uk", "london", "ireland", "dublin", "germany", "berlin",
    "france", "paris", "netherlands", "amsterdam", "spain", "poland", "brazil", "mexico",
    "australia", "sydney", "singapore", "japan", "tokyo", "seoul", "new york", "san francisco",
    "seattle", "chicago", "austin", "boston", "toronto", "vancouver", "nyc", "sf bay",
    "emea", "europe", "latam", "israel", "tel aviv", "dubai", "uae",
)
_WORD = re.compile(r"[a-z]+")
_REMOTE_NEUTRAL = {
    "remote", "global", "globally", "worldwide", "anywhere", "apac", "asia", "india", "fully",
    "first", "friendly", "hybrid", "or", "and", "in", "from", "the", "work", "home", "wfh",
    "office", "based", "location", "locations", "flexible", "distributed", "team", "only",
}
_TITLE_FOREIGN_RE = re.compile(
    r"\b(toronto|vancouver|montreal|ontario|canada|london|dublin|berlin|paris|amsterdam|madrid|"
    r"warsaw|krakow|lisbon|munich|zurich|stockholm|copenhagen|singapore|sydney|melbourne|tokyo|"
    r"seoul|new york|nyc|san francisco|seattle|austin|boston|chicago|denver|atlanta|los angeles|"
    r"usa|u\.s\.|united states|united kingdom|emea|latam|americas|europe|mexico|brazil|"
    r"sao paulo|tel aviv|dubai|us only|us-based|uk-based)\b",
    re.I,
)


def is_india(location: str) -> bool:
    loc = (location or "").lower()
    return any(p in loc for p in INDIA_PLACES)


def is_remote(location: str) -> bool:
    return "remote" in (location or "").lower()


def title_names_foreign_place(title: str) -> bool:
    """Titles like 'AI Support Engineer - Toronto' pin the role abroad even when location says Remote."""
    t = title or ""
    return bool(_TITLE_FOREIGN_RE.search(t)) and not is_india(t.lower())


def location_fit(location: str) -> float:
    """1.0 India/India-remote, 0.7 global remote, 0.5 unknown, 0.0 clearly foreign."""
    loc = (location or "").lower().strip()
    if not loc:
        return 0.5
    if is_india(loc):
        return 1.0
    foreign = any(h in loc for h in FOREIGN_HINTS)
    if is_remote(loc) and not foreign:
        # "Ontario - Remote", "Remote, Americas": remote but restricted to some other region.
        extra = [w for w in _WORD.findall(loc) if w not in _REMOTE_NEUTRAL]
        return 0.3 if extra else 0.7
    if any(h in loc for h in APAC_REMOTE) and not foreign:
        return 0.6
    if foreign:
        return 0.0
    return 0.3
