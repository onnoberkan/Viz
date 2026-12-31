import argparse
from collections import OrderedDict
import os
from pathlib import Path
import sqlite3
import sys

from PySide6.QtCore import QEvent, Qt, QThreadPool, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QMainWindow,
                               QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSplitter, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from functions.emg.spans import CropStore
from functions.recordings import library_paths
from functions.recordings.channels import ChannelRoleStore, voltage_calibration
from functions.recordings.find_folders import find_library, save_library, valid_library
from functions.saving.ratings import NeuronNotes
from functions.saving.work import open_work, save_copy, save_work
from functions.window import emg_overlay, messages, theme
from functions.window.channels import Channels
from functions.window.emg_tab import EmgSpans
from functions.window.parts import (install_gui_garbage_collection, page, set_checked_silently, sorted_icon, TabPage,
                                    Task)
from functions.window.patients import ClinicalDialog, PatientList
from functions.window.plots import shift_zoom_x
from functions.window.sort_tab import Units
from functions.window.traces import Traces


VERSION = '3.17.4'
BUILD = '105'

TABS = (('traces', 'Traces', 'Drag or swipe sideways to move in time. Double-click to enlarge.'),
        ('sort', 'Sort spikes', 'Sort a spike channel, then accept or reject the unit.'),
        ('features', 'Features', 'Firing features of the sorted neuron.'),
        ('spans', 'EMG spans', 'Mark rest and movement. Tick the good ECoG channels.'),
        ('spectra', 'Spectra', 'Power spectra, colored by channel quality.'),
        ('clinical', 'Clinical data', 'Diagnosis, age, disease duration and UPDRS.'))
PLOT_TABS = ('traces', 'sort', 'features', 'spans', 'spectra')
CROP_ERRORS = {'crop_emg': 'Could not load EMG', 'emg_movement': 'Could not check EMG for movement',
               'emg_overlay': 'Could not filter EMG'}


