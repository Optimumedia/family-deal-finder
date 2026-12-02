"""A photo for hotels no source gave one: the hotel's own website's preview image (og:image /
twitter:image), the picture the hotel itself publishes for link previews.

The website comes from the Google Places answer cached by ratings.py (websiteUri). Pages are read with
the polite, robots.txt-aware session; results (misses too) are cached in data/photo_cache.json and
retried after `refresh_days`. At most `budget` sites are read per run. Offline runs use the cache only.
"""
from __future__ import annotations

import html
import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urljoin

from . import ratings, validate
from .http import Blocked, PoliteSession

log = logging.getLogger(__name__)
DEFAULTS = {"enabled": True, "budget": 40, "refresh_days": 30, "cache": "data/photo_cache.json"}
_META = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR = re.compile(r'([a-zA-Z:_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
_KEYS = ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src")
_SKIP = re.compile(r"logo|favicon|icon|placeholder|default|blank|sprite", re.I)   # in the file name
_SKIP_DIR = re.compile(r"logo|favicon|icon", re.I)                                  # anywhere in the path


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("photos") or {})}


def preview_image(page: str, base: str) -> str | None:
    """The page's og:image (or twitter:image) as an absolute https URL; None for logos and icons."""
    found = {}
    for tag in _META.findall(page or ""):
        a = {k.lower(): html.unescape(v1 or v2) for k, v1, v2 in _ATTR.findall(tag)}
        key = (a.get("property") or a.get("name") or "").lower()
        if key in _KEYS and a.get("content", "").strip():
            found.setdefault(key, a["content"].strip())
    for k in _KEYS:
        if k in found:
            url = urljoin(base, found[k])
            if url.startswith("http://"):
                url = "https://" + url[len("http://"):]
            path = url.split("://", 1)[-1].split("?", 1)[0]
            if _SKIP.search(path.rsplit("/", 1)[-1]) or _SKIP_DIR.search(path.split("/", 1)[-1])                     or validate.bad_image({"image": url}):
                return None
            return url
    return None


_PHOTO_TYPES = ("image/jpeg", "image/webp", "image/avif")   # PNG previews are nearly always logo cards


def is_photo(session: PoliteSession, url: str) -> bool:
    """The URL really serves a photo (robots.txt permitting): JPEG/WebP/AVIF, not HTML or a PNG card."""
    try:
        if not session._allowed(url):
            return False
        r = session.s.get(url, timeout=session.timeout, stream=True)
        ok = r.ok and r.headers.get("Content-Type", "").split(";")[0].strip().lower() in _PHOTO_TYPES
        r.close()
        return ok
    except Exception:
        return False


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def apply(hotels: dict[str, dict], need: set[str], cfg: dict, today: date, offline: bool = False,
          session: PoliteSession | None = None, check=None) -> dict:
    """Set hotel["image"] for hotels in `need` from their website's preview image. Returns stats."""
    st = settings(cfg)
    stats = {"read": 0, "found": 0, "from_cache": 0}
    if not st["enabled"] or not need:
        return stats
    path = Path(st["cache"])
    cache, sites = _load(path), ratings.websites(cfg)
    stale = (today - timedelta(days=st["refresh_days"])).isoformat()
    todo = []
    for hid in sorted(need):
        site, c = sites.get(hid), cache.get(hid)
        if not site or hid not in hotels:
            continue
        if c and c.get("site") == site and (c.get("image") or c.get("checked", "") >= stale):
            if c.get("image"):
                hotels[hid]["image"] = c["image"]
                stats["from_cache"] += 1
            continue
        todo.append((hid, site))
    if todo and not offline:
        s = session or PoliteSession(3, 2, 20)
        for hid, site in todo[: st["budget"]]:
            try:
                img = preview_image(s.get(site), site)
                if img and not (check or is_photo)(s, img):
                    img = None
            except Blocked as e:
                log.info("photos: %s refused (%s)", site, e)
                img = None
            except Exception as e:                       # one bad site never stops the run
                log.warning("photos: %s failed: %s", site, e)
                continue
            stats["read"] += 1
            cache[hid] = {"site": site, "image": img, "checked": today.isoformat()}
            if img:
                hotels[hid]["image"] = img
                stats["found"] += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("photos: %d hotel sites read (%d photos), %d from cache", stats["read"], stats["found"],
             stats["from_cache"])
    return stats
