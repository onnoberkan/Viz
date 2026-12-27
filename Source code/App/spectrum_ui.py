from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QSplitter, QStackedWidget, QToolButton, QWidget, QCheckBox, QScrollArea, QFrame, QComboBox, QDialogButtonBox
import numpy as np
import pyqtgraph as pg
import channel_quality
from channel_roles import ROLES, inferred_role, role_for
from plot_view import new_plot
from shift_zoom import ShiftXWheelFilter
import theme

COLORS = theme.QUALITY
OTHER = theme.MUTED


class ChannelLabelPanel(QWidget):
    """Takes the place of the spectra in their tab while the channels are labeled."""
    saved = Signal(object)
    cancelled = Signal()

    def __init__(self, channels, saved, parent=None):
        super().__init__(parent)
        self.setMaximumWidth(640)
        self.combos = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel('Label channels')
        title.setObjectName('title')
        layout.addWidget(title)
        note = QLabel('Applies to all of this patient’s PLX recordings, on every tab and in exports.')
        note.setWordWrap(True);layout.addWidget(note)
        scroll = QScrollArea();scroll.setWidgetResizable(True)
        content = QWidget();rows = QVBoxLayout(content)
        for channel in channels:
            row = QHBoxLayout()
            name = QLabel(f'{channel.name} · channel {channel.key[1]} · {channel.fs/1000:g} kHz')
            name.setToolTip(str(channel.key));row.addWidget(name, 1)
            choice = QComboBox();choice.addItems(ROLES)
            choice.setCurrentText(role_for(channel, saved))
            row.addWidget(choice);rows.addLayout(row)
            self.combos[channel.key] = choice
        rows.addStretch(1);scroll.setWidget(content);layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(lambda: self.saved.emit(self.assignments()));buttons.rejected.connect(self.cancelled)
        layout.addWidget(buttons)

    def assignments(self):
        return {key:combo.currentText() for key,combo in self.combos.items()}


