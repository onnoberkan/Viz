"""Background export/import with reversible review-copy activation."""

from pathlib import Path
import threading

from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool, Slot
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QFileDialog)

import in_window
import library_paths
from review_sharing import export_review, import_review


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
        in_window.run_dialog(self, parent)
        if self.error and not isinstance(self.error, InterruptedError):
            in_window.warn(parent, 'Sharing did not finish',
                                f'{self.error}\n\nYour recordings and markings are unchanged.')
        return self.result_value


def ready(viewer, parent):
    if not viewer.flags or not viewer.catalog_loaded:
        in_window.warn(parent, 'Please wait', 'The library is still loading.')
        return False
    if viewer.unfinished_review():
        in_window.warn(parent, 'Finish the open review',
                                'Accept, reject or discard the open sort, and let any calculation finish.')
        return False
    return viewer.save_neuron_note()


def export_markings(viewer, parent=None, range_overrides=()):
    from alpha_viewer import VERSION, BUILD

    parent = parent or viewer
    if not ready(viewer, parent):
        return
    path, _ = QFileDialog.getSaveFileName(parent, 'Export everything to one file', str(library_paths.EXPORT), 'JSON (*.json)')
    if not path:
        return
    database = viewer.flags.path
    # Make even a newly opened, unmarked library exportable.
    viewer.flags.connect().commit()
    result = SharingProgress(parent, 'Exporting all markings', lambda **callbacks: export_review(
        path, database, viewer.root, viewer.catalog, version=VERSION, build=BUILD,
        data_dir=library_paths.data_dir(viewer.root), clinical=library_paths.CLINICAL, results=library_paths.RESULTS,
        range_overrides=range_overrides, **callbacks)).run()
    if result:
        in_window.warn(parent, 'Everything exported',
                                f'{result["recordings"]} recordings, {"with" if result["clinical"] else "without"} clinical data, in one file:\n{result["path"]}\n\n'
                                'To open it in Viz 3.14.0 or later, choose File → Import markings…')


def activate(viewer, workspace):
    # Clear the old view while it still points to the old database.
    if not viewer.save_neuron_note():
        return False
    viewer.pages['spans'].close_dialog()
    if not viewer.clear():
        return False
    library_paths.select_workspace(workspace)
    viewer.root = library_paths.open_root(viewer.root)
    viewer.scan()
    return True


def import_markings(viewer):
    if not ready(viewer, viewer):
        return
    path, _ = QFileDialog.getOpenFileName(viewer, 'Import a Viz export', str(library_paths.EXPORT.parent), 'JSON (*.json)')
    if not path:
        return
    result = SharingProgress(viewer, 'Importing a separate review copy', lambda **callbacks: import_review(
        path, viewer.root, library_paths.SUPPORT, clinical=library_paths.CLINICAL, **callbacks)).run()
    if result:
        try:
            if not activate(viewer, result['workspace']):
                return
        except (OSError, ValueError) as error:
            in_window.warn(viewer, 'Review copy saved',
                                f'The copy is saved at {result["workspace"]}, but could not be opened:\n{error}')
            return
        in_window.warn(viewer, 'Imported markings opened',
                                f'{result["recordings"]} recordings, in a separate copy that reopens next time.\n\n'
                                'Your own markings are kept. Go back with File → Use my local markings.')


def use_local_markings(viewer):
    if not ready(viewer, viewer):
        return
    if library_paths.active_workspace() == library_paths.WORKSPACE:
        return
    try:
        activate(viewer, library_paths.WORKSPACE)
    except (OSError, ValueError) as error:
        in_window.warn(viewer, 'Could not switch markings', str(error))


def choose_markings_copy(viewer):
    if not ready(viewer, viewer):
        return
    folder = library_paths.SUPPORT / 'Review copies'
    copies = sorted((p for p in folder.iterdir() if (p / 'Data/recording_flags.db').is_file()),
                    reverse=True) if folder.is_dir() else []
    labels = ['My local markings'] + [p.name for p in copies]
    current = library_paths.active_workspace()
    index = next((i + 1 for i, path in enumerate(copies) if path == current), 0)
    selected = in_window.choose(viewer, 'Choose saved markings',
                                'All copies stay saved.', labels, index)
    if selected is not None:
        path = library_paths.WORKSPACE if selected == labels[0] else copies[labels.index(selected) - 1]
        try:
            activate(viewer, path)
        except (OSError, ValueError) as error:
            in_window.warn(viewer, 'Could not switch markings', str(error))
