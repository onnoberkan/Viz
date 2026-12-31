from collections import Counter
from html import escape
import json
from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from functions.recordings import channel_quality, hemispheres, library_paths, patient_targets, reader
from functions.saving.ratings import RecordingFlags
from functions.saving.work import save_work
from functions.spikes.review import UnitAcceptanceStore
from functions.spikes.sorting import SpikeSortStore
from functions.window import messages
from functions.window.parts import page, set_checked_silently


def load():
    try:
        data = json.loads(library_paths.CLINICAL.read_text(encoding='utf-8'))
        return data['patients'] if data.get('version') == 1 else {}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def years(value):
    return None if value is None else f'{value} years'


def summary(record):
    scores = record['updrs3_off']
    rows = [('Diagnosis', record['diagnosis']), ('Target', record['target']),
            ('Sex', {'M': 'Male', 'F': 'Female'}.get(record['sex'], record['sex'])),
            ('Age at surgery', years(record['age_at_surgery'])),
            ('Disease duration', years(record['disease_duration'])),
            (f'{record["scale"] or "UPDRS"}-III OFF total', scores['total'])]
    if scores['total'] is not None:
        rows += [(name.capitalize(), scores[name]) for name in ('tremor', 'rigidity', 'bradykinesia', 'axial')]
        if record['exam']:
            rows.append(('Exam', record['exam']))
    if record['notes']:
        rows.append(('Notes', record['notes']))
    return [(label, 'Not recorded' if value is None else str(value)) for label, value in rows]


class ClinicalDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setMinimumWidth(380)
        self.text.setTextFormat(Qt.RichText)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text.setAlignment(Qt.AlignTop)
        layout.addWidget(self.text)

    def show_patient(self, name):
        self.setWindowTitle(f'Clinical data · {name}')
        record = load().get(name)
        if record is None:
            self.text.setText(f'<h3>{escape(name)}</h3>No clinical data')
        else:
            rows = ''.join(
                f'<tr><td style="color:#636363;padding:3px 18px 3px 0;white-space:nowrap">{escape(label)}</td>'
                f'<td style="padding:3px 0">{escape(value)}</td></tr>' for label, value in summary(record))
            other = '' if record['database_id'] == name else f'<p>Spreadsheet ID: {escape(record["database_id"])}</p>'
            self.text.setText(f'<h3>{escape(name)}</h3>{other}<table>{rows}</table>')
        if self.isWindow():
            self.adjustSize()

    def set_embedded(self, embedded):
        margin = 0 if embedded else 11
        self.layout().setContentsMargins(margin, margin, margin, margin)
        if not embedded:
            self.adjustSize()


SORT_TOTAL_HELP = ('Totals follow the filters, not the search. '
                   'Each sorted channel in a recording counts as one neuron.')


def plural(word, count):
    return word if count == 1 else word+'s'


