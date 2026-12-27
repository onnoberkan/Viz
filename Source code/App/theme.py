"""Colors, type and controls, matching Perception in its light appearance."""

import atexit
from pathlib import Path
import shutil
import tempfile

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

BACKGROUND = '#FFFFFF'
SURFACE = '#F5F5F5'
HEADER = '#EAEAEA'
HOVER = '#F0F0F0'
HIGHLIGHT = '#EDF1F6'
BORDER = '#E1E1E1'
BORDER_STRONG = '#D2D2D2'
TEXT = '#272727'
MUTED = '#636363'
DISABLED = '#6C6C6C'
ACCENT = '#4A6FA5'
ACCENT_HOVER = '#426393'
ACCENT_DARK = '#354459'
SUCCESS = '#2F6F50'
WARNING = '#8A4B08'
AMBER = '#D97706'
ERROR = '#C0392B'
# The order curves take their colors in.
CURVES = ('#4A6FA5', '#2E7D4F', '#C47D2A', '#8B6DAF', '#4A9B8E', '#C0392B', '#7A8B8C', '#D97757')
SPIKES = ERROR
QUALITY = {'neural': SUCCESS, 'noisy': AMBER, 'quiet': AMBER, 'noise': ERROR, 'unconnected': ERROR, 'flat': ERROR, 'clipped': ERROR}
# Amber is too light for small text, so words use the darker shade.
QUALITY_TEXT = {**QUALITY, 'noisy': WARNING, 'quiet': WARNING}


