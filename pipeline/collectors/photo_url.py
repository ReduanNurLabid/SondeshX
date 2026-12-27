"""
The publisher's plain photo instead of its share picture.

Newspapers add a logo strip (sometimes an advert) to the picture meant for social media.
The same photo without it is on their own site under a slightly different address. The
photo still belongs to them: the site and the Reels name the outlet next to it.
"""
import re
from typing import List, Optional
from urllib.parse import urlparse

import requests

from pipeline.config import DEFAULT_HEADERS

MAX_BYTES = 800_000          # larger originals would slow the site down
HEAVY_BYTES = 3_000_000      # accepted only when the outlet has no lighter clean copy
STYLE = re.compile(r"/styles/[^/]+/public/")
# Clean smaller sizes each outlet offers, for when the original file is too heavy (PNG photos
# often are): the largest first.
MEDIUM = {"www.tbsnews.net": ("very_big_1", "big_3"), "www.thedailystar.net": ("big_1",)}


def original_photo(url: str) -> str:
    """The full-size photo without a strip; unchanged when the outlet has no known rule."""
    host = urlparse(url).netloc
    if host in MEDIUM:
        return STYLE.sub("/", url)
    if host == "media.prothomalo.com":
        return url.split("?")[0] + "?w=1200&auto=format%2Ccompress"
    if host == "ichef.bbci.co.uk":
        return url.replace("/ace/branded_news/", "/ace/standard/")
    return url


def _options(url: str) -> List[str]:
    options = [original_photo(url)]
    if STYLE.search(url):
        options += [STYLE.sub(f"/styles/{size}/public/", url) for size in MEDIUM.get(urlparse(url).netloc, ())]
    if "/ace/standard/1200/" in options[0]:
        options.append(options[0].replace("/1200/", "/800/", 1))
    return options


def _loads(url: str, limit: int = MAX_BYTES) -> bool:
    try:
        r = requests.get(url, headers=DEFAULT_HEADERS, timeout=10, stream=True)
        try:
            return (r.status_code == 200 and (r.headers.get("content-type") or "").startswith("image/")
                    and int(r.headers.get("content-length") or 0) <= limit)
        finally:
            r.close()
    except (requests.RequestException, ValueError):
        return False


def site_photo(url: Optional[str]) -> Optional[str]:
    """The clean photo for the site, checked to load: a light one if there is, else a heavier one.
    The given address, with its logo strip, only if no clean photo loads."""
    if not url or original_photo(url) == url:
        return url
    options = _options(url)
    return next((u for limit in (MAX_BYTES, HEAVY_BYTES) for u in options if _loads(u, limit)), url)