class PatientList:
    def build_sidebar(self):
        left, layout = page()
        left.setMinimumWidth(230)
        self.search = QLineEdit(placeholderText='Search patients…', clearButtonEnabled=True)
        self.search.textChanged.connect(self.filter)
        layout.addWidget(self.search)
        layout.addLayout(self.build_recording_filter())
        layout.addLayout(self.build_type_boxes())
        self.filters_applied = self.filters()
        self.tree = QTreeWidget(headerHidden=True, indentation=12)
        self.tree.currentItemChanged.connect(self.choose)
        self.tree.itemExpanded.connect(self.expanded)
        layout.addWidget(self.tree, 1)
        self.sort_total = QLabel('0 patients · 0 sorted neurons')
        self.sort_total.setObjectName('muted')
        self.sort_total.setWordWrap(False)
        self.sort_total.setToolTip(SORT_TOTAL_HELP)
        layout.addWidget(self.sort_total)
        self.save_button = QPushButton('Save')
        self.save_button.setToolTip('Update the saved file with all markings, spike sorts and notes (⌘S).')
        self.save_button.clicked.connect(lambda: save_work(self))
        layout.addWidget(self.save_button)
        return left

    def build_recording_filter(self):
        row = QHBoxLayout()
        row.setSpacing(1)
        self.show_all = QPushButton('All')
        self.only_good = QPushButton('Good')
        self.only_bad = QPushButton('Bad')
        self.show_movement = QPushButton('Movement')
        self.filter_buttons = (self.only_good, self.only_bad, self.show_movement)
        self.show_all.setToolTip('Every recording.')
        self.only_good.setToolTip('Recordings marked good.')
        self.only_bad.setToolTip('Recordings not marked good, including rejected units.')
        self.show_movement.setToolTip('Recordings with movement marked on EMG, good or not.')
        for place, button in zip(('first', 'middle', 'middle', 'last'), (self.show_all, *self.filter_buttons)):
            button.setObjectName('segment')
            button.setProperty('place', place)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.NoFocus)
            row.addWidget(button, 1)
        self.show_all.setChecked(True)
        self.show_all.clicked.connect(self.clear_recording_filter)
        for button in self.filter_buttons:
            button.toggled.connect(lambda checked, source=button: self.recording_filter_changed(source, checked))
        return row

    def build_type_boxes(self):
        row = QHBoxLayout()
        row.setSpacing(12)
        self.type_boxes = {}
        for suffix, label, tip in (
                ('.map', 'MAP', 'Alpha Omega .map, 12 or 24 kHz.'),
                ('.mpx', 'MPX', 'Alpha Omega .mpx, 44 kHz.'),
                ('.plx', 'PLX', 'Plexon-format copies (UCSF_141 onward), '
                                'converted from APM (20 kHz) or Alpha Omega (24 kHz).')):
            box = QCheckBox(label)
            box.setChecked(True)
            box.setToolTip(tip)
            box.toggled.connect(self.format_changed)
            row.addWidget(box)
            self.type_boxes[suffix] = box
        row.addStretch(1)
        return row

    def scan(self):
        if not self.save_neuron_note() or not self.leave_sort():
            return
        self.pages['spans'].close_dialog()
        self.catalog_loaded = False
        self.sort_progress = {}
        self.sort_total.setText('Finding patients…')
        if not self.clear():
            return
        self.catalog = {}
        self.patient = None
        self.tree.clear()
        if self.flags:
            self.flags.close()
        self.flags = RecordingFlags(self.root)
        self.trace_cache.clear()
        self.open_caches()

        def find():
            if library_paths.is_library(self.root):
                groups = {p.name: reader.raw_files(p) for p in self.root.iterdir() if library_paths.is_patient(p)}
            else:
                groups = {self.root.name: reader.raw_files(self.root)}
            return {name: files for name, files in groups.items() if files}

        def found(catalog):
            self.targets = patient_targets.build(self.root, catalog)
            self.set_hemispheres(hemispheres.build(self.root, catalog))
            self.list_patients(catalog)

        self.submit('library', find, found)

    def open_caches(self):
        self.source_cache = None
        self.wave_cache = None
        self.quality_store = None
        try:
            if not library_paths.is_library(self.root):
                return
            folder = library_paths.cache_dir(self.root)
            source_cache = reader.SourceCache(folder/'reader-cache.sqlite3', lazy=True)
            wave_cache = reader.WaveformCache(folder/'waveforms')
            quality_store = channel_quality.Store(folder/'channel-quality.sqlite3', self.root)
        except (OSError, sqlite3.Error):
            return
        self.source_cache = source_cache
        self.wave_cache = wave_cache
        self.quality_store = quality_store

    def set_hemispheres(self, patients):
        self.hemispheres = patients
        self.hemisphere_files = {path: entry for patient in patients.values()
                                 for path, entry in patient['files'].items()}

    def list_patients(self, catalog, refresh_progress=True):
        if not self.save_neuron_note():
            return
        if catalog is not self.catalog or not self.catalog_sources:
            self.index_catalog_sources(catalog)
        self.load_recording_filter(catalog)
        self.next_revision('library')
        if not self.clear():
            return
        self.pages['clinical'].close_dialog()
        self.patient = None
        self.views = []
        self.issues = []
        self.title.setText('Choose a patient')
        self.subtitle.clear()
        self.subtitle.setToolTip('')
        self.catalog = catalog
        if refresh_progress:
            self.load_sort_progress()
        else:
            self.update_sort_total()
        self.tree.blockSignals(True)
        self.tree.clear()
        for name in sorted(catalog, key=reader.natural):
            if not self.patient_files(name):
                continue
            item = QTreeWidgetItem(self.tree)
            item.setData(0, Qt.UserRole, ('patient', name))
            self.label_patient(item, name)
            QTreeWidgetItem(item, [''])
        self.tree.blockSignals(False)
        self.filter()
        if not self.tree.topLevelItemCount():
            kind = 'movement' if self.show_movement.isChecked() else 'good' if self.only_good.isChecked() else 'bad'
            self.note.setText(f'No {kind} recordings match these filters.' if self.recording_filter_active()
                              else 'No recordings match the ticked file types.')
        self.catalog_loaded = True
        self.update_header()
        self.schedule_fill()

    def expanded(self, item):
        data = item.data(0, Qt.UserRole)
        if data and data[0] == 'patient' and data[1] != self.patient:
            self.open_patient(data[1])

    def choose(self, item, previous=None):
        if item is None:
            return
        data = item.data(0, Qt.UserRole)
        if not data:
            return
        if data[0] == 'patient' and data[1] != self.patient:
            self.open_patient(data[1])
        elif data[0] == 'view':
            self.select_view(self.views[data[1]])

    def open_patient(self, name):
        if not self.clear():
            return
        if self.crop_dialog and self.crop_dialog.patient != name:
            self.pages['spans'].close_dialog()
        self.patient = name
        self.title.setText(self.patient_label(name))
        self.subtitle.setText('Loading original recordings…')
        self.subtitle.setToolTip('')
        self.views = []
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            matches = item.data(0, Qt.UserRole) == ('patient', name)
            item.takeChildren()
            QTreeWidgetItem(item, ['Loading…' if matches else ''])
            item.setExpanded(matches)
        self.tree.blockSignals(False)
        files = self.patient_files(name)
        cache = self.source_cache
        self.submit('library', lambda: reader.recordings(files, cache), self.list_views)

    def list_views(self, result):
        self.views, self.issues = result
        if self.recording_filter_active():
            self.views = [view for view in self.views if self.flags.identity(view)[0] in self.filtered_records]
        self.load_sort_progress()
        parent = self.patient_item()
        if parent is None:
            return
        self.tree.blockSignals(True)
        parent.takeChildren()
        rows = []
        for i, view in enumerate(self.views):
            item = QTreeWidgetItem(parent)
            item.setData(0, Qt.UserRole, ('view', i))
            self.label_recording(item, view)
            rows.append(item)
        self.label_patient(parent, self.patient)
        self.tree.blockSignals(False)
        self.filter()
        resume, self.resume_at = self.resume_at, None
        if not rows:
            self.subtitle.setText('No recordings found.')
            self.update_header()
            self.schedule_fill()
            return
        first = rows[0]
        if resume:
            identity, row = resume
            first = next((item for item, view in zip(rows, self.views) if self.flags.identity(view)[0] == identity),
                         rows[min(row or 0, len(rows)-1)])
        self.tree.setCurrentItem(first)

    def filter(self):
        query = self.search.text().casefold()

        def visit(item, ancestor=''):
            text = ancestor+' '+item.text(0).casefold()+' '+(item.data(0, Qt.UserRole+1) or '').casefold()
            children = [visit(item.child(i), text) for i in range(item.childCount())]
            show = query in text or any(children)
            item.setHidden(not show)
            return show

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))
        self.update_header()

    def patient_item(self, name=None):
        wanted = ('patient', name or self.patient)
        return next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())
                     if self.tree.topLevelItem(i).data(0, Qt.UserRole) == wanted), None)

    def recording_items(self):
        parent = self.patient_item() if self.patient else None
        items = [parent.child(i) for i in range(parent.childCount())] if parent is not None else []
        return [item for item in items if (item.data(0, Qt.UserRole) or ('',))[0] == 'view' and not item.isHidden()]

    def recording_row(self):
        if self.view is None:
            return None
        active = self.flags.identity(self.view)[0]
        return next((i for i, item in enumerate(self.recording_items())
                     if self.flags.identity(self.views[item.data(0, Qt.UserRole)[1]])[0] == active), None)

    def step_recording(self, step):
        rows = self.recording_items()
        row = self.recording_row()
        if row is not None and 0 <= row+step < len(rows):
            self.tree.setCurrentItem(rows[row+step])

    def select_current_item(self):
        row = self.recording_row()
        item = self.recording_items()[row] if row is not None else self.patient_item() if self.patient else None
        self.tree.blockSignals(True)
        self.tree.setCurrentItem(item)
        self.tree.blockSignals(False)

    def next_patient_name(self):
        patients = []
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            data = item.data(0, Qt.UserRole)
            if not item.isHidden() and data and data[0] == 'patient':
                patients.append(data[1])
        if self.patient not in patients:
            return None
        index = patients.index(self.patient)+1
        return patients[index] if index < len(patients) else None

    def next_patient(self):
        name = self.next_patient_name()
        if name is not None:
            self.open_patient(name)

    def recording_hemisphere(self, view):
        return hemispheres.record(self.hemispheres, self.patient, self.root, view.sources[0].path)

    def short_label(self, view):
        name = view.label
        prefix = f'{self.patient}_'
        return name[len(prefix):] if self.patient and name.startswith(prefix) else name

    def with_hemisphere(self, view, text):
        mark = hemispheres.mark(self.recording_hemisphere(view))
        return f'{mark} · {text}' if mark else text

    def recording_text(self, view):
        return self.with_hemisphere(view, view.label)

    def show_hemisphere(self, view):
        entry = self.recording_hemisphere(view)
        about = [self.targets.get(self.patient, {}).get('label', 'Unknown'), hemispheres.text(entry) if entry else '',
                 '/'.join(sorted({s.path.suffix[1:].upper() for s in view.sources})), f'{view.duration:.1f} s']
        saved = self.spike_results.get(self.active_spike_channel)
        if saved is not None:
            channel = next(c for c in self.selected_channels if c.key == self.active_spike_channel)
            try:
                review = UnitAcceptanceStore(self.flags).load(view, channel)
            except (OSError, sqlite3.Error, ValueError, TypeError):
                review = None
            decision = review.decision.replace('_', ' ') if review else 'needs review'
            about.append(f'{channel.name}: {len(saved.spike_times):,} spikes, {decision}')
        self.subtitle.setText(' · '.join(text for text in about if text))
        self.subtitle.setToolTip(hemispheres.tooltip(entry) if entry else '')

    def patient_label(self, name):
        kinds = '/'.join(s[1:].upper() for s in sorted({p.suffix.lower() for p in self.catalog.get(name, [])}))
        target = self.targets.get(name, {}).get('label', 'Unknown')
        return f'{name} ({target})'+(f' · {kinds}' if kinds else '')

    def label_patient(self, item, name):
        available = self.available_sources(name)
        count = sum(bool(entry['sources']) and entry['sources'] <= available for entry in self.sort_progress.values())
        item.setText(0, self.patient_label(name)+(f' · {count} sorted' if count else ''))
        tooltip = patient_targets.tooltip(self.targets.get(name, {}))
        files = self.hemispheres.get(name, {}).get('files', {})
        sides = Counter(entry.get('side') or 'unknown' for entry in files.values())
        if sides:
            counts = ', '.join(f'{sides[s]} {s.lower()}' for s in ('Left', 'Right', 'unknown') if sides[s])
            tooltip += f'\n\nRecorded hemisphere: {counts} recordings.'
        if count:
            tooltip += f'\n\n{count} spike-sorted {plural("recording", count)} in the current filters.'
        item.setToolTip(0, tooltip)
        self.color_sorted_item(item, count > 0)

    def color_sorted_item(self, item, is_sorted):
        item.setIcon(0, self.sorted_icon if is_sorted else QIcon())

    def label_recording(self, item, view):
        entry = self.sort_progress.get(self.flags.identity(view)[0])
        count = len(entry['channels']) if entry else 0
        side = self.recording_hemisphere(view)
        item.setData(0, Qt.UserRole+1, self.recording_text(view))
        item.setText(0, self.with_hemisphere(view, self.short_label(view)))
        self.color_sorted_item(item, count > 0)
        tooltip = '\n'.join(str(s.path) for s in view.sources)
        if side:
            tooltip += '\n\n'+hemispheres.tooltip(side)
        if count:
            tooltip += f'\n\nSpike sorted · {count} {plural("channel", count)} saved'
        item.setToolTip(0, tooltip)

    def load_sort_progress(self):
        try:
            self.sort_progress = SpikeSortStore(self.flags).progress(self.views)
            self.progress_revision = self.database_revision()
            self.update_sort_total()
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.sort_total.setText(f'{len(self.listed_patients()):,} patients · neuron total unavailable')
            self.sort_progress = {}
            self.note.setText(f'Could not read spike-sorting progress: {error}')

    def refresh_sort_progress(self):
        if not self.flags:
            return
        self.load_sort_progress()
        for i in range(self.tree.topLevelItemCount()):
            parent = self.tree.topLevelItem(i)
            data = parent.data(0, Qt.UserRole)
            if not data or data[0] != 'patient':
                continue
            self.label_patient(parent, data[1])
            if data[1] != self.patient:
                continue
            for j in range(parent.childCount()):
                item = parent.child(j)
                child = item.data(0, Qt.UserRole)
                if child and child[0] == 'view' and child[1] < len(self.views):
                    self.label_recording(item, self.views[child[1]])

    def update_sort_total(self):
        listed = self.listed_patients()
        available = set().union(*map(self.available_sources, listed))
        entries = [entry for entry in self.sort_progress.values() if entry['sources'] and entry['sources'] <= available]
        patients = len(listed)
        neurons = sum(len(entry['channels']) for entry in entries)
        self.sort_total.setText(f'{patients:,} {plural("patient", patients)} · '
                                f'{neurons:,} sorted {plural("neuron", neurons)}')
        sides = Counter()
        for entry in entries:
            found = {(self.hemisphere_files.get(source) or {}).get('side') for source in entry['sources']}
            sides[found.pop() if len(found) == 1 and None not in found else 'Unknown'] += len(entry['channels'])
        by_side = (f'\n\nSorted neurons by hemisphere: {sides["Left"]:,} left, {sides["Right"]:,} right, '
                   f'{sides["Unknown"]:,} unknown.')
        self.sort_total.setToolTip(SORT_TOTAL_HELP+(by_side if neurons else ''))

    def listed_patients(self):
        return [name for name in self.catalog if self.patient_files(name)]

    def filters(self):
        return [button.isChecked() for button in (*self.filter_buttons, *self.type_boxes.values())]

    def recording_filter_active(self):
        return any(button.isChecked() for button in self.filter_buttons)

    def recording_filter_changed(self, source, checked):
        if checked:
            for other in self.filter_buttons:
                if other is not source:
                    set_checked_silently(other, False)
        self.show_all.setChecked(not self.recording_filter_active())
        self.format_changed()

    def clear_recording_filter(self):
        self.show_all.setChecked(True)
        active = next((button for button in self.filter_buttons if button.isChecked()), None)
        if active is not None:
            active.setChecked(False)

    def format_changed(self, *_):
        if self.catalog and (not self.save_neuron_note() or not self.leave_sort()):
            for button, checked in zip((*self.filter_buttons, *self.type_boxes.values()), self.filters_applied):
                set_checked_silently(button, checked)
            self.show_all.setChecked(not self.recording_filter_active())
            return
        self.filters_applied = self.filters()
        if self.catalog:
            self.list_patients(self.catalog, refresh_progress=self.database_revision() != self.progress_revision)

    def refresh_filtered_list(self):
        if not self.catalog or not self.recording_filter_active() or self.flags is None:
            return
        if self.sort_dialog is not None and self.sort_dialog.has_unsaved():
            return
        shown = set(self.filtered_records)
        self.load_recording_filter(self.catalog)
        if set(self.filtered_records) == shown:
            return
        patient = self.patient
        resume = (self.flags.identity(self.view)[0], self.recording_row()) if self.view is not None else None
        self.list_patients(self.catalog)
        if patient and self.patient_files(patient):
            self.resume_at = resume
            self.open_patient(patient)

    def load_recording_filter(self, catalog):
        self.filtered_records = {}
        self.filtered_files = {}
        if not self.recording_filter_active():
            return
        try:
            self.filtered_records = self.matching_records(catalog)
            for name in catalog:
                available = {relative: path for relative, path in self.catalog_sources[name].items()
                             if self.type_shown(path)}
                wanted = set()
                for sources in self.filtered_records.values():
                    if sources and sources <= available.keys():
                        wanted.update(sources)
                if wanted:
                    self.filtered_files[name] = [path for relative, path in available.items() if relative in wanted]
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            for button in self.filter_buttons:
                set_checked_silently(button, False)
            self.show_all.setChecked(True)
            self.filters_applied = self.filters()
            messages.warn(self, 'Cannot filter recordings', f'Could not read {self.flags.path}:\n{error}')

    def matching_records(self, catalog):
        if self.show_movement.isChecked():
            return self.flags.movement_recordings()
        good = self.flags.good_recordings()
        if not self.only_bad.isChecked():
            return good
        bad = {}
        for paths in catalog.values():
            for path in paths:
                key, sources = self.flags.paths_identity([path])
                if key not in good:
                    bad[key] = frozenset(json.loads(sources))
        return bad

    def type_shown(self, path):
        box = self.type_boxes.get(Path(path).suffix.lower())
        return box is None or box.isChecked()

    def patient_files(self, name):
        if self.recording_filter_active():
            return self.filtered_files.get(name, [])
        return [p for p in self.catalog[name] if self.type_shown(p)]

    def index_catalog_sources(self, catalog):
        self.catalog_sources = {}
        prefix = str(self.flags.root).rstrip('/')+'/'
        for name, paths in catalog.items():
            available = {}
            for path in paths:
                text = str(path)
                if text.startswith(prefix):
                    relative = text[len(prefix):]
                else:
                    relative = str(path.resolve().relative_to(self.flags.root))
                available[relative] = path
            self.catalog_sources[name] = available

    def available_sources(self, name):
        sources = self.catalog_sources.get(name, {})
        if self.recording_filter_active():
            wanted = set(self.filtered_files.get(name, []))
            return {relative for relative, path in sources.items() if path in wanted}
        return {relative for relative, path in sources.items() if self.type_shown(path)}

    def database_revision(self):
        connection = self.flags.connection if self.flags else None
        if connection is None:
            return None
        return connection.total_changes, connection.execute('PRAGMA data_version').fetchone()[0]
