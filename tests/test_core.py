"""Tests for the parts that handle untrusted input. Run: pytest"""

import io
import os
import struct
import zipfile

import pytest

from lgts import download, files, net, sources


# ── URL safety ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)",
    "http://127.0.0.1/x", "http://localhost:8080/", "http://192.168.1.1/admin",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://10.0.0.5/",
    "https://user:pw@example.com/", "https:///nohost", "", "smb://host/share",
    "http://0x7f000001/", "http://2130706433/",
])
def test_unsafe_urls_rejected(url):
    with pytest.raises(net.UnsafeURL):
        net.check_url(url)


def test_https_only():
    with pytest.raises(net.UnsafeURL):
        net.check_url("http://example.com/x", https_only=True, resolve=False)
    assert net.check_url("https://example.com/x", https_only=True, resolve=False)


def test_is_web_url():
    assert net.is_web_url("https://rhythmverse.co/songfile/abc")
    assert not net.is_web_url("file:///C:/Windows/System32/calc.exe")
    assert not net.is_web_url("ms-msdt:/id PCWDiagnostic")
    assert not net.is_web_url(None)


def test_redirect_to_private_address_blocked(monkeypatch):
    class Resp:
        is_redirect, is_permanent_redirect = True, False
        headers = {"Location": "http://127.0.0.1/secret"}
        def close(self): pass
    monkeypatch.setattr(net, "_host_is_public", lambda h, p: h == "good.example")
    monkeypatch.setattr(net.SESSION, "get", lambda *a, **k: Resp())
    with pytest.raises(net.UnsafeURL):
        net.safe_get("https://good.example/file")


def test_read_capped():
    class Resp:
        headers = {}
        def iter_content(self, chunk_size): yield from [b"x" * 600] * 3
    with pytest.raises(net.TooLarge):
        net.read_capped(Resp(), 1000)
    Resp.headers = {"Content-Length": "999999"}
    with pytest.raises(net.TooLarge):
        net.read_capped(Resp(), 1000)


def test_fix_url_never_returns_other_schemes():
    assert sources.fix_url("javascript:alert(1)") == ""
    assert sources.fix_url("file:///etc/passwd") == ""
    assert sources.fix_url("//cdn.example.com/a.zip") == "https://cdn.example.com/a.zip"
    assert sources.fix_url("/d/1", "https://rhythmverse.co") == "https://rhythmverse.co/d/1"
    assert sources.fix_url(None) == "" and sources.fix_url({"a": 1}) == ""


# ── names and paths ────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", [
    "../../etc/passwd", "..\\..\\Windows", "C:\\evil", "/abs/path", "a/b", "CON",
    "nul", "name. ", "...", "x" * 500, "日本語のタイトル", "a\x00b", "", "  ",
])
def test_safe_name(raw):
    out = files.safe_name(raw)
    assert "/" not in out and "\\" not in out and ":" not in out and ".." not in out
    assert len(out) <= 81 and out == out.strip() and not out.endswith(".")
    assert out.lower() not in files._WIN_RESERVED
    if raw.strip():
        assert out


def test_safe_name_non_latin_do_not_collide():
    assert files.safe_name("日本語") != files.safe_name("中文歌")


@pytest.mark.parametrize("member", [
    "../evil.txt", "../../../../etc/cron.d/x", "/etc/passwd", "C:\\Windows\\x.ini",
    "a/../../b", "..\\..\\b", "\\\\server\\share\\x",
])
def test_safe_join_stays_inside(tmp_path, member):
    out = files.safe_join(str(tmp_path), member)
    assert out is None or files.is_inside(str(tmp_path), out)


def test_is_inside_follows_symlinks(tmp_path):
    outside = tmp_path / "outside"; outside.mkdir()
    root = tmp_path / "root"; root.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert not files.is_inside(str(root), str(root / "link" / "x"))
    assert files.is_inside(str(root), str(root / "real" / "x"))
    assert not files.is_inside(str(root), str(root))


# ── archives ───────────────────────────────────────────────────────────────

def make_zip(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)


