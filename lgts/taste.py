"""
taste.py — recommendations from what you download.

Download history -> MusicBrainz tags -> TF-IDF taste vector -> similar
artists (ListenBrainz + MusicBrainz), scored by cosine similarity.

Privacy: this sends the names of artists you download to musicbrainz.org
and listenbrainz.org. It can be switched off in Settings, in which case
nothing here touches the network.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import defaultdict

from . import files, net

log = logging.getLogger("lgts.taste")

MB_BASE = "https://musicbrainz.org/ws/2"
LB_BASE = "https://api.listenbrainz.org/1"
SESSION = net.SESSION
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9/-]+$")

IGNORE_TAGS = frozenset({
    "seen live", "favorites", "favourite", "favorite", "my favorite",
    "check out", "todo", "to listen", "spotify", "awesome",
})

GENERIC_TAGS = frozenset({
    "rock", "metal", "alternative", "indie", "electronic", "pop",
    "american", "british", "canadian", "australian", "male vocalists",
    "female vocalists", "singer-songwriter",
})


class TasteEngine:
    """
    Personal music taste profiler.
    - Tracks download history per artist
    - Resolves artists → MusicBrainz IDs → tags
    - Builds TF-IDF weighted taste vector
    - Discovers similar artists via ListenBrainz + MB tag search
    - Scores candidates against taste vector (cosine similarity)
    """

    def __init__(self):
        self.path = os.path.join(files.CONFIG_DIR, "taste.json")
        self.enabled = True
        self._mb_lock = threading.Lock()
        self._busy = threading.Lock()
        self._last_mb = 0.0

        # Persisted state
        self.downloads: dict[str, int] = {}          # artist_lower → count
        self.mbids: dict[str, str] = {}              # artist_lower → mbid
        self.artist_tags: dict[str, dict] = {}       # artist_lower → {tag: weight}
        self.taste_vector: dict[str, float] = {}     # tag → TF-IDF score
        self.recommendations: list[str] = []
        self.discovery: list[str] = []
        self.lb_available: bool | None = None        # None = untested

        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                return

            def typed(key, kind, inner):
                """Accept a stored value only if it has the expected shape."""
                v = d.get(key)
                if not isinstance(v, kind):
                    return kind()
                if kind is dict:
                    return {k: x for k, x in v.items()
                            if isinstance(k, str) and isinstance(x, inner)}
                return [x for x in v if isinstance(x, inner)]

            self.downloads = typed("downloads", dict, int)
            self.mbids = typed("mbids", dict, str)
            self.artist_tags = {
                a: {t: w for t, w in tags.items()
                    if isinstance(t, str) and isinstance(w, (int, float))}
                for a, tags in typed("artist_tags", dict, dict).items()}
            self.taste_vector = typed("taste_vector", dict, (int, float))
            self.recommendations = typed("recommendations", list, str)[:20]
            self.discovery = typed("discovery", list, str)[:20]
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning(f"Failed to load taste profile: {e}")

    def save(self):
        try:
            files.write_atomic(self.path, json.dumps({
                "downloads": self.downloads,
                "mbids": self.mbids,
                "artist_tags": self.artist_tags,
                "taste_vector": self.taste_vector,
                "recommendations": self.recommendations,
                "discovery": self.discovery,
            }, indent=2))
        except Exception as e:
            log.warning(f"Failed to save taste profile: {e}")

    def _mb_throttle(self):
        """MusicBrainz requires 1 req/sec."""
        with self._mb_lock:
            wait = max(0, 1.1 - (time.time() - self._last_mb))
            if wait > 0:
                time.sleep(wait)
            self._last_mb = time.time()

    def _mb_get(self, path: str, params: dict | None = None):
        if not _SAFE_PATH.match(path):       # ids are interpolated into paths
            return None
        self._mb_throttle()
        url = f"{MB_BASE}{path}"
        try:
            r = SESSION.get(url, params={**(params or {}), "fmt": "json"}, timeout=10)
            if r.status_code == 200:
                return r.json()
            log.debug(f"MB {r.status_code}: {url}")
        except Exception as e:
            log.debug(f"MB error: {e}")
        return None

    def _lb_get(self, path: str):
        """ListenBrainz GET — auto-detects if API is reachable."""
        if self.lb_available is False or not _SAFE_PATH.match(path):
            return None
        try:
            r = SESSION.get(f"{LB_BASE}{path}", timeout=8)
            if r.status_code == 200:
                self.lb_available = True
                return r.json()
            log.debug(f"LB {r.status_code}: {path}")
        except Exception as e:
            if self.lb_available is None:
                log.info(f"ListenBrainz unavailable, using MB only: {e}")
                self.lb_available = False
        return None

    def resolve_mbid(self, name: str) -> str | None:
        low = name.lower().strip()
        if low in self.mbids:
            return self.mbids[low]
        data = self._mb_get("/artist/", {"query": 'artist:"%s"' % name.replace('"', ""), "limit": "3"})
        if not data or not data.get("artists"):
            return None
        best = data["artists"][0]
        mbid = best.get("id")
        if mbid:
            self.mbids[low] = mbid
        return mbid

    def fetch_tags(self, name: str) -> dict[str, float]:
        low = name.lower().strip()
        # Cached entries are authoritative, including an empty one ("MB has no
        # tags for this artist") — that is the negative cache.
        if low in self.artist_tags:
            return self.artist_tags[low]
        mbid = self.resolve_mbid(name)
        if not mbid:
            return {}
        data = self._mb_get(f"/artist/{mbid}", {"inc": "tags+genres"})
        if not data:
            return {}
        tags = {}
        # Genres (curated, higher quality)
        for g in data.get("genres", []):
            gn = g.get("name", "").lower().strip()
            c = g.get("count", 0)
            if gn and c > 0 and gn not in IGNORE_TAGS:
                tags[gn] = max(tags.get(gn, 0), c * 1.5)  # boost curated genres
        # Tags (user-submitted)
        for t in data.get("tags", []):
            tn = t.get("name", "").lower().strip()
            c = t.get("count", 0)
            if tn and c > 0 and tn not in IGNORE_TAGS:
                tags[tn] = max(tags.get(tn, 0), c)
        self.artist_tags[low] = tags
        return tags

    def fetch_similar_lb(self, name: str) -> list[tuple[str, str]]:
        """Get similar artists from ListenBrainz. Returns [(name, mbid), ...]"""
        mbid = self.mbids.get(name.lower().strip())
        if not mbid:
            return []
        data = self._lb_get(f"/artist/{mbid}/similar")
        if not data or "payload" not in data:
            return []
        results = []
        for item in data["payload"].get("artists", [])[:20]:
            n = item.get("name", "")
            m = item.get("artist_mbid", "")
            if isinstance(n, str) and isinstance(m, str) and n and m:
                results.append((n, m))
        return results

    def fetch_similar_mb(self, name: str) -> list[str]:
        """Get related artists from MusicBrainz relationships."""
        mbid = self.mbids.get(name.lower().strip())
        if not mbid:
            return []
        data = self._mb_get(f"/artist/{mbid}", {"inc": "artist-rels"})
        if not data:
            return []
        related = set()
        for rel in data.get("relations", []):
            target = rel.get("artist", {})
            rn = target.get("name", "")
            if rn and rn.lower() != name.lower():
                related.add(rn)
        return list(related)

    def rebuild_taste(self):
        """Build TF-IDF weighted taste vector from downloaded artists."""
        if not self.downloads:
            self.taste_vector = {}
            return

        # Document frequency: how many artists have each tag
        doc_freq: dict[str, int] = defaultdict(int)
        n_artists = len(self.downloads)
        for artist in self.downloads:
            for tag in self.artist_tags.get(artist, {}):
                doc_freq[tag] += 1

        # Weighted TF-IDF
        taste: dict[str, float] = defaultdict(float)
        for artist, dl_count in self.downloads.items():
            tags = self.artist_tags.get(artist, {})
            if not tags:
                continue
            max_w = max(tags.values())
            for tag, weight in tags.items():
                tf = weight / max_w
                idf = math.log(1 + n_artists / (1 + doc_freq.get(tag, 0)))
                # Generic tags get additional dampening
                penalty = 0.3 if tag in GENERIC_TAGS else 1.0
                taste[tag] += tf * idf * penalty * (1 + dl_count * 0.3)

        # Normalize to 0-100
        mx = max(taste.values()) if taste else 1
        self.taste_vector = {t: round(v / mx * 100, 1)
                            for t, v in taste.items() if v / mx > 0.05}

    def _cosine_sim(self, vec_a: dict, vec_b: dict) -> float:
        """Cosine similarity between two sparse tag vectors."""
        common = set(vec_a) & set(vec_b)
        if not common:
            return 0.0
        dot = sum(vec_a[t] * vec_b[t] for t in common)
        mag_a = math.sqrt(sum(v ** 2 for v in vec_a.values()))
        mag_b = math.sqrt(sum(v ** 2 for v in vec_b.values()))
        if mag_a == 0 or mag_b == 0:
            return 0.0
        return dot / (mag_a * mag_b)

    def _score_candidate(self, name: str) -> tuple[float, float]:
        """Score a candidate: (full_similarity, discovery_score).
        Discovery emphasizes rare/specific tags over generic ones."""
        tags = self.fetch_tags(name)
        if not tags or not self.taste_vector:
            return (0.0, 0.0)

        # Normalize candidate tags
        mx = max(tags.values())
        norm = {t: v / mx for t, v in tags.items()}

        full = self._cosine_sim(self.taste_vector, norm)

        # Discovery: filter out generic tags from both vectors
        taste_rare = {t: v for t, v in self.taste_vector.items() if t not in GENERIC_TAGS}
        cand_rare = {t: v for t, v in norm.items() if t not in GENERIC_TAGS}
        disc = self._cosine_sim(taste_rare, cand_rare)

        return (full, disc)

    def generate_recommendations(self):
        """Build recommendation + discovery lists."""
        if not self.taste_vector:
            self.recommendations = []
            self.discovery = []
            return

        known = set(self.downloads.keys())
        candidates: set[str] = set()

        # Source 1: ListenBrainz similar artists (best signal)
        top_artists = sorted(self.downloads, key=self.downloads.get, reverse=True)[:5]
        for artist in top_artists:
            for name, mbid in self.fetch_similar_lb(artist):
                low = name.lower().strip()
                if low not in known:
                    candidates.add(name)
                    self.mbids[low] = mbid

        # Source 2: MusicBrainz relationships
        for artist in top_artists[:3]:
            for name in self.fetch_similar_mb(artist):
                if name.lower().strip() not in known:
                    candidates.add(name)

        # Source 3: MB tag search on top taste tags
        top_tags = sorted(self.taste_vector, key=self.taste_vector.get, reverse=True)
        rare_tags = [t for t in top_tags if t not in GENERIC_TAGS][:4]
        for tag in rare_tags:
            data = self._mb_get("/artist/", {"query": 'tag:"%s"' % tag.replace('"', ""), "limit": "15"})
            if data:
                for a in data.get("artists", []):
                    n = a.get("name", "")
                    if n and n.lower().strip() not in known:
                        candidates.add(n)
                        mid = a.get("id")
                        if mid:
                            self.mbids[n.lower().strip()] = mid

        # Score all candidates
        scored = {}
        disc_scored = {}
        for name in list(candidates)[:40]:  # cap to avoid hammering MB
            full, disc = self._score_candidate(name)
            scored[name] = full
            disc_scored[name] = disc

        self.recommendations = sorted(
            [n for n, s in scored.items() if s > 0.05],
            key=scored.get, reverse=True
        )[:8]

        # Discovery: high rare-tag overlap, not already in recommendations
        rec_set = set(self.recommendations)
        self.discovery = sorted(
            [n for n, s in disc_scored.items() if s > 0.05 and n not in rec_set],
            key=disc_scored.get, reverse=True
        )[:4]

    def record_download(self, artist: str):
        low = artist.lower().strip()
        if not low:
            return
        self.downloads[low] = self.downloads.get(low, 0) + 1

    def background_update(self, artists: list[str], callback=None):
        """Refresh tags + recommendations off the UI thread (one run at a time)."""
        if not self.enabled:
            return

        def _run():
            if not self._busy.acquire(blocking=False):
                return
            try:
                for a in artists[:5]:
                    self.fetch_tags(a)
                self.rebuild_taste()
                self.generate_recommendations()
                self.save()
                log.info(f"Taste updated: {len(self.taste_vector)} tags, "
                         f"{len(self.recommendations)} recs")
            except Exception as e:
                log.error(f"Taste update failed: {e}")
            finally:
                self._busy.release()
            if callback:
                callback()
        threading.Thread(target=_run, daemon=True).start()

    def clear(self):
        """Forget everything (Settings -> Clear history)."""
        self.downloads, self.mbids, self.artist_tags = {}, {}, {}
        self.taste_vector, self.recommendations, self.discovery = {}, [], []
        self.save()

    def top_tags(self, n: int = 8) -> list[tuple[str, float]]:
        return sorted(self.taste_vector.items(),
                      key=lambda x: x[1], reverse=True)[:n]
