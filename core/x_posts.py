"""Read one public X post through X's own oEmbed endpoint: no login, no credential to renew.

x.com serves a bare "enable JavaScript" notice to non-browser clients. The oEmbed endpoint
(what websites use to embed a post) returns the post text, author and date as JSON. It does
not return images, replies or threads; a post that is only media yields no text.
"""
import html
import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import aiohttp

from core.web_fetcher import read_capped

OEMBED_URL = "https://publish.x.com/oembed"
MAX_OEMBED_BYTES = 256 * 1024
X_HOSTS = {"x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_STATUS_PATH = re.compile(r"^/(?P<user>[A-Za-z0-9_]{1,15}|i(?:/web)?)/status(?:es)?/(?P<id>\d{1,25})(?:/|$)")
_MEDIA_LINK = re.compile(r"<a [^>]*>\s*pic\.(?:twitter|x)\.com/\S+?\s*</a>", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class XPost:
    url: str
    author: str
    handle: str
    date: str
    text: str
    has_media: bool


def canonical_status_url(url: str) -> str | None:
    """https://x.com/<user>/status/<id> for an X/Twitter post link, else None."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in X_HOSTS:
        return None
    match = _STATUS_PATH.match(parsed.path)
    if not match:
        return None
    return f"https://x.com/{match['user']}/status/{match['id']}"


def parse_oembed(payload: dict, url: str) -> XPost:
    markup = payload.get("html")
    if not isinstance(markup, str):
        raise ValueError("oEmbed 没有返回帖子内容")
    paragraph = re.search(r"<p\b[^>]*>(.*?)</p>", markup, re.DOTALL | re.IGNORECASE)
    body = paragraph.group(1) if paragraph else ""
    has_media = bool(_MEDIA_LINK.search(body))
    body = _MEDIA_LINK.sub("", body)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
    handle_match = re.search(r"\(@([A-Za-z0-9_]{1,15})\)", markup)
    date_match = re.search(r"<a [^>]*>([^<]{4,40})</a>\s*</blockquote>", markup)
    return XPost(
        url=url,
        author=str(payload.get("author_name") or "").strip(),
        handle=handle_match.group(1) if handle_match else "",
        date=html.unescape(date_match.group(1)).strip() if date_match else "",
        text=text,
        has_media=has_media,
    )


async def fetch_x_post(url: str) -> XPost:
    """Fetch one post from the fixed oEmbed host; bounded size and time, no redirects."""
    canonical = canonical_status_url(url)
    if canonical is None:
        raise ValueError("不是 X 帖子链接")
    params = {"url": canonical, "omit_script": "1", "dnt": "true"}
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(OEMBED_URL, params=params, allow_redirects=False) as response:
            response.raise_for_status()
            content = await read_capped(response, MAX_OEMBED_BYTES)
    if len(content) > MAX_OEMBED_BYTES:
        raise RuntimeError("oEmbed 响应超过大小限制")
    payload = json.loads(content.decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("oEmbed 响应格式无效")
    return parse_oembed(payload, canonical)
