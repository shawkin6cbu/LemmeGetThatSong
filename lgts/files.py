"""
files.py — settings, filesystem-safe names, archive handling and the
"what do I already own" library scan. No GUI and no network in here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import threading
import unicodedata
import zipfile

log = logging.getLogger("lgts.files")

# ── settings ───────────────────────────────────────────────────────────────

# Kept at ~/.config on every OS so existing installs keep their settings.
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "LemmeGetThatSong")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")

DEFAULT_HIDDEN_CHARTERS = ["Harmonix", "Neversoft"]

DEFAULTS = {
    "songs_path": "",
    "theme": "dark",                 # dark | light
    "ui_scale": 1.0,
    "hide_official": False,
    "hidden_charters": DEFAULT_HIDDEN_CHARTERS,
    "hide_owned": False,
    "recommendations": True,
    "preview_volume": 0.7,
}


def write_atomic(path: str, text: str) -> None:
    """Write via a temp file + rename so a crash never leaves half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def load_settings() -> dict:
    data = {}
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        pass
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        val = data.get(key)
        # Only accept a stored value of the expected type.
        if isinstance(default, bool):
            ok = isinstance(val, bool)
        elif isinstance(default, float):
            ok = isinstance(val, (int, float)) and not isinstance(val, bool)
        elif isinstance(default, list):
            ok = isinstance(val, list) and all(isinstance(x, str) for x in val)
        else:
            ok = isinstance(val, type(default))
        if ok:
            out[key] = val
    return out


def save_settings(data: dict) -> None:
    try:
        write_atomic(SETTINGS_FILE, json.dumps(data, indent=2))
    except OSError as e:
        log.warning("Could not save settings: %s", e)


# ── songs folder discovery ─────────────────────────────────────────────────

def yarg_config_dirs() -> list[str]:
    """Unity persistentDataPath locations for YARG (company: YARC)."""
    home = os.path.expanduser("~")
    if os.name == "nt":
        low = os.path.join(home, "AppData", "LocalLow")
        return [os.path.join(low, "YARC", "YARG"),
                os.path.join(low, "YARC Official", "YARG")]
    if sys.platform == "darwin":
        sup = os.path.join(home, "Library", "Application Support")
        return [os.path.join(sup, "YARC", "YARG"),
                os.path.join(sup, "unity.YARC.YARG")]
    cfg = os.path.join(home, ".config", "unity3d")
    return [os.path.join(cfg, "YARC", "YARG"),
            os.path.join(cfg, "YARC Official", "YARG")]


def detect_yarg_songs_path() -> str | None:
    """Read the one known key ("SongFolders") from YARG's own settings.json."""
    for base in yarg_config_dirs():
        for rel in ("release", "", "nightly"):
            path = os.path.join(base, rel, "settings.json")
            if not os.path.isfile(path):
                continue
            try:
                if os.path.getsize(path) > 5 * 1024 * 1024:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    cfg = json.load(f)
            except (OSError, ValueError):
                continue
            folders = cfg.get("SongFolders") if isinstance(cfg, dict) else None
            if not isinstance(folders, list):
                continue
            for entry in folders:
                if isinstance(entry, str) and os.path.isdir(entry):
                    return entry
    return None


def find_songs_path(saved: str = "") -> str:
    """Saved setting > YARG's own config > per-OS default."""
    if saved and os.path.isdir(saved):
        return saved
    detected = detect_yarg_songs_path()
    if detected:
        return detected

    home = os.path.expanduser("~")
    if os.name == "nt":
        docs = os.path.join(home, "Documents")
        candidates = [os.path.join(docs, "YARG", "Songs"),
                      os.path.join(docs, "My Games", "YARG", "Songs")]
    elif sys.platform == "darwin":
        candidates = [os.path.join(home, "Music", "YARG", "Songs")]
    else:
        candidates = [os.path.join(home, "YARG", "Songs"),
                      os.path.join(home, "Music", "YARG")]
    for c in candidates:
        if os.path.isdir(c):
            return c
    # Do not create anything yet: the folder is made on the first download,
    # after the user has seen (and can change) where charts will go.
    return candidates[0]


# ── names and paths ────────────────────────────────────────────────────────

_WIN_RESERVED = {"con", "prn", "aux", "nul",
                 *(f"com{i}" for i in range(1, 10)),
                 *(f"lpt{i}" for i in range(1, 10))}


