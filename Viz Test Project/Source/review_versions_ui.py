"""Browse saved good_channels exports and review annotation changes side by side."""

from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFontDatabase, QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTextEdit, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

import library_paths
from review_versions import add_version, compare_versions, list_versions, read_snapshot
from review_preview import VIEWS


def settings():
    return QSettings(str(library_paths.TEST_SUPPORT / 'good-channels-history.ini'), QSettings.IniFormat)


def versions_folder():
    default = str(library_paths.TEST_SUPPORT / 'Good Channels Versions')
    return Path(settings().value('folder', default, type=str)).expanduser()


def author_name(parent, *, edit=False):
    preferences = settings()
    name = preferences.value('author', '', type=str)
    if name and not edit:
        return name
    while True:
        text, ok = QInputDialog.getText(parent, 'Version author', 'Name to show on your saved versions',
                                        text=name)
        if not ok:
            return None
        if text.strip():
            name = text.strip()
            preferences.setValue('author', name)
            return name


def workspace_key(database, root):
    return 'heads/' + hashlib.sha256(f'{Path(database).resolve()}\n{Path(root).resolve()}'.encode()).hexdigest()


def workspace_parent(database, root):
    parent_id = settings().value(workspace_key(database, root), '', type=str)
    if parent_id:
        return parent_id
    report = Path(database).parent.parent / 'import-report.json'
    try:
        origin = json.loads(report.read_text())
        return origin.get('version_id') or origin.get('original_checksums', {}).get('manifest')
    except (OSError, ValueError):
        return None


def remember_version(database, root, version_id):
    settings().setValue(workspace_key(database, root), version_id)


def compare_paths(before, after, *, progress, cancelled):
    progress('Reading the earlier version…')
    left = read_snapshot(before, cancelled, index_previews=True)
    progress('Reading the later version…')
    right = read_snapshot(after, cancelled, index_previews=True)
    progress('Comparing saved annotations…')
    return left, right, compare_versions(left, right)


def lines(marking):
    if marking is None:
        return []
    if isinstance(marking.value, str):
        return marking.value.split('\n')
    if isinstance(marking.value, list) and all(isinstance(value, str) for value in marking.value):
        return marking.value or ['(none)']
    return json.dumps(marking.value, ensure_ascii=False, indent=2, sort_keys=True).splitlines()


def changed_events(change):
    left_events = change.before.events if change.before else None
    right_events = change.after.events if change.after else None
    if not (left_events or right_events):
        return [], []
    if left_events and right_events and left_events.unit != right_events.unit:
        notice = 'The older sort uses timestamps. The other sort uses native sample positions.'
        return ['', notice], ['', notice]

    unit = (left_events or right_events).unit
    left = left_events.assignments() if left_events else {}
    right = right_events.assignments() if right_events else {}
    changed = sorted(key for key in left.keys() | right.keys() if left.get(key) != right.get(key))
    if not changed:
        return [], []
    count = f'Changed spike assignments ({len(changed):,})'

    def describe(assignments):
        output = ['', count]
        for run, point in changed[:150]:
            label = assignments.get((run, point))
            value = f'cluster {label + 1}' if label is not None else '–'
            position = f'run {run + 1}, sample {point}' if unit == 'sample' else f'{point:.12g} s'
            output.append(f'{position}   {value}')
        if len(changed) > 150:
            output.append(f'First 150 of {len(changed):,} shown')
        return output

    return describe(left), describe(right)


