"""
net.py — every network request the app makes goes through here.

Two kinds of request:

* API calls to fixed, hard-coded HTTPS hosts (Chorus Encore, RhythmVerse,
  YARG Charts, MusicBrainz, ...). These use SESSION directly.

* Fetches of URLs that a third-party API *told us* to fetch: download links,
  album art, audio previews. Those URLs are untrusted input. A hostile or
  compromised listing could point one at file://, at the user's router, or
  at a cloud metadata endpoint, or serve an endless body. safe_get() and the
  helpers built on it refuse anything that is not plain http(s) to a public
  address, re-check every redirect hop, and enforce a byte cap.

Known limit: the address check resolves the name, then requests resolves it
again to connect, so a DNS-rebinding server could in theory answer
differently the second time. The responses are only ever treated as data
(type-checked chart files and images), never executed, so the residual risk
is a blind GET.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import REPO_URL, __version__

log = logging.getLogger("lgts.net")

UA = f"LemmeGetThatSong/{__version__} ({REPO_URL})"
# Some file hosts (Google Drive in particular) refuse non-browser agents on
# the actual file download.
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) "
              "Gecko/20100101 Firefox/140.0")

MAX_REDIRECTS = 5
MAX_CHART_BYTES = 2 * 1024 ** 3      # 2 GB: generous for full-album charts
MAX_IMAGE_BYTES = 10 * 1024 ** 2
MAX_PREVIEW_BYTES = 10 * 1024 ** 2
MAX_API_BYTES = 20 * 1024 ** 2


class UnsafeURL(ValueError):
    """The URL is not something this app will fetch or open."""


class TooLarge(IOError):
    """The response body exceeded its byte cap."""


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    retry = Retry(total=2, backoff_factor=0.5,
                  status_forcelist=[429, 500, 502, 503, 504])
    s.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=10))
    s.mount("http://", HTTPAdapter(max_retries=retry))
    return s


SESSION = make_session()


def _host_is_public(host: str, port: int) -> bool:
    """True only if every address the name resolves to is globally routable."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            return False
        if not addr.is_global:
            return False
    return True


def check_url(url: str, *, https_only: bool = False, resolve: bool = True) -> str:
    """Return `url` if it is safe to fetch, otherwise raise UnsafeURL."""
    if not isinstance(url, str) or len(url) > 4096:
        raise UnsafeURL("missing or oversized URL")
    # Characters that URL parsers disagree about ("http://good\\@evil/").
    if any(ch <= " " or ch in "\\\x7f" for ch in url):
        raise UnsafeURL("URL contains whitespace, control or backslash characters")
    try:
        parts = urlparse(url)
        port = parts.port
    except ValueError:
        raise UnsafeURL("malformed URL")
    allowed = ("https",) if https_only else ("https", "http")
    if parts.scheme not in allowed:
        raise UnsafeURL(f"scheme not allowed: {parts.scheme or '(none)'}")
    if not parts.hostname:
        raise UnsafeURL("URL has no host")
    if parts.username or parts.password:
        raise UnsafeURL("URLs with embedded credentials are not allowed")
    if resolve and not _host_is_public(
            parts.hostname, port or (443 if parts.scheme == "https" else 80)):
        raise UnsafeURL(f"host is not a public address: {parts.hostname}")
    return url


def is_web_url(url: str) -> bool:
    """Cheap syntactic check for 'is this an http(s) link' (no DNS)."""
    try:
        check_url(url, resolve=False)
        return True
    except UnsafeURL:
        return False


def safe_get(url: str, *, headers: dict | None = None, timeout: float = 30,
             stream: bool = False, https_only: bool = False) -> requests.Response:
    """
    GET an untrusted URL. Redirects are followed by hand so that each hop is
    validated; requests' own redirect handling would happily follow a public
    URL to http://127.0.0.1/.
    """
    for _ in range(MAX_REDIRECTS + 1):
        check_url(url, https_only=https_only)
        r = SESSION.get(url, headers=headers, timeout=timeout,
                        stream=stream, allow_redirects=False)
        if r.is_redirect or r.is_permanent_redirect:
            target = r.headers.get("Location", "")
            r.close()
            if not target:
                raise UnsafeURL("redirect without a Location header")
            url = urljoin(url, target)
            continue
        return r
    raise UnsafeURL("too many redirects")


def read_capped(r: requests.Response, max_bytes: int) -> bytes:
    """Read a streamed response body, refusing to go past max_bytes."""
    declared = r.headers.get("Content-Length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise TooLarge(f"response is larger than {max_bytes:,} bytes")
    buf = bytearray()
    for chunk in r.iter_content(chunk_size=64 * 1024):
        buf += chunk
        if len(buf) > max_bytes:
            raise TooLarge(f"response is larger than {max_bytes:,} bytes")
    return bytes(buf)


def fetch_bytes(url: str, max_bytes: int, *, timeout: float = 15,
                https_only: bool = False) -> bytes:
    """GET an untrusted URL fully into memory, with a hard size cap."""
    r = safe_get(url, timeout=timeout, stream=True, https_only=https_only)
    try:
        if r.status_code != 200:
            raise IOError(f"HTTP {r.status_code}")
        return read_capped(r, max_bytes)
    finally:
        r.close()


def api_json(method: str, url: str, *, ok=(200,), timeout: float = 10, **kw):
    """Call one of the hard-coded API hosts and decode a size-capped JSON body."""
    r = SESSION.request(method, url, timeout=timeout, stream=True, **kw)
    try:
        if r.status_code not in ok:
            return None
        import json
        return json.loads(read_capped(r, MAX_API_BYTES))
    finally:
        r.close()


def api_text(method: str, url: str, *, timeout: float = 10, **kw) -> str | None:
    r = SESSION.request(method, url, timeout=timeout, stream=True, **kw)
    try:
        if r.status_code != 200:
            return None
        return read_capped(r, MAX_API_BYTES).decode("utf-8", "replace")
    finally:
        r.close()