def safe_name(text: str, max_len: int = 80) -> str:
    """
    A file/folder name component that is safe on Windows, macOS and Linux.

    Artist and title come from third-party listings, so this must never
    return something containing a path separator, "..", a drive letter, a
    reserved device name or a trailing dot/space. Names that strip to nothing
    (Japanese, Cyrillic, ...) get a short hash so that different charts do
    not collide on one folder.
    """
    text = text if isinstance(text, str) else ""
    cleaned = re.sub(r"[^a-zA-Z0-9\s\-\(\)\[\]&!,']", "", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()[:max_len].strip()
    if not cleaned and text.strip():
        cleaned = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:10]
    if cleaned.lower() in _WIN_RESERVED:
        cleaned = "_" + cleaned
    return cleaned


def chart_basename(artist: str, title: str) -> str:
    a, t = safe_name(artist), safe_name(title)
    if not a and not t:
        raise ValueError("chart has no usable artist or title")
    return f"{a or 'Unknown'} - {t or 'Unknown'}"


def is_inside(root: str, path: str) -> bool:
    """True if `path` is strictly inside `root` (after resolving symlinks)."""
    root_r, path_r = os.path.realpath(root), os.path.realpath(path)
    try:
        return path_r != root_r and os.path.commonpath([root_r, path_r]) == root_r
    except ValueError:                       # different drives on Windows
        return False


def safe_join(dest: str, entry_path: str) -> str | None:
    """
    Resolve an archive member name inside `dest`, or None if it would escape.

    Member names in ZIP and STFS archives are attacker-controlled bytes.
    Without this, a member called "../../.ssh/authorized_keys", "C:\\x" or
    "/etc/cron.d/x" writes wherever the user can.
    """
    parts = []
    for raw in entry_path.replace("\\", "/").split("/"):
        part = raw.split(":")[-1]                       # drop drive letters
        part = "".join(ch for ch in part if ch >= " " and ch not in '<>"|?*')
        part = part.strip().rstrip(". ")
        if not part or set(part) <= {"."}:
            continue
        if part.split(".")[0].lower() in _WIN_RESERVED:
            part = "_" + part
        parts.append(part[:150])
    if not parts or len(parts) > 12:
        return None
    out = os.path.normpath(os.path.join(dest, *parts))
    return out if is_inside(dest, out) else None


# ── file type detection ────────────────────────────────────────────────────

MAGIC_BYTES = [(b"SNGPKG", ".sng"), (b"PK\x03\x04", ".zip"),
               (b"CON ", ".con"), (b"LIVE", ".live"), (b"PIRS", ".pirs"),
               (b"Rar!\x1a\x07", ".rar"), (b"7z\xbc\xaf\x27\x1c", ".7z")]


def detect_type(head: bytes) -> str:
    """Identify a download from its first bytes, never from its name."""
    for magic, ext in MAGIC_BYTES:
        if head.startswith(magic):
            return ext
    probe = head[:512].lstrip().lower()
    if probe.startswith((b"<!doctype", b"<html", b"<head", b"<?xml")):
        return ".html"
    return ""


# ── zip extraction ─────────────────────────────────────────────────────────

MAX_EXTRACT_BYTES = 4 * 1024 ** 3
MAX_EXTRACT_FILES = 5000

# A chart is data: notes, audio, images, video. Nothing in one needs to be
# runnable, so anything the OS might execute on a double-click is dropped.
BLOCKED_EXTENSIONS = frozenset("""
    exe dll com scr pif msi msp msix appx bat cmd ps1 psm1 vbs vbe js jse wsf
    wsh hta cpl jar lnk url reg inf scf sh bash zsh command app dmg pkg deb
    rpm appimage run desktop so dylib py pyc pyw pl rb php apk elf
    docm xlsm pptm iso img vhd vhdx msc chm vb ws wsc sct gadget application
    diagcab settingcontent-ms library-ms search-ms website xll ade mde scpt
    workflow action terminal ipa xbe xex
""".split())


def is_blocked_file(path: str) -> bool:
    """
    True if the name it will have ON DISK is an executable type. Must be
    asked of the sanitized path: Windows drops trailing dots and spaces, so
    "run.exe." and "run.exe " both land as run.exe.
    """
    name = os.path.basename(path).lower().rstrip(". ")
    return any(part in BLOCKED_EXTENSIONS for part in name.split(".")[1:][-2:])

SKIP_NAMES = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini"}


class ArchiveError(Exception):
    pass


