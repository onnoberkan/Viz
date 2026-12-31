import json
from pathlib import Path
import sqlite3

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLayout,
                               QListView, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSpinBox, QSplitter,
                               QVBoxLayout, QWidget)

from functions.emg import movement
from functions.emg.spans import SPAN_TYPES, WHOLE_RANGES, clear_crop, copy_sort_counts, CropStore, use_selected_cluster
from functions.recordings import reader
from functions.recordings.channels import ChannelRoleStore, role_for
from functions.recordings.spans import SpanStore
from functions.spikes.review import UnitAcceptanceStore
from functions.spikes.sorting import channel_identity, SpikeSortStore
from functions.window import emg_overlay, messages, theme
from functions.window.emg_panels import EmgPanel, NeuronPanel, titled
from functions.window.plots import Heights, PageScroll


SAVE_ERRORS = (OSError, sqlite3.Error, ValueError, TypeError)
MODES = {
    'filtered': (('Raw', 'The recorded EMG.'),
                 ('Filtered', '20–450 Hz without mains hum. Movement is where the level is over the threshold.'),
                 ('Overlay', 'Bandpass, envelope, RMS and power over the raw EMG, with your own settings.')),
    'auto': (('Manual', 'The spans you marked.'),
             ('Auto', 'Spans found in the filtered EMG. Your own are kept.'))}
KEY_STYLE = ('QPushButton{font-size:12px;font-weight:400;padding:4px 7px;border:1px solid transparent;'
             'background:transparent}')
KEY_STYLE_EDITING = KEY_STYLE+('QPushButton{border-color:#E1E1E1}'
                               'QPushButton:checked{border:2px solid #4A6FA5;padding:3px 6px;background:#EDF1F6}')


class StatusLine(QLabel):
    def __init__(self):
        super().__init__()
        self.setWordWrap(True)
        self.setObjectName('muted')
        self.hide()

    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))


def segment_button(label, tip, place):
    button = QPushButton(label)
    button.setObjectName('segment')
    button.setProperty('place', place)
    button.setCheckable(True)
    button.setFocusPolicy(Qt.NoFocus)
    button.setAutoDefault(False)
    button.setToolTip(tip)
    return button


def swatch(kind):
    pixmap = QPixmap(52, 30)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.white)
    painter = QPainter(pixmap)
    r, g, b, a = EmgPanel.COLORS[kind]
    painter.setBrush(QColor(r, g, b, a))
    painter.setPen(QColor(150, 155, 165) if kind == 'erase' else QColor(r, g, b, 200))
    painter.drawRect(0, 0, 25, 14)
    painter.end()
    return pixmap