def test_extract_zip_blocks_traversal_and_programs(tmp_path):
    zp = tmp_path / "a.zip"
    make_zip(zp, {"Song/notes.chart": b"ok", "Song/song.ini": b"[song]",
                  "../../escape.txt": b"bad", "Song/run.exe": b"MZ",
                  "Song/x.BAT": b"@echo", "__MACOSX/junk": b"", "/abs.txt": b"x"})
    dest = tmp_path / "out"
    skipped = files.extract_zip(str(zp), str(dest))
    found = sorted(os.path.relpath(os.path.join(r, f), dest).replace(os.sep, "/")
                   for r, _, fs in os.walk(dest) for f in fs)
    assert "Song/notes.chart" in found and "Song/song.ini" in found
    assert not any(f.lower().endswith((".exe", ".bat")) for f in found)
    assert not (tmp_path / "escape.txt").exists()
    assert "Song/run.exe" in skipped and "Song/x.BAT" in skipped
    for r, _, fs in os.walk(tmp_path):
        for f in fs:
            p = os.path.join(r, f)
            assert p == str(zp) or files.is_inside(str(dest), p)


def test_extract_zip_skips_symlinks(tmp_path):
    zp = tmp_path / "a.zip"
    with zipfile.ZipFile(zp, "w") as z:
        info = zipfile.ZipInfo("link")
        info.external_attr = 0o120777 << 16
        z.writestr(info, "/etc/passwd")
        z.writestr("ok.ini", "x")
    dest = tmp_path / "out"
    assert files.extract_zip(str(zp), str(dest)) == ["link"]
    assert os.listdir(dest) == ["ok.ini"]


def test_extract_zip_bomb_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "MAX_EXTRACT_BYTES", 1024 * 1024)
    zp = tmp_path / "bomb.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.ogg", b"\0" * (5 * 1024 * 1024))
    with pytest.raises(files.ArchiveError):
        files.extract_zip(str(zp), str(tmp_path / "out"))


def test_extract_zip_corrupt(tmp_path):
    zp = tmp_path / "bad.zip"
    zp.write_bytes(b"PK\x03\x04 not really a zip")
    with pytest.raises(files.ArchiveError):
        files.extract_zip(str(zp), str(tmp_path / "out"))


def test_detect_type():
    assert files.detect_type(b"SNGPKG\x01") == ".sng"
    assert files.detect_type(b"PK\x03\x04..") == ".zip"
    assert files.detect_type(b"CON \x00") == ".con"
    assert files.detect_type(b"  <!DOCTYPE html><html>") == ".html"
    assert files.detect_type(b"MZ\x90\x00") == ""


def test_stfs_safe_join_used():
    from lgts import mogg_check
    assert not hasattr(mogg_check.Stfs, "_safe_join")
    assert mogg_check.safe_join is files.safe_join


# ── download pipeline (network stubbed) ────────────────────────────────────

class FakeResp:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status
        self.headers = {"Content-Length": str(len(body))}
    def iter_content(self, chunk_size):
        for i in range(0, len(self.body), chunk_size):
            yield self.body[i:i + chunk_size]
    def close(self): pass


def chart(**kw):
    return {"artist": "Artist", "title": "Title", "dl": "https://x.example/f", **kw}


def serve(monkeypatch, body, status=200):
    monkeypatch.setattr(net, "safe_get", lambda *a, **k: FakeResp(body, status))


def test_download_sng(tmp_path, monkeypatch):
    serve(monkeypatch, b"SNGPKG" + b"\0" * 100)
    path, note = download.download_chart(chart(), str(tmp_path))
    assert path == str(tmp_path / "Artist - Title.sng") and note == ""
    assert os.path.isfile(path)


