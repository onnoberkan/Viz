from collections import Counter
import sqlite3

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QScrollArea, QSplitter, QStackedWidget, QToolButton,
                               QVBoxLayout, QWidget)

from functions.recordings import channel_quality, reader
from functions.recordings.channels import ROLES, ChannelRoleStore, is_plx, role_for
from functions.window import messages, theme
from functions.window.parts import channel_title
from functions.window.plots import new_plot, ShiftXWheelFilter


COLORS = theme.QUALITY
OTHER = theme.MUTED


class ChannelLabelPanel(QWidget):
    saved = Signal(object)
    cancelled = Signal()

    def __init__(self, channels, saved_roles, parent=None):
        super().__init__(parent)
        self.setMaximumWidth(640)
        self.combos = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel('Label channels')
        title.setObjectName('title')
        layout.addWidget(title)
        note = QLabel('Applies to all of this patient’s PLX recordings, on every tab and in exports.')
        note.setWordWrap(True)
        layout.addWidget(note)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        rows = QVBoxLayout(content)
        for channel in channels:
            row = QHBoxLayout()
            name = QLabel(f'{channel.name} · channel {channel.key[1]} · {channel.fs/1000:g} kHz')
            name.setToolTip(str(channel.key))
            row.addWidget(name, 1)
            choice = QComboBox()
            choice.addItems(ROLES)
            choice.setCurrentText(role_for(channel, saved_roles))
            row.addWidget(choice)
            rows.addLayout(row)
            self.combos[channel.key] = choice
        rows.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(lambda: self.saved.emit(self.assignments()))
        buttons.rejected.connect(self.cancelled)
        layout.addWidget(buttons)

    def assignments(self):
        return {key: combo.currentText() for key, combo in self.combos.items()}


def small_label(text=''):
    label = QLabel(text)
    label.setObjectName('muted')
    label.setWordWrap(True)
    return label