def extract_zip(zip_path: str, dest: str) -> list[str]:
    """
    Extract a chart ZIP into `dest`. Returns names of members that were
    skipped for safety.

    Guards: path traversal (safe_join), symlink members, executable file
    types, and zip bombs. The bomb limit counts bytes actually written, not
    the sizes the archive header claims.
    """
    skipped: list[str] = []
    written = 0
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise ArchiveError("The downloaded ZIP is corrupted.")
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_EXTRACT_FILES:
            raise ArchiveError("ZIP has too many files to be a chart.")
        os.makedirs(dest, exist_ok=True)
        for info in infos:
            name = info.filename
            lowered = name.replace("\\", "/").lower().split("/")
            if info.is_dir() or any(p in SKIP_NAMES for p in lowered):
                continue
            if stat.S_ISLNK(info.external_attr >> 16):
                skipped.append(name)
                continue
            if info.flag_bits & 0x1:
                raise ArchiveError("ZIP is password-protected.")
            target = safe_join(dest, name)
            if target is None or is_blocked_file(target):
                log.warning("Skipping unsafe ZIP member: %r", name)
                skipped.append(name)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_EXTRACT_BYTES:
                            raise ArchiveError(
                                "ZIP expands to more than 4 GB; refusing.")
                        out.write(chunk)
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError,
                    EOFError) as e:
                raise ArchiveError(f"The downloaded ZIP is corrupted ({e}).")
    return skipped


# ── RAR / 7z extraction ────────────────────────────────────────────────────
#
# Python cannot unpack RAR itself, so these go through an extractor that is
# already on the computer: 7-Zip, unar, unrar, or the bsdtar that ships with
# Windows 10+ and macOS as "tar". The tool unpacks into a private temp
# folder; copy_safe_tree() then moves over only what passes the same rules
# as a ZIP, so nothing the tool wrote is trusted as-is.

def find_program(names) -> str:
    """
    Absolute path of the first of `names` found on PATH, or "".

    Unlike shutil.which(), this never looks in the current directory or in
    relative PATH entries (on Windows, which() tries the current folder
    first, and that could be a folder full of downloads).
    """
    exts = [""]
    if os.name == "nt":
        exts = [e for e in os.environ.get("PATHEXT", ".EXE").split(os.pathsep) if e]
    for name in names:
        for d in os.environ.get("PATH", "").split(os.pathsep):
            if not d or not os.path.isabs(d):
                continue
            for ext in exts:
                cand = os.path.join(d, name + ext)
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    return cand
    return ""