def test_download_zip_installs_folder(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Whatever (charter)/song.ini", "[song]\nname=Title\nartist=Artist\n")
        z.writestr("Whatever (charter)/setup.exe", "MZ")
    serve(monkeypatch, buf.getvalue())
    path, note = download.download_chart(chart(), str(tmp_path))
    assert os.listdir(path) == ["song.ini"]
    assert "skipped" in note


@pytest.mark.parametrize("body", [b"<!DOCTYPE html><html>login</html>",
                                  b"MZ\x90\x00" + b"\0" * 64, b""])
def test_download_rejects_non_charts(tmp_path, monkeypatch, body):
    serve(monkeypatch, body)
    with pytest.raises(download.DownloadError):
        download.download_chart(chart(), str(tmp_path))
    assert os.listdir(tmp_path) == []


def test_download_hostile_names_stay_in_songs_dir(tmp_path, monkeypatch):
    serve(monkeypatch, b"SNGPKG" + b"\0" * 10)
    songs = tmp_path / "songs"
    path, _ = download.download_chart(
        chart(artist="../../../etc", title="..\\..\\passwd"), str(songs))
    assert files.is_inside(str(songs), path)
    assert os.listdir(tmp_path) == ["songs"]


def test_download_unsafe_url(tmp_path):
    with pytest.raises(download.DownloadError):
        download.download_chart(chart(dl="http://127.0.0.1/x.sng"), str(tmp_path))
    with pytest.raises(download.DownloadError):
        download.download_chart(chart(dl="file:///etc/passwd"), str(tmp_path))


# ── library scan (multi-level) ─────────────────────────────────────────────

def sng_bytes(meta):
    blob = b"".join(struct.pack("<i", len(k)) + k.encode()
                    + struct.pack("<i", len(v.encode())) + v.encode()
                    for k, v in meta.items())
    return b"SNGPKG" + struct.pack("<I", 1) + b"\0" * 16 + \
        struct.pack("<QQ", len(blob), len(meta)) + blob


def test_scan_library_nested(tmp_path):
    deep = tmp_path / "Rock" / "2000s" / "Modest Mouse" / "Good News" / "Float On"
    deep.mkdir(parents=True)
    (deep / "song.ini").write_text("[song]\nname = Float On\nartist = Modest Mouse\n")
    pack = tmp_path / "Packs" / "Some Pack"
    pack.mkdir(parents=True)
    (pack / "whatever.sng").write_bytes(sng_bytes({"name": "Dramamine", "artist": "Modest Mouse"}))
    (tmp_path / "Wilco - Jesus, Etc.").mkdir()
    excon = tmp_path / "rb" / "pack1" / "songs"
    excon.mkdir(parents=True)
    (excon / "songs.dta").write_text(
        '(thesong (name "Everlong") (artist "Foo Fighters") (master 1))')
    (tmp_path / "Loose").mkdir()
    (tmp_path / "Loose" / "Pixies - Debaser.con").write_bytes(b"CON ")

    lib = files.scan_library(str(tmp_path))
    assert lib.owns("Modest Mouse", "Float On")
    assert lib.owns("modest mouse", "DRAMAMINE")
    assert lib.owns("Wilco", "Jesus, Etc.")
    assert lib.owns("Foo Fighters", "Everlong")
    assert lib.owns("Pixies", "Debaser")
    assert not lib.owns("Modest Mouse", "Dashboard")


def test_scan_library_missing_dir():
    assert files.scan_library("/definitely/not/here").count == 0


# ── filters ────────────────────────────────────────────────────────────────

def row(**kw):
    base = dict(artist="A", title="T", charter="someone", guitar=3, bass=-1,
                drums=2, keys=-1, vocals=1, has_pro=False, owned=False)
    return {**base, **kw}


def test_instrument_combination_filter():
    r = row()
    assert sources.matches(r, instruments=("guitar", "drums", "vocals"))
    assert sources.matches(r, instruments=("guitar",))
    assert not sources.matches(r, instruments=("guitar", "bass"))
    assert sources.matches(r, instruments=())
    assert sources.matches(row(drums=0), instruments=("drums",))   # unrated but present


def test_hidden_charters_filter():
    hidden = sources.parse_charters("Harmonix, Neversoft")
    assert not sources.matches(row(charter="Harmonix"), hidden_charters=hidden)
    assert not sources.matches(row(charter="neversoft"), hidden_charters=hidden)
    assert not sources.matches(row(charter="Harmonix, Pksage"), hidden_charters=hidden)
    assert sources.matches(row(charter="Kamotch"), hidden_charters=hidden)
    assert sources.matches(row(charter="Harmonix"), hidden_charters=())


def test_other_filters():
    assert not sources.matches(row(), pro_drums=True)
    assert not sources.matches(row(owned=True), hide_owned=True)
    assert sources.matches(row(artist="Modest Mouse"), scope="artist", needle="modest")
    assert not sources.matches(row(artist="Wilco"), scope="artist", needle="modest")


def test_settings_reject_wrong_types(tmp_path, monkeypatch):
    f = tmp_path / "settings.json"
    f.write_text('{"theme": 5, "ui_scale": "big", "hidden_charters": [1, 2], '
                 '"hide_owned": "yes", "songs_path": "/x"}')
    monkeypatch.setattr(files, "SETTINGS_FILE", str(f))
    s = files.load_settings()
    assert s["theme"] == "dark" and s["ui_scale"] == 1.0
    assert s["hidden_charters"] == files.DEFAULT_HIDDEN_CHARTERS
    assert s["hide_owned"] is False and s["songs_path"] == "/x"


# ── RAR / 7z ───────────────────────────────────────────────────────────────

def make_7z(tmp_path, populate):
    import shutil, subprocess
    seven = files.find_program(["7z", "7zz", "7za"])
    if not seven:
        pytest.skip("7-Zip not installed")
    src = tmp_path / "src"
    src.mkdir()
    populate(src)
    out = tmp_path / "a.7z"
    subprocess.run([seven, "a", "-snl", str(out), "."], cwd=src, check=True,
                   stdout=subprocess.DEVNULL)
    shutil.rmtree(src)
    return out


def test_extract_archive_filters_like_zip(tmp_path):
    def populate(src):
        (src / "Song").mkdir()
        (src / "Song" / "song.ini").write_text("[song]")
        (src / "Song" / "notes.mid").write_bytes(b"MThd")
        (src / "Song" / "install.exe").write_bytes(b"MZ")
        (src / "Song" / "go.sh").write_text("#!/bin/sh")
    arc = make_7z(tmp_path, populate)
    dest = tmp_path / "out"
    skipped = files.extract_archive(str(arc), str(dest))
    assert sorted(os.listdir(dest / "Song")) == ["notes.mid", "song.ini"]
    assert any("install.exe" in s for s in skipped)
    assert not os.path.exists(str(dest) + ".raw")
    if os.name != "nt":                  # Windows has no executable bit
        assert not os.access(dest / "Song" / "song.ini", os.X_OK)


def test_extract_archive_never_keeps_symlinks(tmp_path):
    def populate(src):
        (src / "song.ini").write_text("[song]")
        try:
            (src / "link").symlink_to("/etc/passwd")
        except OSError:
            pytest.skip("symlinks unavailable")
    arc = make_7z(tmp_path, populate)
    dest = tmp_path / "out"
    try:
        files.extract_archive(str(arc), str(dest))
    except files.ArchiveError:
        return                                   # refusing outright is fine too
    assert not os.path.lexists(dest / "link")


def test_extract_archive_bomb(tmp_path, monkeypatch):
    arc = make_7z(tmp_path, lambda src: (src / "big.ogg").write_bytes(b"\0" * 8_000_000))
    monkeypatch.setattr(files, "MAX_EXTRACT_BYTES", 1_000_000)
    with pytest.raises(files.ArchiveError):
        files.extract_archive(str(arc), str(tmp_path / "out"))


def test_extract_archive_corrupt(tmp_path):
    bad = tmp_path / "bad.rar"
    bad.write_bytes(b"Rar!\x1a\x07\x00" + b"garbage" * 50)
    with pytest.raises(files.ArchiveError):
        files.extract_archive(str(bad), str(tmp_path / "out"))


def test_download_7z_is_extracted(tmp_path, monkeypatch):
    def populate(src):
        (src / "Chart (someone)").mkdir()
        (src / "Chart (someone)" / "song.ini").write_text("[song]")
    arc = make_7z(tmp_path, populate)
    serve(monkeypatch, arc.read_bytes())
    songs = tmp_path / "songs"
    (songs).mkdir()
    (songs / "Artist - Title.7z").write_bytes(b"old leftover")
    path, note = download.download_chart(chart(), str(songs))
    assert path == str(songs / "Artist - Title") and note == ""
    assert os.listdir(path) == ["song.ini"]
    assert os.listdir(songs) == ["Artist - Title"]


def test_download_rar_without_tool_keeps_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_extractor_commands", lambda a, d: [])
    serve(monkeypatch, b"Rar!\x1a\x07\x00" + b"\0" * 50)
    path, note = download.download_chart(chart(), str(tmp_path))
    assert path.endswith("Artist - Title.rar") and "extracted automatically" in note


def test_find_program_ignores_relative_path(tmp_path, monkeypatch):
    # Windows only treats files with a PATHEXT extension as programs.
    exe = tmp_path / ("sometool.exe" if os.name == "nt" else "sometool")
    exe.write_text("#!/bin/sh\n"); exe.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "." + os.pathsep + "")
    assert files.find_program(["sometool"]) == ""
    monkeypatch.setenv("PATH", str(tmp_path))
    assert files.find_program(["sometool"]).lower() == str(exe).lower()


