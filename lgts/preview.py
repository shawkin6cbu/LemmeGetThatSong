"""
preview.py — 30-second song previews.

Looks the track up on Deezer (MP3, playable in-app through pygame) and falls
back to iTunes (M4A, which pygame cannot decode, so it is offered as an
"open in browser" link). pygame is optional and only loaded on first use.
"""

from __future__ import annotations

import io
import logging
import threading
from dataclasses import dataclass

from . import net
from .files import norm

log = logging.getLogger("lgts.preview")

DEEZER_API = "https://api.deezer.com/search"
ITUNES_API = "https://itunes.apple.com/search"


@dataclass
class Preview:
    url: str
    source: str          # deezer | itunes
    playable: bool       # can we play it in-process?
    title: str = ""
    artist: str = ""


_cache: dict[tuple[str, str], Preview | None] = {}
_lock = threading.Lock()
_mixer = None            # None = not tried yet, False = unavailable
_volume = 0.7


def set_volume(level: float) -> None:
    """Preview loudness, 0.0 to 1.0. Applies immediately if something plays."""
    global _volume
    _volume = max(0.0, min(float(level), 1.0))
    if _mixer:
        try:
            _mixer.set_volume(_volume)
        except Exception:
            pass


def _audio():
    """pygame.mixer.music, or None. Initialised lazily and only once."""
    global _mixer
    with _lock:
        if _mixer is None:
            try:
                import os
                os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
                import pygame
                pygame.mixer.init()
                _mixer = pygame.mixer.music
            except Exception as e:           # pygame missing or no audio device
                log.info("In-app preview playback unavailable: %s", e)
                _mixer = False
        return _mixer or None


def lookup(artist: str, title: str) -> Preview | None:
    """Find a 30s preview. Returns None if nothing matches."""
    key = (artist.casefold().strip(), title.casefold().strip())
    with _lock:
        if key in _cache:
            return _cache[key]
    result = _deezer(artist, title) or _itunes(artist, title)
    with _lock:
        _cache[key] = result
    return result


def _deezer(artist: str, title: str) -> Preview | None:
    """
    Deezer's strict artist:"…" track:"…" search misses many songs it does
    have, so search loosely and pick the best match ourselves.
    """
    try:
        j = net.api_json("GET", DEEZER_API, timeout=8, params={
            "q": f"{artist} {title}", "limit": 15})
        want_a, want_t = norm(artist), norm(title)
        best, best_score = None, 0
        for t in (j or {}).get("data") or []:
            if not isinstance(t, dict):
                continue
            url = t.get("preview")
            if not isinstance(url, str) or not url.startswith("https://"):
                continue
            who = t.get("artist") if isinstance(t.get("artist"), dict) else {}
            got_a, got_t = norm(str(who.get("name", ""))), norm(str(t.get("title", "")))
            if not got_a or not got_t:
                continue
            # Same artist is required; then the closer the title the better,
            # so the studio track beats "(Live)" and tribute-band covers.
            if not (got_a == want_a or got_a in want_a or want_a in got_a):
                continue
            score = (3 if got_t == want_t else
                     2 if got_t.startswith(want_t) or want_t.startswith(got_t) else
                     1 if want_t in got_t or got_t in want_t else 0)
            if score > best_score:
                best_score = score
                best = Preview(url, "deezer", True, str(t.get("title", ""))[:200],
                               str(who.get("name", ""))[:200])
        return best
    except Exception as e:
        log.debug("Deezer preview lookup failed: %s", e)
        return None


def _itunes(artist: str, title: str) -> Preview | None:
    try:
        j = net.api_json("GET", ITUNES_API, timeout=8, params={
            "term": f"{artist} {title}", "media": "music", "limit": 1})
        res = (j or {}).get("results") or []
        t = res[0] if res and isinstance(res[0], dict) else {}
        url = t.get("previewUrl")
        if not isinstance(url, str) or not url.startswith("https://"):
            return None
        return Preview(url, "itunes", False, str(t.get("trackName", ""))[:200],
                       str(t.get("artistName", ""))[:200])
    except Exception as e:
        log.debug("iTunes preview lookup failed: %s", e)
        return None


def play(p: Preview) -> bool:
    """Download (HTTPS only, size-capped) and play. False if unsupported."""
    music = _audio() if p.playable else None
    if not music:
        return False
    try:
        data = net.fetch_bytes(p.url, net.MAX_PREVIEW_BYTES, https_only=True)
        # Only hand the decoder something that at least looks like an MP3.
        if not (data[:3] == b"ID3" or (len(data) > 2 and data[0] == 0xFF
                                       and data[1] & 0xE0 == 0xE0)):
            return False
        music.stop()
        music.load(io.BytesIO(data))
        music.set_volume(_volume)
        music.play()
        return True
    except Exception as e:
        log.warning("Preview playback failed: %s", e)
        return False


def stop() -> None:
    if _mixer:
        try:
            _mixer.stop()
        except Exception:
            pass


def is_playing() -> bool:
    try:
        return bool(_mixer and _mixer.get_busy())
    except Exception:
        return False