class Viewer(PatientList, Channels, Traces, Units, EmgSpans, QMainWindow):
    def __init__(self, root):
        super().__init__()
        install_gui_garbage_collection()
        self.root = Path(root)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.quality_pool = QThreadPool(self)
        self.quality_pool.setMaxThreadCount(1)
        self.revisions = {}
        self.callbacks = {}
        self.flags = None
        self.source_cache = None
        self.wave_cache = None
        self.quality_store = None

        self.catalog = {}
        self.catalog_loaded = False
        self.catalog_sources = {}
        self.patient = None
        self.views = []
        self.issues = []
        self.targets = {}
        self.hemispheres = {}
        self.hemisphere_files = {}
        self.filtered_records = {}
        self.filtered_files = {}
        self.resume_at = None
        self.sort_progress = {}
        self.progress_revision = None
        self.sorted_icon = sorted_icon()

        self.view = None
        self.ready = False
        self.error = ''
        self.good_saved = False
        self.rating_unlocked = False
        self.saved_note = ''
        self.crop_span = None

        self.available_channels = []
        self.selected_channels = []
        self.channels_complete = False
        self.channel_error = ''
        self.channel_roles = {}
        self.channel_preferences = None
        self.pending_channel_selection = None
        self.auto_channels = True
        self.quality_pending = False
        self.channel_quality = {}
        self.quality_cache = OrderedDict()
        self.channel_votes = {}
        self.labels_pending = False
        self.label_error = ''

        self.trace = None
        self.depth = None
        self.traces = []
        self.spare_plots = []
        self.plot_keys = []
        self.plot_heights = {}
        self.loaded_by_channel = {}
        self.trace_cache = OrderedDict()
        self.recording_windows = {}
        self.trace_timer = QTimer(self, interval=120, singleShot=True)
        self.trace_timer.timeout.connect(self.load_trace)

        self.active_spike_channel = None
        self.spike_results = {}
        self.spike_store_error = ''

        self.sort_dialog = None
        self.feature_dialog = None
        self.crop_dialog = None
        self.spectrum_dialog = None
        self.clinical_dialog = None
        self.tab_heights = {'sort': {}, 'spans': {}}
        self.emg_modes = {'filtered': False, 'auto': False, 'overlay': False}
        self.emg_overlay = emg_overlay.defaults()
        self.last_tab = 'traces'
        self.filling = False
        self.fill_timer = QTimer(self, interval=0, singleShot=True)
        self.fill_timer.timeout.connect(self.fill_pages)

        self.setWindowTitle('Viz — Read-only recordings')
        self.fit_window()
        self.setMinimumSize(940, 600)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(6)
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)
        split.addWidget(self.build_sidebar())
        split.addWidget(self.build_workspace())
        split.setStretchFactor(1, 1)
        split.setSizes([285, 1035])
        self.trace_area.viewport().installEventFilter(self)
        self.build_file_menu()
        self.build_go_menu()
        self.update_header()
        self.closing = False
        QTimer.singleShot(0, self.start)

    def start(self):
        if open_work(self):
            library_paths.load_file_records(self.root)
            self.scan()
        else:
            self.closing = True
            self.close()

    def fit_window(self):
        screen = self.screen().availableGeometry()
        self.resize(min(1320, screen.width()-40), min(880, screen.height()-60))

    def build_workspace(self):
        right, layout = page()
        layout.setContentsMargins(16, 12, 16, 8)
        layout.setSpacing(6)
        layout.addWidget(self.build_header())
        self.subtitle = QLabel('')
        self.subtitle.setObjectName('muted')
        layout.addWidget(self.subtitle)
        body = QSplitter(Qt.Vertical)
        body.setHandleWidth(6)
        body.setChildrenCollapsible(False)
        body.addWidget(self.build_tabs())
        body.addWidget(self.build_notes())
        body.setStretchFactor(0, 1)
        body.setSizes([640, 92])
        layout.addWidget(body, 1)
        self.note = QLabel('')
        self.note.setObjectName('muted')
        layout.addWidget(self.note)
        return right

    def build_header(self):
        header = QWidget()
        header.setFixedHeight(34)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.title = QLabel('Choose a patient')
        self.title.setObjectName('heading')
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.title, 1)
        self.good_recording = QCheckBox('Good recording')
        self.good_recording.hide()
        self.good_recording.toggled.connect(self.mark_good)
        layout.addWidget(self.good_recording)
        self.rating_lock = QToolButton(text='Unlock')
        self.rating_lock.setToolTip('Allow one change to this rating.')
        self.rating_lock.hide()
        self.rating_lock.clicked.connect(self.toggle_rating_lock)
        layout.addWidget(self.rating_lock)
        layout.addSpacing(14)
        self.previous_button = QToolButton(text='‹')
        self.next_button = QToolButton(text='›')
        self.position = QLabel()
        self.position.setObjectName('position')
        self.position.setAlignment(Qt.AlignCenter)
        self.previous_button.setToolTip('Previous recording (⌘[)')
        self.next_button.setToolTip('Next recording (⌘])')
        self.previous_button.clicked.connect(lambda: self.step_recording(-1))
        self.next_button.clicked.connect(lambda: self.step_recording(1))
        for button in (self.previous_button, self.next_button):
            button.setObjectName('step')
        for widget in (self.previous_button, self.position, self.next_button):
            layout.addWidget(widget)
        self.next_patient_button = QPushButton('Next patient')
        self.next_patient_button.clicked.connect(self.next_patient)
        layout.addWidget(self.next_patient_button)
        return header

    def build_tabs(self):
        self.tabs = QTabWidget()
        self.pages = {}
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabBar().setExpanding(False)
        for name, label, tip in TABS:
            if name == 'traces':
                tab = self.build_traces()
            else:
                tab = self.pages[name] = TabPage()
                tab.changed.connect(self.update_header)
            self.tabs.setTabToolTip(self.tabs.addTab(tab, label), tip)
        corner = QWidget()
        layout = QHBoxLayout(corner)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(6)
        self.channel_picker = QComboBox()
        self.channel_picker.setToolTip('Spike channel to sort.')
        self.channel_picker.activated.connect(lambda index: self.set_spike_channel(self.channel_picker.itemData(index)))
        layout.addWidget(self.channel_picker)
        self.reset_heights_button = QToolButton(text='Reset heights')
        self.reset_heights_button.clicked.connect(self.reset_heights)
        self.reset_heights_button.hide()
        layout.addWidget(self.reset_heights_button)
        self.reset_button = QToolButton(text='Reset view')
        self.reset_button.setToolTip('Undo zooming and moving on this tab (⌘0).')
        self.reset_button.clicked.connect(self.reset_current_view)
        self.reset_button.hide()
        layout.addWidget(self.reset_button)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)
        self.tabs.currentChanged.connect(self.tab_changed)
        return self.tabs

    def build_notes(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(4)
        row = QHBoxLayout()
        self.notes_title = QLabel('NOTES')
        self.notes_title.setObjectName('subheading')
        row.addWidget(self.notes_title)
        self.notes_status = QLabel('')
        self.notes_status.setObjectName('muted')
        row.addWidget(self.notes_status, 1)
        self.notes_save = QPushButton('Save')
        self.notes_save.clicked.connect(self.save_neuron_note)
        row.addWidget(self.notes_save)
        layout.addLayout(row)
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText('Add a note…')
        self.notes_edit.setMinimumHeight(44)
        self.notes_edit.textChanged.connect(self.note_edited)
        layout.addWidget(self.notes_edit, 1)
        self.notes_edit.setEnabled(False)
        self.notes_save.setEnabled(False)
        return panel

    def build_file_menu(self):
        menu = self.menuBar().addMenu('File')

        def add(title, fn):
            action = menu.addAction(title)
            action.triggered.connect(lambda _=False: fn())
            return action

        add('Choose folder…', self.choose_folder)
        add('Refresh', self.scan)
        add('Reset view', self.reset_current_view).setShortcut(QKeySequence('Ctrl+0'))
        add('Save image…', self.save_image)
        add('Recording details…', self.details)
        menu.addSeparator()
        add('Save', lambda: save_work(self)).setShortcut(QKeySequence('Ctrl+S'))
        add('Save a copy…', lambda: save_copy(self))

    def build_go_menu(self):
        menu = self.menuBar().addMenu('Go')

        def add(title, keys, fn):
            action = menu.addAction(title)
            action.setShortcut(QKeySequence(keys))
            action.triggered.connect(lambda _=False: fn())

        for number, (name, label, _) in enumerate(TABS, 1):
            add(label, f'Ctrl+{number}', lambda name=name: self.show_tab(name))
        menu.addSeparator()
        add('Previous recording', 'Ctrl+[', lambda: self.step_recording(-1))
        add('Next recording', 'Ctrl+]', lambda: self.step_recording(1))
        add('Next patient', 'Ctrl+Shift+N', self.next_patient)

    def current_tab(self):
        return TABS[self.tabs.currentIndex()][0]

    def show_tab(self, name):
        index = next(i for i, tab in enumerate(TABS) if tab[0] == name)
        if index != self.tabs.currentIndex():
            self.tabs.setCurrentIndex(index)
        else:
            self.fill_pages()

    def tab_changed(self, _):
        left, self.last_tab = self.last_tab, self.current_tab()
        self.lock_rating()
        self.fill_pages()
        if left == 'spans':
            QTimer.singleShot(0, self.refresh_filtered_list)

    def schedule_fill(self):
        if not self.filling:
            self.fill_timer.start()

    def fill_pages(self):
        if self.filling:
            return
        self.filling = True
        try:
            name = self.current_tab()
            tab = self.pages.get(name)
            if tab is not None:
                load = {'sort': self.load_sort, 'features': self.load_features, 'spans': self.load_spans,
                        'spectra': self.load_spectra, 'clinical': self.load_clinical}[name]
                message = self.tab_needs(name) or load()
                if message is not None and tab.dialog is None:
                    tab.show_message(*message)
        finally:
            self.filling = False
        self.update_header()

    def tab_needs(self, name):
        if not self.patient:
            return ('Choose a patient',)
        if name == 'clinical':
            return None
        if self.view is None:
            return (self.error or self.subtitle.text() or 'Choose a recording',)
        if name in ('spans', 'spectra'):
            return None
        if self.error:
            return (self.error,)
        if not self.ready:
            return ('Loading…',)
        if not self.spike_channels():
            return ('No spike channel shown. Tick one under Channels.', 'Go to Traces', lambda: self.show_tab('traces'))
        if self.span_editor.span is None or self.span_editor.load_error:
            return ('Span unavailable. Reopen the recording.',)
        if not self.span_editor.locked:
            return ('Lock the span first', 'Lock span', self.span_editor.toggle_lock)
        if name == 'features' and self.active_spike_channel not in self.spike_results:
            return ('Sort this channel first', 'Go to Sort spikes', lambda: self.show_tab('sort'))
        return None

    def load_clinical(self):
        if self.clinical_dialog is not None:
            self.clinical_dialog.show_patient(self.patient)
            return
        dialog = ClinicalDialog(self)
        self.clinical_dialog = dialog
        dialog.show_patient(self.patient)

        def finished(_):
            if self.clinical_dialog is dialog:
                self.clinical_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        self.pages['clinical'].mount(dialog)

    def update_header(self):
        shown = self.view is not None
        self.update_position()
        for widget in (self.previous_button, self.position, self.next_button):
            widget.setVisible(shown)
        following = self.next_patient_name()
        self.next_patient_button.setVisible(self.patient is not None)
        self.next_patient_button.setEnabled(following is not None)
        self.next_patient_button.setToolTip(f'{following} (⇧⌘N)' if following
                                            else 'This is the last patient listed.')
        reviewing = self.reviewing_spans()
        self.good_recording.setVisible(shown)
        self.rating_lock.setVisible(shown and not reviewing)
        self.good_recording.setEnabled(reviewing or self.rating_unlocked)
        self.channel_button.setVisible(shown)
        self.update_resets()
        self.update_channel_picker()

    def update_position(self):
        rows = self.recording_items()
        row = self.recording_row()
        text = tip = ''
        if row is not None:
            text = f'{row+1} of {len(rows)}'
            if len(self.catalog.get(self.patient, [])) != len(self.patient_files(self.patient)):
                text += ' · filtered'
                tip = 'Some recordings are hidden by the filters.'
        self.position.setText(text)
        self.position.setToolTip(tip)
        self.previous_button.setEnabled(bool(row))
        self.next_button.setEnabled(row is not None and row+1 < len(rows))

    def update_channel_picker(self):
        picker = self.channel_picker
        channels = self.spike_channels() if self.view is not None else []
        keys = [c.key for c in channels]
        picker.setVisible(self.current_tab() in ('sort', 'features') and len(channels) > 1)
        if [picker.itemData(i) for i in range(picker.count())] != keys:
            picker.clear()
            for channel in channels:
                picker.addItem(channel.name, channel.key)
        picker.setCurrentIndex(keys.index(self.active_spike_channel) if self.active_spike_channel in keys else -1)

    def eventFilter(self, watched, event):
        if watched is self.trace_area.viewport():
            if event.type() == QEvent.Resize:
                self.size_trace_panels()
        elif event.type() in (QEvent.Wheel, QEvent.MouseButtonDblClick):
            plot = next((trace for trace in self.traces if watched is trace.viewport()), None)
            if plot is not None and self.use_plot_event(plot, event):
                return True
        return super().eventFilter(watched, event)

    def use_plot_event(self, plot, event):
        if event.type() == QEvent.Wheel:
            return shift_zoom_x(plot, event, self.traces)
        if event.button() != Qt.LeftButton:
            return False
        point = plot.mapToScene(event.position().toPoint())
        return plot.getViewBox().sceneBoundingRect().contains(point) and self.open_recording_from_trace(plot)

    def tab_review(self):
        tab = self.pages.get(self.current_tab())
        return tab.dialog if tab is not None else None

    def update_resets(self):
        name = self.current_tab()
        review = self.tab_review()
        self.reset_button.setVisible(self.view is not None and name in PLOT_TABS
                                     and (name == 'traces' or review is not None))
        if name == 'traces' and self.view is not None and not self.recording_windows:
            resized = any(trace.height_key in self.plot_heights for trace in self.traces)
        else:
            heights = getattr(review, 'heights', None)
            resized = heights is not None and heights.resized()
        self.reset_heights_button.setVisible(resized)

    def reset_heights(self):
        if self.current_tab() == 'traces':
            self.plot_heights.clear()
            self.size_trace_panels()
        else:
            self.tab_review().heights.reset()

    def reset_current_view(self):
        if self.current_tab() == 'traces':
            enlarged = next(iter(self.recording_windows.values()), None)
            if enlarged is not None:
                enlarged.restore_view()
            else:
                self.reset_view()
        elif hasattr(self.tab_review(), 'reset_view'):
            self.tab_review().reset_view()

    def next_revision(self, key):
        self.revisions[key] = self.revisions.get(key, 0)+1
        return self.revisions[key]

    def superseded(self, key):
        revision = self.revisions.get(key, 0)+1
        return lambda: revision != self.revisions.get(key)

    def submit(self, key, fn, callback, pool=None):
        self.callbacks[key] = callback
        task = Task(key, self.next_revision(key), fn)
        task.signals.done.connect(self.done)
        (pool or self.pool).start(task)

    def done(self, key, revision, result, error):
        if revision != self.revisions.get(key):
            return
        if error:
            self.task_failed(key, error)
        else:
            self.callbacks[key](result)

    def task_failed(self, key, error):
        if key == 'sort':
            if self.sort_dialog:
                self.sort_dialog.failed(error)
        elif key == 'sort_cardiac':
            if self.sort_dialog:
                self.sort_dialog.cardiac_status.setText(f'Could not load the cardiac reference: {error}')
        elif key == 'features':
            if self.feature_dialog:
                self.feature_dialog.failed(error)
        elif key == 'notch':
            if self.spectrum_dialog:
                self.spectrum_dialog.notch_failed(error)
        elif key in CROP_ERRORS:
            if self.crop_dialog:
                if key == 'emg_overlay':
                    self.crop_dialog.filtering = None
                self.crop_dialog.message.setText(f'{CROP_ERRORS[key]}: {error}')
        elif key == 'labels':
            self.labels_pending = False
            self.label_error = error
            self.update_channel_menu()
        elif key == 'quality':
            self.quality_pending = False
            self.channel_error = error
            self.update_channel_menu()
            self.rebuild_traces()
            self.note.setText('Channel check failed. Open Channels to retry.')
        else:
            self.error = error
            self.note.setText(error)
            self.schedule_fill()

    def clear(self):
        if not self.save_neuron_note() or not self.leave_sort():
            QTimer.singleShot(0, self.select_current_item)
            return False
        self.close_enlarged()
        self.cancel_features()
        self.cancel_spike_sorting()
        self.trace_timer.stop()
        for key in ('notch', 'trace', 'quality', 'labels'):
            self.next_revision(key)
        self.spike_results = {}
        self.spike_store_error = ''
        self.active_spike_channel = None
        self.span_editor.clear()
        self.view = None
        self.ready = False
        self.error = ''
        self.loaded_by_channel = {}
        self.auto_channels = True
        self.quality_pending = False
        self.channel_quality = {}
        self.labels_pending = False
        self.label_error = ''
        self.available_channels = []
        self.selected_channels = []
        self.channels_complete = False
        self.channel_error = ''
        self.pending_channel_selection = None
        self.channel_preferences = None
        self.channel_roles = {}
        self.channel_menu.clear()
        self.crop_span = None
        self.pages['spectra'].close_dialog()
        self.lock_rating()
        set_checked_silently(self.good_recording, False)
        self.good_saved = False
        self.clear_traces()
        if self.depth is not None:
            self.depth.clear()
            self.depth.hide()
        self.note.clear()
        self.show_note('')
        self.notes_edit.setEnabled(False)
        self.notes_status.clear()
        self.update_header()
        self.schedule_fill()
        return True

    def select_view(self, view):
        self.ensure_plots()
        if not self.clear():
            return
        name = Path(view.label).stem
        self.view = view
        self.title.setText(name if name.startswith(self.patient) else f'{self.patient} · {name}')
        self.show_hemisphere(view)
        try:
            self.channel_roles = ChannelRoleStore(self.flags).load(view)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(self, 'Cannot load channel labels', str(error))
            self.channel_roles = {}
        try:
            self.crop_span = CropStore(self.flags).effective_crop(view)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            self.crop_span = None
        self.load_neuron_note()
        self.restore_good()
        self.span_editor.bind(self.flags, view)
        self.restore_channels(view)
        self.load_labels()
        self.update_channel_menu()
        self.update_header()
        self.schedule_fill()
        if self.auto_channels:
            self.trace.setXRange(0, max(view.duration, 1e-9), padding=0)
            self.note.setText('Choosing channels…')
            self.load_available_channels()
        elif self.pending_channel_selection is not None:
            self.load_available_channels()
        else:
            self.rebuild_traces(reset=True)

    def note_edited(self):
        self.notes_save.setEnabled(self.view is not None and self.notes_edit.toPlainText() != self.saved_note)
        self.notes_status.setText('Not saved yet' if self.notes_save.isEnabled() else 'Saved')

    def show_note(self, text):
        self.notes_edit.blockSignals(True)
        self.notes_edit.setPlainText(text)
        self.notes_edit.blockSignals(False)
        self.notes_save.setEnabled(False)

    def load_neuron_note(self):
        try:
            self.saved_note = NeuronNotes(self.flags).load(self.view)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.saved_note = ''
            self.notes_status.setText(f'Could not load note: {error}')
            self.notes_edit.setEnabled(False)
            self.notes_save.setEnabled(False)
            return
        self.show_note(self.saved_note)
        self.notes_edit.setEnabled(True)
        self.notes_status.setText('Saved' if self.saved_note else '')

    def save_neuron_note(self):
        if self.view is None or not self.notes_save.isEnabled():
            return True
        value = self.notes_edit.toPlainText()
        try:
            NeuronNotes(self.flags).save(self.view, value)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(self, 'Cannot save neuron note', f'Could not save this note to {self.flags.path}:\n{error}')
            self.notes_status.setText('Not saved')
            return False
        self.saved_note = value
        self.notes_save.setEnabled(False)
        self.notes_status.setText('Saved')
        return True

    def restore_good(self):
        self.lock_rating()
        try:
            self.good_saved = self.flags.is_good(self.view)
        except (OSError, sqlite3.Error, ValueError) as error:
            messages.warn(self, 'Cannot load recording flag', f'Could not read {self.flags.path}:\n{error}')
            return
        set_checked_silently(self.good_recording, self.good_saved)
        self.sync_crop_good_recording()

    def lock_rating(self):
        self.rating_unlocked = False
        self.good_recording.setEnabled(self.reviewing_spans())
        self.rating_lock.setText('Unlock')

    def toggle_rating_lock(self):
        if self.view is None:
            return
        if self.rating_unlocked:
            self.lock_rating()
        else:
            self.rating_unlocked = True
            self.good_recording.setEnabled(True)
            self.rating_lock.setText('Lock')

    def mark_good(self, good):
        if self.view is None:
            return
        if self.reviewing_spans():
            self.crop_dialog.mark_good_recording(good)
            return
        if not self.rating_unlocked:
            set_checked_silently(self.good_recording, self.good_saved)
            return
        try:
            self.flags.set_good(self.view, self.patient, good)
        except (OSError, sqlite3.Error, ValueError) as error:
            set_checked_silently(self.good_recording, self.good_saved)
            self.lock_rating()
            messages.warn(self, 'Recording flag not saved', f'Could not save to {self.flags.path}:\n{error}')
            return
        self.good_saved = good
        self.lock_rating()
        self.sync_crop_good_recording()
        self.refresh_filtered_list()

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, 'Choose recordings folder', str(self.root))
        if path:
            self.root = library_paths.open_root(path)
            self.scan()

    def save_image(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Save image', 'recording.png', 'PNG (*.png)')
        if path:
            self.centralWidget().grab().save(path)

    def details(self):
        files = '\n'.join(str(s.path) for s in self.view.sources) if self.view else ''
        units = '\n'.join(f'{c.name}: {voltage_calibration(c).detail}' for c in self.selected_channels)
        messages.ask(self, 'Recording details',
                      'Calibrated axes are in µV. Gaps between files are removed; gaps within a file are kept. '
                      'Depth is the signed value in the file name, in mm.',
                      details=files+'\n\n'+units+'\n\n'+'\n'.join(self.issues))

    def closeEvent(self, event):
        if messages.busy(self) or not self.save_neuron_note() or not self.leave_sort():
            event.ignore()
            return
        if not self.closing and self.flags and not save_work(self):
            if messages.ask(self, 'Your work is not in the saved file yet',
                             'It is safe on this Mac, and Viz will save it the next time you quit.',
                             ('Keep Viz open', 'Quit anyway')) == 0:
                event.ignore()
                return
        self.closing = True
        for tab in self.pages.values():
            if tab.dialog is not None and tab.dialog is not self.sort_dialog:
                tab.close_dialog()
        self.close_enlarged()
        self.cancel_features()
        self.cancel_spike_sorting()
        self.trace_timer.stop()
        self.next_revision('trace')
        self.next_revision('quality')
        self.pool.clear()
        self.pool.waitForDone()
        if self.flags:
            self.flags.close()
        super().closeEvent(event)


def default_root():
    if os.environ.get('VIZ_DELIVERY'):
        return Path(os.environ['VIZ_DELIVERY'])
    if getattr(sys, 'frozen', False):
        parent = Path(sys.executable).resolve().parents[3]
        try:
            return Path((parent/'data-root.txt').read_text().strip())
        except OSError:
            return parent
    return Path(__file__).resolve().parents[3]


def choose_root():
    support = os.environ.get('VIZ_SUPPORT')
    if not support:
        return default_root()
    root = find_library(default_root(), Path(support))
    while root is None:
        chosen = QFileDialog.getExistingDirectory(None, 'Choose your raw_UCSF recordings folder', str(Path.home()))
        if not chosen:
            return None
        if valid_library(chosen):
            root = save_library(Path(support), chosen)
        else:
            QMessageBox.warning(None, 'Choose recordings folder',
                                'Choose the raw_UCSF folder containing patient folders.')
    os.environ['VIZ_RECORDINGS'] = str(root)
    library_paths.RECORDINGS = Path(root)
    return root


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    install_gui_garbage_collection()
    theme.apply(app)
    root = args.root or choose_root()
    if root is None:
        return
    window = Viewer(library_paths.open_root(root))
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