def test_libarchive_fallback(tmp_path, monkeypatch):
    if files._load_libarchive() is None:
        pytest.skip("libarchive not installed")
    def populate(src):
        (src / "Song").mkdir()
        (src / "Song" / "song.ini").write_text("[song]")
        (src / "Song" / "evil.exe").write_bytes(b"MZ")
    arc = make_7z(tmp_path, populate)
    monkeypatch.setattr(files, "_extractor_commands", lambda a, d: [])
    dest = tmp_path / "out"
    skipped = files.extract_archive(str(arc), str(dest))
    assert os.listdir(dest / "Song") == ["song.ini"] and len(skipped) == 1
    bad = tmp_path / "bad.rar"
    bad.write_bytes(b"Rar!\x1a\x07\x00" + b"junk" * 40)
    with pytest.raises(files.NoExtractor):
        files.extract_archive(str(bad), str(tmp_path / "out2"))


# ── review fixes ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "Song/run.exe.", "Song/run.exe ", "Song/run.exe. . ", "Song/readme.txt:evil.exe",
    "Song/a.EXE", "Song/x.scr..", "Song/setup.msi", "Song/tool.tar.sh", "Song/x.lnk ",
])
def test_zip_blocks_disguised_programs(tmp_path, name):
    zp = tmp_path / "a.zip"
    make_zip(zp, {"Song/song.ini": b"[song]", name: b"MZ"})
    dest = tmp_path / "out"
    skipped = files.extract_zip(str(zp), str(dest))
    assert os.listdir(dest / "Song") == ["song.ini"] and skipped == [name]