def tool_env() -> dict:
    """
    Environment for running a system program. The packaged app points the
    library search path at its own bundled libraries, which can break other
    programs, so that is put back to what the user had.
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            orig = env.pop(var + "_ORIG", None)
            if orig is not None:
                env[var] = orig
            else:
                env.pop(var, None)
    return env


def _extractor_commands(archive: str, dest: str) -> list[list[str]]:
    """
    Command lines for every extractor installed, best first. Several are
    returned because not every build can open every archive (many Linux
    builds of 7-Zip ship without the RAR decoder, for instance).
    """
    cmds: list[list[str]] = []
    is_rar = archive.lower().endswith(".rar")
    win_dirs = []
    if os.name == "nt":
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if base:
                win_dirs.append(os.path.join(base, "7-Zip", "7z.exe"))
    seven = next((c for c in win_dirs if os.path.isfile(c)), "") \
        or find_program(["7z", "7zz", "7za", "7zr"])
    if seven:
        # -p with an empty password: fail on encrypted archives, never prompt.
        cmds.append([seven, "x", "-y", "-bd", "-p", f"-o{dest}", "--", archive])
    unar = find_program(["unar"])
    if unar:
        cmds.append([unar, "-quiet", "-force-overwrite", "-no-directory",
                     "-output-directory", dest, archive])
    unrar = find_program(["unrar"])
    if unrar and is_rar:
        cmds.append([unrar, "x", "-y", "-p-", "-o+", "-inul", "--", archive,
                     dest + os.sep])
    # bsdtar (libarchive) reads RAR and 7z. Plain "tar" is bsdtar on Windows
    # and macOS; on Linux it is GNU tar, which cannot.
    tar = find_program(["bsdtar"])
    if not tar and os.name == "nt":
        sys_tar = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"),
                               "System32", "tar.exe")
        tar = sys_tar if os.path.isfile(sys_tar) else ""
    if not tar and sys.platform == "darwin" and os.path.isfile("/usr/bin/tar"):
        tar = "/usr/bin/tar"
    if tar:
        cmds.append([tar, "-x", "-f", archive, "-C", dest])
    return cmds


def _tree_size(path: str) -> tuple[int, int]:
    total = count = 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            count += 1
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
    return total, count


class NoExtractor(ArchiveError):
    """Nothing installed on this computer could open the archive."""


def _run_extractor(cmd: list[str], work: str, timeout: int) -> bool:
    """Run one extractor into `work`. True on success, False if it failed."""
    try:
        proc = subprocess.Popen(          # argument list: no shell involved
            cmd, cwd=work, env=tool_env(), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        log.warning("Could not start %s: %s", cmd[0], e)
        return False
    # Archive bomb guard: watch what lands on disk and stop if it balloons.
    bomb = threading.Event()
    done = threading.Event()

    def watch():
        while not done.wait(0.4):
            size, count = _tree_size(work)
            if size > MAX_EXTRACT_BYTES or count > MAX_EXTRACT_FILES:
                bomb.set()
                proc.kill()
                return
    threading.Thread(target=watch, daemon=True).start()
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise ArchiveError("Extracting the archive took too long.")
    finally:
        done.set()
    size, count = _tree_size(work)
    if bomb.is_set() or size > MAX_EXTRACT_BYTES or count > MAX_EXTRACT_FILES:
        raise ArchiveError("Archive expands to more than 4 GB; refusing.")
    if proc.returncode != 0:
        tail = (err or b"").decode("utf-8", "replace").strip().splitlines()
        log.warning("%s failed (%s): %s", os.path.basename(cmd[0]),
                    proc.returncode, tail[-2:])
        return False
    return True


_libarchive = None       # None = not looked for yet, False = unavailable


def _load_libarchive():
    """The system's libarchive (the library behind bsdtar), via ctypes."""
    global _libarchive
    if _libarchive is None:
        try:
            import ctypes
            import ctypes.util
            name = ctypes.util.find_library("archive")
            if not name:
                raise OSError("libarchive not installed")
            lib = ctypes.CDLL(name)
            vp, ci = ctypes.c_void_p, ctypes.c_int
            for fn, res, args in (
                    ("archive_read_new", vp, []),
                    ("archive_read_support_filter_all", ci, [vp]),
                    ("archive_read_support_format_rar", ci, [vp]),
                    ("archive_read_support_format_7zip", ci, [vp]),
                    ("archive_read_open_filename", ci, [vp, ctypes.c_char_p,
                                                        ctypes.c_size_t]),
                    ("archive_read_next_header", ci, [vp, ctypes.POINTER(vp)]),
                    ("archive_entry_pathname", ctypes.c_char_p, [vp]),
                    ("archive_entry_pathname_utf8", ctypes.c_char_p, [vp]),
                    ("archive_entry_filetype", ctypes.c_uint, [vp]),
                    ("archive_read_data", ctypes.c_ssize_t,
                     [vp, ctypes.c_void_p, ctypes.c_size_t]),
                    ("archive_read_free", ci, [vp])):
                f = getattr(lib, fn)
                f.restype, f.argtypes = res, args
            _libarchive = lib
        except (OSError, AttributeError) as e:
            log.info("libarchive unavailable: %s", e)
            _libarchive = False
    return _libarchive or None