def mark_images():
    """The tick of a check box and the arrows of the fields, as files, because a style sheet can only name files."""
    folder = Path(tempfile.mkdtemp(prefix='viz-marks-'))
    atexit.register(shutil.rmtree, folder, True)
    marks = {'tick': ([(2.2, 6.4), (4.9, 9.1), (9.9, 3.1)], '#FFFFFF', 1.5),
             'down': ([(3, 4.5), (6, 7.5), (9, 4.5)], MUTED, 1.3), 'up': ([(3, 7.5), (6, 4.5), (9, 7.5)], MUTED, 1.3)}
    for name, (points, color, width) in marks.items():
        for scale, suffix in ((1, ''), (2, '@2x')):
            image = QImage(12 * scale, 12 * scale, QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.scale(scale, scale)
            painter.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline([QPointF(x, y) for x, y in points])
            painter.end()
            image.save(str(folder / f'{name}{suffix}.png'))
    return {name: (folder / f'{name}.png').as_posix() for name in marks}


def apply(app):
    app.setStyle('Fusion')
    app.setFont(QFont('Arial', 12))
    marks = mark_images()
    app.setStyleSheet(f'''
        QWidget {{ background: {BACKGROUND}; color: {TEXT}; font-family: Arial;
            selection-background-color: {ACCENT}; selection-color: white; }}
        QWidget:disabled {{ color: {DISABLED}; }}
        QLabel {{ background: transparent; }}
        QLabel#muted {{ color: {MUTED}; font-size: 11px; }}
        QLabel#heading {{ font-size: 16px; font-weight: 600; }}
        QLabel#subheading {{ color: {ACCENT}; font-size: 10px; font-weight: 700; letter-spacing: 0.8px; }}
        QLabel#title {{ font-size: 13px; font-weight: 600; }}
        QLabel#plottitle {{ font-size: 12px; }}
        QLabel#position {{ color: {MUTED}; font-size: 11px; padding: 0 2px; }}
        QLabel#empty {{ color: {MUTED}; font-size: 13px; padding: 10px; }}
        QToolTip {{ background: {BACKGROUND}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 4px 6px; }}
        QWidget#cover {{ background: rgba(39, 39, 39, 60); }}
        QFrame#strip {{ background: {BACKGROUND}; border: none; border-bottom: 1px solid {BORDER_STRONG}; }}

        QPushButton, QToolButton {{ background: {BACKGROUND}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 6px;
            padding: 5px 12px; font-size: 12px; font-weight: 600; min-height: 16px; }}
        QPushButton:hover, QToolButton:hover {{ background: {HOVER}; border-color: {BORDER_STRONG}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {HIGHLIGHT}; }}
        QPushButton:disabled, QToolButton:disabled {{ background: {SURFACE}; color: #A0A0A0; border-color: {BORDER}; }}
        QPushButton#primary {{ background: {ACCENT}; color: white; border-color: {ACCENT}; }}
        QPushButton#primary:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
        QPushButton#primary:disabled {{ background: {BORDER}; color: {DISABLED}; border-color: {BORDER}; }}
        QPushButton#link {{ border: none; background: transparent; color: {ACCENT}; padding: 1px 4px; font-size: 11px; min-height: 13px; }}
        QPushButton#link:hover {{ color: {ACCENT_DARK}; }}
        QToolButton#step {{ border: none; background: transparent; color: {MUTED}; padding: 3px 8px; font-size: 16px; }}
        QToolButton#step:hover {{ background: {HOVER}; color: {TEXT}; }}
        QToolButton#step:disabled {{ color: #BEBEBE; }}
        QToolButton#menu {{ padding-right: 24px; }}
        QToolButton#menu::menu-indicator {{ image: url({marks['down']}); subcontrol-origin: padding;
            subcontrol-position: center right; right: 7px; }}
        QPushButton#segment {{ background: {SURFACE}; color: {MUTED}; border: none; border-radius: 0; padding: 5px 2px; font-weight: 400; }}
        QPushButton#segment:hover {{ color: {TEXT}; }}
        QPushButton#segment[place="first"] {{ border-top-left-radius: 5px; border-bottom-left-radius: 5px; }}
        QPushButton#segment[place="last"] {{ border-top-right-radius: 5px; border-bottom-right-radius: 5px; }}
        QPushButton#segment[place="only"] {{ border-radius: 5px; padding: 5px 10px; }}
        QPushButton#segment:checked {{ background: {ACCENT}; color: white; font-weight: 600; }}

        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {BACKGROUND}; border: 1px solid {BORDER_STRONG};
            border-radius: 6px; padding: 5px 8px; font-size: 12px; min-height: 16px; }}
        QComboBox {{ border-color: {BORDER}; padding-right: 22px; }}
        QLineEdit:hover, QLineEdit:focus, QSpinBox:hover, QDoubleSpinBox:hover, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {ACCENT}; }}
        QComboBox:hover {{ border-color: {BORDER_STRONG}; }}
        QComboBox::drop-down {{ border: none; width: 22px; }}
        QComboBox::down-arrow {{ image: url({marks['down']}); width: 12px; height: 12px; margin-right: 6px; }}
        QComboBox QAbstractItemView {{ border: 1px solid {BORDER_STRONG}; padding: 1px;
            selection-background-color: {HOVER}; selection-color: {TEXT}; }}
        QSpinBox, QDoubleSpinBox {{ padding-right: 20px; }}
        QSpinBox::up-button, QDoubleSpinBox::up-button {{ border: none; width: 18px; subcontrol-origin: border; subcontrol-position: top right; }}
        QSpinBox::down-button, QDoubleSpinBox::down-button {{ border: none; width: 18px; subcontrol-origin: border; subcontrol-position: bottom right; }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({marks['up']}); width: 10px; height: 10px; }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({marks['down']}); width: 10px; height: 10px; }}
        QPlainTextEdit {{ border: 1px solid {BORDER}; border-radius: 6px; padding: 4px; font-size: 12px; }}
        QPlainTextEdit:focus {{ border-color: {ACCENT}; }}

        QCheckBox {{ spacing: 6px; font-size: 12px; }}
        QCheckBox::indicator, QAbstractItemView::indicator {{ width: 14px; height: 14px; border-radius: 4px;
            border: 1px solid {BORDER_STRONG}; background: {BACKGROUND}; }}
        QCheckBox::indicator:hover, QAbstractItemView::indicator:hover {{ border-color: {ACCENT}; }}
        QCheckBox::indicator:checked, QAbstractItemView::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url({marks['tick']}); }}
        QCheckBox::indicator:checked:disabled {{ background: #9DB0CB; border-color: #9DB0CB; }}

        QTreeWidget, QTableWidget, QTableView {{ border: none; outline: none; alternate-background-color: {SURFACE};
            gridline-color: transparent; font-size: 12px; }}
        QTreeWidget::item {{ padding: 6px 3px; }}
        QTreeWidget::item:hover:!selected {{ background: {HOVER}; }}
        QTreeWidget::item:selected {{ background: {ACCENT}; color: white; }}
        QTreeWidget::branch:selected {{ background: {ACCENT}; }}
        QTableWidget::item, QTableView::item {{ padding: 3px 6px; }}
        QListWidget {{ border: 1px solid {BORDER}; border-radius: 6px; padding: 3px; outline: none; font-size: 12px;
            selection-background-color: {HIGHLIGHT}; selection-color: {TEXT}; }}
        QListWidget::item {{ padding: 4px 3px; }}
        QHeaderView::section {{ background: {HEADER}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
            padding: 5px 6px; font-size: 11px; font-weight: 600; }}

        QTabWidget::pane {{ border: none; top: -1px; }}
        QTabBar {{ border-bottom: 1px solid {BORDER_STRONG}; }}
        QTabBar::tab {{ background: transparent; color: {MUTED}; border: 1px solid transparent; border-bottom: none;
            border-top-left-radius: 6px; border-top-right-radius: 6px; padding: 6px 12px 5px; margin-top: 3px;
            min-height: 20px; font-size: 12px; font-weight: 600; }}
        QTabBar::tab:selected {{ background: {BACKGROUND}; color: {ACCENT_DARK}; border-color: {BORDER_STRONG};
            border-bottom: 1px solid {BACKGROUND}; }}
        QTabBar::tab:hover:!selected {{ background: {HOVER}; color: {TEXT}; }}

        QMenu {{ border: 1px solid {BORDER}; padding: 6px; font-size: 12px; }}
        QMenu::item {{ background: transparent; border-radius: 6px; padding: 5px 22px; }}
        QMenu::item:selected {{ background: {HOVER}; color: {TEXT}; }}
        QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
        QProgressBar {{ background: {HEADER}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
        QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
        QSplitter::handle {{ background: {BORDER}; }}
        QSplitter::handle:hover {{ background: {BORDER_STRONG}; }}
        QScrollArea {{ border: none; }}
        QScrollBar:vertical {{ background: transparent; width: 10px; }}
        QScrollBar::handle:vertical {{ background: {BORDER_STRONG}; border-radius: 3px; min-height: 24px; margin: 2px; }}
        QScrollBar::handle:vertical:hover {{ background: #A0A0A0; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    ''')
