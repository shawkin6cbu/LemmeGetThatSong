# Security

## Reporting a problem

Please report vulnerabilities privately through GitHub's
**Security → Report a vulnerability** on this repository rather than in a
public issue.

## What the app does and does not do

LemmeGetThatSong downloads community-made chart files and puts them in your
songs folder. Listings, links and the files themselves come from third-party
sites, so the app treats all of them as untrusted:

- **Nothing downloaded is ever run.** Files are identified by their contents,
  not their name; anything that is not a chart format is discarded.
- **Archives cannot write outside your songs folder.** ZIP, RAR, 7z and Rock
  Band CON members are checked for path tricks (`../`, absolute paths, drive letters,
  symlinks) and extraction is size-limited against zip bombs.
- **RAR and 7z** are unpacked by a program already on your computer (7-Zip,
  unar, unrar, or the system's bsdtar/libarchive) into a private temporary
  folder; only files that pass the same checks are then moved into your
  songs folder. The app never looks for those programs in the current or
  downloads folder.
- **Programs and scripts inside archives are skipped** (`.exe`, `.bat`, `.lnk`,
  `.sh`, and similar) and you are told when that happens.
- **Links are restricted.** Only `http(s)` links to public internet addresses
  are fetched or opened, including after redirects. Downloads are size-capped.
- **No account, no telemetry, no auto-update.** The only things sent anywhere
  are your search text (to the chart sites), and, if recommendations are on,
  the names of artists you download (to MusicBrainz / ListenBrainz). Song
  previews look the song up on Deezer / iTunes when you press Preview.
- **Onyx** (optional, for encrypted Rock Band audio) is a separate program
  that you install yourself. The app only runs it from locations you control
  and never from the downloads folder.

## Verifying a release

Each release includes `SHA256SUMS.txt`. Binaries are built by GitHub Actions
from the tagged source with hash-locked dependencies; they are not
code-signed, so Windows SmartScreen and macOS Gatekeeper will warn.