def _extract_with_libarchive(archive: str, work: str) -> bool:
    """
    Unpack with the system libarchive. Only regular files are written, each
    to a path checked by safe_join, with the size cap enforced as bytes are
    produced. Returns False if the library is missing or cannot read it.
    """
    lib = _load_libarchive()
    if lib is None:
        return False
    import ctypes
    a = lib.archive_read_new()
    if not a:
        return False
    try:
        lib.archive_read_support_filter_all(a)
        # Only the formats asked for. "all" would include mtree, a format
        # whose entries can point at arbitrary files on this computer.
        lib.archive_read_support_format_rar(a)
        lib.archive_read_support_format_7zip(a)
        rar5 = getattr(lib, "archive_read_support_format_rar5", None)
        if rar5 is not None:
            rar5.restype, rar5.argtypes = ctypes.c_int, [ctypes.c_void_p]
            rar5(a)
        if lib.archive_read_open_filename(a, os.fsencode(archive), 65536) != 0:
            return False
        entry = ctypes.c_void_p()
        buf = ctypes.create_string_buffer(256 * 1024)
        total = count = 0
        while True:
            rc = lib.archive_read_next_header(a, ctypes.byref(entry))
            if rc == 1:                               # end of archive
                return count > 0
            if rc < -20:                              # failed / fatal
                return False
            raw = lib.archive_entry_pathname_utf8(entry) \
                or lib.archive_entry_pathname(entry) or b""
            name = raw.decode("utf-8", "replace")
            if lib.archive_entry_filetype(entry) & 0o170000 != 0o100000:
                continue                              # dirs, links, devices
            target = safe_join(work, name)
            if target is None:
                continue
            count += 1
            if count > MAX_EXTRACT_FILES:
                raise ArchiveError("Archive has too many files to be a chart.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as out:
                while True:
                    n = lib.archive_read_data(a, buf, len(buf))
                    if n == 0:
                        break
                    if n < 0:
                        return False                  # corrupt or encrypted
                    total += n
                    if total > MAX_EXTRACT_BYTES:
                        raise ArchiveError(
                            "Archive expands to more than 4 GB; refusing.")
                    out.write(buf.raw[:n])
    finally:
        lib.archive_read_free(a)


def extract_archive(archive: str, dest: str, timeout: int = 900) -> list[str]:
    """
    Unpack a RAR or 7z into `dest` (which must not exist yet). Returns names
    skipped for safety. Raises NoExtractor if no installed program could open
    it, ArchiveError for anything else.
    """
    work = dest + ".raw"
    try:
        for cmd in _extractor_commands(archive, work):
            shutil.rmtree(work, ignore_errors=True)   # no partial leftovers
            os.makedirs(work)
            if _run_extractor(cmd, work, timeout):
                os.makedirs(dest)
                return copy_safe_tree(work, dest)
        # Last resort, mainly for Linux: most desktops have libarchive
        # installed even when no RAR-capable command-line tool is.
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        if _extract_with_libarchive(archive, work):
            os.makedirs(dest)
            return copy_safe_tree(work, dest)
        raise NoExtractor("no installed program could open this archive")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def copy_safe_tree(src: str, dest: str) -> list[str]:
    """
    Move the regular, non-executable files from an extractor's output into
    `dest`. Symlinks (to files or folders) are never followed or copied.
    """
    skipped: list[str] = []
    total = 0
    for root, dirs, names in os.walk(src, followlinks=False):
        dirs[:] = [d for d in dirs
                   if not os.path.islink(os.path.join(root, d))
                   and d.lower() not in SKIP_NAMES]
        for n in names:
            full = os.path.join(root, n)
            rel = os.path.relpath(full, src)
            if n.lower() in SKIP_NAMES:
                continue
            st = os.lstat(full)
            target = safe_join(dest, rel)
            # st_nlink > 1: a hard link, which could alias a file elsewhere.
            if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1 \
                    or target is None or is_blocked_file(target):
                log.warning("Skipping unsafe archive member: %r", rel)
                skipped.append(rel)
                continue
            total += st.st_size
            if total > MAX_EXTRACT_BYTES:
                raise ArchiveError("Archive expands to more than 4 GB; refusing.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(full, target)
            try:
                os.chmod(target, 0o644)          # drop any executable bit
            except OSError:
                pass
    return skipped


# ── library scan: which charts does the user already have? ─────────────────

MAX_SCAN_DEPTH = 8
MAX_SCAN_ENTRIES = 400_000
CHART_FILE_EXTS = (".sng", ".con", ".live", ".pirs", ".rb3con", ".zip")


def norm(text: str) -> str:
    """Loose comparison key: lowercase letters and digits only."""
    text = unicodedata.normalize("NFKD", text or "").casefold()
    return "".join(ch for ch in text if ch.isalnum())


def song_key(artist: str, title: str) -> str:
    return f"{norm(artist)}|{norm(title)}"


def _read_song_ini(path: str) -> tuple[str, str] | None:
    try:
        if os.path.getsize(path) > 256 * 1024:
            return None
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    text = raw.decode("utf-8-sig", "replace")
    vals = {}
    for line in text.splitlines():
        key, sep, val = line.partition("=")
        if sep:
            vals.setdefault(key.strip().lower(), val.strip())
    artist, title = vals.get("artist", ""), vals.get("name", "")
    return (artist, title) if title else None


def _read_sng_meta(path: str) -> tuple[str, str] | None:
    """Artist/title from an .sng header (metadata block is stored unmasked)."""
    try:
        with open(path, "rb") as f:
            head = f.read(6 + 4 + 16 + 8 + 8)
            if len(head) < 42 or head[:6] != b"SNGPKG":
                return None
            meta_len, count = struct.unpack_from("<QQ", head, 26)
            if meta_len > 1024 * 1024 or count > 500:
                return None
            blob = f.read(meta_len)
    except OSError:
        return None
    vals, pos = {}, 0
    try:
        for _ in range(count):
            (klen,) = struct.unpack_from("<i", blob, pos); pos += 4
            key = blob[pos:pos + klen].decode("utf-8", "replace"); pos += klen
            (vlen,) = struct.unpack_from("<i", blob, pos); pos += 4
            val = blob[pos:pos + vlen].decode("utf-8", "replace"); pos += vlen
            if klen < 0 or vlen < 0:
                return None
            vals[key.lower()] = val
    except struct.error:
        return None
    artist, title = vals.get("artist", ""), vals.get("name", "")
    return (artist, title) if title else None


_DTA_SONG = re.compile(
    r"\(\s*'?name'?\s+\"((?:[^\"\\]|\\.)*)\"\s*\)\s*"
    r"\(\s*'?artist'?\s+\"((?:[^\"\\]|\\.)*)\"\s*\)", re.S)


def _read_songs_dta(path: str) -> list[tuple[str, str]]:
    """(artist, title) pairs from an ex-CON songs.dta."""
    try:
        if os.path.getsize(path) > 8 * 1024 * 1024:
            return []
        with open(path, "rb") as f:
            text = f.read().decode("latin-1")
    except OSError:
        return []
    unq = lambda s: s.replace('\\q', '"').replace('\\"', '"')
    return [(unq(a), unq(t)) for t, a in _DTA_SONG.findall(text)]


class Library:
    """Index of charts already on disk, at any folder depth."""

    def __init__(self):
        self.keys: set[str] = set()      # song_key(artist, title)
        self.names: set[str] = set()     # norm() of file/folder names
        self.count = 0

    def add(self, artist: str, title: str) -> None:
        self.keys.add(song_key(artist, title))
        try:
            self.names.add(norm(chart_basename(artist, title)))
        except ValueError:
            pass

    def owns(self, artist: str, title: str) -> bool:
        if song_key(artist, title) in self.keys:
            return True
        try:
            return norm(chart_basename(artist, title)) in self.names
        except ValueError:
            return False


def scan_library(songs_dir: str) -> Library:
    """
    Walk the songs folder recursively and index every chart found.

    Charts are recognised by their metadata, not their location, so
    Songs/Rock/Artist/Album/Title/song.ini is found just as well as
    Songs/Artist - Title/. File and folder names are indexed too, as a
    fallback for formats whose metadata is not read (packed CON files).
    """
    lib = Library()
    if not songs_dir or not os.path.isdir(songs_dir):
        return lib
    root_depth = songs_dir.rstrip(os.sep).count(os.sep)
    seen = 0
    for root, dirs, names in os.walk(songs_dir, followlinks=False):
        depth = root.count(os.sep) - root_depth
        dirs[:] = [] if depth >= MAX_SCAN_DEPTH else \
            [d for d in dirs if not d.startswith(".")]
        seen += len(names) + len(dirs)
        if seen > MAX_SCAN_ENTRIES:
            log.warning("Library scan stopped early: folder is very large")
            break
        lower = {n.lower(): n for n in names}
        if "song.ini" in lower:
            meta = _read_song_ini(os.path.join(root, lower["song.ini"]))
            if meta:
                lib.add(*meta)
                lib.count += 1
            lib.names.add(norm(os.path.basename(root)))
            dirs[:] = []                 # a chart folder has no charts below it
            continue
        if "songs.dta" in lower:
            for artist, title in _read_songs_dta(
                    os.path.join(root, lower["songs.dta"])):
                lib.add(artist, title)
                lib.count += 1
            lib.names.add(norm(os.path.basename(os.path.dirname(root))))
        for n in names:
            base, ext = os.path.splitext(n)
            if ext.lower() not in CHART_FILE_EXTS:
                continue
            lib.names.add(norm(base))
            if ext.lower() == ".sng":
                meta = _read_sng_meta(os.path.join(root, n))
                if meta:
                    lib.keys.add(song_key(*meta))
            lib.count += 1
        if depth == 0:
            # Top-level folders named "Artist - Title" (older downloads).
            for d in dirs:
                lib.names.add(norm(d))
    return lib
