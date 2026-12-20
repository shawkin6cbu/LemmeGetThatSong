"""app.py — the Qt interface. All network and disk work happens off the UI thread."""

from __future__ import annotations

import html
import logging
import os
import sys
import threading
from collections import OrderedDict

from PySide6.QtCore import (QAbstractTableModel, QBuffer, QByteArray, QModelIndex,
                            QObject, QRectF, QSortFilterProxyModel, Qt,
                            QTimer, QUrl, Signal, Slot)
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon,
                           QImageReader, QKeySequence, QPainter, QPainterPath, QPalette,
                           QPixmap, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                               QComboBox, QDialog, QFileDialog, QFrame,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSlider,
                               QSizePolicy, QStackedWidget, QStyledItemDelegate,
                               QTableView, QVBoxLayout, QWidget)

from . import APP_NAME, REPO_URL, __version__, download, files, net, sources, theme
from .taste import TasteEngine

try:
    from . import preview
except Exception:                                    # pragma: no cover
    preview = None
try:
    from . import mogg_check, mogg_crypt
except Exception:                                    # pragma: no cover
    mogg_check = mogg_crypt = None

log = logging.getLogger("lgts.app")

SORT_ROLE = Qt.UserRole + 1
COLS = [  # key, header, tooltip, width (0 = stretch)
    ("state", "", "In your library / download status", 34),
    ("title", "TITLE", "", 0),
    ("artist", "ARTIST", "", 160),
    ("charter", "CHARTER", "Who made the chart", 140),
    ("source", "SOURCE", "Site the chart is listed on", 116),
    ("guitar", "GTR", "Guitar difficulty (0-6)", 46),
    ("bass", "BASS", "Bass difficulty (0-6)", 48),
    ("drums", "DRM", "Drums difficulty (0-6)", 46),
    ("keys", "KEYS", "Keys difficulty (0-6)", 48),
    ("vocals", "VOX", "Vocals difficulty (0-6)", 46),
    ("downloads", "DLS", "Downloads on the source site", 62),
]
INST_COLS = set(sources.INST_CODES)
STATE_GLYPH = {"queued": "…", "downloading": "↓", "failed": "!"}


def open_url(url: str) -> bool:
    """Open a link in the browser. http(s) only: listings are untrusted."""
    if not net.is_web_url(url):
        log.warning("Refusing to open non-web URL: %r", str(url)[:120])
        return False
    return QDesktopServices.openUrl(QUrl(url))


def plain_tip(text: str) -> str:
    """Tooltip for untrusted text. Qt auto-detects HTML in tooltips, so escape."""
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def menu_text(text: str) -> str:
    return text.replace("&", "&&")


class UiBridge(QObject):
    """Run a callable on the UI thread from any worker thread."""
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run, Qt.QueuedConnection)

    @Slot(object)
    def _run(self, fn):
        try:
            fn()
        except RuntimeError:          # widget was destroyed while a job ran
            pass


def background(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


# ── table model ────────────────────────────────────────────────────────────

class ChartModel(QAbstractTableModel):
    def __init__(self, palette: dict):
        super().__init__()
        self.rows: list[dict] = []
        self.p = palette

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal:
            return None
        key, label, tip, _ = COLS[section]
        if role == Qt.DisplayRole:
            return label
        if role == Qt.ToolTipRole:
            return tip or None
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignVCenter | (
                Qt.AlignLeft if key in ("title", "artist", "charter", "source")
                else Qt.AlignHCenter))
        return None

    def data(self, index, role=Qt.DisplayRole):
        r = self.rows[index.row()]
        key = COLS[index.column()][0]
        if key == "state":
            st = r.get("state", "")
            if role == Qt.DisplayRole:
                return STATE_GLYPH.get(st) or ("✓" if r.get("owned") else "")
            if role == Qt.ForegroundRole:
                return QColor(self.p["red"] if st == "failed" else
                              self.p["accent"] if st else self.p["green"])
            if role == Qt.ToolTipRole:
                return {"queued": "Waiting to download",
                        "downloading": "Downloading",
                        "failed": "Download failed"}.get(st) or (
                    "Already in your songs folder" if r.get("owned") else None)
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            if role == SORT_ROLE:
                return 1 if r.get("owned") else 0
            return None
        val = r.get(key)
        if role == SORT_ROLE:
            return val.casefold() if isinstance(val, str) else val
        if key in INST_COLS:
            return val if role == Qt.UserRole else None
        if role == Qt.DisplayRole:
            if key == "downloads":
                return f"{val:,}" if val else "–"
            return val
        if role == Qt.ToolTipRole and key in ("title", "artist", "charter"):
            return plain_tip(val) if val else None
        if role == Qt.TextAlignmentRole and key == "downloads":
            return int(Qt.AlignCenter)
        if role == Qt.ForegroundRole and key in ("charter", "source", "downloads"):
            return QColor(self.p["sub"])
        if role == Qt.FontRole and key == "title":
            f = QFont()
            f.setWeight(QFont.DemiBold)
            return f
        return None

    def row_changed(self, chart: dict):
        for i, r in enumerate(self.rows):
            if r is chart:
                self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLS) - 1))
                return


class FilterProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.criteria: dict = {}
        self.setSortRole(SORT_ROLE)

    def set_criteria(self, **kw):
        self.criteria = kw
        self.invalidate()

    def filterAcceptsRow(self, row, parent):
        return sources.matches(self.sourceModel().rows[row], **self.criteria)


