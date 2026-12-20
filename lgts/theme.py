"""theme.py — colours and the Qt stylesheet. No logic."""

from __future__ import annotations

DARK = dict(
    bg="#0f1115", surface="#171a21", surface2="#1f242e", hover="#262c38",
    border="#2a303c", text="#e8ebf1", sub="#a0a8b7", muted="#6c7484",
    accent="#7c9cff", accent_hover="#93aeff", accent_text="#0b0e14",
    select="#243055", green="#5fd38d", yellow="#f2c94c", orange="#f2994a",
    red="#ef6b73", purple="#b594f7",
)

LIGHT = dict(
    bg="#f4f5f8", surface="#ffffff", surface2="#eceef3", hover="#e2e5ec",
    border="#d9dde5", text="#1b1e25", sub="#566072", muted="#8a93a3",
    accent="#3b5bdb", accent_hover="#2f4cc4", accent_text="#ffffff",
    select="#dbe4ff", green="#1f9d57", yellow="#b7860b", orange="#d9730d",
    red="#d6404a", purple="#7c4ddb",
)

THEMES = {"dark": DARK, "light": LIGHT}


def diff_color(p: dict, tier: int) -> str:
    """Colour for a 0-6 difficulty tier."""
    if tier < 0:
        return p["muted"]
    return (p["green"], p["green"], p["yellow"], p["yellow"],
            p["orange"], p["red"], p["red"])[min(tier, 6)]


QSS = """
* { font-size: 14px; }
QWidget { background: %(bg)s; color: %(text)s; }
QToolTip { background: %(surface2)s; color: %(text)s;
           border: 1px solid %(border)s; padding: 5px 8px; border-radius: 6px; }

QLabel, QWidget#empty, QStackedWidget { background: transparent; }
QLabel#wordmark { font-size: 20px; font-weight: 700; }
QLabel#wordmarkAccent { font-size: 20px; font-weight: 700; color: %(accent)s; }
QLabel#rowLabel { color: %(sub)s; font-size: 13px; font-weight: 600; }
QLabel#dTitle { font-size: 19px; font-weight: 700; }
QLabel#dArtist { font-size: 15px; color: %(sub)s; }
QLabel#dMeta { font-size: 13px; color: %(muted)s; }
QLabel#emptyTitle { font-size: 22px; font-weight: 700; }
QLabel#emptyText { font-size: 14px; color: %(sub)s; }
QLabel#status { color: %(sub)s; font-size: 13px; }
QLabel#queue { color: %(accent)s; font-size: 13px; font-weight: 600; }
QLabel#h2 { font-size: 15px; font-weight: 700; }
QLabel#hint { color: %(sub)s; font-size: 13px; }

QFrame#card { background: %(surface)s; border: 1px solid %(border)s;
              border-radius: 14px; }
QFrame#statusBar { background: %(surface)s; border-top: 1px solid %(border)s; }

QLineEdit { background: %(surface)s; border: 1px solid %(border)s;
            border-radius: 10px; padding: 8px 12px;
            selection-background-color: %(accent)s;
            selection-color: %(accent_text)s; }
QLineEdit:focus { border: 1px solid %(accent)s; }
QLineEdit#search { font-size: 17px; padding: 12px 16px; border-radius: 13px; }

QPushButton { background: %(surface2)s; border: 1px solid %(border)s;
              border-radius: 10px; padding: 8px 14px; }
QPushButton:hover { background: %(hover)s; }
QPushButton:pressed { background: %(border)s; }
QPushButton:disabled { color: %(muted)s; }
QPushButton:focus { border: 1px solid %(accent)s; }

QPushButton#primary { background: %(accent)s; color: %(accent_text)s;
                      border: none; font-weight: 700; font-size: 15px;
                      padding: 12px 18px; border-radius: 12px; }
QPushButton#primary:hover { background: %(accent_hover)s; }
QPushButton#primary:disabled { background: %(surface2)s; color: %(muted)s; }

QPushButton#chip { border-radius: 15px; padding: 5px 13px; font-size: 13px;
                   background: %(surface)s; color: %(sub)s; }
QPushButton#chip:hover { background: %(hover)s; color: %(text)s; }
QPushButton#chip:checked { background: %(accent)s; color: %(accent_text)s;
                           border: 1px solid %(accent)s; }
QPushButton#rec { border-radius: 15px; padding: 5px 13px; font-size: 13px;
                  background: transparent; color: %(accent)s; }
QPushButton#rec:hover { background: %(select)s; }
QPushButton#ghost { background: transparent; border: 1px solid transparent;
                    color: %(sub)s; padding: 8px 10px; }
QPushButton#ghost:hover { background: %(hover)s; color: %(text)s; }
QPushButton#link { background: transparent; border: none; color: %(accent)s;
                   padding: 2px; text-align: left; }

QComboBox { background: %(surface)s; border: 1px solid %(border)s;
            border-radius: 10px; padding: 6px 12px; min-width: 96px; }
QComboBox:hover { background: %(hover)s; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: %(surface)s; border: 1px solid %(border)s;
            selection-background-color: %(select)s; selection-color: %(text)s;
            outline: 0; padding: 4px; }

QCheckBox { spacing: 8px; background: transparent; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px;
                       border: 2px solid %(muted)s; background: %(surface)s; }
QCheckBox::indicator:checked { background: %(accent)s; border: 2px solid %(accent)s; }

QTableView { background: %(surface)s; border: none; outline: 0;
             selection-background-color: %(select)s; selection-color: %(text)s;
             gridline-color: transparent; }
QTableView::item { padding: 0 8px; border: none; }
QTableView::item:hover { background: %(surface2)s; }
QTableView::item:selected { background: %(select)s; color: %(text)s; }
QHeaderView { background: %(surface)s; }
QHeaderView::section { background: %(surface)s; color: %(muted)s; border: none;
                       border-bottom: 1px solid %(border)s; padding: 9px 8px;
                       font-size: 12px; font-weight: 700; }
QHeaderView::section:hover { color: %(text)s; }
QTableCornerButton::section { background: %(surface)s; border: none; }

QScrollBar:vertical { background: transparent; width: 12px; margin: 2px; }
QScrollBar::handle:vertical { background: %(border)s; border-radius: 4px;
                              min-height: 36px; }
QScrollBar::handle:vertical:hover { background: %(muted)s; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QScrollBar:horizontal { height: 0; }

QSlider::groove:horizontal { height: 6px; border-radius: 3px;
                             background: %(surface2)s; }
QSlider::sub-page:horizontal { background: %(accent)s; border-radius: 3px; }
QSlider::handle:horizontal { width: 16px; height: 16px; margin: -5px 0;
                             border-radius: 8px; background: %(text)s; }
QSlider::handle:horizontal:hover { background: %(accent_hover)s; }
QSlider:focus { outline: none; }

QProgressBar { background: %(surface2)s; border: none; border-radius: 3px;
               max-height: 6px; min-height: 6px; }
QProgressBar::chunk { background: %(accent)s; border-radius: 3px; }

QMenu { background: %(surface)s; border: 1px solid %(border)s;
        border-radius: 10px; padding: 6px; }
QMenu::item { padding: 7px 22px 7px 14px; border-radius: 6px; }
QMenu::item:selected { background: %(select)s; }
QMenu::item:disabled { color: %(muted)s; }
QMenu::separator { height: 1px; background: %(border)s; margin: 5px 8px; }

QDialog { background: %(bg)s; }
QMessageBox { background: %(surface)s; }
QScrollArea { border: none; background: transparent; }
"""


def stylesheet(name: str) -> str:
    return QSS % THEMES.get(name, DARK)
