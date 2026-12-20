# LemmeGetThatSong

A desktop chart downloader for [YARG](https://yarg.in). Searches Chorus Encore,
RhythmVerse and YARG Charts at once and drops charts straight into your songs
folder. Windows, macOS and Linux.

![screenshot](docs/screenshot.png)

## What it does

- **One search, three sources.** Chorus Encore, RhythmVerse and YARG Charts are
  queried in parallel; results are merged and de-duplicated.
- **Filter by any combination of instruments.** Click Guitar + Drums + Vocals
  and you only see charts that have all three.
- **Hide official charts.** One click hides Harmonix / Neversoft charts you
  probably already own from the games and DLC. The list of hidden charters is
  yours to edit, and you can right-click any chart to hide its charter.
- **Knows what you already have.** Your songs folder is scanned at any depth
  (`Songs/Rock/Artist/Album/Song/` works), reading each chart's own metadata,
  and owned charts are ticked. "Hide owned" removes them from results.
- **30-second previews** that play inside the app, with a volume slider.
- **Queue downloads.** Select several rows and download them all; the app
  keeps working while they come in.
- **Unpacks everything for you.** ZIP, RAR and 7z downloads are extracted
  into a ready-to-play folder automatically.
- **Handles Rock Band CONs.** Detects formats from file contents rather than
  names, and flags (or, with Onyx, repairs) encrypted audio that YARG skips.
- **Recommendations.** Suggests artists based on what you download
  (optional; see Privacy).
- **Dark and light themes**, and an interface-size setting.

## Install

Download the file for your system from [Releases](../../releases). No Python
needed.

**Windows:** run `LemmeGetThatSong-windows-x64.exe`. SmartScreen warns because
the program is not code-signed: choose "More info", then "Run anyway".

**macOS (Apple silicon):** unzip `LemmeGetThatSong-macos-arm64.zip`, then
right-click the app and choose Open the first time (it is not notarized).

**Linux:**

```bash
chmod +x LemmeGetThatSong-linux-x64
```

```bash
./LemmeGetThatSong-linux-x64
```

To check a download, compare it with `SHA256SUMS.txt` from the same release.

### From source

```bash
git clone https://github.com/shawkin6cbu/LemmeGetThatSong
```

```bash
cd LemmeGetThatSong
```

```bash
pip install -r requirements.txt
```

```bash
python yarg_gui.py
```

Python 3.10 or newer. `requirements.txt` is hash-locked; edit
`requirements.in` and re-lock with
`uv pip compile requirements.in --universal --generate-hashes -o requirements.txt`.

## Using it

1. Type a song, artist or album and press Enter.
2. Narrow with the chips: **Must have** instruments, **Pro drums**,
   **Hide official charts**, **Hide owned**.
3. Double-click a chart (or select several and press **Download**).

Shortcuts: `Ctrl+F` search, `Enter` download selected, `Ctrl+,` settings.
Click a column header to sort. Right-click a row for more.

## Encrypted Rock Band audio (optional)

Some Rock Band CONs, especially Wii conversions, ship with encrypted `.mogg`
audio. YARG silently skips those songs. The app detects this and tells you. To
repair them, install [Onyx](https://github.com/mtolly/onyx/releases)
separately, then use **Settings → Locate Onyx…** (or put `onyx` on `PATH`, or
set `ONYX_BIN`). Everything else works without it.

## Privacy and safety

- No account, no telemetry, no auto-updater.
- Search text goes to the three chart sites. If recommendations are on, the
  names of artists you download go to MusicBrainz and ListenBrainz. Pressing
  Preview looks the song up on Deezer / iTunes. That is everything.
- Downloads are treated as untrusted: nothing is ever executed, archives
  cannot write outside your songs folder, and programs or scripts hidden in a
  ZIP are skipped.

Details and how to report a problem: [SECURITY.md](SECURITY.md).

## Development

```bash
pip install -r requirements.txt -r requirements-build.txt
```

```bash
pytest
```

```bash
pyinstaller LemmeGetThatSong.spec
```

## Notes

- Charts are made by the charting community. Support them.
- This tool downloads publicly available charts. It doesn't host anything.

## License

MIT. See [LICENSE](LICENSE).
