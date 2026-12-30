"""Background export/import with reversible review-copy activation."""

from pathlib import Path
import threading

from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool, Qt, Slot
from PySide6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QLabel, QProgressBar, QPushButton,
                               QFileDialog, QInputDialog, QMessageBox)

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
        self.setWindowModality(Qt.ApplicationModal)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        self.label = QLabel('Preparing…')
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        layout.addWidget(bar)
        self.cancel_button = QPushButton('Cancel')
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(self.cancel_button)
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
        self.label.setText('Cancelling safely. Existing markings will be kept…')
        self.cancel_button.setEnabled(False)

    def closeEvent(self, event):
        # Qt closes modal windows when quitting. Allow the close and cancel
        # the operation, then application shutdown can drain the worker pool.
        self.stop.set()
        self.done(QDialog.Rejected)
        event.accept()

    def run(self):
        app = QApplication.instance()
        cancel = self.stop.set
        app.aboutToQuit.connect(cancel)
        try:
            QThreadPool.globalInstance().start(self.task)
            self.exec()
            if self.error and not self.stop.is_set() and not isinstance(self.error, InterruptedError):
                QMessageBox.warning(self.parentWidget(), 'Sharing did not finish',
                                    f'{self.error}\n\nExisting recordings and markings have been kept.')
            return self.result_value
        finally:
            cancel()
            app.aboutToQuit.disconnect(cancel)
            self.deleteLater()


def ready(viewer, parent):
    if not viewer.flags or not viewer.catalog_loaded:
        QMessageBox.information(parent, 'Please wait', 'Wait for the recording library to finish loading.')
        return False
    if viewer.sort_dialog or viewer.feature_dialog:
        QMessageBox.information(parent, 'Finish the open review',
                                'Save and close the sorting or feature window before sharing markings.')
        return False
    return viewer.save_neuron_note()


def export_markings(viewer, parent=None, range_overrides=()):
    from alpha_viewer import VERSION, BUILD
    from review_sharing import stamp
    from review_versions import new_version
    from review_versions_ui import author_name, remember_version, versions_folder, workspace_parent

    parent = parent or viewer
    if not ready(viewer, parent):
        return
    author = author_name(parent)
    if author is None:
        return
    database = viewer.flags.path
    root = viewer.root
    folder = versions_folder()
    version = new_version(author, workspace_parent(database, root))
    path = folder / f'good_channels-{stamp()}-{version["id"][:12]}.json'
    # Make even a newly opened, unmarked library exportable.
    viewer.flags.connect().commit()
    result = SharingProgress(parent, 'Saving Good Channels version', lambda **callbacks: export_review(
        path, database, root, viewer.catalog, version=VERSION, build=BUILD,
        data_dir=database.parent, range_overrides=range_overrides,
        version_metadata=version, **callbacks)).run()
    if result:
        remember_version(database, root, version['id'])
        QMessageBox.information(parent, 'Version saved',
                                f'{result["recordings"]} recordings saved to:\n{result["path"]}\n\n'
                                'Open Good Channels History to compare this version with another. '
                                'Share the JSON and its companion source ZIP when your collaborator '
                                'needs to build or import it.')


def activate(viewer, workspace):
    # Clear the old view while it still points to the old database.
    if not viewer.save_neuron_note():
        return False
    if viewer.crop_dialog:
        viewer.crop_dialog.close()
    if not viewer.clear():
        return False
    library_paths.select_workspace(workspace)
    viewer.root = library_paths.open_root(viewer.root)
    viewer.scan()
    return True


def import_markings(viewer):
    if not ready(viewer, viewer):
        return
    from review_versions_ui import versions_folder

    folder = versions_folder()
    start = folder if folder.is_dir() else library_paths.TEST_SUPPORT / 'Exports'
    path, _ = QFileDialog.getOpenFileName(viewer, 'Import complete good_channels.json',
                                         str(start), 'JSON (*.json)')
    if not path:
        return
    result = SharingProgress(viewer, 'Importing a separate review copy', lambda **callbacks: import_review(
        path, viewer.root, library_paths.TEST_SUPPORT, **callbacks)).run()
    if result:
        try:
            if not activate(viewer, result['workspace']):
                return
        except (OSError, ValueError) as error:
            QMessageBox.warning(viewer, 'Review copy saved',
                                f'The copy is saved at {result["workspace"]}, but could not be opened:\n{error}')
            return
        QMessageBox.information(viewer, 'Imported markings opened',
                                f'Opened {result["recordings"]} recordings in a separate review copy. '
                                'Comments, sorts and all saved annotations are available in their usual places.\n\n'
                                'Your previous markings remain saved. Choose File → Use my local markings '
                                'to return to the original workspace. This imported copy will reopen next launch.')


def use_local_markings(viewer):
    if not ready(viewer, viewer):
        return
    if library_paths.active_workspace() == library_paths.TEST_WORKSPACE:
        return
    try:
        activate(viewer, library_paths.TEST_WORKSPACE)
    except (OSError, ValueError) as error:
        QMessageBox.warning(viewer, 'Could not switch markings', str(error))


def choose_markings_copy(viewer):
    if not ready(viewer, viewer):
        return
    folder = library_paths.TEST_SUPPORT / 'Review copies'
    copies = sorted((p for p in folder.iterdir() if (p / 'Data/recording_flags.db').is_file()),
                    reverse=True) if folder.is_dir() else []
    labels = ['My local markings'] + [p.name for p in copies]
    current = library_paths.active_workspace()
    index = next((i + 1 for i, path in enumerate(copies) if path == current), 0)
    selected, ok = QInputDialog.getItem(viewer, 'Choose saved markings',
                                       'Markings workspace (all copies stay saved):', labels, index, False)
    if ok:
        path = library_paths.TEST_WORKSPACE if selected == labels[0] else copies[labels.index(selected) - 1]
        try:
            activate(viewer, path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(viewer, 'Could not switch markings', str(error))
