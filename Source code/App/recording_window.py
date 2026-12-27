"""Large, read-only view of one non-electrode recording channel. It takes the place of the traces in their tab."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel, QToolButton, QVBoxLayout

from plot_view import draw_curve, new_plot
import theme
from signal_units import set_voltage_axis
from shift_zoom import ShiftXWheelFilter


class RecordingWindow(QWidget):
    closed = Signal()

    def __init__(self, recording, channel, pieces, duration, source_plot, parent=None, crop_span=None):
        super().__init__(parent)
        self.channel = channel
        self.duration = duration
        self.crop_span = crop_span
        self.initial_range = source_plot.getViewBox().viewRange()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        header = QHBoxLayout()
        self.back_button = QToolButton(text='‹ All traces')
        self.back_button.setToolTip('Escape')
        self.back_button.clicked.connect(self.closed)
        header.addWidget(self.back_button)
        title = QLabel(f'{channel.name} · {channel.fs / 1000:g} kHz')
        title.setObjectName('title')
        title.setToolTip(recording)
        header.addWidget(title, 1)
        self.full_button = QToolButton(text='Full crop' if crop_span else 'Full recording')
        self.full_button.clicked.connect(self.show_full_recording)
        header.addWidget(self.full_button)
        layout.addLayout(header)

        self.plot = new_plot()
        self.shift_zoom_filter = ShiftXWheelFilter(self.plot)
        self.plot.setClipToView(True)
        self.plot.setDownsampling(auto=True, mode='peak')
        self.plot.getAxis('left').setWidth(70)
        self.plot.setLabel('bottom', 'Recorded time (s)')
        set_voltage_axis(self.plot, channel)
        for piece in pieces:
            draw_curve(self.plot, piece['x'], piece['y'], theme.ACCENT)
        self.plot.getViewBox().disableAutoRange()
        layout.addWidget(self.plot, 1)

        self.restore_view()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.closed.emit()
        else:
            super().keyPressEvent(event)

    def restore_view(self):
        x_range, y_range = self.initial_range
        self.plot.getViewBox().disableAutoRange()
        self.plot.getViewBox().setRange(xRange=x_range, yRange=y_range, padding=0)

    def show_full_recording(self):
        start=self.crop_span.start if self.crop_span else 0
        end=self.crop_span.end if self.crop_span else max(self.duration, 1 / self.channel.fs)
        self.plot.setXRange(start,end,padding=0)
        self.plot.enableAutoRange(axis='y')