class DiffDelegate(QStyledItemDelegate):
    """Difficulty cell: a coloured number, or a faint dot when the part is absent."""

    def __init__(self, palette, parent=None):
        super().__init__(parent)
        self.p = palette

    def paint(self, painter, option, index):
        opt = option
        self.initStyleOption(opt, index)
        opt.text = ""
        opt.widget.style().drawControl(
            opt.widget.style().ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        tier = index.data(Qt.UserRole)
        tier = -1 if tier is None else tier
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor(theme.diff_color(self.p, tier))
        c = option.rect.center()
        if tier < 0:
            color.setAlpha(110)
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(c, 2, 2)
        else:
            box = QRectF(c.x() - 13, c.y() - 11, 26, 22)
            bg = QColor(color)
            bg.setAlpha(38)
            painter.setBrush(bg)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(box, 7, 7)
            f = painter.font()
            f.setBold(True)
            painter.setFont(f)
            painter.setPen(color)
            painter.drawText(box, Qt.AlignCenter, str(tier))
        painter.restore()


# ── small widgets ──────────────────────────────────────────────────────────

class DiffBars(QWidget):
    """Five instrument rows with 7-step difficulty meters."""

    def __init__(self, palette):
        super().__init__()
        self.p = palette
        self.chart: dict | None = None
        self.setMinimumHeight(5 * 24)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_chart(self, chart):
        self.chart = chart
        self.update()

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        for i, (code, label) in enumerate(sources.INSTRUMENTS):
            y = i * 24
            tier = self.chart.get(code, -1) if self.chart else -1
            painter.setPen(QColor(self.p["sub" if tier >= 0 else "muted"]))
            painter.drawText(QRectF(0, y, 62, 24), Qt.AlignVCenter | Qt.AlignLeft, label)
            x0, seg_w, gap = 66, max(8.0, (w - 66 - 34) / 7 - 4), 4
            color = QColor(theme.diff_color(self.p, tier))
            for s in range(7):
                painter.setPen(Qt.NoPen)
                painter.setBrush(color if 0 <= s <= tier else QColor(self.p["surface2"]))
                painter.drawRoundedRect(
                    QRectF(x0 + s * (seg_w + gap), y + 8, seg_w, 8), 3, 3)
            painter.setPen(color)
            f = painter.font()
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(QRectF(w - 30, y, 30, 24), Qt.AlignVCenter | Qt.AlignRight,
                             str(tier) if tier >= 0 else "–")
            f.setBold(False)
            painter.setFont(f)
        painter.end()


class ArtLabel(QLabel):
    SIZE = 180

    def __init__(self, palette):
        super().__init__()
        self.p = palette
        self.setFixedSize(self.SIZE, self.SIZE)
        self.set_art(None)

    def set_art(self, pix: QPixmap | None):
        dpr = self.devicePixelRatioF()
        side = int(self.SIZE * dpr)
        out = QPixmap(side, side)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, side, side), 14 * dpr, 14 * dpr)
        painter.setClipPath(path)
        if pix is None or pix.isNull():
            painter.fillRect(0, 0, side, side, QColor(self.p["surface2"]))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self.p["border"]))
            painter.drawEllipse(QRectF(side * .3, side * .3, side * .4, side * .4))
            painter.setBrush(QColor(self.p["surface2"]))
            painter.drawEllipse(QRectF(side * .45, side * .45, side * .1, side * .1))
        else:
            scaled = pix.scaled(side, side, Qt.KeepAspectRatioByExpanding,
                                Qt.SmoothTransformation)
            painter.drawPixmap((side - scaled.width()) // 2,
                               (side - scaled.height()) // 2, scaled)
        painter.end()
        out.setDevicePixelRatio(dpr)
        self.setPixmap(out)


def decode_image(data: bytes) -> QPixmap | None:
    """Decode album art defensively: known formats and sane dimensions only."""
    buf = QBuffer()
    buf.setData(QByteArray(data))
    buf.open(QBuffer.ReadOnly)
    reader = QImageReader(buf)
    if bytes(reader.format()).lower() not in (b"jpeg", b"jpg", b"png", b"webp", b"gif"):
        return None
    size = reader.size()
    if not size.isValid() or size.width() > 6000 or size.height() > 6000:
        return None
    if max(size.width(), size.height()) > 600:
        reader.setScaledSize(size.scaled(600, 600, Qt.KeepAspectRatio))
    img = reader.read()
    return None if img.isNull() else QPixmap.fromImage(img)


def app_icon() -> QIcon:
    pix = QPixmap(256, 256)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#7c9cff"))
    painter.drawRoundedRect(QRectF(8, 8, 240, 240), 56, 56)
    painter.setBrush(QColor("#0b0e14"))
    arrow = QPainterPath()
    arrow.moveTo(108, 56); arrow.lineTo(148, 56); arrow.lineTo(148, 124)
    arrow.lineTo(184, 124); arrow.lineTo(128, 184); arrow.lineTo(72, 124)
    arrow.lineTo(108, 124); arrow.closeSubpath()
    painter.drawPath(arrow)
    painter.drawRoundedRect(QRectF(72, 194, 112, 16), 8, 8)
    painter.end()
    return QIcon(pix)


def chip(text: str, tip: str = "", checked: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setObjectName("chip")
    b.setCheckable(True)
    b.setChecked(checked)
    b.setCursor(Qt.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
    return b


# ── settings dialog ────────────────────────────────────────────────────────

class SettingsDialog(QDialog):
    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Settings")
        self.setFixedWidth(580)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(8)

        def section(title, hint=""):
            lay.addSpacing(8)
            h = QLabel(title)
            h.setObjectName("h2")
            lay.addWidget(h)
            if hint:
                t = QLabel(hint)
                t.setObjectName("hint")
                t.setWordWrap(True)
                lay.addWidget(t)

        section("Songs folder", "Charts are saved here. Point it at a folder "
                                "YARG scans (Settings → Song Folders in YARG).")
        row = QHBoxLayout()
        self.path_edit = QLineEdit(win.songs_path)
        self.path_edit.setReadOnly(True)
        browse = QPushButton("Change…")
        browse.clicked.connect(self._browse)
        opn = QPushButton("Open")
        opn.clicked.connect(win.open_songs_folder)
        row.addWidget(self.path_edit, 1); row.addWidget(browse); row.addWidget(opn)
        lay.addLayout(row)

        section("Appearance")
        row = QHBoxLayout()
        self.theme_box = QComboBox()
        self.theme_box.addItem("Dark", "dark"); self.theme_box.addItem("Light", "light")
        self.theme_box.setCurrentIndex(1 if win.settings["theme"] == "light" else 0)
        self.scale_box = QComboBox()
        for pct in (80, 90, 100, 110, 125, 150, 175, 200):
            self.scale_box.addItem(f"{pct}%", pct / 100)
        self.scale_box.setCurrentIndex(max(0, self.scale_box.findData(
            min((80, 90, 100, 110, 125, 150, 175, 200),
                key=lambda p: abs(p / 100 - win.settings["ui_scale"])) / 100)))
        row.addWidget(QLabel("Theme")); row.addWidget(self.theme_box)
        row.addSpacing(18)
        row.addWidget(QLabel("Interface size")); row.addWidget(self.scale_box)
        row.addStretch(1)
        lay.addLayout(row)
        note = QLabel("Interface size applies the next time the app starts.")
        note.setObjectName("hint")
        lay.addWidget(note)

        section("Hidden charters",
                "Used by the “Hide official charts” filter. Comma-separated; "
                "a chart is hidden when its charter contains one of these.")
        self.charters_edit = QLineEdit(", ".join(win.settings["hidden_charters"]))
        lay.addWidget(self.charters_edit)

        section("Recommendations")
        self.rec_box = QCheckBox("Suggest artists based on what I download")
        self.rec_box.setChecked(win.settings["recommendations"])
        lay.addWidget(self.rec_box)
        t = QLabel("When on, artist names from your downloads are looked up on "
                   "musicbrainz.org and listenbrainz.org. Your history stays "
                   "on this computer.")
        t.setObjectName("hint"); t.setWordWrap(True)
        lay.addWidget(t)
        clear = QPushButton("Clear download history")
        clear.clicked.connect(self._clear_history)
        row = QHBoxLayout(); row.addWidget(clear); row.addStretch(1)
        lay.addLayout(row)

        if mogg_check:
            section("Rock Band audio repair",
                    "Some Rock Band charts ship with encrypted audio that YARG "
                    "skips. With the free Onyx toolkit installed, this app can "
                    "repair them.")
            self.onyx_label = QLabel()
            self.onyx_label.setObjectName("hint")
            self.onyx_label.setWordWrap(True)
            lay.addWidget(self.onyx_label)
            row = QHBoxLayout()
            get = QPushButton("Get Onyx")
            get.clicked.connect(
                lambda: open_url("https://github.com/mtolly/onyx/releases"))
            loc = QPushButton("Locate Onyx…")
            loc.clicked.connect(self._locate_onyx)
            rep = QPushButton("Repair my library…")
            rep.clicked.connect(win.repair_library)
            for b in (get, loc, rep):
                row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)
            self._refresh_onyx()

        lay.addSpacing(14)
        row = QHBoxLayout()
        about = QPushButton(f"{APP_NAME} {__version__} · GitHub")
        about.setObjectName("link")
        about.setCursor(Qt.PointingHandCursor)
        about.clicked.connect(lambda: open_url(REPO_URL))
        done = QPushButton("Done")
        done.setObjectName("primary")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        row.addWidget(about); row.addStretch(1); row.addWidget(done)
        lay.addLayout(row)
        # Word-wrapped labels under-report their height to the layout.
        for lbl in self.findChildren(QLabel):
            if lbl.wordWrap():
                lbl.setMinimumHeight(lbl.heightForWidth(580 - 56) + 4)

    def _browse(self):
        if self.win.choose_songs_folder(self):
            self.path_edit.setText(self.win.songs_path)

    def _clear_history(self):
        if QMessageBox.question(
                self, "Clear history",
                "Forget your download history and recommendations?"
        ) == QMessageBox.Yes:
            self.win.taste.clear()
            self.win.render_recs()

    def _refresh_onyx(self):
        path = mogg_crypt.current_binary() if mogg_crypt else ""
        self.onyx_label.setText(f"Onyx found: {path}" if path
                                else "Onyx is not installed (optional).")

    def _locate_onyx(self):
        path, _ = QFileDialog.getOpenFileName(self, "Locate the Onyx program")
        if not path:
            return
        try:
            mogg_crypt.set_binary(path)
        except Exception as e:
            QMessageBox.warning(self, "Not usable", str(e))
        self._refresh_onyx()

    def accept(self):
        s = self.win.settings
        s["hidden_charters"] = [c.strip() for c in
                                self.charters_edit.text().split(",") if c.strip()]
        s["recommendations"] = self.rec_box.isChecked()
        s["ui_scale"] = float(self.scale_box.currentData())
        new_theme = self.theme_box.currentData()
        changed = new_theme != s["theme"]
        s["theme"] = new_theme
        files.save_settings(s)
        self.win.taste.enabled = s["recommendations"]
        if changed:
            self.win.apply_theme()
        self.win.render_recs()
        self.win.apply_filters()
        super().accept()


# ── main window ────────────────────────────────────────────────────────────

class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.settings = files.load_settings()
        self.p = dict(theme.THEMES.get(self.settings["theme"], theme.DARK))
        self.songs_path = files.find_songs_path(self.settings["songs_path"])
        self.bridge = UiBridge()
        self.taste = TasteEngine()
        self.taste.enabled = self.settings["recommendations"]
        self.library = files.Library()
        self.queue: list[dict] = []
        self.active: dict | None = None
        self.current: dict | None = None
        self.search_gen = 0
        self.art_gen = 0
        self.last_query = ""
        self.last_insts: tuple = ()
        self.counts: dict = {}
        self.art_cache: OrderedDict[str, QPixmap] = OrderedDict()
        self.done_count = 0

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1320, int(screen.width() * .92)),
                    min(840, int(screen.height() * .9)))
        self.setMinimumSize(min(900, screen.width()), min(560, screen.height()))

        self._build()
        self.apply_theme()
        self.render_recs()
        self.rescan_library()

        self.research_timer = QTimer(self, singleShot=True, interval=500)
        self.research_timer.timeout.connect(self._research_if_needed)
        self.preview_timer = QTimer(self, interval=500)
        self.preview_timer.timeout.connect(self._watch_preview)

        for seq, fn in (("Ctrl+F", self.focus_search), ("Ctrl+L", self.focus_search),
                        ("Ctrl+,", self.open_settings)):
            QShortcut(QKeySequence(seq), self, activated=fn)
        QTimer.singleShot(0, self.focus_search)

    # ── layout ──────────────────────────────────────────────────────────

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QVBoxLayout()
        body.setContentsMargins(22, 18, 22, 16)
        body.setSpacing(12)
        root.addLayout(body, 1)

        # Top bar
        top = QHBoxLayout()
        top.setSpacing(10)
        a, b = QLabel("Lemme"), QLabel("GetThatSong")
        a.setObjectName("wordmark"); b.setObjectName("wordmarkAccent")
        brand = QHBoxLayout(); brand.setSpacing(0)
        brand.addWidget(a); brand.addWidget(b)
        top.addLayout(brand)
        top.addSpacing(14)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search songs, artists or albums…")
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(200)
        self.search.returnPressed.connect(self.start_search)
        top.addWidget(self.search, 1)
        self.search_btn = QPushButton("Search")
        self.search_btn.setObjectName("primary")
        self.search_btn.setCursor(Qt.PointingHandCursor)
        self.search_btn.clicked.connect(self.start_search)
        top.addWidget(self.search_btn)
        self.folder_btn = QPushButton()
        self.folder_btn.setObjectName("ghost")
        self.folder_btn.setCursor(Qt.PointingHandCursor)
        self.folder_btn.clicked.connect(lambda: self.choose_songs_folder(self))
        top.addWidget(self.folder_btn)
        gear = QPushButton("Settings")
        gear.setObjectName("ghost")
        gear.setCursor(Qt.PointingHandCursor)
        gear.setToolTip("Settings (Ctrl+,)")
        gear.clicked.connect(self.open_settings)
        top.addWidget(gear)
        body.addLayout(top)

        # Filters
        frow = QHBoxLayout()
        frow.setSpacing(7)
        lbl = QLabel("Must have")
        lbl.setObjectName("rowLabel")
        lbl.setToolTip("Pick any combination. Results must include every "
                       "instrument you select.")
        frow.addWidget(lbl)
        self.inst_chips: dict[str, QPushButton] = {}
        for code, label in sources.INSTRUMENTS:
            c = chip(label, f"Only show charts that include {label.lower()}")
            c.toggled.connect(self._instruments_changed)
            self.inst_chips[code] = c
            frow.addWidget(c)
        self.pro_chip = chip("Pro drums", "Only show charts with pro drums")
        self.pro_chip.toggled.connect(self.apply_filters)
        frow.addWidget(self.pro_chip)
        sep = QFrame(); sep.setFixedSize(1, 20)
        sep.setStyleSheet(f"background: {self.p['border']};")
        self._sep = sep
        frow.addSpacing(6); frow.addWidget(sep); frow.addSpacing(6)
        self.official_chip = chip(
            "Hide official charts",
            "Hide charts by Harmonix, Neversoft and any other charters listed "
            "in Settings: songs you probably own from the games and DLC.",
            self.settings["hide_official"])
        self.official_chip.toggled.connect(self._persist_filters)
        frow.addWidget(self.official_chip)
        self.owned_chip = chip("Hide owned", "Hide charts already in your songs folder",
                               self.settings["hide_owned"])
        self.owned_chip.toggled.connect(self._persist_filters)
        frow.addWidget(self.owned_chip)
        frow.addStretch(1)
        lbl = QLabel("Match in")
        lbl.setObjectName("rowLabel")
        frow.addWidget(lbl)
        self.scope_box = QComboBox()
        for text, val in (("Anything", "all"), ("Artist", "artist"), ("Title", "title")):
            self.scope_box.addItem(text, val)
        self.scope_box.setToolTip("Keep only results whose artist or title "
                                  "contains your search text")
        self.scope_box.currentIndexChanged.connect(self.apply_filters)
        frow.addWidget(self.scope_box)
        body.addLayout(frow)

        # Recommendations
        self.rec_row = QWidget()
        self.rec_lay = QHBoxLayout(self.rec_row)
        self.rec_lay.setContentsMargins(0, 0, 0, 0)
        self.rec_lay.setSpacing(4)
        body.addWidget(self.rec_row)

        # Content
        content = QHBoxLayout()
        content.setSpacing(14)
        body.addLayout(content, 1)

        table_card = QFrame(); table_card.setObjectName("card")
        tl = QVBoxLayout(table_card); tl.setContentsMargins(1, 1, 1, 1)
        self.stack = QStackedWidget()
        tl.addWidget(self.stack)
        content.addWidget(table_card, 1)

        empty = QWidget()
        empty.setObjectName("empty")
        el = QVBoxLayout(empty); el.setAlignment(Qt.AlignCenter); el.setSpacing(8)
        self.empty_title = QLabel("Find a song to play")
        self.empty_title.setObjectName("emptyTitle")
        self.empty_title.setAlignment(Qt.AlignCenter)
        self.empty_text = QLabel()
        self.empty_text.setObjectName("emptyText")
        self.empty_text.setAlignment(Qt.AlignCenter)
        self.empty_text.setWordWrap(True)
        self.empty_text.setTextFormat(Qt.PlainText)
        self.empty_text.setFixedWidth(520)
        el.addWidget(self.empty_title); el.addWidget(self.empty_text, 0, Qt.AlignCenter)
        self.stack.addWidget(empty)

        self.model = ChartModel(self.p)
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setSortingEnabled(True)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(lambda _i: self.download_selected())
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(-1, Qt.AscendingOrder)
        hh.setMinimumSectionSize(30)
        self.diff_delegate = DiffDelegate(self.p, self.table)
        for i, (key, _l, _t, width) in enumerate(COLS):
            if width:
                hh.setSectionResizeMode(
                    i, QHeaderView.Interactive if key in ("artist", "charter")
                    else QHeaderView.Fixed)
                self.table.setColumnWidth(i, width)
            else:
                hh.setSectionResizeMode(i, QHeaderView.Stretch)
            if key in INST_COLS:
                self.table.setItemDelegateForColumn(i, self.diff_delegate)
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        QShortcut(QKeySequence(Qt.Key_Return), self.table,
                  activated=self.download_selected, context=Qt.WidgetShortcut)
        self.stack.addWidget(self.table)

        # Detail panel
        detail = QFrame(); detail.setObjectName("card")
        detail.setFixedWidth(272)
        outer = QVBoxLayout(detail)
        outer.setContentsMargins(6, 18, 6, 18)
        outer.setSpacing(4)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        info = QWidget()
        info.setAttribute(Qt.WA_TranslucentBackground)
        dl = QVBoxLayout(info)
        dl.setContentsMargins(12, 0, 12, 0)
        dl.setSpacing(2)
        scroll.setWidget(info)
        outer.addWidget(scroll, 1)
        self.art = ArtLabel(self.p)
        dl.addWidget(self.art, 0, Qt.AlignHCenter)
        dl.addSpacing(12)
        self.d_title = QLabel("Nothing selected"); self.d_title.setObjectName("dTitle")
        self.d_artist = QLabel("Pick a chart to see its details")
        self.d_artist.setObjectName("dArtist")
        self.d_meta = QLabel(""); self.d_meta.setObjectName("dMeta")
        for w in (self.d_title, self.d_artist, self.d_meta):
            w.setWordWrap(True)
            w.setTextFormat(Qt.PlainText)        # listings are untrusted text
            dl.addWidget(w)
        dl.addSpacing(12)
        self.bars = DiffBars(self.p)
        dl.addWidget(self.bars)
        dl.addStretch(1)
        dl = QVBoxLayout()
        dl.setContentsMargins(12, 8, 12, 0)
        dl.setSpacing(4)
        outer.addLayout(dl)
        self.dl_btn = QPushButton("Download")
        self.dl_btn.setObjectName("primary")
        self.dl_btn.setCursor(Qt.PointingHandCursor)
        self.dl_btn.setEnabled(False)
        self.dl_btn.clicked.connect(self.download_selected)
        dl.addWidget(self.dl_btn)
        dl.addSpacing(4)
        row = QHBoxLayout(); row.setSpacing(8)
        self.preview_btn = QPushButton("Preview")
        self.preview_btn.setToolTip("Play a 30-second sample of the song")
        self.preview_btn.setEnabled(False)
        self.preview_btn.clicked.connect(self.toggle_preview)
        self.page_btn = QPushButton("Source page")
        self.page_btn.setToolTip("Open this chart's page in your browser")
        self.page_btn.setEnabled(False)
        self.page_btn.clicked.connect(self.open_source_page)
        row.addWidget(self.preview_btn); row.addWidget(self.page_btn)
        dl.addLayout(row)
        if preview is not None:
            dl.addSpacing(4)
            vrow = QHBoxLayout(); vrow.setSpacing(10)
            vlbl = QLabel("Volume")
            vlbl.setObjectName("dMeta")
            self.volume = QSlider(Qt.Horizontal)
            self.volume.setRange(0, 100)
            self.volume.setPageStep(10)
            self.volume.setValue(round(
                max(0.0, min(self.settings["preview_volume"], 1.0)) * 100))
            self.volume.setToolTip("Preview volume")
            self.volume.setAccessibleName("Preview volume")
            self.volume.valueChanged.connect(self._volume_changed)
            self.volume.sliderReleased.connect(self._volume_saved)
            preview.set_volume(self.volume.value() / 100)
            vrow.addWidget(vlbl); vrow.addWidget(self.volume, 1)
            dl.addLayout(vrow)
        content.addWidget(detail)

        # Status bar
        bar = QFrame(); bar.setObjectName("statusBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(22, 8, 22, 8)
        bl.setSpacing(14)
        self.status = QLabel("Ready")
        self.status.setObjectName("status")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bl.addWidget(self.status, 1)
        self.queue_lbl = QLabel(""); self.queue_lbl.setObjectName("queue")
        bl.addWidget(self.queue_lbl)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(170)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.hide()
        bl.addWidget(self.progress)
        root.addWidget(bar)

        self._refresh_folder_ui()

    def apply_theme(self):
        self.p.clear()
        self.p.update(theme.THEMES.get(self.settings["theme"], theme.DARK))
        pal = QPalette()
        for role, key in ((QPalette.Window, "bg"), (QPalette.Base, "surface"),
                          (QPalette.Button, "surface2"), (QPalette.Text, "text"),
                          (QPalette.WindowText, "text"), (QPalette.ButtonText, "text"),
                          (QPalette.Highlight, "accent"),
                          (QPalette.HighlightedText, "accent_text"),
                          (QPalette.PlaceholderText, "muted")):
            pal.setColor(role, QColor(self.p[key]))
        QApplication.instance().setPalette(pal)
        QApplication.instance().setStyleSheet(theme.stylesheet(self.settings["theme"]))
        self._sep.setStyleSheet(f"background: {self.p['border']};")
        self.art.set_art(self.art_cache.get(
            self.current.get("art_url", "")) if self.current else None)
        self.bars.update()
        self.table.viewport().update()

    # ── helpers ─────────────────────────────────────────────────────────

    def ui(self, fn):
        self.bridge.call.emit(fn)

    def say(self, text: str):
        self.status.setText(" ".join(str(text).split())[:300])

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def notify(self, title: str, text: str, error: bool = False):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning if error else QMessageBox.Information)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.PlainText)
        box.setText(text)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.open()                       # non-blocking: the queue keeps going

    def _refresh_folder_ui(self):
        name = os.path.basename(self.songs_path.rstrip("/\\")) or self.songs_path
        self.folder_btn.setText(f"Folder: {name[:22]}")
        self.folder_btn.setToolTip(plain_tip(
            f"Charts are saved to:\n{self.songs_path}\n\nClick to change."))
        self.empty_text.setText(
            "Search Chorus Encore, RhythmVerse and YARG Charts at once.\n"
            f"Downloads go to {self.songs_path}")

    def choose_songs_folder(self, parent) -> bool:
        start = self.songs_path if os.path.isdir(self.songs_path) \
            else os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(parent, "Choose your YARG songs folder",
                                                start)
        if not path:
            return False
        self.songs_path = os.path.normpath(path)
        self.settings["songs_path"] = self.songs_path
        files.save_settings(self.settings)
        self._refresh_folder_ui()
        self.rescan_library()
        return True

    def open_songs_folder(self):
        if not os.path.isdir(self.songs_path):
            self.notify("Folder not found",
                        f"This folder does not exist yet:\n{self.songs_path}\n\n"
                        "It is created on your first download.", error=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.songs_path))

    def open_settings(self):
        SettingsDialog(self).exec()

    # ── library ─────────────────────────────────────────────────────────

    def rescan_library(self):
        path = self.songs_path

        def work():
            lib = files.scan_library(path)
            self.ui(lambda: self._library_ready(path, lib))
        background(work)

    def _library_ready(self, path, lib):
        if path != self.songs_path:
            return
        self.library = lib
        for r in self.model.rows:
            r["owned"] = lib.owns(r["artist"], r["title"])
        if self.model.rows:
            self.model.dataChanged.emit(self.model.index(0, 0),
                                        self.model.index(len(self.model.rows) - 1, 0))
            self.apply_filters()
        elif lib.count:
            self.say(f"Found {lib.count:,} charts in your songs folder "
                     "(including subfolders)")

    # ── recommendations ─────────────────────────────────────────────────

    def render_recs(self):
        while self.rec_lay.count():
            item = self.rec_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        names = (self.taste.recommendations + self.taste.discovery)[:10]
        if not (self.settings["recommendations"] and names):
            self.rec_row.hide()
            return
        lbl = QLabel("For you")
        lbl.setObjectName("rowLabel")
        tags = ", ".join(t for t, _ in self.taste.top_tags(6))
        lbl.setToolTip(plain_tip("Suggested from what you have downloaded"
                                 + (f"\nYour top genres: {tags}" if tags else "")))
        self.rec_lay.addWidget(lbl)
        self.rec_lay.addSpacing(4)
        for name in names:
            b = QPushButton(menu_text(name[:40]))
            b.setObjectName("rec")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, n=name: self.search_for(n))
            self.rec_lay.addWidget(b)
        self.rec_lay.addStretch(1)
        self.rec_row.show()

    def search_for(self, text: str):
        self.search.setText(text)
        self.start_search()

    # ── search + filters ────────────────────────────────────────────────

    def selected_instruments(self) -> tuple:
        return tuple(c for c, b in self.inst_chips.items() if b.isChecked())

    def _instruments_changed(self):
        self.apply_filters()
        self.research_timer.start()

    def _research_if_needed(self):
        # The sites return better matches when told which parts are wanted,
        # so refresh in the background after the chips settle.
        if self.last_query and self.selected_instruments() != self.last_insts:
            self.start_search(keep_results=True)

    def _persist_filters(self):
        self.settings["hide_official"] = self.official_chip.isChecked()
        self.settings["hide_owned"] = self.owned_chip.isChecked()
        files.save_settings(self.settings)
        self.apply_filters()

    def apply_filters(self):
        self.proxy.set_criteria(
            instruments=self.selected_instruments(),
            pro_drums=self.pro_chip.isChecked(),
            hidden_charters=sources.parse_charters(self.settings["hidden_charters"])
            if self.official_chip.isChecked() else (),
            hide_owned=self.owned_chip.isChecked(),
            scope=self.scope_box.currentData(), needle=self.last_query)
        self._update_result_status()

    def _update_result_status(self):
        total, shown = len(self.model.rows), self.proxy.rowCount()
        if not self.last_query:
            return
        if not total:
            self.empty_title.setText("No charts found")
            self.empty_text.setText("Try a different spelling, or fewer words.")
            self.stack.setCurrentIndex(0)
        elif not shown:
            self.empty_title.setText("Everything is filtered out")
            self.empty_text.setText(f"{total} charts matched your search, but "
                                    "none pass the filters above.")
            self.stack.setCurrentIndex(0)
        else:
            self.stack.setCurrentIndex(1)
        parts = [f"{name} {n}" if n is not None else f"{name} unavailable"
                 for name, n in self.counts.items()]
        head = f"{shown} of {total} charts" if shown != total else f"{total} charts"
        self.say(f"{head}  ·  " + "  ·  ".join(parts))

    def start_search(self, keep_results: bool = False):
        q = " ".join(self.search.text().split())
        if keep_results:
            q = self.last_query
        if not q:
            return
        self.search_gen += 1
        gen = self.search_gen
        insts = self.selected_instruments()
        self.last_query, self.last_insts = q, insts
        self.search_btn.setEnabled(False)
        self.search_btn.setText("Searching…")
        self.say(f"Searching for “{q}”…")
        if not keep_results:
            self.model.set_rows([])
            self._show_chart(None)
            self.empty_title.setText("Searching…")
            self.empty_text.setText("Asking Chorus Encore, RhythmVerse and YARG Charts.")
            self.stack.setCurrentIndex(0)

        def work():
            try:
                rows, counts = sources.search_all(q, insts)
            except Exception as e:
                log.error("Search failed: %s", e)
                rows, counts = [], {n: None for n in sources.SOURCE_NAMES}
            self.ui(lambda: self._search_done(gen, rows, counts))
        background(work)

    def _search_done(self, gen, rows, counts):
        if gen != self.search_gen:
            return                                   # a newer search superseded this
        self.search_btn.setEnabled(True)
        self.search_btn.setText("Search")
        for r in rows:
            r["owned"] = self.library.owns(r["artist"], r["title"])
        self.counts = counts
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.proxy.sort(-1)
        self.model.set_rows(rows)
        self.apply_filters()
        if all(v is None for v in counts.values()):
            self.empty_title.setText("Could not reach the chart sites")
            self.empty_text.setText("Check your internet connection and try again.")
        self._show_chart(None)
        if self.proxy.rowCount():
            self.table.scrollToTop()

    # ── selection + detail panel ────────────────────────────────────────

    def selected_charts(self) -> list[dict]:
        rows = sorted({self.proxy.mapToSource(i).row()
                       for i in self.table.selectionModel().selectedRows()})
        return [self.model.rows[r] for r in rows if 0 <= r < len(self.model.rows)]

    def _selection_changed(self, *_):
        charts = self.selected_charts()
        cur = self.table.currentIndex()
        chart = None
        if cur.isValid() and charts:
            chart = self.model.rows[self.proxy.mapToSource(cur).row()]
            if chart not in charts:
                chart = charts[-1]
        self._show_chart(chart, len(charts))

    def _show_chart(self, c: dict | None, n_selected: int = 0):
        self.current = c
        self.bars.set_chart(c)
        has = c is not None
        self.dl_btn.setEnabled(has)
        self.preview_btn.setEnabled(has and preview is not None)
        self.page_btn.setEnabled(has and bool(c.get("page_url")))
        self.dl_btn.setText(f"Download {n_selected} charts" if n_selected > 1
                            else "Download again" if has and c.get("owned")
                            else "Download")
        if not has:
            self.d_title.setText("Nothing selected")
            self.d_artist.setText("Pick a chart to see its details")
            self.d_meta.setText("")
            self.art.set_art(None)
            return
        self.d_title.setText(c["title"])
        self.d_artist.setText(c["artist"])
        meta = [c["album"]] if c.get("album") else []
        if c.get("charter"):
            meta.append(f"Charted by {c['charter']}")
        tail = c["source"] + (f"  ·  {c['downloads']:,} downloads"
                              if c.get("downloads") else "")
        if c.get("has_pro"):
            tail += "  ·  Pro drums"
        meta.append(tail)
        self.d_meta.setText("\n".join(meta))
        self._load_art(c.get("art_url", ""))

    def _load_art(self, url: str):
        self.art_gen += 1
        gen = self.art_gen
        if url in self.art_cache:
            self.art.set_art(self.art_cache[url])
            return
        self.art.set_art(None)
        if not url:
            return

        def work():
            try:
                data = net.fetch_bytes(url, net.MAX_IMAGE_BYTES, timeout=8)
            except Exception as e:
                log.debug("Art fetch failed: %s", e)
                return
            self.ui(lambda: self._art_ready(gen, url, data))
        background(work)

    def _art_ready(self, gen, url, data):
        pix = decode_image(data)
        if pix is None:
            return
        self.art_cache[url] = pix
        while len(self.art_cache) > 60:
            self.art_cache.popitem(last=False)
        if gen == self.art_gen:
            self.art.set_art(pix)

    def _context_menu(self, pos):
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        charts = self.selected_charts()
        c = self.model.rows[self.proxy.mapToSource(index).row()]
        menu = QMenu(self)
        n = len(charts)
        menu.addAction(f"Download {n} charts" if n > 1 else "Download",
                       self.download_selected)
        if n <= 1:
            act = menu.addAction("Open source page", self.open_source_page)
            act.setEnabled(bool(c.get("page_url")))
            menu.addSeparator()
            menu.addAction(menu_text(f"More by {c['artist'][:40]}"),
                           lambda: self.search_for(c["artist"]))
            menu.addAction("Copy “Artist – Title”", lambda: QApplication.clipboard()
                           .setText(f"{c['artist']} - {c['title']}"))
            if c.get("charter"):
                menu.addSeparator()
                menu.addAction(menu_text(f"Always hide charts by {c['charter'][:40]}"),
                               lambda: self._hide_charter(c["charter"]))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _hide_charter(self, name: str):
        lst = self.settings["hidden_charters"]
        if name.casefold() not in [x.casefold() for x in lst]:
            lst.append(name)
        self.official_chip.setChecked(True)
        self._persist_filters()

    def open_source_page(self):
        if self.current and not open_url(self.current.get("page_url", "")):
            self.say("This chart has no source page link")

    # ── preview ─────────────────────────────────────────────────────────

    def toggle_preview(self):
        if preview is None:
            return
        if preview.is_playing():
            preview.stop()
            self._watch_preview()
            return
        c = self.current
        if not c:
            return
        self.preview_btn.setEnabled(False)
        self.preview_btn.setText("Loading…")

        def work():
            p = preview.lookup(c["artist"], c["title"])
            ok = bool(p) and preview.play(p)
            self.ui(lambda: self._preview_started(p, ok))
        background(work)

    def _preview_started(self, p, ok):
        self.preview_btn.setEnabled(self.current is not None)
        self.preview_btn.setText("Stop" if ok else "Preview")
        if ok:
            self.say(f"Playing preview: {p.artist} – {p.title}")
            self.preview_timer.start()
        elif not p:
            self.say("No preview found for this song")
        elif QMessageBox.question(
                self, "Preview",
                "Only an Apple Music sample was found for this song, and the "
                "app cannot play that format.\nOpen it in your browser "
                "instead?") == QMessageBox.Yes:
            open_url(p.url)

    def _volume_changed(self, value: int):
        preview.set_volume(value / 100)
        self.settings["preview_volume"] = value / 100
        if not self.volume.isSliderDown():       # keyboard / wheel / click
            self._volume_saved()

    def _volume_saved(self):
        files.save_settings(self.settings)

    def _watch_preview(self):
        if not preview.is_playing():
            self.preview_timer.stop()
            self.preview_btn.setText("Preview")

    # ── downloads ───────────────────────────────────────────────────────

    def download_selected(self):
        charts = self.selected_charts()
        if not charts:
            return
        added, no_link = 0, []
        for c in charts:
            if c.get("state") in ("queued", "downloading"):
                continue
            if not c.get("dl"):
                no_link.append(c)
                continue
            c["state"] = "queued"
            self.model.row_changed(c)
            self.queue.append(c)
            added += 1
        if no_link:
            c = no_link[0]
            if len(charts) == 1 and c.get("page_url"):
                if QMessageBox.question(
                        self, "No direct download",
                        "This chart has no direct download link.\n"
                        "Open its page in your browser?") == QMessageBox.Yes:
                    open_url(c["page_url"])
            else:
                self.say(f"{len(no_link)} chart(s) have no direct download link")
        if added:
            self._pump()

    def _pump(self):
        self._update_queue_ui()
        if self.active or not self.queue:
            return
        chart = self.queue.pop(0)
        self.active = chart
        chart["state"] = "downloading"
        self.model.row_changed(chart)
        self._update_queue_ui()
        self.progress.setRange(0, 0)                 # busy until size is known
        self.progress.show()
        label = f"{chart['artist']} – {chart['title']}"
        self.say(f"Downloading {label}…")
        songs_dir = self.songs_path
        last = [0.0]

        def on_progress(got, total):
            import time
            now = time.monotonic()
            if now - last[0] < 0.08 and got != total:
                return
            last[0] = now
            mb = got / 1048576
            text = (f"Downloading {label}  ·  {mb:.1f} / {total / 1048576:.1f} MB"
                    if total else f"Downloading {label}  ·  {mb:.1f} MB")
            self.ui(lambda: (self.progress.setRange(0, 1000 if total else 0),
                             self.progress.setValue(int(got / total * 1000) if total else 0),
                             self.say(text)))

        def work():
            try:
                path, note = download.download_chart(
                    chart, songs_dir, on_progress,
                    lambda t: self.ui(lambda: self.say(f"{label}  ·  {t}")))
                self.ui(lambda: self._download_done(chart, path, note, None))
            except download.DownloadError as e:
                msg = str(e)
                self.ui(lambda: self._download_done(chart, "", "", msg))
            except Exception as e:
                log.exception("Download crashed")
                msg = f"Unexpected error: {e}"
                self.ui(lambda: self._download_done(chart, "", "", msg))
        background(work)

    def _download_done(self, chart, path, note, error):
        self.active = None
        label = f"{chart['artist']} – {chart['title']}"
        if error:
            chart["state"] = "failed"
            self.say(f"Failed: {label}")
            self.notify("Download failed", f"{label}\n\n{error}", error=True)
        else:
            chart["state"] = ""
            chart["owned"] = True
            self.library.add(chart["artist"], chart["title"])
            self.done_count += 1
            self.say(f"Saved {label}  →  {path}")
            if note:
                self.notify("Downloaded, with a note", f"{label}\n\n{note}")
            if chart.get("artist") and self.settings["recommendations"]:
                self.taste.record_download(chart["artist"])
                self.taste.background_update(
                    [chart["artist"]], callback=lambda: self.ui(self.render_recs))
        self.model.row_changed(chart)
        if chart is self.current:
            self._selection_changed()
        if not self.queue:
            self.progress.hide()
            if self.owned_chip.isChecked():
                self.proxy.invalidate()
        self._pump()

    def _update_queue_ui(self):
        n = len(self.queue) + (1 if self.active else 0)
        self.queue_lbl.setText(f"{n} downloading" if n > 1 else "")

    # ── library audio repair ────────────────────────────────────────────

    def repair_library(self):
        if not mogg_check.decryptor_available():
            self.notify("Onyx needed",
                        "Repairing encrypted Rock Band audio needs the Onyx "
                        "toolkit. Use “Get Onyx”, install it, then “Locate "
                        "Onyx…” in Settings.", error=True)
            return
        path = self.songs_path
        if QMessageBox.question(
                self, "Repair library audio",
                f"Scan {path} for encrypted Rock Band audio and repair it?\n\n"
                "This rewrites .mogg files in place and unpacks CON files. "
                "Back up first if you are unsure.") != QMessageBox.Yes:
            return
        self.say("Scanning library…")

        def work():
            try:
                songs, moggs, errs = mogg_check.fix_library(
                    path, progress=lambda i, n, p: self.ui(lambda: self.say(
                        f"Repairing {i + 1}/{n}: {os.path.basename(p)}")))
            except Exception as e:
                msg = str(e)
                self.ui(lambda: self.notify("Repair failed", msg, error=True))
                return
            msg = f"Repaired {songs} song(s), {moggs} audio file(s)."
            if errs:
                msg += "\n\nProblems:\n" + "\n".join(errs[:10])
                if len(errs) > 10:
                    msg += f"\n…and {len(errs) - 10} more."
            self.ui(lambda: (self.say(msg.splitlines()[0]),
                             self.notify("Library repair", msg)))
        background(work)

    def closeEvent(self, event):
        if preview:
            preview.stop()
        if self.active or self.queue:
            if QMessageBox.question(
                    self, "Downloads in progress",
                    "Downloads are still running. Quit anyway?") != QMessageBox.Yes:
                event.ignore()
                return
        event.accept()