class CropDialog(QDialog):
    def __init__(self, viewer, views):
        super().__init__(viewer)
        self.viewer = viewer
        self.flags = viewer.flags
        self.store = CropStore(self.flags)
        self.patient = viewer.patient
        self.views = list(views)
        self.view = None
        self.review = None
        self.channels = []
        self.sorted = {}
        self.roles = {}
        self.emg_panels = {}
        self.emg_revision = 0
        self.overlay_revision = 0
        self.filtering = None
        self.locked = True
        self.matching = False
        self.kind = 'voluntary'
        self.selected = None
        self.history = []
        self.good_saved = False
        self.setWindowTitle(f'EMG spans · {self.patient}')
        self.resize(1180, min(880, viewer.screen().availableGeometry().height()-40))
        self.build_split()
        self.build_head()
        self.build_modes()
        self.build_neuron()
        self.build_key()
        self.build_tools()
        self.build_traces()
        self.build_ecog()
        self.build_bottom()
        for view in self.views:
            self.recordings.addItem(view.label)
        self.recordings.currentRowChanged.connect(self.select_recording)
        if self.views:
            index = next((i for i, view in enumerate(self.views) if self.same_recording(view, viewer.view)), 0)
            self.recordings.setCurrentRow(index)

    def build_split(self):
        layout = QVBoxLayout(self)
        self.split = QSplitter(Qt.Horizontal)
        layout.addWidget(self.split, 1)
        self.list_panel = QWidget()
        column = QVBoxLayout(self.list_panel)
        column.addWidget(QLabel('Recordings'))
        self.recordings = QListWidget()
        column.addWidget(self.recordings, 1)
        self.split.addWidget(self.list_panel)
        right = QWidget()
        self.body = QVBoxLayout(right)
        self.split.addWidget(right)
        self.split.setSizes([235, 945])

    def build_head(self):
        self.head = QWidget()
        row = QHBoxLayout(self.head)
        row.setContentsMargins(0, 0, 0, 0)
        self.heading = QLabel()
        self.heading.setObjectName('heading')
        row.addWidget(self.heading, 1)
        self.good_recording = QCheckBox('Good recording')
        self.good_recording.setEnabled(False)
        self.good_recording.setToolTip('Saved at once.')
        self.good_recording.toggled.connect(self.mark_good_recording)
        row.addWidget(self.good_recording)
        self.body.addWidget(self.head)

    def build_modes(self):
        row = QHBoxLayout()
        self.crop_status = QLabel()
        self.crop_status.setObjectName('muted')
        self.crop_status.setWordWrap(True)
        row.addWidget(self.crop_status, 1)
        self.lead_emg = QLabel()
        self.lead_emg.setStyleSheet('font-size:12px')
        row.addWidget(self.lead_emg)
        row.addSpacing(6)
        self.modes = {}
        for name, choices in MODES.items():
            pair = QHBoxLayout()
            pair.setSpacing(0)
            group = QButtonGroup(self)
            self.modes[name] = []
            for index, (label, tip) in enumerate(choices):
                place = 'first' if index == 0 else 'last' if index == len(choices)-1 else 'middle'
                button = segment_button(label, tip, place)
                button.setMinimumWidth(66)
                group.addButton(button)
                pair.addWidget(button)
                self.modes[name].append(button)
                button.clicked.connect(lambda _=False, name=name, index=index: self.choose_mode(name, index))
            row.addSpacing(6)
            row.addLayout(pair)
        row.addSpacing(6)
        self.lock_button = QPushButton()
        self.lock_button.setAutoDefault(False)
        self.lock_button.clicked.connect(lambda: self.set_locked(not self.locked))
        self.lock_button.setToolTip('Edit spans, good ECoG channels and the spike channel. '
                                    'Locks again when you switch recordings.')
        row.addWidget(self.lock_button)
        self.body.addLayout(row)

    def build_neuron(self):
        self.neuron = NeuronPanel(self)
        self.spike_channel = QComboBox()
        self.spike_channel.currentIndexChanged.connect(self.choose_spike_channel)
        self.neuron.row.addWidget(self.spike_channel)
        self.body.addWidget(self.neuron)
        self.crop_range = QWidget(self)
        self.crop_range.hide()
        row = QHBoxLayout(self.crop_range)
        self.crop_mode = QComboBox()
        self.crop_mode.addItem('Span', 'span')
        self.crop_mode.addItem('Whole recording', 'whole_recording')
        self.crop_mode.addItem('First N spikes in selected cluster', 'first_n_spikes')
        row.addWidget(self.crop_mode)
        self.spike_count = QSpinBox()
        self.spike_count.setRange(2, 1000000000)
        self.spike_count.setValue(1000)
        self.spike_count.setSuffix(' spikes')
        row.addWidget(self.spike_count)
        self.crop_button = QPushButton('Apply range')
        self.crop_button.clicked.connect(self.compute_crop)
        row.addWidget(self.crop_button)

    def build_key(self):
        self.emg_key = QWidget()
        colors = QHBoxLayout(self.emg_key)
        colors.setContentsMargins(0, 0, 0, 0)
        colors.setSpacing(4)
        self.kinds = {}
        group = QButtonGroup(self)
        for kind, label in (*SPAN_TYPES.items(), ('erase', 'Not marked')):
            icon = swatch(kind)
            button = QPushButton(QIcon(icon), label)
            button.setIconSize(icon.deviceIndependentSize().toSize())
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.NoFocus)
            button.setChecked(kind == self.kind)
            button.clicked.connect(lambda _=False, kind=kind: self.choose_kind(kind))
            group.addButton(button)
            self.kinds[kind] = button
            colors.addWidget(button)
        colors.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(self.emg_key, 1)
        self.body.addLayout(row)
        self.line_key = QLabel(f'<span style="color:{EmgPanel.LEVEL}"><b>—</b></span> Level &nbsp;&nbsp; '
                               f'<span style="color:{EmgPanel.THRESHOLD}"><b>- -</b></span> Threshold')
        self.line_key.setStyleSheet('font-size:12px')
        row.addWidget(self.line_key)
        self.line_key.setToolTip('No threshold line: the level is too steady to split into rest and movement.')

    def build_tools(self):
        self.overlay_bar = emg_overlay.OverlayBar(self.viewer.emg_overlay)
        self.body.addWidget(self.overlay_bar)
        self.overlay_bar.shown.connect(self.show_overlay)
        self.overlay_bar.changed.connect(self.show_overlay)
        self.emg_tools = QWidget()
        row = QHBoxLayout(self.emg_tools)
        row.setContentsMargins(0, 0, 0, 0)
        self.body.addWidget(self.emg_tools)
        self.emg_hint = QLabel()
        self.emg_hint.setObjectName('muted')
        self.emg_hint.setWordWrap(True)
        row.addWidget(self.emg_hint, 1)
        self.remove_button = QPushButton('Remove span')
        self.undo_button = QPushButton('Undo')
        for button, action, keys in ((self.remove_button, self.remove_span, (Qt.Key_Backspace, Qt.Key_Delete)),
                                     (self.undo_button, self.undo, (QKeySequence.Undo,))):
            button.setAutoDefault(False)
            button.clicked.connect(action)
            row.addWidget(button)
            for key in keys:
                QShortcut(QKeySequence(key), self, activated=action)

    def build_traces(self):
        self.emg_scroll = QScrollArea()
        self.emg_scroll.setWidgetResizable(True)
        self.emg_scroll.setFrameShape(QFrame.NoFrame)
        self.page_scroll = PageScroll(self.emg_scroll)
        self.body.addWidget(self.emg_scroll, 1)
        self.heights = Heights(self.viewer.tab_heights['spans'], self.heights_changed)
        bar = self.emg_scroll.verticalScrollBar()

        def match_width(low, high):
            self.neuron.layout().setContentsMargins(0, 0, 8+(bar.sizeHint().width() if high > low else 0), 8)
        bar.rangeChanged.connect(match_width)

    def build_ecog(self):
        self.ecog_title = QLabel()
        self.ecog_title.setWordWrap(True)
        self.body.addWidget(self.ecog_title)
        self.ecog = QListWidget()
        self.ecog.setFlow(QListView.LeftToRight)
        self.ecog.setWrapping(True)
        self.ecog.setResizeMode(QListView.Adjust)
        self.ecog.setSpacing(4)
        self.ecog.itemChanged.connect(self.mark_ecog)
        self.body.addWidget(self.ecog)

    def build_bottom(self):
        row = QHBoxLayout()
        self.message = StatusLine()
        row.addWidget(self.message, 1)
        self.next_patient_button = QPushButton('Next patient')
        self.next_patient_button.clicked.connect(self.next_patient)
        following = self.viewer.next_patient_name()
        self.next_patient_button.setEnabled(following is not None)
        self.next_patient_button.setToolTip(following or 'This is the last patient listed.')
        row.addWidget(self.next_patient_button)
        self.body.addLayout(row)

    def set_embedded(self, embedded):
        for widget in (self.list_panel, self.head, self.next_patient_button):
            widget.setVisible(not embedded)
        if not embedded:
            self.split.setSizes([235, 945])
        margin = 0 if embedded else 11
        self.layout().setContentsMargins(margin, margin, margin, margin)
        self.body.setContentsMargins(margin, margin, margin, margin)

    def next_patient(self):
        if self.view is not None and not self.save():
            return
        self.viewer.next_patient()

    def same_recording(self, first, second):
        return (first is not None and second is not None
                and self.flags.identity(first)[0] == self.flags.identity(second)[0])

    def save(self):
        if self.view is None:
            return False
        try:
            self.store.save(self.view, self.patient, self.review)
        except SAVE_ERRORS as error:
            messages.warn(self, 'Crop review not saved', str(error))
            return False
        self.message.setText('Saved')
        if self.same_recording(self.viewer.view, self.view):
            self.viewer.apply_crop_view()
        return True

    def sync_good_recording(self, view, good):
        if not self.same_recording(self.view, view):
            return
        self.good_saved = bool(good)
        with QSignalBlocker(self.good_recording):
            self.good_recording.setChecked(self.good_saved)

    def mark_good_recording(self, good):
        if self.view is None:
            return
        try:
            self.flags.set_good(self.view, self.patient, good)
        except SAVE_ERRORS as error:
            self.sync_good_recording(self.view, self.good_saved)
            messages.warn(self, 'Recording flag not saved', str(error))
            return
        self.sync_good_recording(self.view, good)
        if self.same_recording(self.viewer.view, self.view):
            self.viewer.good_saved = bool(good)
            with QSignalBlocker(self.viewer.good_recording):
                self.viewer.good_recording.setChecked(bool(good))
            self.viewer.lock_rating()
            self.viewer.update_header()
        self.message.setText('Marked good' if good else 'Good mark removed')

    def select_recording(self, index):
        if index < 0 or index >= len(self.views):
            return
        if not self.viewer.show_crop_recording(self.views[index]):
            previous = next((i for i, view in enumerate(self.views) if view is self.view), -1)
            with QSignalBlocker(self.recordings):
                self.recordings.setCurrentRow(previous)
            return
        self.emg_revision += 1
        self.good_recording.setEnabled(False)
        self.view = self.views[index]
        try:
            good = self.flags.is_good(self.view)
            self.review = self.store.load(self.view)
            saved_basis, saved_count = self.review.crop_basis, self.review.requested_spikes
            self.review.crop_basis = 'span'
            self.review.crop = None
            self.review.requested_spikes = None
            self.load_channels()
        except (*SAVE_ERRORS, KeyError) as error:
            messages.warn(self, 'Cannot load crop review', str(error))
            return
        if saved_basis != 'span' and not self.save():
            return
        self.heading.setText(Path(self.view.label).stem)
        self.sync_good_recording(self.view, good)
        self.good_recording.setEnabled(True)
        self.list_spike_channels()
        self.crop_mode.setCurrentIndex(self.crop_mode.findData('span'))
        self.spike_count.setValue(saved_count or 1000)
        self.update_crop_status()
        self.list_ecog()
        self.show_emg()

    def load_channels(self):
        self.good_selectors = self.store.load_good_ecog(self.patient)
        self.channels = reader.channel_options(self.view, self.viewer.source_cache)
        self.roles = ChannelRoleStore(self.flags).load(self.view)
        span = SpanStore(self.flags).load(self.view)
        sorts = SpikeSortStore(self.flags)
        self.spike_candidates = [c for c in self.channels if role_for(c, self.roles) == 'Spike']
        self.sorted = {channel_identity(c): (c, saved) for c in self.spike_candidates
                       if c.fs >= reader.MIN_FS
                       if (saved := sorts.load(self.view, c, span)) is not None}
        self.spike_candidates.sort(key=lambda c: channel_identity(c) not in self.sorted)

    def list_spike_channels(self):
        with QSignalBlocker(self.spike_channel):
            self.spike_channel.clear()
            for channel in self.spike_candidates:
                key = channel_identity(channel)
                text = f'{channel.name} · sort needed'
                if key in self.sorted:
                    _, saved = self.sorted[key]
                    text = (f'{channel.name} · Cluster {saved.selected+1}: {len(saved.spike_times):,} selected / '
                            f'{len(saved.times):,} detected')
                self.spike_channel.addItem(text, key)
            selected = self.spike_channel.findData(self.review.spike_channel)
            if selected >= 0:
                self.spike_channel.setCurrentIndex(selected)

    def list_ecog(self):
        with QSignalBlocker(self.ecog):
            self.ecog.clear()
            for channel in self.channels:
                if role_for(channel, self.roles) != 'ECoG':
                    continue
                item = QListWidgetItem(channel.name)
                item.setData(Qt.UserRole, channel_identity(channel))
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if self.flags.channel_selector(channel.key) in self.good_selectors
                                   else Qt.Unchecked)
                item.setSizeHint(QSize(self.ecog.fontMetrics().horizontalAdvance(channel.name)+36, 24))
                self.ecog.addItem(item)

    def choose_spike_channel(self):
        if self.review is None:
            return
        key = self.spike_channel.currentData()
        if key == self.review.spike_channel:
            return
        self.review.spike_channel = key
        clear_crop(self.review)
        self.crop_mode.setCurrentIndex(self.crop_mode.findData('span'))
        self.save()
        self.update_crop_status()
        self.load_emg()

    def update_crop_status(self):
        if self.view is None:
            return
        self.crop_status.setText(self.range_text())
        key = self.spike_channel.currentData()
        channel, saved = self.sorted.get(key, (None, None))
        review = UnitAcceptanceStore(self.flags).load(self.view, channel) if channel is not None else None
        decision = review.decision.replace('_', ' ') if review is not None else 'needs review'
        self.neuron.set_channel(next((c for c in self.spike_candidates if channel_identity(c) == key), None),
                                saved, decision)

    def range_text(self):
        review = self.review
        if review.crop_basis == 'span':
            span = SpanStore(self.flags).load(self.view)
            return f'{span.start:.1f}–{span.end:.1f} s' if span else 'No span'
        if review.crop_basis == 'whole_recording':
            return f'Whole recording, 0–{self.view.duration:.6f} s'
        if review.crop and self.store.effective_crop(self.view, review):
            return (f'First {review.requested_spikes:,} spikes of cluster {review.selected_cluster+1}, '
                    f'{review.crop.start:.6f}–{review.crop.end:.6f} s')
        available = review.selected_cluster_spikes
        if available is not None and available < review.requested_spikes:
            return f'Not cropped: {review.requested_spikes:,} spikes requested, {available:,} available.'
        return 'The saved crop no longer matches the sort. Apply it again.'

    def compute_crop(self):
        key = self.spike_channel.currentData()
        basis = self.crop_mode.currentData()
        if basis == 'first_n_spikes' and key not in self.sorted:
            self.message.setText('Sort this channel first.')
            return
        self.review.spike_channel = key
        channel, saved = self.sorted.get(key, (None, None))
        revision = self.store.sort_revision(self.view, channel) if channel is not None else None
        if basis in WHOLE_RANGES:
            clear_crop(self.review, basis)
            if saved is not None:
                copy_sort_counts(self.review, saved)
                self.review.sort_updated_at = revision
        else:
            use_selected_cluster(self.review, saved, revision, self.spike_count.value())
        if self.save():
            self.update_crop_status()
            self.load_emg()
            if self.same_recording(self.viewer.view, self.view):
                self.viewer.apply_crop_view(force=True)
            else:
                self.viewer.select_view(self.view)

    def ecog_items(self):
        return [self.ecog.item(i) for i in range(self.ecog.count())]

    def mark_ecog(self, _item):
        if self.view is None:
            return
        visible = set()
        checked = set()
        for item in self.ecog_items():
            selector = self.flags.channel_selector(tuple(json.loads(item.data(Qt.UserRole))))
            visible.add(selector)
            if item.checkState() == Qt.Checked:
                checked.add(selector)
        selectors = (self.good_selectors-visible) | checked
        try:
            self.store.save_good_ecog(self.patient, selectors)
        except SAVE_ERRORS as error:
            messages.warn(self, 'Good ECoG channels not saved', str(error))
            return
        self.good_selectors = selectors
        self.describe_ecog()
        self.message.setText('Saved')

    def show_emg(self):
        self.emg_revision += 1
        self.selected = None
        self.history = []
        self.emg_panels = {}
        channels = [c for c in self.channels if role_for(c, self.roles) == 'EMG']
        panels = [EmgPanel(self, channel) for channel in channels]
        self.emg_panels = {panel.key: panel for panel in panels}
        old = self.emg_scroll.takeWidget()
        if old:
            old.deleteLater()
        self.emg_scroll.setWidget(self.emg_page(panels))
        self.heights.panels = {}
        for box in self.boxes():
            box.partners = self.boxes
        self.page_scroll.watch(self.neuron.plot)
        for panel in panels:
            self.page_scroll.watch(panel.plot)
            self.heights.add(panel.channel.name, panel.plot)
        self.heights.add('neuron', self.neuron.plot)
        self.heights.apply()
        for widget in (self.emg_key, *self.modes['filtered'], *self.modes['auto']):
            widget.setVisible(bool(panels))
        self.show_modes()
        self.load_emg()

    def emg_page(self, panels):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSizeConstraint(QLayout.SetMinimumSize)
        for panel in panels:
            layout.addWidget(panel, 10)
        for panel in panels[:-1]:
            panel.plot.getAxis('bottom').setStyle(showValues=False)
            panel.plot.setMinimumHeight(160)
        if panels:
            panels[-1].plot.setLabel('bottom', 'Time (s)')
        else:
            layout.addWidget(QLabel('No EMG in this recording'))
        layout.addStretch(1)
        layout.setContentsMargins(0, 0, 8, 0)
        return page

    def boxes(self):
        return [panel.plot.getViewBox() for panel in (self.neuron, *self.emg_panels.values())]

    def heights_changed(self, resized):
        page = self.emg_scroll.widget()
        if page is not None and page.layout() is not None:
            for panel in self.emg_panels.values():
                page.layout().setStretchFactor(panel, 0 if resized else 10)
        self.viewer.update_resets()

    def reset_view(self):
        for panel in (self.neuron, *self.emg_panels.values()):
            panel.apply_range()

    def choose_mode(self, name, index):
        chosen = {'auto': index == 1} if name == 'auto' else {'filtered': index == 1, 'overlay': index == 2}
        if all(self.viewer.emg_modes[key] == on for key, on in chosen.items()):
            return
        self.viewer.emg_modes.update(chosen)
        self.show_modes(name)

    def overlaying(self):
        return self.viewer.emg_modes['overlay']

    def show_overlay(self):
        if not self.overlaying():
            return
        wanted, problem = emg_overlay.settings(self.viewer.emg_overlay)
        self.message.setText(problem)
        axis = self.neuron.plot.getAxis('right')
        axis.setStyle(showValues=False)
        axis.setPen(pg.mkPen(None))
        axis.setTickPen(pg.mkPen(None))
        axis.setWidth(emg_overlay.AXIS_WIDTH)
        self.neuron.plot.showAxis('right', bool(wanted and wanted[3] and self.emg_panels))
        for panel in self.emg_panels.values():
            panel.show_trace(False)
        if not wanted:
            self.overlay_revision += 1
            self.filtering = None
            return
        panels = [panel for panel in self.emg_panels.values()
                  if panel.raw and not emg_overlay.covers(panel.stages and panel.stages[0], wanted)]
        running = (self.filtering and self.filtering[0] == self.emg_revision
                   and emg_overlay.covers(self.filtering[1], wanted))
        if panels and not running:
            self.filter_panels(panels, wanted)

    def filter_panels(self, panels, wanted):
        self.overlay_revision += 1
        revision = (self.emg_revision, self.overlay_revision)
        self.filtering = (self.emg_revision, wanted)
        duration = self.view.duration
        jobs = [(panel.channel, *panel.extent) for panel in panels]
        caches = (self.viewer.source_cache, self.viewer.wave_cache)
        for panel in panels:
            panel.load_status.setText('Filtering…')
            panel.load_status.show()

        def cancelled():
            return revision != (self.emg_revision, self.overlay_revision)

        def work():
            try:
                return [emg_overlay.calculate(channel, start, end, duration, wanted, *caches, cancelled)
                        for channel, start, end in jobs]
            except InterruptedError:
                return None

        def ready(result):
            if result is None or cancelled():
                return
            self.filtering = None
            for panel, (pieces, warnings) in zip(panels, result):
                panel.stages = (wanted, pieces, warnings)
                panel.load_status.hide()
                if self.overlaying():
                    panel.show_trace(False)
        self.viewer.submit('emg_overlay', work, ready)

    def show_modes(self, changed=None):
        filtered = self.viewer.emg_modes['filtered']
        auto = self.viewer.emg_modes['auto']
        self.modes['auto'][auto].setChecked(True)
        self.modes['filtered'][2 if self.overlaying() else 1 if filtered else 0].setChecked(True)
        if changed != 'filtered':
            self.set_locked(True)
            self.lock_button.setVisible(not (auto and self.emg_panels))
            for panel in self.emg_panels.values():
                panel.show_spans(auto)
        if changed != 'auto':
            self.line_key.setVisible(filtered and bool(self.emg_panels))
            self.overlay_bar.setVisible(self.overlaying() and bool(self.emg_panels))
            self.neuron.plot.showAxis('right', False)
            for panel in self.emg_panels.values():
                panel.load_status.hide()
                panel.show_trace(filtered)
            self.show_overlay()
        self.show_lead()
        self.detect_movement()

    def detect_movement(self):
        panels = [panel for panel in self.emg_panels.values() if panel.raw and panel.found is None]
        if not panels or not (self.viewer.emg_modes['filtered'] or self.viewer.emg_modes['auto']):
            return
        revision = self.emg_revision
        jobs = [(panel.raw, panel.channel.fs) for panel in panels]

        def find():
            return [movement.detect(*job) for job in jobs if revision == self.emg_revision]

        def found(result):
            if revision != self.emg_revision:
                return
            for panel, found in zip(panels, result):
                panel.found = found
                panel.show_spans(panel.auto)
                if panel.filtered:
                    panel.show_trace(True)
            self.show_lead()
        self.viewer.submit('emg_movement', find, found)

    def show_lead(self):
        panels = self.emg_panels
        auto = self.viewer.emg_modes['auto']
        self.lead_emg.setVisible(len(panels) > 1
                                 and (not auto or all(panel.found for panel in panels.values())))
        key, reason = movement.leading_channel({key: panel.spans() for key, panel in panels.items()})
        name = panels[key].name() if key else 'unclear'
        self.lead_emg.setText(f'<span style="color:{theme.MUTED}">Most voluntary movement:</span> <b>{name}</b>')
        reason = reason or f'At least {movement.LEAD_RATIO:.0f} times as much as any other channel.'
        self.lead_emg.setToolTip(reason+'\nThis does not show the side of the body.')

    def set_locked(self, locked):
        self.locked = locked
        self.lock_button.setText('Unlock' if locked else 'Lock')
        self.emg_tools.setVisible(not locked and bool(self.emg_panels))
        self.kinds['erase'].setText('Not marked' if locked else 'Erase')
        self.emg_key.setAttribute(Qt.WA_TransparentForMouseEvents, locked)
        self.emg_key.setStyleSheet(KEY_STYLE if locked else KEY_STYLE_EDITING)
        self.spike_channel.setVisible(not locked and self.spike_channel.count() > 1)
        self.ecog.setFixedHeight(34 if self.ecog.count() < 9 else 64)
        self.ecog.setVisible(not locked and self.ecog.count() > 0)
        self.describe_ecog()
        self.select_span(None)

    def select_span(self, region):
        self.selected = region
        self.remove_button.setEnabled(region is not None)
        self.undo_button.setEnabled(bool(self.history))
        self.emg_hint.setText('Drag to move, pick a color to change, or press Delete.' if region else
                              'Pick a color and drag on a trace. Click a span to change it. Shift-drag moves the view.')
        for panel in self.emg_panels.values():
            panel.refresh()
        self.show_lead()

    def selected_panel(self):
        return next(panel for panel in self.emg_panels.values() if self.selected in panel.regions)

    def choose_kind(self, kind):
        self.kind = kind
        if self.locked or self.selected is None:
            self.select_span(None)
            return
        panel = self.selected_panel()
        region = self.selected
        panel.drop(region)
        panel.mark(*region.saved, kind)

    def remove_span(self):
        if self.locked or self.selected is None:
            return
        self.selected_panel().remove(self.selected)

    def undo(self):
        if self.locked or not self.history:
            return
        panel, intervals = self.history.pop()
        panel.restore(intervals)

    def describe_ecog(self):
        good = []
        other = []
        for item in self.ecog_items():
            name = item.text().replace('ContinuousChannel', 'channel ').split(' - ')[0]
            (good if item.checkState() == Qt.Checked else other).append(name)
        count = len(good)+len(other)
        if not count:
            text = 'No ECoG in this recording'
        elif not other:
            text = f'All {count} good'
        else:
            text = f'{len(good)} of {count} good'
            if good:
                text += f': {", ".join(good)}' if len(good) <= len(other) else f', all but {", ".join(other)}'
        if count and not self.locked:
            text += f' · applies to every recording of {self.patient}'
        self.ecog_title.setText(titled('ECoG', text))

    def match_range(self, source, limits):
        if self.matching or self.view is None:
            return
        self.matching = True
        for panel in (self.neuron, *self.emg_panels.values()):
            if panel.plot.getViewBox() is not source:
                panel.plot.setXRange(*limits, padding=0)
        self.matching = False

    def load_emg(self):
        self.emg_revision += 1
        revision = self.emg_revision
        panels = [*self.emg_panels.values(), self.neuron]
        if self.neuron.channel is None:
            self.neuron.set_pieces([])
            panels.remove(self.neuron)
        jobs = [(panel.channel, *panel.apply_range()) for panel in panels]
        for panel in panels:
            panel.set_pieces([])
            panel.load_status.setText('Loading…')
            panel.load_status.show()
        cache = self.viewer.source_cache
        wave_cache = self.viewer.wave_cache
        view = self.view

        def load():
            result = []
            for channel, start, end in jobs:
                if revision != self.emg_revision:
                    raise InterruptedError('Recording or range changed')
                try:
                    resolved = reader.resolve_channels([channel], cache, lambda: revision != self.emg_revision)[0]
                    result.append((reader.read_channel(resolved, start, end, wave_cache), None))
                except (OSError, ValueError, KeyError, TypeError) as error:
                    result.append(([], str(error)))
            return result

        def loaded(result):
            if revision != self.emg_revision or self.view is not view:
                return
            for panel, (pieces, error) in zip(panels, result):
                panel.set_pieces(pieces, error)
            self.detect_movement()
            self.show_overlay()
        self.viewer.submit('crop_emg', load, loaded)


