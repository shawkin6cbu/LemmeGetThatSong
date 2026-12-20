"""
sources.py — search Chorus Encore, RhythmVerse and YARG Charts.

Each search_* function returns a list of chart dicts with the same keys.
Everything in those dicts is third-party text: URLs are validated before
they are fetched or opened (see net.py), names before they touch the disk
(see files.safe_name).
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from . import net

log = logging.getLogger("lgts.sources")

ENCHOR_API = "https://api.enchor.us/search"
ENCHOR_HDR = {"Content-Type": "application/json",
              "Origin": "https://www.enchor.us",
              "Referer": "https://www.enchor.us/"}
RV_API = "https://rhythmverse.co/api/all/songfiles/search/live"
RV_HDR = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
          "X-Requested-With": "XMLHttpRequest",
          "Origin": "https://rhythmverse.co",
          "Referer": "https://rhythmverse.co/songfiles/game"}
YC_API = "https://www.yargcharts.com/api/songs"

INSTRUMENTS = [("guitar", "Guitar"), ("bass", "Bass"), ("drums", "Drums"),
               ("keys", "Keys"), ("vocals", "Vocals")]
INST_CODES = [c for c, _ in INSTRUMENTS]

_HEX = re.compile(r"^[0-9a-fA-F]{8,64}$")
_DRIVE_ID = re.compile(r"^[\w-]{10,100}$")


def _s(val, limit: int = 300) -> str:
    """Coerce an API field to a bounded, single-line string."""
    if not isinstance(val, (str, int, float)) or isinstance(val, bool):
        return ""
    return " ".join(str(val).split())[:limit]


def _int(val) -> int:
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def pdiff(val) -> int:
    """Difficulty tier 0-6, or -1 when the part is absent."""
    try:
        v = int(val)
    except (TypeError, ValueError):
        return -1
    return -1 if v < 0 else min(v, 6)


def fix_url(url, base: str = "") -> str:
    """Absolutise a link from a listing. Returns "" unless it ends up http(s)."""
    url = _s(url, 2048)
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("/"):
        url = base.rstrip("/") + url
    elif "://" not in url:
        url = "https://" + url
    return url if net.is_web_url(url) else ""


def _chart(**kw) -> dict:
    kw.setdefault("downloads", 0)
    kw.setdefault("has_pro", False)
    kw["owned"] = False
    return kw


# ── Chorus Encore ──────────────────────────────────────────────────────────

def search_enchor(q: str, inst: str | None, max_pages: int = 15) -> list[dict]:
    body = {"search": q, "instrument": inst, "difficulty": None,
            "drumType": None, "drumsReviewed": False, "source": "website"}

    def fetch(pg):
        try:
            data = net.api_json("POST", ENCHOR_API, ok=(200, 201), timeout=8,
                                json={**body, "page": pg}, headers=ENCHOR_HDR)
            return data if isinstance(data, dict) else None
        except Exception as e:
            log.warning("Chorus page %s failed: %s", pg, e)
            return None

    first = fetch(1)
    if not first:
        return []
    rows = list(first.get("data") or [])
    found = _int(first.get("found"))
    per_page = len(rows) or 1
    n_pages = min(max_pages, -(-found // per_page))
    if n_pages > 1:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for page in ex.map(fetch, range(2, n_pages + 1)):
                if page:
                    rows.extend(page.get("data") or [])

    out = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        nd = it.get("notesData") if isinstance(it.get("notesData"), dict) else {}
        insts = {i for i in (nd.get("instruments") or []) if isinstance(i, str)}

        def rating(key):
            """-1 when absent, 0 when charted but unrated."""
            v = pdiff(it.get("diff_" + key))
            return v if v >= 0 else (0 if key in insts else -1)

        has_pro = (nd.get("drumType") == "fourLanePro"
                   or pdiff(it.get("diff_drums_real")) >= 0
                   or bool(it.get("pro_drums")))

        # Identifiers are interpolated into URLs, so they must look like what
        # they claim to be.
        md5 = _s(it.get("md5"))
        art = _s(it.get("albumArtMd5"))
        drive = _s(it.get("driveFileId"))
        md5 = md5 if _HEX.match(md5) else ""
        if md5:
            # Encore hosts the .sng itself: no Drive throttling or confirm pages.
            dl = f"https://files.enchor.us/{md5}.sng"
        elif _DRIVE_ID.match(drive):
            dl = f"https://drive.google.com/uc?id={drive}&export=download"
        else:
            dl = ""
        out.append(_chart(
            artist=_s(it.get("artist")), title=_s(it.get("name")),
            album=_s(it.get("album")), source="Chorus",
            charter=_s(it.get("charter")),
            guitar=rating("guitar"), bass=rating("bass"), drums=rating("drums"),
            keys=rating("keys"), vocals=rating("vocals"),
            has_pro=has_pro, dl=dl,
            art_url=f"https://files.enchor.us/{art}.jpg" if _HEX.match(art) else "",
            page_url=f"https://www.enchor.us/songs/{md5}" if md5 else ""))
    return out


# ── RhythmVerse ────────────────────────────────────────────────────────────

def search_rv(q: str, inst: str | None, pages: int = 2) -> list[dict]:
    out = []
    for pg in range(1, pages + 1):
        form = [("text", q), ("page", pg), ("records", 25),
                ("data_type", "full"),
                ("sort[0][sort_by]", "update_date"),
                ("sort[0][sort_order]", "DESC")]
        if inst:
            form.insert(0, ("instrument", inst))
        j = net.api_json("POST", RV_API, data=urlencode(form), headers=RV_HDR)
        if not isinstance(j, dict) or j.get("status") != "success":
            break
        payload = j.get("data")
        if not isinstance(payload, dict):
            break                  # RV returns data: false when there are no hits
        records = payload.get("records")
        total = _int(records.get("total_filtered")) if isinstance(records, dict) else 0
        for s in payload.get("songs") or []:
            if not isinstance(s, dict):
                continue
            d = s.get("data") if isinstance(s.get("data"), dict) else {}
            f = s.get("file") if isinstance(s.get("file"), dict) else {}
            author = f.get("author")
            # RhythmVerse tiers are 1-based and only meaningful on `file`:
            # `data.diff_*` is "0" for parts that do not exist. A part exists
            # if `file.difficulties` lists it (or, failing that, if it has a
            # positive tier).
            fd = f.get("difficulties")
            present = set(fd) if isinstance(fd, dict) else None

            def diff(key):
                tier = pdiff(f.get("diff_" + key))
                has = key in present if present is not None else tier > 0
                return max(tier - 1, 0) if has else -1

            out.append(_chart(
                artist=_s(d.get("artist") or f.get("file_artist")),
                title=_s(d.get("title") or f.get("file_title")),
                album=_s(d.get("album") or f.get("file_album")),
                source="RhythmVerse",
                charter=_s(author.get("name")) if isinstance(author, dict) else "",
                guitar=diff("guitar"), bass=diff("bass"), drums=diff("drums"),
                keys=diff("keys"), vocals=diff("vocals"),
                has_pro=bool(f.get("pro_drums")),
                dl=fix_url(f.get("download_url") or f.get("external_url"),
                           "https://rhythmverse.co"),
                art_url=fix_url(d.get("album_art") or f.get("album_art"),
                                "https://rhythmverse.co"),
                page_url=fix_url(f.get("file_url_full"), "https://rhythmverse.co"),
                downloads=_int(f.get("downloads"))))
        if pg * 25 >= total:
            break
    return out


# ── YARG Charts ────────────────────────────────────────────────────────────

def search_yc(q: str, insts=(), pages: int = 2) -> list[dict]:
    """yargcharts.com JSON API. Its `instrument` filter accepts several parts."""
    out = []
    for pg in range(1, pages + 1):
        params = {"q": q, "page": pg}
        if insts:
            params["instrument"] = ",".join(insts)
        j = net.api_json("GET", YC_API, params=params)
        if not isinstance(j, dict):
            break
        songs = j.get("songs") or []
        for it in songs:
            if not isinstance(it, dict):
                continue
            tiers = {t.get("instrument"): t for t in it.get("tiers") or []
                     if isinstance(t, dict)}
            # Site tiers are 1-based; everything else here is 0-based.
            diff = lambda k: pdiff(tiers[k].get("tier", 1) - 1) \
                if k in tiers and isinstance(tiers[k].get("tier", 1), int) else -1
            charter = it.get("charter")
            out.append(_chart(
                artist=_s(it.get("artist")), title=_s(it.get("title")),
                album=_s(it.get("album")), source="YARG Charts",
                charter=_s(charter.get("name")) if isinstance(charter, dict) else "",
                guitar=diff("guitar"), bass=diff("bass"), drums=diff("drums"),
                keys=diff("keys"), vocals=diff("vocals"),
                has_pro=(tiers.get("drums") or {}).get("badge") == "PRO",
                dl=fix_url(it.get("downloadUrl")),
                art_url=fix_url(it.get("albumArt")),
                page_url=fix_url(it.get("pageUrl")),
                downloads=_int(it.get("downloads"))))
        if len(songs) < 25 or pg * 25 >= _int(j.get("total")):
            break
    return out


# ── combined search + filtering ────────────────────────────────────────────

SOURCE_NAMES = ["Chorus", "RhythmVerse", "YARG Charts"]


def search_all(q: str, insts=()) -> tuple[list[dict], dict]:
    """
    Query every source in parallel; merge and de-duplicate.

    `insts` is passed to the sites as a hint so they return more charts with
    those parts. Exact filtering happens locally in matches().
    Returns (charts, {source: count, or None if that source failed}).
    """
    insts = [i for i in insts if i in INST_CODES]
    first = insts[0] if insts else None
    jobs = [("Chorus", lambda: search_enchor(q, first)),
            ("RhythmVerse", lambda: search_rv(q, first)),
            ("YARG Charts", lambda: search_yc(q, insts))]
    counts: dict[str, int | None] = {}
    merged: list[dict] = []
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        futures = [(name, ex.submit(fn)) for name, fn in jobs]
        for name, fut in futures:
            try:
                rows = fut.result()
                counts[name] = len(rows)
                merged.extend(rows)
            except Exception as e:
                log.error("[%s] search failed: %s", name, e)
                counts[name] = None

    seen, unique = set(), []
    for r in merged:
        if not r["title"]:
            continue
        k = (r["artist"].casefold(), r["title"].casefold(), r["charter"].casefold())
        if k not in seen:
            seen.add(k)
            unique.append(r)
    return unique, counts


def parse_charters(text_or_list) -> list[str]:
    items = text_or_list.split(",") if isinstance(text_or_list, str) else text_or_list
    return [c.strip().casefold() for c in items if c.strip()]


def matches(chart: dict, *, instruments=(), pro_drums: bool = False,
            hidden_charters=(), hide_owned: bool = False,
            scope: str = "all", needle: str = "") -> bool:
    """
    Local result filter.

    instruments: the chart must have *every* one of these parts, so
    ("guitar", "drums", "vocals") finds full-band-minus-bass charts and up.
    hidden_charters: lowercase names; a chart is hidden if its charter field
    contains any of them ("Harmonix" also hides "Harmonix, Pksage").
    """
    if any(chart.get(i, -1) < 0 for i in instruments):
        return False
    if pro_drums and not chart.get("has_pro"):
        return False
    if hide_owned and chart.get("owned"):
        return False
    if hidden_charters:
        charter = chart.get("charter", "").casefold()
        if any(h in charter for h in hidden_charters):
            return False
    if needle and scope in ("artist", "title"):
        if needle.casefold() not in chart.get(scope, "").casefold():
            return False
    return True
