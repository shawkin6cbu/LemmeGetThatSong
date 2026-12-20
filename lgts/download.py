"""
download.py — fetch one chart and install it into the songs folder.

Flow: stream to a temp file (size-capped) -> identify by magic bytes ->
install. Nothing downloaded is ever executed, and nothing is written outside
the songs folder.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import tempfile

from . import files, net

try:
    from . import mogg_check
except Exception:                                    # pragma: no cover
    mogg_check = None

log = logging.getLogger("lgts.download")


class DownloadError(Exception):
    """A failure with a message that is fit to show the user."""


def _drive_direct(url: str) -> str:
    """Google Drive serves an HTML interstitial for big files; skip it."""
    m = re.search(r"[?&]id=([\w-]{10,100})", url) or \
        re.search(r"/file/d/([\w-]{10,100})", url)
    if not m:
        return url
    return ("https://drive.usercontent.google.com/download"
            f"?id={m.group(1)}&export=download&confirm=t")


def _stream_to(url: str, out, progress) -> int:
    r = net.safe_get(url, headers={"User-Agent": net.BROWSER_UA},
                     timeout=60, stream=True)
    try:
        if r.status_code == 404:
            raise DownloadError("The download link is dead (404).")
        if r.status_code != 200:
            raise DownloadError(f"The file host answered HTTP {r.status_code}.")
        declared = r.headers.get("Content-Length", "")
        total = int(declared) if declared.isdigit() else 0
        if total > net.MAX_CHART_BYTES:
            raise DownloadError("File is larger than 2 GB; refusing.")
        got = 0
        for chunk in r.iter_content(chunk_size=256 * 1024):
            got += len(chunk)
            if got > net.MAX_CHART_BYTES:
                raise DownloadError("File is larger than 2 GB; refusing.")
            out.write(chunk)
            progress(got, total)
        if total and got != total:
            raise IOError(f"truncated: {got:,} of {total:,} bytes")
        return got
    finally:
        r.close()


def download_chart(chart: dict, songs_dir: str, progress=lambda got, total: None,
                   status=lambda text: None) -> tuple[str, str]:
    """
    Download and install `chart`. Returns (installed_path, note); `note` is
    non-empty only when there is something the user should read.
    Raises DownloadError with a user-facing message on failure.
    """
    url = chart.get("dl") or ""
    try:
        base = files.chart_basename(chart.get("artist", ""), chart.get("title", ""))
    except ValueError:
        raise DownloadError("This listing has no usable artist or title.")
    if not songs_dir:
        raise DownloadError("Choose a songs folder first.")
    try:
        os.makedirs(songs_dir, exist_ok=True)
    except OSError as e:
        raise DownloadError(f"Cannot create the songs folder:\n{e}")

    host = (re.match(r"https?://([^/]+)", url) or [None, ""])[1].lower()
    if host in ("drive.google.com", "docs.google.com"):
        url = _drive_direct(url)

    work = tempfile.mkdtemp(prefix="lgts-")
    try:
        blob = os.path.join(work, "download")
        last = None
        for attempt in (1, 2):
            try:
                with open(blob, "wb") as out:
                    _stream_to(url, out, progress)
                last = None
                break
            except net.UnsafeURL as e:
                raise DownloadError(f"Blocked an unsafe download link:\n{e}")
            except DownloadError:
                raise
            except Exception as e:               # network trouble: retry once
                last = e
                log.warning("Download attempt %s failed: %s", attempt, e)
                status("Connection dropped, retrying…")
        if last is not None:
            raise DownloadError(f"Download failed:\n{last}")

        with open(blob, "rb") as f:
            kind = files.detect_type(f.read(600))
        if kind == ".html":
            raise DownloadError(
                "The link returned a web page instead of a chart.\n"
                "Use “Open source page” to download it in your browser.")
        if kind == "":
            raise DownloadError(
                "The download is not a chart format this app recognises "
                "(.sng, .zip, or a Rock Band CON), so it was not saved.")

        status("Installing…")
        note = ""
        dest = ""
        if kind in (".zip", ".rar", ".7z"):
            staged = os.path.join(work, "x")
            try:
                if kind == ".zip":
                    skipped = files.extract_zip(blob, staged)
                else:
                    status("Extracting…")
                    named = blob + kind          # extractors go by extension
                    os.rename(blob, named)
                    blob = named
                    skipped = files.extract_archive(blob, staged)
            except files.NoExtractor:
                staged = ""                      # fall through: keep the archive
            except files.ArchiveError as e:
                raise DownloadError(str(e))
            if staged:
                items = os.listdir(staged)
                if not items:
                    raise DownloadError(
                        "The archive contained no usable chart files.")
                # Unwrap a single top-level folder.
                src = staged
                if len(items) == 1 and os.path.isdir(os.path.join(staged, items[0])):
                    src = os.path.join(staged, items[0])
                dest = os.path.join(songs_dir, base)
                _replace(songs_dir, dest, src)
                # An earlier download may have left the unextracted archive.
                for old in (".rar", ".7z"):
                    stale = os.path.join(songs_dir, base + old)
                    if os.path.isfile(stale) and files.is_inside(songs_dir, stale):
                        os.remove(stale)
                if skipped:
                    note = (f"{len(skipped)} file(s) inside the archive were "
                            "skipped for safety (programs, scripts or bad paths).")
        if not dest:
            dest = os.path.join(songs_dir, base + kind)
            _replace(songs_dir, dest, blob)
            if kind in (".rar", ".7z"):
                how = ("Install 7-Zip (7-zip.org)" if os.name == "nt" else
                       "Install The Unarchiver's command-line tools ("
                       "brew install unar)" if sys.platform == "darwin" else
                       "Install unar or unrar (for example: "
                       "sudo apt install unar)")
                note = (f"Saved as a {kind[1:].upper()} archive, because no "
                        "program on this computer could open it. "
                        f"{how}, then download the chart again and it will "
                        "be extracted automatically.")

        if mogg_check and (os.path.isdir(dest)
                           or kind in (".con", ".live", ".pirs")):
            dest, audio = _audio_fix(dest, songs_dir, base, status)
            note = "\n\n".join(x for x in (note, audio) if x)
        return dest, note
    except OSError as e:
        raise DownloadError(f"Could not save the chart:\n{e}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _replace(songs_dir: str, dest: str, src: str) -> None:
    """Move `src` to `dest`, replacing an earlier copy of the same chart."""
    if not files.is_inside(songs_dir, dest):
        raise DownloadError("Refusing to write outside the songs folder.")
    if os.path.islink(dest):
        os.unlink(dest)
    elif os.path.isdir(dest):
        shutil.rmtree(dest)
    elif os.path.exists(dest):
        os.remove(dest)
    shutil.move(src, dest)


def _audio_fix(target: str, songs_dir: str, base: str, status) -> tuple[str, str]:
    """Detect (and, with Onyx installed, repair) encrypted Rock Band audio."""
    try:
        if not any(r.encrypted for r in mogg_check.scan(target)):
            return target, ""
        status("Decrypting audio… this can take a moment")
        final, note = mogg_check.autofix(target, songs_dir, base)
        return final, "\n".join(
            l for l in note.splitlines()
            if l.strip() and not l.startswith(("Saved:", "Extracted", songs_dir)))
    except Exception as e:
        log.error("Audio check failed: %s", e)
        return target, f"Could not check this chart's audio: {e}"