class SpectrumDialog(QDialog):
    requestNotched = Signal(object)
    saveLabels = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Spectra')
        self.resize(980, 600)
        self.channels, self.qualities, self.checked = [], {}, None
        self.saved_roles = {}
        self.can_label = False
        self.recording_id = None
        self.notched, self.notch_pending, self.notch_errors = {}, set(), {}
        layout = QVBoxLayout(self)
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.note = small_label()
        layout.addWidget(self.note)
        self.filter_status = small_label()
        self.filter_status.hide()
        layout.addWidget(self.filter_status)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(self.channel_panel())
        split.addWidget(self.graph_panel())
        split.setSizes([330, 650])
        self.stack = QStackedWidget()
        self.stack.addWidget(split)
        self.label_panel = None
        layout.addWidget(self.stack, 1)

    def channel_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 12, 0)
        buttons = QHBoxLayout()
        for text, action in (('Field inputs', self.check_fields), ('All', lambda: self.check_all(True)),
                             ('None', lambda: self.check_all(False))):
            button = QToolButton(text=text)
            button.clicked.connect(action)
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.label_button = QToolButton(text='Label channels')
        self.label_button.setToolTip('Set which channels are spike, ECoG or EMG.')
        self.label_button.clicked.connect(self.edit_labels)
        self.label_button.hide()
        buttons.addWidget(self.label_button)
        self.notch = QCheckBox('60 Hz notch')
        self.notch.setToolTip('Changes the plot only, not the recording or the channel labels.')
        self.notch.toggled.connect(self.redraw)
        buttons.addWidget(self.notch)
        self.db = QCheckBox('dB')
        self.db.setToolTip('10·log₁₀ power')
        self.db.setChecked(True)
        self.db.toggled.connect(self.redraw)
        buttons.addWidget(self.db)
        layout.addLayout(buttons)
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.itemChanged.connect(self.redraw)
        self.list.currentItemChanged.connect(self.redraw)
        layout.addWidget(self.list, 1)
        return panel

    def graph_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 0, 0, 0)
        self.highlight_label = small_label('Click a curve to highlight it')
        self.highlight_label.setToolTip(
            'Welch spectra of the whole recording: Hann windows of about 1 s, 50% overlap, '
            'none spanning a recording gap.\n'
            'ECoG, LFP and other inputs are downsampled to about 1 kHz and shown to 400 Hz; '
            'microelectrodes to about 8 kHz, shown to 3.2 kHz.')
        layout.addWidget(self.highlight_label)
        self.plot = new_plot()
        self.shift_zoom_filter = ShiftXWheelFilter(self.plot)
        self.plot.setLabel('bottom', 'Frequency (Hz)')
        layout.addWidget(self.plot, 1)
        self.selection_summary = QLabel('0 channels selected')
        self.selection_summary.setWordWrap(True)
        self.selection_summary.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.selection_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.selection_summary)
        scroll.setMinimumHeight(48)
        scroll.setMaximumHeight(90)
        layout.addWidget(scroll)
        return panel

    def set_embedded(self, embedded):
        self.heading.setVisible(not embedded)
        margin = 0 if embedded else 11
        self.layout().setContentsMargins(margin, margin, margin, margin)

    def set_recording(self, title, channels, qualities, selected, pending=False, recording_id=None,
                      saved_roles=None, can_label=False):
        new_recording = recording_id != self.recording_id
        if new_recording:
            self.close_labels()
            self.recording_id = recording_id
            self.notched.clear()
            self.notch_pending.clear()
            self.notch_errors.clear()
        same = [c.key for c in channels] == [c.key for c in self.channels]
        checked = self.checked_keys() if same and self.checked is not None else None
        current = self.current_key() if same else None
        self.channels, self.qualities = list(channels), dict(qualities)
        self.saved_roles = dict(saved_roles or {})
        self.can_label = can_label
        self.label_button.setVisible(can_label)
        self.heading.setText(title)
        missing = sum(1 for c in self.channels if c.key not in self.qualities)
        self.note.setText(f'Measuring {missing} channel{"s" * (missing != 1)}…' if pending and missing else '')
        self.note.setVisible(bool(self.note.text()))
        if checked is None:
            checked = self.field_keys() or set(selected)
        self.list.blockSignals(True)
        self.list.clear()
        for channel in self.channels:
            item = self.channel_item(channel, channel.key in checked)
            self.list.addItem(item)
            if channel.key == current:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.checked = checked
        self.redraw(reset_view=new_recording)

    def channel_item(self, channel, checked):
        quality = self.qualities.get(channel.key)
        text = f'{channel.name} · {channel.fs/1000:g} kHz' + (f' · {quality.label}' if quality else '')
        if self.can_label:
            text += f' · {role_for(channel, self.saved_roles)}'
        item = QListWidgetItem(text)
        item.setData(Qt.UserRole, channel.key)
        item.setToolTip(quality.detail if quality else 'Not measured yet.')
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        item.setForeground(QColor(theme.QUALITY_TEXT.get(quality.verdict, OTHER) if quality else OTHER))
        return item

    def items(self):
        return [self.list.item(i) for i in range(self.list.count())]

    def current_key(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def checked_keys(self):
        return {item.data(Qt.UserRole) for item in self.items() if item.checkState() == Qt.Checked}

    def field_keys(self):
        return {c.key for c in self.channels if self.is_field(c)}

    def is_field(self, channel):
        field = channel_quality.kind(channel.name, channel.fs) == 'field'
        if not self.can_label:
            return field
        role = role_for(channel, self.saved_roles)
        return role == 'ECoG' or (field and role == 'Other')

    def edit_labels(self):
        if not self.can_label or self.label_panel is not None:
            return
        self.label_panel = ChannelLabelPanel(self.channels, self.saved_roles)

        def save(assignments):
            self.close_labels()
            self.saveLabels.emit(assignments)

        self.label_panel.saved.connect(save)
        self.label_panel.cancelled.connect(self.close_labels)
        self.stack.addWidget(self.label_panel)
        self.stack.setCurrentWidget(self.label_panel)

    def close_labels(self):
        panel, self.label_panel = self.label_panel, None
        if panel is None:
            return
        self.stack.setCurrentIndex(0)
        self.stack.removeWidget(panel)
        panel.hide()
        panel.deleteLater()

    def check_all(self, state):
        self.check({c.key for c in self.channels} if state else set())

    def check_fields(self):
        self.check(self.field_keys())

    def check(self, keys):
        self.list.blockSignals(True)
        for item in self.items():
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in keys else Qt.Unchecked)
        self.list.blockSignals(False)
        self.redraw()

    def set_notched(self, results, errors=None):
        self.notch_pending.difference_update(results)
        self.notch_pending.difference_update(errors or {})
        self.notched.update(results)
        self.notch_errors.update(errors or {})
        self.redraw()

    def notch_failed(self, error):
        for key in self.notch_pending:
            self.notch_errors[key] = error
        self.notch_pending.clear()
        self.redraw()

    def highlight_curve(self, key):
        for item in self.items():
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
        self.show_selection()
        filtered = self.notch.isChecked()
        if filtered:
            self.request_notched()
        else:
            self.filter_status.clear()
        self.filter_status.setVisible(bool(self.filter_status.text()))
        self.plot.clear()
        self.draw_spectra(filtered, self.db.isChecked())
        if previous_range is None:
            self.plot.enableAutoRange()
            return
        for axis, name in enumerate(('xRange', 'yRange')):
            if previous_auto[axis]:
                view.enableAutoRange(axis=axis)
            else:
                view.setRange(padding=0, **{name: previous_range[axis]})

    def show_selection(self):
        selected = [c.name for c in self.channels if c.key in self.checked]
        self.selection_summary.setText(f'{len(selected)} channel{"s" * (len(selected) != 1)} selected'
                                       + (': ' + ', '.join(selected) if selected else ''))
        current = self.current_key()
        highlighted = next((c.name for c in self.channels if c.key == current), None)
        self.highlight_label.setText(f'Highlighted: {highlighted}' if highlighted else 'Click a curve to highlight it')

    def request_notched(self):
        needed = {key for key in self.checked if self.qualities.get(key) and self.qualities[key].spectrum is not None}
        missing = needed - self.notched.keys() - self.notch_pending - self.notch_errors.keys()
        if missing and not self.notch_pending:
            self.notch_pending.update(missing)
            self.requestNotched.emit(missing)
        waiting = len(needed & self.notch_pending)
        failed = len(needed & self.notch_errors.keys())
        text = f'Filtering {waiting} channel{"s" * (waiting != 1)}… ' if waiting else ''
        if failed:
            text += f'{failed} not filtered: {next(iter(self.notch_errors.values()))}'
        self.filter_status.setText(text)

    def draw_spectra(self, filtered, decibels):
        self.plot.setLabel('left', 'Power (dB, native counts²/Hz)' if decibels else 'Power (native counts²/Hz)')
        current = self.current_key()
        keys = [c.key for c in self.channels if c.key in self.checked]
        for key in sorted(keys, key=lambda key: key == current):
            quality = self.qualities.get(key)
            if not quality or quality.spectrum is None:
                continue
            spectrum = self.notched.get(key) if filtered else quality.spectrum
            if spectrum is None:
                continue
            freq, power = spectrum
            color = QColor(COLORS.get(quality.verdict, OTHER))
            if key != current:
                color.setAlpha(150)
            self.draw_curve(key, freq, 10*np.log10(power) if decibels else power, color, 3 if key == current else 1)

    def draw_curve(self, key, freq, power, color, width):
        item = self.plot.plot(freq, power, pen=pg.mkPen(color, width=width))
        item.setCurveClickable(True, width=12)
        item.setToolTip(next(c.name for c in self.channels if c.key == key))
        item.sigClicked.connect(lambda _curve, _event, channel_key=key: self.highlight_curve(channel_key))


