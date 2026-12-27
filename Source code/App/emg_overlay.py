"""Overlay in EMG spans: the stages of an adjustable EMG filter, drawn over the raw trace. For viewing only, nothing is saved.

The calculations are in emg_processing and emg_power. This file has the controls, the background job and the power axis.
"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QHBoxLayout, QLabel, QWidget
import numpy as np
import pyqtgraph as pg

import alpha_reader as reader
from emg_power import validate_power_band
from emg_processing import context_seconds, process_emg, trim_processed, validate_settings
from plot_view import draw_curve

COLORS = {'raw': '#9AA0A9', 'bandpass': '#2878B5', 'envelope': '#9467BD', 'rms': '#D55E00', 'power': '#178F73'}
LABELS = {'raw': 'Raw', 'bandpass': 'Bandpass', 'envelope': 'Envelope', 'rms': 'RMS', 'power': 'Power'}
TIPS = {'raw': 'The recorded EMG around its mean.',
        'bandpass': 'Fourth-order Butterworth filter, run forward and backward.',
        'envelope': 'Size of the Hilbert transform of the bandpassed EMG.',
        'rms': 'Moving RMS of the envelope, over a centered window.',
        'power': 'Power of the bandpassed EMG in this frequency range, in a centered 1 s window. Its axis is on the right.'}
AXIS_WIDTH = 72


def defaults():
    return {'show': {'raw': True, 'bandpass': True, 'envelope': True, 'rms': True, 'power': False},
            'band': (1., 450.), 'rms': 100., 'power': (1., 10.)}  # 450 Hz also suits channels sampled at 1000 Hz.


def settings(choice):
    """What the traces are calculated from: low and high cutoff, RMS window, and the power range if power is shown.
    None if the filter cannot be used. The second value says what is wrong."""
    values, power, problem = (*choice['band'], choice['rms']), choice['power'] if choice['show']['power'] else None, ''
    try:
        validate_settings(*values)
    except ValueError as error:
        return None, str(error)
    try:
        if power:
            validate_power_band(*power)
    except ValueError as error:
        power, problem = None, str(error)
    return (*values, power), problem


def covers(have, want):
    """Whether traces calculated with one set of settings can be shown for another."""
    return bool(have and want) and have[:3] == want[:3] and (want[3] is None or have[3] == want[3])


def calculate(channel, start, end, duration, values, source_cache, wave_cache, cancelled):
    """The filtered traces of one channel between two times, and any warnings."""
    low, high, rms, power = values
    channel = reader.resolve_channels([channel], source_cache, cancelled)[0]
    # Power needs a full second on both sides of every sample, and the filter needs data around the span.
    margin = context_seconds(low, rms)
    first, last = (0., duration) if power else (max(0., start - margin), min(duration, end + margin))
    pieces = reader.read_channel(channel, first, last, wave_cache)
    try:
        traces, warnings = process_emg(pieces, channel.fs, low, high, rms, cancelled, bool(power), power or (1., 10.))
    except ValueError as error:
        return [], [str(error)]
    return trim_processed(traces, start, end), warnings


class Field(QDoubleSpinBox):
    """A small number field without arrows or needless zeros."""

    def __init__(self, low, high, value, unit, decimals=2):
        super().__init__()
        self.setKeyboardTracking(False)
        self.setDecimals(decimals)
        self.setRange(low, high)
        self.setSuffix(unit)
        self.setValue(value)
        self.setFixedWidth(66)
        # Without its buttons, a styled field leaves no room for its text. So they stay, with no width.
        self.setStyleSheet('QDoubleSpinBox { padding: 2px 0; }'
                           'QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 0; }'
                           'QDoubleSpinBox::up-arrow, QDoubleSpinBox::down-arrow { image: none; width: 0; height: 0; }')
        self.lineEdit().setTextMargins(6, 0, 0, 0)

    def textFromValue(self, value):
        return f'{value:.{self.decimals()}f}'.rstrip('0').rstrip('.') if self.decimals() else f'{value:.0f}'


class OverlayBar(QWidget):
    """One row: which traces to show, each beside its own settings."""

    shown = Signal()    # Another choice of traces.
    changed = Signal()  # Other settings, so the traces have to be calculated again.

    def __init__(self, choice):
        super().__init__()
        self.choice = choice
        self.checks, self.fields = {}, {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        for name, label in LABELS.items():
            check = self.checks[name] = QCheckBox(label)
            check.setChecked(choice['show'][name])
            check.setFocusPolicy(Qt.NoFocus)
            check.setStyleSheet(f'QCheckBox {{ color: {"#6B717B" if name == "raw" else COLORS[name]}; }}')
            check.setToolTip(TIPS[name])
            check.toggled.connect(lambda on, name=name: self.show_trace(name, on))
            row.addWidget(check)
            if name in ('bandpass', 'power'):
                low, high = choice['band' if name == 'bandpass' else 'power']
                self.add_field(row, name + ' low', low, ' Hz')
                row.addWidget(QLabel('–'))
                self.add_field(row, name + ' high', high, ' Hz')
            elif name == 'rms':
                self.add_field(row, 'rms', choice['rms'], ' ms')
            row.addSpacing(8)
        row.addStretch(1)
        self.timer = QTimer(self, interval=200, singleShot=True)  # Typing in one field after another starts one job.
        self.timer.timeout.connect(self.changed)

    def add_field(self, row, name, value, unit):
        low, high = (1, 2000) if name == 'rms' else (0 if name.startswith('power') else .01, 100000)
        field = self.fields[name] = Field(low, high, value, unit, 0 if name == 'rms' else 2)
        field.valueChanged.connect(self.set_values)
        row.addWidget(field)

    def set_values(self):
        value = {name: field.value() for name, field in self.fields.items()}
        self.choice.update(band=(value['bandpass low'], value['bandpass high']), rms=value['rms'],
                           power=(value['power low'], value['power high']))
        self.timer.start()

    def show_trace(self, name, on):
        self.choice['show'][name] = on
        self.shown.emit()


class PowerBox(pg.ViewBox):
    """Holds the power trace over the EMG. Every gesture goes to the EMG below it."""

    def __init__(self):
        super().__init__(enableMenu=False)

    def wheelEvent(self, event, axis=None):
        event.ignore()

    def mouseDragEvent(self, event, axis=None):
        event.ignore()

    def mouseClickEvent(self, event):
        event.ignore()


class PowerTrace:
    """The power of one channel, with its own axis on the right."""

    def __init__(self, plot):
        self.plot, self.main, self.curves = plot, plot.getViewBox(), []
        self.box = PowerBox()
        plot.scene().addItem(self.box)
        axis = plot.getAxis('right')
        axis.linkToView(self.box)
        axis.enableAutoSIPrefix(False)
        axis.setLabel('Power (units²)', color=COLORS['power'])
        axis.setPen(pg.mkPen(None))
        axis.setTextPen(COLORS['power'])
        axis.setTickPen(COLORS['power'])
        axis.setWidth(AXIS_WIDTH)
        self.main.sigResized.connect(self.align)
        self.main.sigXRangeChanged.connect(self.align)

    def align(self, *_):
        self.box.setGeometry(self.main.sceneBoundingRect())
        self.box.setXRange(*self.main.viewRange()[0], padding=0)

    def draw(self, pieces):
        for curve in self.curves:
            self.box.removeItem(curve)
        self.curves = []
        top = 0.
        for piece in pieces:
            good = np.flatnonzero(np.isfinite(piece['power']))
            if len(good) < 2:
                continue  # The run is shorter than the window.
            part = slice(good[0], good[-1] + 1)
            curve = pg.PlotDataItem(piece['x'][part], piece['power'][part], pen=pg.mkPen(COLORS['power'], width=2))
            self.box.addItem(curve)
            curve.setClipToView(True)
            curve.setDownsampling(auto=True, method='peak')
            self.curves.append(curve)
            top = max(top, float(piece['power'][part].max()))
        self.box.setYRange(0, top * 1.05 or 1, padding=0)
        self.show(True)

    def show(self, on):
        self.plot.showAxis('right', on)
        self.box.setVisible(on)
        self.align()


def draw_stages(plot, pieces, show):
    """The chosen filtered traces, RMS on top."""
    curves = []
    for depth, name in enumerate(('bandpass', 'envelope', 'rms'), 2):
        for piece in pieces if show[name] else ():
            curve = draw_curve(plot, piece['x'], piece[name], COLORS[name], 2 if name == 'rms' else 1)
            curve.setZValue(depth)
            curve.stage = name
            curves.append(curve)
    return curves