class EmgSpans:
    def load_spans(self):
        if self.crop_dialog:
            index = next((i for i, view in enumerate(self.crop_dialog.views) if self.same_recording(view, self.view)),
                         -1)
            if index >= 0 and index != self.crop_dialog.recordings.currentRow():
                self.crop_dialog.recordings.setCurrentRow(index)
            return
        try:
            views, _ = reader.recordings(self.catalog[self.patient], self.source_cache)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            return (f'Cannot open the EMG spans: {error}',)
        dialog = CropDialog(self, views)
        self.crop_dialog = dialog

        def finished(_):
            dialog.emg_revision += 1
            self.next_revision('crop_emg')
            if self.crop_dialog is dialog:
                self.crop_dialog = None
            dialog.deleteLater()
            QTimer.singleShot(0, self.refresh_filtered_list)

        dialog.finished.connect(finished)
        self.pages['spans'].mount(dialog)

    def same_recording(self, view, other):
        return (view is not None and other is not None
                and self.flags.identity(view)[0] == self.flags.identity(other)[0])

    def reviewing_spans(self):
        return (self.current_tab() == 'spans' and self.pages['spans'].dialog is not None
                and self.crop_dialog is not None and self.same_recording(self.crop_dialog.view, self.view))

    def show_crop_recording(self, view):
        if not self.same_recording(self.view, view):
            self.select_view(view)
        if not self.same_recording(self.view, view):
            return False
        self.select_current_item()
        self.update_header()
        return True

    def span_range_changed(self):
        self.apply_crop_view()
        if self.crop_dialog is not None and self.same_recording(self.crop_dialog.view, self.view):
            self.crop_dialog.select_recording(self.crop_dialog.recordings.currentRow())

    def apply_crop_view(self, force=False):
        if self.view is None:
            return
        try:
            span = CropStore(self.flags).effective_crop(self.view)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(self, 'Cannot load crop', str(error))
            return
        if self.span_editor.view is self.view and not self.span_editor.locked:
            span = None
        if span == self.crop_span:
            if force:
                self.reset_view()
            return
        self.crop_span = span
        self.close_enlarged()
        self.reset_view()

    def sync_crop_good_recording(self):
        if self.crop_dialog is not None and self.view is not None:
            self.crop_dialog.sync_good_recording(self.view, self.good_saved)