class SpectrumDialog(QDialog):
    requestNotched = Signal(object)
    saveLabels = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Spectra')
        self.resize(980, 600)
        self.channels, self.qualities, self.checked = [], {}, None
        self.saved_roles = {};self.can_label = False
        self.recording_id = None
        self.notched, self.notch_pending, self.notch_errors = {}, set(), {}
        layout = QVBoxLayout(self)
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.note = QLabel()
        self.note.setObjectName('muted')
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.filter_status = QLabel()
        self.filter_status.setObjectName('muted')
        self.filter_status.setWordWrap(True)
        self.filter_status.hide()
        layout.addWidget(self.filter_status)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        left = QVBoxLayout()
        buttons = QHBoxLayout()
        for text, fn in (('Field inputs', self.check_fields), ('All', lambda: self.check_all(True)), ('None', lambda: self.check_all(False))):
            button = QToolButton(text=text)
            button.clicked.connect(fn)
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.label_button = QToolButton(text='Label channels')
        self.label_button.setToolTip('Set which channels are spike, ECoG or EMG.')
        self.label_button.clicked.connect(self.edit_labels)
        self.label_button.hide();buttons.addWidget(self.label_button)
        self.notch = QCheckBox('60 Hz notch')
        self.notch.setToolTip('Changes the plot only, not the recording or the channel labels.')
        self.notch.toggled.connect(self.redraw)
        buttons.addWidget(self.notch)
        self.db = QCheckBox('dB')
        self.db.setToolTip('10·log₁₀ power')
        self.db.setChecked(True)
        self.db.toggled.connect(self.redraw)
        buttons.addWidget(self.db)
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.itemChanged.connect(self.redraw)
        self.list.currentItemChanged.connect(self.redraw)
        panel = QWidget()
        panel.setLayout(left)
        left.setContentsMargins(0, 0, 12, 0)
        left.addLayout(buttons)
        left.addWidget(self.list, 1)
        split.addWidget(panel)
        graph_panel = QWidget()
        graph_layout = QVBoxLayout(graph_panel)
        graph_layout.setContentsMargins(12, 0, 0, 0)
        self.highlight_label = QLabel('Click a curve to highlight it')
        self.highlight_label.setObjectName('muted')
        self.highlight_label.setWordWrap(True)
        graph_layout.addWidget(self.highlight_label)
        self.plot = new_plot()
        self.shift_zoom_filter = ShiftXWheelFilter(self.plot)
        self.plot.setLabel('bottom', 'Frequency (Hz)')
        graph_layout.addWidget(self.plot, 1)
        self.selection_summary = QLabel('0 channels selected')
        self.selection_summary.setWordWrap(True)
        self.selection_summary.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.selection_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        summary_scroll = QScrollArea()
        summary_scroll.setWidgetResizable(True)
        summary_scroll.setFrameShape(QFrame.NoFrame)
        summary_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        summary_scroll.setWidget(self.selection_summary)
        summary_scroll.setMinimumHeight(48)
        summary_scroll.setMaximumHeight(90)
        graph_layout.addWidget(summary_scroll)
        split.addWidget(graph_panel)
        split.setSizes([330, 650])
        self.stack = QStackedWidget()
        self.stack.addWidget(split)
        self.label_panel = None
        layout.addWidget(self.stack, 1)

    def set_embedded(self, embedded):
        """In a tab, the main window already names the recording."""
        self.heading.setVisible(not embedded)
        margin = 0 if embedded else 11
        self.layout().setContentsMargins(margin, margin, margin, margin)

    def set_recording(self, title, channels, qualities, selected, pending=False, recording_id=None,
                      saved_roles=None, can_label=False):
        new_recording = recording_id != self.recording_id
        if new_recording:
            self.close_labels()
            self.recording_id = recording_id
            self.notched.clear();self.notch_pending.clear();self.notch_errors.clear()
        same = [c.key for c in channels] == [c.key for c in self.channels]
        checked = self.checked_keys() if same and self.checked is not None else None
        current = self.list.currentItem().data(Qt.UserRole) if same and self.list.currentItem() else None
        self.channels, self.qualities = list(channels), dict(qualities)
        self.saved_roles=dict(saved_roles or {});self.can_label=can_label
        self.label_button.setVisible(can_label)
        self.heading.setText(title)
        missing = sum(1 for c in self.channels if c.key not in self.qualities)
        self.highlight_label.setToolTip('Welch spectra of the whole recording: Hann windows of about 1 s, 50% overlap, none spanning a recording gap.\n'
                                        'ECoG, LFP and other inputs are downsampled to about 1 kHz and shown to 400 Hz; microelectrodes to about 8 kHz, shown to 3.2 kHz.')
        self.note.setText(f'Measuring {missing} channel{"s" * (missing != 1)}…' if pending and missing else '')
        self.note.setVisible(bool(self.note.text()))
        if checked is None:
            fields = self.field_keys()
            checked = fields or set(selected)
        self.list.blockSignals(True)
        self.list.clear()
        for channel in self.channels:
            quality = self.qualities.get(channel.key)
            text = f'{channel.name} · {channel.fs/1000:g} kHz' + (f' · {quality.label}' if quality else '')
            if can_label:text += f' · {role_for(channel,self.saved_roles)}'
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, channel.key)
            item.setToolTip(quality.detail if quality else 'Not measured yet.')
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if channel.key in checked else Qt.Unchecked)
            item.setForeground(QColor(theme.QUALITY_TEXT.get(quality.verdict, OTHER) if quality else OTHER))
            self.list.addItem(item)
            if channel.key == current:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.checked = checked
        self.redraw(reset_view=new_recording)

    def checked_keys(self):
        return {self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked}

    def field_keys(self):
        return {c.key for c in self.channels if
                (self.can_label and role_for(c,self.saved_roles)=='ECoG') or
                (channel_quality.kind(c.name,c.fs)=='field' and
                 (not self.can_label or role_for(c,self.saved_roles)=='Other'))}

    def edit_labels(self):
        if not self.can_label or self.label_panel is not None:return
        self.label_panel=ChannelLabelPanel(self.channels,self.saved_roles)
        def save(assignments):
            self.close_labels();self.saveLabels.emit(assignments)
        self.label_panel.saved.connect(save);self.label_panel.cancelled.connect(self.close_labels)
        self.stack.addWidget(self.label_panel);self.stack.setCurrentWidget(self.label_panel)

    def close_labels(self):
        panel,self.label_panel=self.label_panel,None
        if panel is None:return
        self.stack.setCurrentIndex(0);self.stack.removeWidget(panel);panel.hide();panel.deleteLater()

    def check_all(self, state):
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if state else Qt.Unchecked)
        self.list.blockSignals(False)
        self.redraw()

    def check_fields(self):
        fields = self.field_keys()
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in fields else Qt.Unchecked)
        self.list.blockSignals(False)
        self.redraw()

    def set_notched(self, results, errors=None):
        self.notch_pending.difference_update(results)
        self.notch_pending.difference_update(errors or {})
        self.notched.update(results)
        self.notch_errors.update(errors or {})
        self.redraw()

    def notch_failed(self, error):
        for key in self.notch_pending:self.notch_errors[key] = error
        self.notch_pending.clear()
        self.redraw()

    def highlight_curve(self, key):
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.data(Qt.UserRole) == key:
                self.list.setCurrentItem(item)
                self.list.scrollToItem(item)
                return

    def reset_view(self):
        self.plot.enableAutoRange()

    def redraw(self, *_, reset_view=False):
        view = self.plot.getViewBox()
        had_curves = bool(self.plot.listDataItems())
        previous_range = view.viewRange() if had_curves and not reset_view else None
        previous_auto = view.autoRangeEnabled() if previous_range is not None else None
        self.checked = self.checked_keys()
        selected = [c.name for c in self.channels if c.key in self.checked]
        self.selection_summary.setText(f'{len(selected)} channel{"s" if len(selected) != 1 else ""} selected'
                                       + (': ' + ', '.join(selected) if selected else ''))
        filtered = self.notch.isChecked()
        needed = {key for key in self.checked if self.qualities.get(key) and self.qualities[key].spectrum is not None}
        missing = needed - self.notched.keys() - self.notch_pending - self.notch_errors.keys()
        if filtered and missing and not self.notch_pending:
            self.notch_pending.update(missing)
            self.requestNotched.emit(missing)
        if filtered:
            waiting = len(needed & self.notch_pending)
            failed = len(needed & self.notch_errors.keys())
            self.filter_status.setText((f'Filtering {waiting} channel{"s" * (waiting != 1)}… ' if waiting else '') +
                                       (f'{failed} not filtered: {next(iter(self.notch_errors.values()))}' if failed else ''))
        else:self.filter_status.clear()
        self.filter_status.setVisible(bool(self.filter_status.text()))
        decibels = self.db.isChecked()
        self.plot.setLabel('left', 'Power (dB, native counts²/Hz)' if decibels else 'Power (native counts²/Hz)')
        scale = (lambda power: 10*np.log10(power)) if decibels else (lambda power: power)
        current = self.list.currentItem().data(Qt.UserRole) if self.list.currentItem() else None
        highlighted = next((c.name for c in self.channels if c.key == current), None)
        self.highlight_label.setText(f'Highlighted: {highlighted}' if highlighted else 'Click a curve to highlight it')
        self.plot.clear()
        names = {c.key: c.name for c in self.channels}
        top = None
        for key in [k for k in names if k in self.checked]:
            quality = self.qualities.get(key)
            if not quality or quality.spectrum is None:
                continue
            spectrum = self.notched.get(key) if filtered else quality.spectrum
            if spectrum is None:continue
            freq, power = spectrum
            power = scale(power)
            color = QColor(COLORS.get(quality.verdict, OTHER))
            if key == current:
                top = (key, freq, power, color)
                continue
            color.setAlpha(150)
            self.draw_curve(key, freq, power, color, 1)
        if top:
            self.draw_curve(top[0], top[1], top[2], top[3], 3)
        if previous_range is None:
            self.plot.enableAutoRange()
        else:
            for axis in (0, 1):
                if previous_auto[axis]:view.enableAutoRange(axis=axis)
                else:
                    kwargs = {'xRange' if axis == 0 else 'yRange': previous_range[axis]}
                    view.setRange(padding=0, **kwargs)

    def draw_curve(self, key, freq, power, color, width):
        item = self.plot.plot(freq, power, pen=pg.mkPen(color, width=width))
        item.setCurveClickable(True, width=12)
        item.setToolTip(next(c.name for c in self.channels if c.key == key))
        item.sigClicked.connect(lambda _curve, _event, channel_key=key: self.highlight_curve(channel_key))
