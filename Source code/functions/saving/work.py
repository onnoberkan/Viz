from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import threading

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from functions.recordings import library_paths
from functions.recordings.find_folders import find_old_markings
from functions.saving.saved_file import export_review, file_hash, import_review, publish, readonly, stamp
from functions.window import messages


DATABASE = library_paths.DATA / 'recording_flags.db'
STATE = library_paths.SUPPORT / 'saved-state.json'


def state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def changes():
    try:
        with DATABASE.open('rb') as file:
            file.seek(24)
            return int.from_bytes(file.read(4), 'big')
    except OSError:
        return None


def file_version():
    return file_hash(library_paths.SAVED_FILE) if library_paths.SAVED_FILE.is_file() else None


def remember(**values):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    waiting = STATE.with_suffix('.tmp')
    waiting.write_text(json.dumps({**state(), **values}))
    waiting.replace(STATE)


def mark_saved():
    remember(file=file_version(), changes=changes())


def keep_working_copy():
    remember(file=file_version(), changes=None)


def unsaved():
    return DATABASE.is_file() and (changes() != state().get('changes') or not library_paths.SAVED_FILE.is_file())


def file_changed():
    version = file_version()
    return version is not None and version != state().get('file')


def set_aside(path):
    folder = library_paths.SUPPORT / 'Replaced'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f'{stamp()} {path.name}'


def adopt(old):
    library_paths.DATA.mkdir(parents=True, exist_ok=True)
    for name in ('library-files.json', 'patient-target-evidence.json', 'figure-lists.json'):
        if (old / name).is_file():
            shutil.copyfile(old / name, library_paths.DATA / name)
    waiting = DATABASE.with_suffix('.tmp')
    waiting.unlink(missing_ok=True)
    with closing(readonly(old / 'recording_flags.db')) as saved, closing(sqlite3.connect(waiting)) as copy:
        saved.backup(copy)
    waiting.replace(DATABASE)


def load_file(root, **callbacks):
    version = file_version()
    new = library_paths.SUPPORT / f'Data-{stamp()}'
    result = import_review(library_paths.SAVED_FILE, root, new, clinical=library_paths.CLINICAL, **callbacks)
    if library_paths.DATA.exists():
        if unsaved():
            library_paths.DATA.rename(set_aside(library_paths.DATA))
        else:
            shutil.rmtree(library_paths.DATA)
    new.rename(library_paths.DATA)
    remember(file=version, changes=changes())
    return result


def keep_other_version():
    publish(library_paths.SAVED_FILE, set_aside(library_paths.SAVED_FILE))


class SharingSignals(QObject):
    progress = Signal(str)
    finished = Signal(object, object)


class SharingTask(QRunnable):
    def __init__(self, operation, stop):
        super().__init__()
        self.operation, self.stop = operation, stop
        self.signals = SharingSignals()

    def run(self):
        try:
            result = self.operation(progress=self.signals.progress.emit, cancelled=self.stop.is_set)
        except Exception as error:
            self.signals.finished.emit(None, error)
        else:
            self.signals.finished.emit(result, None)


class SharingProgress(QDialog):
    def __init__(self, parent, title, operation):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel('Preparing…')
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        bar.setTextVisible(False)
        row = QHBoxLayout()
        row.addWidget(bar, 1)
        self.cancel_button = QPushButton('Cancel')
        self.cancel_button.clicked.connect(self.reject)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)
        self.stop = threading.Event()
        self.result_value, self.error = None, None
        self.task = SharingTask(operation, self.stop)
        self.task.signals.progress.connect(self.show_progress)
        self.task.signals.finished.connect(self.finished_job)

    @Slot(str)
    def show_progress(self, message):
        if not self.stop.is_set():
            self.label.setText(message)

    @Slot(object, object)
    def finished_job(self, result, error):
        self.result_value, self.error = result, error
        self.done(QDialog.Accepted)

    def reject(self):
        self.stop.set()
        self.label.setText('Cancelling…')
        self.cancel_button.setEnabled(False)

    def closeEvent(self, event):
        self.reject()
        event.ignore()

    def run(self):
        QThreadPool.globalInstance().start(self.task)
        parent = self.parentWidget()
        messages.run_dialog(self, parent)
        if self.error and not isinstance(self.error, InterruptedError):
            messages.warn(parent, 'That did not finish',
                           f'{self.error}\n\nYour recordings and markings are unchanged.')
        return self.result_value


def ready(viewer, parent):
    if not viewer.flags or not viewer.catalog_loaded:
        messages.warn(parent, 'Please wait', 'The library is still loading.')
        return False
    if viewer.unfinished_review():
        messages.warn(parent, 'Finish the open review',
                       'Accept, reject or discard the open sort, and let any calculation finish.')
        return False
    return viewer.save_neuron_note()


def write_file(viewer, parent, title, path):
    from functions.window.main import BUILD, VERSION

    viewer.flags.connect().commit()
    return SharingProgress(parent, title, lambda **callbacks: export_review(
        path, viewer.flags.path, viewer.root, viewer.catalog, version=VERSION, build=BUILD,
        data_dir=library_paths.data_dir(viewer.root), clinical=library_paths.CLINICAL,
        cache_dir=library_paths.cache_dir(viewer.root), **callbacks)).run()


def open_work(viewer):
    if not library_paths.is_library(viewer.root):
        return True
    old = find_old_markings(os.environ['VIZ_DELIVERY']) if os.environ.get('VIZ_DELIVERY') else None
    if old and not DATABASE.is_file():
        adopt(old)
    exists = DATABASE.is_file()
    if not file_changed():
        return True
    if exists and unsaved():
        answer = messages.ask(viewer, 'The saved file and this Mac have different work',
                               f'{library_paths.SAVED_FILE.name} does not match the work on this Mac, and this Mac has '
                               'work that is not in it. The version you do not choose is set aside, not deleted.',
                               ('Open the saved file', 'Keep the work on this Mac'))
        if answer == 1:
            keep_other_version()
            keep_working_copy()
            return True
    result = SharingProgress(viewer, 'Opening your saved work',
                             lambda **callbacks: load_file(viewer.root, **callbacks)).run()
    return bool(result) or exists


def save_work(viewer):
    if not library_paths.is_library(viewer.root) or not unsaved():
        return True
    if not ready(viewer, viewer):
        return False
    if file_changed():
        answer = messages.ask(viewer, 'The saved file was changed by someone else',
                               f'{library_paths.SAVED_FILE.name} changed after you opened it. If you replace it, the '
                               'other version is set aside on this Mac.', ('Cancel', 'Replace it'))
        if answer == 0:
            return False
        keep_other_version()
    if not write_file(viewer, viewer, 'Saving your work', library_paths.SAVED_FILE):
        return False
    mark_saved()
    return True


def save_copy(viewer):
    if not ready(viewer, viewer):
        return
    suggested = Path.home() / 'Desktop' / library_paths.SAVED_FILE.name
    path, _ = QFileDialog.getSaveFileName(viewer, 'Save a copy', str(suggested), 'JSON (*.json)')
    if not path:
        return
    if Path(path).resolve() == library_paths.SAVED_FILE.resolve():
        save_work(viewer)
        return
    result = write_file(viewer, viewer, 'Saving a copy', path)
    if result:
        messages.warn(viewer, 'Copy saved', f'{result["recordings"]} recordings, in one file:\n{result["path"]}')