@pytest.mark.parametrize("name", ["song.ini", "notes.chart", "guitar.ogg",
                                  "album.png", "video.mp4", "Mr. Brightside.mid",
                                  "song.milo_xbox", "songs.dta", "a.mogg"])
def test_chart_files_are_not_blocked(name):
    assert not files.is_blocked_file(name)


@pytest.mark.parametrize("url", [
    "https://good.example\\@evil.example/x", "https://exa mple.com/",
    "https://example.com/a\nb", "https://example.com/\x00",
])
def test_ambiguous_urls_rejected(url):
    assert not net.is_web_url(url)


def test_copy_safe_tree_skips_hardlinks(tmp_path):
    src = tmp_path / "src"; src.mkdir()
    secret = tmp_path / "secret.txt"; secret.write_text("private")
    (src / "song.ini").write_text("[song]")
    try:
        os.link(secret, src / "notes.txt")
    except OSError:
        pytest.skip("hard links unavailable")
    dest = tmp_path / "out"; dest.mkdir()
    assert files.copy_safe_tree(str(src), str(dest)) == ["notes.txt"]
    assert os.listdir(dest) == ["song.ini"]


def test_onyx_not_searched_next_to_app():
    from lgts import mogg_crypt
    here = os.path.dirname(os.path.dirname(os.path.abspath(mogg_crypt.__file__)))
    assert all(not d.startswith(here) for d in mogg_crypt.SEARCH_DIRS)


# ── previews ───────────────────────────────────────────────────────────────

def deezer(monkeypatch, tracks):
    from lgts import preview
    preview._cache.clear()
    data = [{"title": t, "artist": {"name": a}, "preview": u} for a, t, u in tracks]
    monkeypatch.setattr(net, "api_json", lambda *a, **k: {"data": data})
    return preview


def test_preview_picks_matching_track(monkeypatch):
    p = deezer(monkeypatch, [
        ("Pickin' On Series", "Trailer Trash", "https://cdn.example/cover.mp3"),
        ("Modest Mouse", "Trailer Trash (Live)", "https://cdn.example/live.mp3"),
        ("Modest Mouse", "Trailer Trash", "https://cdn.example/right.mp3"),
    ])._deezer("Modest Mouse", "Trailer Trash")
    assert p.url.endswith("right.mp3") and p.playable


def test_preview_rejects_wrong_artist_and_bad_urls(monkeypatch):
    pv = deezer(monkeypatch, [
        ("Someone Else", "Hysteria", "https://cdn.example/a.mp3"),
        ("Muse", "Hysteria", "http://cdn.example/insecure.mp3"),
        ("Muse", "Hysteria", "file:///etc/passwd"),
    ])
    assert pv._deezer("Muse", "Hysteria") is None


def test_preview_volume_is_clamped():
    from lgts import preview
    preview.set_volume(5); assert preview._volume == 1.0
    preview.set_volume(-1); assert preview._volume == 0.0
    preview.set_volume(0.7)