class Channels:
    def restore_channels(self, view):
        saved = None
        try:
            saved = self.flags.patient_visible_channels(view)
            self.auto_channels = self.flags.automatic_channels(view)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.auto_channels = False
            messages.warn(self, 'Cannot load channel selection', f'Could not read {self.flags.path}:\n{error}')
        self.channel_preferences = saved
        self.quality_pending = self.auto_channels
        self.channel_quality = self.quality_cache.get(self.quality_signature(view), {})
        self.available_channels = list(view.channels)
        self.selected_channels = list(view.channels)
        if saved is not None:
            self.select_channels(saved)
            found = {self.flags.channel_selector(c.key) for c in view.channels}
            if not self.auto_channels and saved-found:
                self.pending_channel_selection = saved

    def update_channel_menu(self):
        selected = {c.key for c in self.selected_channels}
        self.channel_menu.clear()
        titles = Counter(map(channel_title, self.available_channels))
        for channel in self.available_channels:
            label = channel_title(channel)
            if titles[label] > 1:
                label += f' · channel {channel.key[1]} · gain {channel.key[4]:g} · amp {channel.key[3]:g}'
            quality = self.channel_quality.get(channel.key)
            tooltip = label
            if quality:
                tooltip += '\n'+quality.detail
                label += ' · '+quality.label
            votes = self.channel_votes.get(self.patient, {}).get(self.flags.channel_selector(channel.key))
            if votes:
                tooltip += (f'\nOne-off choice: looked neural in {votes[0]}/{votes[1]} '
                            'sampled recordings of this patient.')
            self.channel_menu.add_channel(label, channel.key, channel.key in selected, tooltip,
                                          theme.QUALITY_TEXT.get(quality.verdict) if quality else None)
        if self.labels_pending:
            self.channel_menu.add_note('Checking channels…')
        elif self.label_error:
            self.channel_menu.add_note('Channel check failed. Reopen the recording.', self.label_error)
        if self.quality_pending:
            self.channel_menu.add_note('Choosing channels…')
        elif self.channels_complete and self.channel_error:
            self.channel_menu.add_note('Check failed. Reopen to retry.', self.channel_error)
        if not self.channels_complete:
            self.channel_menu.add_note('Other channels load when opened')
        elif not self.available_channels:
            self.channel_menu.add_note('No continuous signals in this recording')
        self.channel_menu.fit_list()

    def load_available_channels(self):
        if not self.view:
            return
        if self.channels_complete:
            if self.auto_channels and self.channel_error:
                self.check_channel_quality()
            return
        self.channel_error = ''
        resolved = {c.key: c for c in self.selected_channels}
        self.available_channels = [resolved.get(c.key, c) for c in reader.channel_options(self.view)]
        restoring = self.pending_channel_selection is not None
        if restoring:
            self.select_channels(self.pending_channel_selection)
            self.pending_channel_selection = None
        self.channels_complete = True
        self.update_channel_menu()
        self.update_spectra()
        if restoring:
            self.rebuild_traces(reset=True)
        if self.auto_channels:
            self.check_channel_quality()

    def select_channels(self, selectors):
        self.selected_channels = [c for c in self.available_channels if self.flags.channel_selector(c.key) in selectors]

    def toggle_channel(self, key, checked):
        if not self.view:
            return
        shown = {self.flags.channel_selector(c.key) for c in self.selected_channels}
        saved = self.channel_preferences
        if saved is None:
            selected = shown
        elif self.auto_channels:
            selected = shown | (saved-{self.flags.channel_selector(c.key) for c in self.available_channels})
        else:
            selected = set(saved)
        selector = self.flags.channel_selector(key)
        if checked:
            selected.add(selector)
        else:
            selected.discard(selector)
        try:
            self.flags.set_patient_visible_channels(self.view, selected)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.update_channel_menu()
            messages.warn(self, 'Channel selection not saved', f'Could not save to {self.flags.path}:\n{error}')
            return
        self.channel_preferences = selected
        was_pending = self.quality_pending
        self.auto_channels = False
        self.quality_pending = False
        self.next_revision('quality')
        if self.pending_channel_selection is not None:
            self.pending_channel_selection = selected
        self.select_channels(selected)
        if was_pending:
            self.update_channel_menu()
        else:
            self.channel_menu.show_checked({c.key for c in self.selected_channels})
        self.rebuild_traces()

    @staticmethod
    def quality_signature(view):
        return tuple((str(s.path), s.size, s.mtime_ns, s.ctime_ns) for s in view.sources)

    def remember_quality(self, checked):
        for view, result in checked:
            signature = self.quality_signature(view)
            self.quality_cache[signature] = {**self.quality_cache.get(signature, {}), **result}
            self.quality_cache.move_to_end(signature)
        while len(self.quality_cache) > 256:
            self.quality_cache.popitem(last=False)

    def load_labels(self):
        view = self.view
        cache = self.source_cache
        store = self.quality_store
        self.labels_pending = True
        self.label_error = ''
        cancelled = self.superseded('labels')

        def loaded(result):
            self.labels_pending = False
            self.remember_quality([(view, result)])
            if self.view is not view:
                return
            self.channel_quality = self.quality_cache[self.quality_signature(view)]
            self.update_channel_menu()
            self.update_spectra()

        self.submit('labels', lambda: channel_quality.label(view, cache, cancelled, store), loaded, self.quality_pool)

    def check_channel_quality(self):
        view = self.view
        views = list(self.views) or [view]
        cache = self.source_cache
        store = self.quality_store
        saved = self.channel_preferences
        patient = self.patient
        self.quality_pending = True
        self.ready = False
        self.channel_error = ''
        self.update_channel_menu()

        def loaded(choice):
            self.quality_pending = False
            self.remember_quality(choice.screened)
            self.channel_quality = self.quality_cache.get(self.quality_signature(view), {})
            self.channel_votes[patient] = choice.votes
            self.update_spectra()
            if not self.auto_channels:
                return
            self.select_channels(choice.selectors)
            self.update_channel_menu()
            self.rebuild_traces()
            try:
                self.flags.set_patient_visible_channels(view, choice.selectors)
            except (OSError, sqlite3.Error, ValueError, TypeError) as error:
                self.note.setText(f'Automatic channel choice not saved: {error}')
                return
            self.channel_preferences = set(choice.selectors)
            self.auto_channels = False

        cancelled = self.superseded('quality')
        self.submit('quality', lambda: channel_quality.choose(views, view, saved, self.flags.channel_selector, cache,
                                                              cancelled, store), loaded, self.quality_pool)

    def load_spectra(self):
        self.load_available_channels()
        if self.spectrum_dialog is not None:
            return
        dialog = SpectrumDialog(self)
        self.spectrum_dialog = dialog
        dialog.requestNotched.connect(self.prepare_notched_spectra)
        dialog.saveLabels.connect(self.save_channel_labels)

        def finished(_):
            self.next_revision('notch')
            if self.spectrum_dialog is dialog:
                self.spectrum_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        self.update_spectra()
        self.pages['spectra'].mount(dialog)

    def update_spectra(self):
        if self.spectrum_dialog is None or not self.view:
            return
        self.spectrum_dialog.set_recording(
            f'{self.patient_label(self.patient)} · {self.recording_text(self.view)}',
            self.available_channels or list(self.view.channels), self.channel_quality,
            {c.key for c in self.selected_channels}, self.labels_pending, self.quality_signature(self.view),
            self.channel_roles, is_plx(self.view))

    def prepare_notched_spectra(self, keys):
        dialog = self.spectrum_dialog
        view = self.view
        if dialog is None or view is None:
            return
        channels = {c.key: c for c in self.available_channels or view.channels}
        selected = [channels[key] for key in keys if key in channels]
        cache = self.source_cache
        cancelled = self.superseded('notch')

        def calculate():
            results, errors = {}, {}
            for channel in selected:
                if cancelled():
                    raise InterruptedError('Spectrum selection changed')
                try:
                    results[channel.key] = channel_quality.notched_spectrum(channel, cache, cancelled)
                except (OSError, ValueError, TypeError, KeyError) as error:
                    errors[channel.key] = str(error)
            return results, errors

        def complete(result):
            if self.view is view and self.spectrum_dialog is dialog:
                dialog.set_notched(*result)

        self.submit('notch', calculate, complete)

    def save_channel_labels(self, assignments):
        if self.view is None or not is_plx(self.view):
            return
        try:
            ChannelRoleStore(self.flags).save(self.view, assignments)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(self.spectrum_dialog or self, 'Channel labels not saved', str(error))
            return
        self.channel_roles = dict(assignments)
        self.update_spectra()
        self.refresh_spike_sorts()
        self.apply_crop_view()
        if self.crop_dialog is not None and self.crop_dialog.view is not None:
            self.crop_dialog.select_recording(self.crop_dialog.recordings.currentRow())
