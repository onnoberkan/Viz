"""Spectrum in EMG spans: compare the spectra of stretches of EMG, also from different recordings and patients.

The panel belongs to the main window, so the stretches stay when another patient opens. Closing it clears them.
"""

from collections import deque

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QPushButton, QVBoxLayout, QWidget)
import numpy as np
import pyqtgraph as pg

from emg_overlay import Field
from emg_psd import read_segment_psds
from plot_view import new_plot
from shift_zoom import ShiftXWheelFilter
import theme

STAGES = (('raw', 'Raw', Qt.DashLine), ('bandpass', 'Bandpass', Qt.SolidLine),
          ('envelope', 'Envelope', Qt.DotLine), ('rms', 'RMS', Qt.DashDotLine))
METHOD = ('Welch spectra: Hann windows of up to 2 s, half overlapping, with the mean of each window removed. '
          'No window crosses a gap in the recording. Not normalized.')
EMPTY = 'Drag across an EMG trace to add its spectrum. Shift-drag moves the view.'


def line_icon(style):
    """A short piece of the line, for the key."""
    image = QPixmap(56, 24)
    image.setDevicePixelRatio(2)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setPen(QPen(QColor(theme.TEXT), 1.6, style))
    painter.drawLine(1, 6, 27, 6)
    painter.end()
    return QIcon(image)


