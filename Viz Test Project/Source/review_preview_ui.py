"""Side-by-side read-only Crop Data, Spectra, and Sort spikes."""

from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer, Slot
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QSplitter, QVBoxLayout, QWidget

from review_preview import Preview, PreviewFlags, VIEWS


class CropPreviewPane(QWidget):
    """Provide Crop Data with its snapshot data and an independent trace loader."""

    def __init__(self, root, pair, side, change, parent):
        super().__init__(parent)
        from crop_ui import CropDialog

        self.view, self.patient = pair.view, pair.patient
        self.source_cache = self.wave_cache = None
        self.revision = 0
        self.callback = None
        self.flags = PreviewFlags(root, side.rows)
        focus = (change.after or change.before).channel_key if change.category == 'EMG spans' else None
        self.crop = CropDialog(self, [self.view], read_only=True, emg_focus=focus)
        self.crop.setWindowFlags(Qt.Widget)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.crop)

        panel = self.crop.emg_panels.get(focus)
        if panel is not None:
            QTimer.singleShot(0, self, lambda: self.crop.emg_scroll.ensureWidgetVisible(panel, 0, 0))

    def show_crop_recording(self, view):
        return view is self.view

    def submit(self, key, fn, callback):
        from alpha_viewer import Task

        self.revision += 1
        self.callback = callback
        task = Task(key, self.revision, fn)
        task.signals.done.connect(self.trace_loaded)
        QThreadPool.globalInstance().start(task)

    @Slot(str, int, object, str)
    def trace_loaded(self, key, revision, result, error):
        if revision != self.revision or self.callback is None:
            return
        if error:
            self.crop.message.setText(f'Could not load EMG: {error}')
        else:
            self.callback(result)
        self.callback = None

    def dispose(self):
        self.crop.emg_filter_timer.stop()
        self.crop.emg_revision += 1
        self.revision += 1
        self.callback = None
        self.flags.close()


def spectra_widget(parent, pair, side):
    from spectrum_ui import SpectrumDialog

    dialog = SpectrumDialog(parent, read_only=True)
    dialog.setWindowFlags(Qt.Widget)
    dialog.requestNotched.connect(lambda keys: show_notched(dialog, pair.channels, keys))
    dialog.set_recording(Path(pair.relative).name, pair.channels, pair.qualities, set(pair.focus),
                         recording_id=pair.relative, saved_roles=side.roles, can_label=True)
    if pair.focus:
        dialog.list.blockSignals(True)
        for i in range(dialog.list.count()):
            item = dialog.list.item(i)
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in pair.focus else Qt.Unchecked)
        dialog.list.blockSignals(False)
        dialog.highlight_curve(pair.focus[0])
        dialog.redraw()
    return dialog


def show_notched(dialog, channels, keys):
    from channel_quality import notched_spectrum
    from sharing_ui import SharingProgress

    selected = [channel for channel in channels if channel.key in keys]

    def calculate(*, progress, cancelled):
        results, errors = {}, {}
        for channel in selected:
            progress(f'Calculating 60 Hz notch spectrum for {channel.name}…')
            try:
                results[channel.key] = notched_spectrum(channel, cancelled=cancelled)
            except InterruptedError:
                raise
            except (OSError, ValueError, KeyError, TypeError) as error:
                errors[channel.key] = str(error)
        return results, errors

    value = SharingProgress(dialog, 'Calculating notch spectra', calculate).run()
    if value is None:
        dialog.notch.setChecked(False)
        dialog.notch_pending.clear()
    else:
        dialog.set_notched(*value)


def sort_widget(parent, side):
    from spike_sort_ui import SortDialog

    channel, span, result, review, pieces, had_sort, cardiac = side.sort
    dialog = SortDialog(channel, span, parent, read_only=True)
    dialog.setWindowFlags(Qt.Widget)
    dialog.setWindowModality(Qt.NonModal)
    if result is None:
        dialog.set_unsorted(pieces)
        if had_sort:
            dialog.status.setText('The saved sort does not match this recording or channel.')
    else:
        dialog.filtering.blockSignals(True)
        dialog.filtering.setChecked(bool(result.parameters.get('filtering', False)))
        dialog.filtering.blockSignals(False)
        dialog.set_result(result, saved=True)
        dialog.set_review(review)
    if cardiac is not None:
        dialog.set_cardiac_trace(*cardiac)
    return dialog


class PreviewDialog(QDialog):
    def __init__(self, parent, root, versions, change, pair):
        super().__init__(parent)
        view_name = VIEWS[change.category]
        self.setWindowTitle(f'{view_name} · Good Channels comparison')
        geometry = self.screen().availableGeometry()
        self.resize(min(1650, geometry.width() - 32), min(870, geometry.height() - 48))
        self.crop_panes = []
        layout = QVBoxLayout(self)
        heading = QLabel(f'{pair.relative}\n{change.category}' + (f' · {change.channel}' if change.channel else ''))
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.split = split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        for title, version, side in zip(('Before', 'After'), versions, pair.sides):
            box = QWidget()
            column = QVBoxLayout(box)
            label = QLabel(f'{title} · {version.label}')
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            column.addWidget(label)
            if not isinstance(side, Preview):
                message = QLabel(side)
                message.setTextFormat(Qt.PlainText)
                message.setWordWrap(True)
                column.addWidget(message)
                column.addStretch(1)
            elif view_name == 'Crop Data':
                pane = CropPreviewPane(root, pair, side, change, box)
                self.crop_panes.append(pane)
                column.addWidget(pane, 1)
            elif view_name == 'Spectra':
                column.addWidget(spectra_widget(box, pair, side), 1)
            else:
                column.addWidget(sort_widget(box, side), 1)
            split.addWidget(box)
        split.setSizes([1, 1])
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.finished.connect(self.dispose)

    def dispose(self, *_):
        for pane in self.crop_panes:
            pane.dispose()
        self.crop_panes.clear()