def main() -> int:
    logging.basicConfig(level=logging.INFO, datefmt="%H:%M:%S",
                        format="%(asctime)s [%(levelname)s] %(message)s")
    if len(sys.argv) == 2 and sys.argv[1] == "--selfcheck":
        # Maintenance/CI hook: can this build play previews?
        ok = preview is not None and preview._audio() is not None
        print(f"{APP_NAME} {__version__}: preview playback "
              f"{'available' if ok else 'UNAVAILABLE'}")
        return 0 if ok else 1
    if len(sys.argv) == 4 and sys.argv[1] == "--extract":
        # Maintenance/CI hook: unpack one RAR/7z with the app's own extractor
        # (and its safety filter) to check that a packaged build can do it.
        try:
            skipped = files.extract_archive(sys.argv[2], sys.argv[3])
        except files.ArchiveError as e:
            print(f"extract failed: {e}")
            return 1
        print(f"extracted to {sys.argv[3]} ({len(skipped)} skipped)")
        return 0
    # Interface size: Qt already follows the OS display scaling; this is an
    # extra multiplier for people who want the app larger or smaller.
    scale = files.load_settings()["ui_scale"]
    try:
        scale = float(os.environ.get("LGTS_UI_SCALE", scale))
    except ValueError:
        scale = 1.0
    scale = max(0.6, min(scale, 2.5))
    if abs(scale - 1.0) > 0.01 and "QT_SCALE_FACTOR" not in os.environ:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"

    QImageReader.setAllocationLimit(128)              # MB, per decoded image
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    return app.exec()