class HistoryDialog(QDialog):
    def __init__(self, parent, *, selected=None):
        super().__init__(parent)
        self.setWindowTitle('Good Channels History')
        self.resize(1200, 760)
        self.versions = {}
        self.changes = []
        self.compared = None
        self.previews = ()
        self.viewer = getattr(parent, 'viewer', parent)
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.folder_label = QLabel()
        self.folder_label.setTextFormat(Qt.PlainText)
        self.folder_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        actions.addWidget(self.folder_label, 1)
        for label, action in (
            ('Choose folder…', self.choose_folder), ('Open folder', self.reveal_folder),
            ('Add version…', self.add_file), ('Set author…', lambda: author_name(self, edit=True)),
            ('Refresh', self.refresh),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            actions.addWidget(button)
        layout.addLayout(actions)

        selectors = QHBoxLayout()
        self.before, self.after = QComboBox(), QComboBox()
        selectors.addWidget(QLabel('Before'))
        selectors.addWidget(self.before, 1)
        selectors.addWidget(QLabel('After'))
        selectors.addWidget(self.after, 1)
        self.compare_button = QPushButton('Compare')
        self.compare_button.clicked.connect(self.compare)
        selectors.addWidget(self.compare_button)
        layout.addLayout(selectors)
        self.after.currentIndexChanged.connect(self.pick_predecessor)
        self.before.currentIndexChanged.connect(self.selection_changed)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        main = QSplitter(Qt.Horizontal)
        sidebar = QWidget()
        left_layout = QVBoxLayout(sidebar)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Filter by recording, change, or channel')
        self.search.textChanged.connect(self.show_tree)
        left_layout.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(self.show_change)
        self.tree.itemActivated.connect(self.open_selected_preview)
        left_layout.addWidget(self.tree)
        self.preview_button = QPushButton('Open comparison…')
        self.preview_button.setEnabled(False)
        self.preview_button.setAutoDefault(False)
        self.preview_button.clicked.connect(self.open_selected_preview)
        left_layout.addWidget(self.preview_button)
        main.addWidget(sidebar)
        panels = QSplitter(Qt.Horizontal)
        self.panes = []
        self.headers = []
        for title in ('Before', 'After'):
            widget = QWidget()
            column = QVBoxLayout(widget)
            header = QLabel(title)
            header.setTextFormat(Qt.PlainText)
            header.setWordWrap(True)
            column.addWidget(header)
            body = QPlainTextEdit()
            body.setReadOnly(True)
            body.setLineWrapMode(QPlainTextEdit.NoWrap)
            body.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
            column.addWidget(body)
            panels.addWidget(widget)
            self.headers.append(header)
            self.panes.append(body)
        for source, target in (self.panes, self.panes[::-1]):
            source.verticalScrollBar().valueChanged.connect(target.verticalScrollBar().setValue)
        main.addWidget(panels)
        main.setSizes([300, 900])
        panels.setSizes([450, 450])
        layout.addWidget(main, 1)
        self.refresh(selected=selected)

    def refresh(self, *, selected=None):
        folder = versions_folder()
        self.folder_label.setText(str(folder))
        try:
            ordered = list_versions(folder)
        except OSError as error:
            QMessageBox.warning(self, 'Could not read versions', str(error))
            return
        self.versions = {version.id: version for version in ordered}
        previous_before, previous_after = self.before.currentData(), self.after.currentData()
        for combo in (self.before, self.after):
            combo.blockSignals(True)
            combo.clear()
            for version in ordered:
                combo.addItem(version.label, version.id)
            combo.blockSignals(False)
        keep = previous_after if selected is None else next(
            (version.id for version in ordered if version.path == selected), None)
        index = self.after.findData(keep)
        if index >= 0:
            self.after.setCurrentIndex(index)
        self.pick_predecessor()
        if selected is None and previous_before in self.versions:
            self.before.setCurrentIndex(self.before.findData(previous_before))
        self.compared = None
        self.selection_changed()

    def pick_predecessor(self, *_):
        version = self.versions.get(self.after.currentData())
        parent_index = self.before.findData(version.parent_id) if version and version.parent_id else -1
        if parent_index < 0 and self.before.count() > 1:
            index = self.after.currentIndex()
            parent_index = index + 1 if index + 1 < self.before.count() else index - 1
        self.before.setCurrentIndex(parent_index if parent_index >= 0 else 0)
        self.selection_changed()

    def selection_changed(self, *_):
        pair = (self.before.currentData(), self.after.currentData())
        good_pair = None not in pair and pair[0] != pair[1]
        self.compare_button.setEnabled(good_pair)
        if self.compared == pair:
            return
        self.changes = []
        self.previews = ()
        self.show_tree()
        self.show_change(None)
        for header, title in zip(self.headers, ('Before', 'After')):
            header.setText(title)
        if self.after.count() < 2:
            text = 'Save or add at least two versions to compare.'
        else:
            text = 'Choose two versions and click Compare.'
            after = self.versions[pair[1]]
            if after.parent_id and after.parent_id not in self.versions:
                text += ' The version this snapshot was based on is absent from this folder.'
        self.status.setText(text)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, 'Choose the Good Channels versions folder',
                                               str(versions_folder()))
        if path:
            settings().setValue('folder', path)
            self.refresh()

    def reveal_folder(self):
        folder = versions_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                raise OSError('The folder could not be opened.')
        except OSError as error:
            QMessageBox.warning(self, 'Could not open versions folder', str(error))

    def add_file(self):
        from sharing_ui import SharingProgress

        path, _ = QFileDialog.getOpenFileName(self, 'Add a Good Channels version',
                                             str(versions_folder()), 'JSON (*.json)')
        if path:
            folder = versions_folder()
            copied = SharingProgress(self, 'Adding version',
                                     lambda **callbacks: add_version(path, folder, **callbacks)).run()
            if copied:
                self.refresh(selected=copied)

    def compare(self):
        from sharing_ui import SharingProgress

        pair = (self.before.currentData(), self.after.currentData())
        if None in pair or pair[0] == pair[1]:
            return
        left, right = (self.versions[key].path for key in pair)
        result = SharingProgress(self, 'Comparing versions',
                                 lambda **callbacks: compare_paths(left, right, **callbacks)).run()
        if result is None:
            return
        left_snapshot, right_snapshot, self.changes = result
        earlier, later = left_snapshot.version, right_snapshot.version
        self.previews = left_snapshot.preview, right_snapshot.preview
        self.compared = pair
        for header, version in zip(self.headers, (earlier, later)):
            header.setText(version.label)
        self.show_tree()
        subject_count = len({change.subject for change in self.changes})
        relation = 'Saved predecessor' if later.parent_id == earlier.id else 'Selected versions'
        self.status.setText(f'{relation} · {len(self.changes):,} changes across {subject_count:,} recordings or patients.'
                            if self.changes else f'{relation} · No saved annotation changes.')

    def show_tree(self, *_):
        query = self.search.text().strip().casefold()
        self.tree.clear()
        groups = {}
        first = None
        for index, change in enumerate(self.changes):
            label = f'{change.status} · {change.category}'
            if change.channel:
                label += f' · {change.channel}'
            if query not in f'{change.subject} {label}'.casefold():
                continue
            if change.subject not in groups:
                groups[change.subject] = QTreeWidgetItem(self.tree, [change.subject])
                groups[change.subject].setExpanded(True)
                groups[change.subject].setToolTip(0, change.subject)
            child = QTreeWidgetItem(groups[change.subject], [label])
            child.setData(0, Qt.UserRole, index)
            child.setToolTip(0, label)
            if first is None:
                first = child
        if first is not None:
            self.tree.setCurrentItem(first)

    def show_change(self, item, *_):
        index = item.data(0, Qt.UserRole) if item else None
        change = self.changes[index] if index is not None else None
        view = VIEWS.get(change.category) if change else None
        self.preview_button.setText(f'Open {view} comparison…' if view else 'Open comparison…')
        self.preview_button.setEnabled(bool(view and self.previews and getattr(self.viewer, 'root', None)))
        if change is None:
            for pane in self.panes:
                pane.clear()
            return
        left, right = lines(change.before), lines(change.after)
        left_events, right_events = changed_events(change)
        left += left_events
        right += right_events
        before, after = [], []
        before_marks, after_marks = [], []
        for tag, a, b, c, d in SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
            width = max(b - a, d - c)
            if tag != 'equal':
                before_marks.extend(range(len(before), len(before) + b - a))
                after_marks.extend(range(len(after), len(after) + d - c))
            before.extend(left[a:b] + [''] * (width - b + a))
            after.extend(right[c:d] + [''] * (width - d + c))
        for pane, text, marks, color in zip(self.panes, (before, after), (before_marks, after_marks),
                                             ('#FBE2E2', '#DAF4DF')):
            pane.setPlainText('\n'.join(text))
            selections = []
            for row in marks:
                selection = QTextEdit.ExtraSelection()
                selection.cursor = QTextCursor(pane.document().findBlockByNumber(row))
                selection.format.setBackground(QColor(color))
                selection.format.setForeground(QColor('#20262E'))
                selection.format.setProperty(QTextFormat.FullWidthSelection, True)
                selections.append(selection)
            pane.setExtraSelections(selections)


    def open_selected_preview(self, *_):
        from review_preview import prepare_pair
        from review_preview_ui import PreviewDialog
        from sharing_ui import SharingProgress

        if not self.preview_button.isEnabled():
            return
        item = self.tree.currentItem()
        change = self.changes[item.data(0, Qt.UserRole)]
        root = Path(self.viewer.root).resolve()
        active = getattr(self.viewer, 'view', None)
        active_paths = {str(s.path.resolve().relative_to(root)) for s in active.sources
                        if s.path.resolve().is_relative_to(root)} if active else set()
        indices = self.previews
        versions = tuple(self.versions[key] for key in self.compared)
        pair = SharingProgress(self, f'Opening {VIEWS[change.category]} comparison',
                               lambda **callbacks: prepare_pair(root, indices, change, active_paths, **callbacks)).run()
        if pair is None:
            return
        dialog = PreviewDialog(self, root, versions, change, pair)
        try:
            dialog.exec()
        finally:
            dialog.dispose()
            dialog.deleteLater()


def open_history(parent):
    dialog = HistoryDialog(parent)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
