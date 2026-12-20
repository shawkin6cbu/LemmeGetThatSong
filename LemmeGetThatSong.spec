# LemmeGetThatSong.spec — build with: pyinstaller LemmeGetThatSong.spec
#
# Produces a single-file executable in dist/ (a .app bundle on macOS).
# Onyx is NOT bundled; it is discovered at runtime (see lgts/mogg_crypt.py).

import sys

a = Analysis(
    ["yarg_gui.py"],
    pathex=["."],
    binaries=[],
    datas=[],
    hiddenimports=["lgts.mogg_check", "lgts.mogg_crypt", "lgts.preview",
                   "pygame", "pygame.mixer", "pygame.mixer_music"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "scipy", "pandas", "PIL",
              "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtPdf",
              "PySide6.QtOpenGL", "PySide6.QtDBus", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="LemmeGetThatSong",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX-packed executables are a common antivirus false positive.
    upx=False,
    runtime_tmpdir=None,
    console=False,          # set True while debugging to see tracebacks
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if sys.platform == "darwin":
    app = BUNDLE(
        exe,
        name="LemmeGetThatSong.app",
        bundle_identifier="io.github.shawkin6cbu.lemmegetthatsong",
        info_plist={"NSHighResolutionCapable": True,
                    "CFBundleShortVersionString": "2.0.1"},
    )