class EmgSpectra(QWidget):
    closed = Signal()

    def __init__(self, viewer):
        super().__init__(viewer)
        self.hide()
        self.viewer = viewer
        self.entries, self.queue, self.active, self.serial, self.closing = {}, deque(), None, 0, False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 8, 0)
        layout.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(9)
        title = QLabel('Spectrum')
        title.setObjectName('title')
        title.setToolTip(METHOD)
        row.addWidget(title)
        self.stage_checks = {}
        for name, label, style in STAGES:
            check = self.stage_checks[name] = QCheckBox(label)
            check.setIcon(line_icon(style))
            check.setIconSize(QSize(28, 12))
            check.setChecked(name in ('raw', 'bandpass'))
            check.setToolTip('The color of a line shows its stretch.')
            check.toggled.connect(lambda _on: self.redraw())
            row.addWidget(check)
        self.db = QCheckBox('dB')
        self.db.setToolTip('10·log₁₀ of the power in units²/Hz.')
        self.db.setChecked(True)
        self.db.toggled.connect(lambda _on: self.redraw())
        row.addWidget(self.db)
        row.addStretch(1)
        limit = QLabel('Up to')
        limit.setStyleSheet('font-size: 12px')
        row.addWidget(limit)
        self.max_frequency = Field(1, 100000, 500, ' Hz', 0)
        self.max_frequency.valueChanged.connect(self.fit)
        row.addWidget(self.max_frequency)
        self.remove_button = QPushButton('Remove')
        self.remove_button.setToolTip('Remove the selected stretches.')
        close = QPushButton('Close')
        close.setToolTip('Closes the panel and clears the stretches.')
        for button, action in ((self.remove_button, self.remove_selected), (close, self.closed.emit)):
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, action=action: action())
            row.addWidget(button)
        layout.addLayout(row)
        body = QHBoxLayout()
        self.list = QListWidget()
        self.list.setFixedWidth(230)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.itemChanged.connect(lambda _item: self.redraw())
        self.list.currentItemChanged.connect(self.describe)
        body.addWidget(self.list)
        self.plot = new_plot()
        self.plot.hideButtons()
        self.plot.setMinimumHeight(130)
        self.plot.setLabel('bottom', 'Frequency (Hz)')
        self.shift_zoom = ShiftXWheelFilter(self.plot)
        body.addWidget(self.plot, 1)
        layout.addLayout(body, 1)
        self.details = QLabel()
        self.details.setObjectName('muted')
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.redraw()
        self.describe()
        self.fit()

    def add_segment(self, *, patient, recording, channel, start, end, duration, settings, source_cache, wave_cache):
        if self.closing:
            return
        self.serial += 1
        item = QListWidgetItem()
        item.setData(Qt.UserRole, self.serial)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked)
        color = theme.CURVES[(self.serial - 1) % len(theme.CURVES)]
        item.setForeground(QColor(color))
        entry = dict(key=self.serial, item=item, color=color, settings=tuple(settings), result=None, error=None, cancelled=False,
                     start=start, end=end, label=f'{self.serial}. {recording}\n{channel.name}, {start:.1f}–{end:.1f} s', patient=patient)
        self.entries[self.serial] = entry
        self.update_item(entry)
        self.list.addItem(item)
        self.list.setCurrentItem(item)
        self.queue.append((entry, channel, duration, source_cache, wave_cache))
        self.start_next()

    def update_item(self, entry):
        low, high, rms = entry['settings']
        state = '' if entry['result'] else '\nCould not calculate' if entry['error'] else '\nCalculating…'
        self.list.blockSignals(True)
        entry['item'].setText(entry['label'] + state)
        entry['item'].setToolTip(f"{entry['patient']} · bandpass {low:g}–{high:g} Hz · RMS {rms:g} ms")
        self.list.blockSignals(False)

    def start_next(self):
        if self.active is not None or self.closing or not self.queue:
            return
        entry, channel, duration, source_cache, wave_cache = self.queue.popleft()
        self.active = entry

        def calculate():
            try:
                return read_segment_psds(channel, entry['start'], entry['end'], duration, entry['settings'], source_cache, wave_cache,
                                         cancelled=lambda: entry['cancelled']), None
            except Exception as error:
                return None, str(error)

        def loaded(value):
            self.active = None
            if entry['key'] in self.entries and not entry['cancelled']:
                entry['result'], entry['error'] = value
                first = not self.plot.listDataItems()
                self.update_item(entry)
                self.redraw()
                self.describe()
                if first:
                    self.fit()
            self.start_next()
        self.viewer.submit('emg_psd', calculate, loaded)

    def describe(self, *_):
        """How the spectra of the selected stretch were made, and what to be careful about."""
        item = self.list.currentItem()
        entry = self.entries.get(item.data(Qt.UserRole)) if item else None
        if entry is None:
            text = EMPTY
        elif entry['result']:
            result = entry['result']
            count = result['windows']
            text = (f"{result['used_seconds']:.1f} s in {count} window{'' if count == 1 else 's'} of {result['window_seconds']:.2g} s · "
                    f"{result['resolution_hz']:.2g} Hz steps")
            if result['warnings']:
                text += ' · ' + ' '.join(result['warnings'])
        else:
            text = entry['error'] or 'Calculating…'
        self.details.setText(text)
        self.remove_button.setEnabled(bool(self.entries))

    def redraw(self):
        for curve in self.plot.listDataItems():
            self.plot.removeItem(curve)
        decibels = self.db.isChecked()
        self.plot.setLabel('left', 'Power (dB)' if decibels else 'Power (units²/Hz)')
        for entry in self.entries.values():
            if entry['result'] is None or entry['item'].checkState() != Qt.Checked:
                continue
            for name, _, style in STAGES:
                if not self.stage_checks[name].isChecked() or name not in entry['result']['powers']:
                    continue
                power = entry['result']['powers'][name]
                y = 10 * np.log10(np.maximum(power, np.finfo(float).tiny)) if decibels else power
                self.plot.plot(entry['result']['frequency'], y, pen=pg.mkPen(entry['color'], width=1.6, style=style),
                               name=f"{entry['key']} {name}")
        self.fit_power()

    def fit(self, *_):
        self.plot.setXRange(0, self.max_frequency.value(), padding=0)
        self.fit_power()

    def fit_power(self):
        """Fit the vertical range to the frequencies in view."""
        low, high = self.plot.getViewBox().viewRange()[0]
        parts = []
        for curve in self.plot.listDataItems():
            x, y = curve.getOriginalDataset()
            parts.append(y[(x >= max(low, 1e-9)) & (x <= high)])  # The mean was removed, so 0 Hz says nothing.
        parts = [part for part in parts if len(part)]
        if parts:
            bottom, top = min(part.min() for part in parts), max(part.max() for part in parts)
            self.plot.setYRange(bottom, top if top > bottom else bottom + 1, padding=.05)

    def remove_selected(self):
        self.remove_entries({item.data(Qt.UserRole) for item in self.list.selectedItems()})

    def clear_entries(self):
        self.remove_entries(set(self.entries))

    def remove_entries(self, keys):
        self.list.blockSignals(True)
        for key in keys:
            entry = self.entries.pop(key, None)
            if entry:
                entry['cancelled'] = True
                self.list.takeItem(self.list.row(entry['item']))
        self.list.blockSignals(False)
        self.queue = deque(job for job in self.queue if job[0]['key'] not in keys)
        self.redraw()
        self.describe()

    def shutdown(self):
        self.clear_entries()
        self.closing = True
