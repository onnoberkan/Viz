import sqlite3

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QHBoxLayout, QLabel,
                               QLayout, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from functions.recordings import reader
from functions.recordings.channels import is_plx, role_for, set_voltage_axis
from functions.spikes.features import calculate_features, FeatureStore
from functions.spikes.review import isi_summary, UnitAcceptanceStore, UnitReview, validate_review
from functions.spikes.sorting import sort_channel, source_signature, SpikeSortStore, waveform_window
from functions.window import messages, theme
from functions.window.features_tab import FeatureDialog
from functions.window.parts import channel_title, set_checked_silently
from functions.window.plots import draw_curve, fit_height, Heights, new_plot, PageScroll, ShiftXWheelFilter


SPIKE_COLOR = theme.SPIKES


def colored_snippets(pieces, times, fs, span, low=-np.inf, high=np.inf, step=1):
    before, after = waveform_window(fs)
    xs, ys = [], []
    for piece in pieces:
        x, y = piece['x'], piece['y']
        if not len(x):
            continue
        start = max(span.start, float(x[0]), low-after/fs)
        end = min(span.end, float(x[-1])+1/fs, high+before/fs)
        selected = times[(times >= start) & (times < end)]
        if not len(selected):
            continue
        peaks = np.clip(np.searchsorted(x, selected), 0, len(x)-1)
        peaks = peaks[np.abs(x[peaks]-selected) < .25/fs]
        if not len(peaks):
            continue
        offsets = np.arange(-before, after+1)
        indices = peaks[:, None]+offsets
        valid = (indices >= 0) & (indices < len(x))
        clipped = np.clip(indices, 0, len(x)-1)
        valid &= (x[clipped] >= span.start) & (x[clipped] < span.end)
        shape = (len(peaks), len(offsets)+1)
        xx = np.full(shape, np.nan)
        yy = np.full(shape, np.nan)
        xx[:, :-1] = np.where(valid, x[clipped], np.nan)
        yy[:, :-1] = np.where(valid, y[clipped], np.nan)
        if step > 1:
            first = np.arange(0, len(offsets), step)
            top, bottom = (f.reduceat(yy[:, :-1], first, axis=1) for f in (np.fmax, np.fmin))
            centers = (np.fmax.reduceat(xx[:, :-1], first, axis=1)+np.fmin.reduceat(xx[:, :-1], first, axis=1))/2
            shape = (len(peaks), 2*len(first)+1)
            xx = np.full(shape, np.nan)
            yy = np.full(shape, np.nan)
            xx[:, :-1] = np.repeat(centers, 2, axis=1)
            yy[:, 0:-1:2] = top
            yy[:, 1::2] = bottom
        xs.append(xx.ravel())
        ys.append(yy.ravel())
    return (np.concatenate(xs), np.concatenate(ys)) if xs else (np.empty(0), np.empty(0))


def refractory_band():
    return pg.LinearRegionItem((0, 3), movable=False, brush=pg.mkBrush(192, 57, 43, 40), pen=pg.mkPen(192, 57, 43))


class SpikeOverlay:
    def __init__(self, plot):
        self.plot = plot
        self.pieces = []
        self.times = np.empty(0)
        self.fs = 0
        self.span = None
        self.snippets = pg.PlotCurveItem(pen=pg.mkPen(SPIKE_COLOR, width=1.5), connect='finite')
        self.raster = pg.PlotCurveItem(pen=pg.mkPen(SPIKE_COLOR, width=1.3), connect='pairs')
        for item in (self.snippets, self.raster):
            item.setZValue(30)
        self.attached = False
        self._drawn = None
        plot.getViewBox().ready.connect(self.redraw)

    def clear(self):
        if self.attached:
            self.plot.removeItem(self.snippets)
            self.plot.removeItem(self.raster)
        self.attached = False
        self.pieces = []
        self.times = np.empty(0)
        self.span = None
        self._drawn = None
        self.plot.spike_sort_applied = False

    def show(self, pieces, times, fs, span):
        self.pieces = pieces
        self.times = np.asarray(times)
        self.fs = fs
        self.span = span
        self._drawn = None
        if not self.attached:
            for item in (self.snippets, self.raster):
                self.plot.addItem(item, ignoreBounds=True)
            self.attached = True
        self.plot.spike_sort_applied = True
        self.plot.getViewBox().update()

    def redraw(self):
        if not self.attached:
            return
        box = self.plot.getViewBox()
        (low, high), (bottom, top) = box.viewRange()
        step = max(1, int((high-low)*self.fs/max(box.width(), 1)/5))
        shown = (low, high, step)
        if self._drawn == (shown, bottom, top):
            return
        moved = self._drawn is None or self._drawn[0] != shown
        self._drawn = (shown, bottom, top)
        visible = self.times[(self.times >= low) & (self.times <= high)]
        x = np.repeat(visible, 2)
        y = np.tile([bottom+.90*(top-bottom), bottom+.985*(top-bottom)], len(visible))
        self.raster.setData(x, y, connect='pairs')
        if moved:
            x, y = colored_snippets(self.pieces, self.times, self.fs, self.span, low, high, step)
            self.snippets.setData(x, y, connect='finite')


class SortDialog(QDialog):
    rerun = Signal(bool)
    applyRequested = Signal(object, int, object)
    reviewRequested = Signal(object)
    clearRequested = Signal()

    def __init__(self, channel, span, parent=None):
        super().__init__(parent)
        self.channel = channel
        self.span = span
        self.result = None
        self.error = ''
        self.unsorted = True
        self.saved_cluster = None
        self.persisted_review = None
        self.setWindowTitle(f'Sort spikes · {channel.name}')
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1100, screen.width()-40), min(850, screen.height()-60))
        layout = QVBoxLayout(self)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll, 1)
        page = QWidget()
        content = QVBoxLayout(page)
        content.setSizeConstraint(QLayout.SetMinimumSize)
        self.scroll.setWidget(page)
        sorting_page = QWidget()
        self.sorting_layout = QVBoxLayout(sorting_page)
        content.addWidget(sorting_page, 1)
        review_page = QWidget()
        review_layout = QVBoxLayout(review_page)
        content.addWidget(review_page)
        for part in (content, self.sorting_layout, review_layout):
            part.setContentsMargins(0, 0, 0, 0)
        self.sorting_layout.addLayout(self.build_settings())
        self.build_plots()
        self.build_review(review_layout)
        self.status = QLabel('Sorting…')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addLayout(self.build_footer())
        self.page_scroll = PageScroll(self.scroll)
        for plot in (self.trace, self.waveforms, self.pca, self.isi_plot, self.stability_plot, self.cardiac_plot):
            plot.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
            self.page_scroll.watch(plot)

    def build_settings(self):
        row = QHBoxLayout()
        row.addWidget(QLabel(f'{self.channel.name} · {self.span.start:.1f}–{self.span.end:.1f} s'), 1)
        row.addWidget(QLabel('Threshold'))
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(.1, 10.)
        self.threshold.setDecimals(1)
        self.threshold.setSingleStep(.1)
        self.threshold.setValue(2.)
        self.threshold.setSuffix(' SD')
        self.threshold.setKeyboardTracking(False)
        self.threshold.setMinimumWidth(100)
        self.threshold.setToolTip('Multiples of the signal’s SD in the span. '
                                  'Lower finds smaller peaks and more noise.')
        self.threshold.valueChanged.connect(self.sort_again)
        row.addWidget(self.threshold)
        self.filtering = QCheckBox('Bandpass')
        self.filtering.setToolTip('300–3000 Hz. Leave off if already filtered.')
        self.filtering.toggled.connect(self.sort_again)
        row.addWidget(self.filtering)
        return row

    def build_plots(self):
        self.trace = new_plot()
        self.trace.setLabel('bottom', 'Recorded time (s)')
        set_voltage_axis(self.trace, self.channel)
        self.shift_zoom = ShiftXWheelFilter(self.trace)
        self.trace.setClipToView(True)
        self.trace.setDownsampling(auto=True, mode='peak')
        self.overlay = SpikeOverlay(self.trace)
        self.sorting_layout.addWidget(self.trace, 3)
        self.waveforms = new_plot()
        self.waveforms.setLabel('bottom', 'Spike time (ms)')
        set_voltage_axis(self.waveforms, self.channel)
        self.pca = new_plot()
        self.pca.setLabel('bottom', 'PC1')
        self.pca.setLabel('left', 'PC2')
        for plot in (self.trace, self.waveforms, self.pca):
            plot.setMinimumHeight(170)
        self.isi_end = 100.
        self.isi_plot = new_plot()
        self.isi_plot.setLabel('bottom', 'Interspike interval (ms)')
        self.isi_plot.setLabel('left', 'Count')
        self.isi_plot.addItem(refractory_band())
        self.stability_plot = new_plot()
        self.stability_plot.setLabel('bottom', 'Recorded time (s)')
        self.stability_plot.setLabel('left', 'Peak-to-peak')
        self.cardiac_plot = new_plot()
        self.cardiac_plot.setLabel('bottom', 'Recorded time (s)')
        self.cardiac_plot.setLabel('left', 'Cardiac')
        self.cardiac_plot.setXLink(self.stability_plot)
        pair = [self.stability_plot.getViewBox(), self.cardiac_plot.getViewBox()]
        for box in pair:
            box.partners = lambda: pair
        self.cardiac_plot.hide()
        self.plots_row = QHBoxLayout()
        self.plots_row.setSpacing(10)
        self.sorting_layout.addLayout(self.plots_row, 2)
        self.sorting_layout.addStretch(0)
        for title, *plots in (('Waveforms', self.waveforms), ('Clusters', self.pca),
                              ('Interspike intervals', self.isi_plot),
                              ('Spike size (native counts)', self.stability_plot, self.cardiac_plot)):
            column = QVBoxLayout()
            column.setSpacing(2)
            label = QLabel(title)
            label.setObjectName('plottitle')
            label.setAlignment(Qt.AlignCenter)
            column.addWidget(label)
            for plot in plots:
                column.addWidget(plot, 1)
            self.plots_row.addLayout(column, 1)

    def build_review(self, layout):
        facts = QHBoxLayout()
        facts.setSpacing(18)
        layout.addLayout(facts)
        self.review_decision = 'needs_review'
        self.decision_status = QLabel('Unit: needs review')
        self.decision_status.setObjectName('title')
        self.isi_summary = QLabel('')
        self.cardiac_status = QLabel('No ECG or pulse channel')
        self.cardiac_status.setToolTip('If you have another cardiac reference, check it and describe any concerns '
                                       'in the notes.')
        self.cardiac_status.setObjectName('muted')
        for label in (self.decision_status, self.isi_summary, self.cardiac_status):
            facts.addWidget(label)
        facts.addStretch(1)
        self.spike_count_warning = QLabel()
        self.spike_count_warning.setWordWrap(True)
        self.spike_count_warning.setStyleSheet(f'color: {theme.WARNING}; font-weight: 600;')
        self.spike_count_warning.hide()
        layout.addWidget(self.spike_count_warning)
        heading = QLabel('REVIEW NOTES')
        heading.setObjectName('subheading')
        layout.addWidget(heading)
        self.review_notes = QPlainTextEdit()
        self.review_notes.setPlaceholderText('Waveform or cardiac concerns…')
        self.review_notes.setFixedHeight(56)
        layout.addWidget(self.review_notes)

    def build_footer(self):
        footer = QHBoxLayout()
        self.cluster = QComboBox()
        self.cluster.setMinimumWidth(230)
        self.cluster.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cluster.setEnabled(False)
        self.cluster.currentIndexChanged.connect(self.update_selection)
        footer.addWidget(self.cluster)
        self.clear_button = QToolButton(text='Clear')
        self.clear_button.setToolTip('Delete the saved sort for this channel.')
        self.clear_button.clicked.connect(self.clearRequested.emit)
        footer.addWidget(self.clear_button)
        self.apply_button = QPushButton('Sort')
        self.apply_button.setAutoDefault(False)
        self.apply_button.setToolTip('Find spike clusters in the span.')
        self.apply_button.clicked.connect(lambda: self.request_sort(self.filtering.isChecked()))
        footer.addWidget(self.apply_button)
        footer.addStretch(1)
        self.accept_button = QPushButton('Accept unit')
        self.accept_button.setToolTip('Save this cluster as accepted.')
        self.accept_button.clicked.connect(lambda: self.decide('accepted'))
        self.accept_button.setObjectName('primary')
        self.reject_button = QPushButton('Reject unit')
        self.reject_button.setToolTip('Save this cluster as rejected.')
        self.reject_button.clicked.connect(lambda: self.decide('rejected'))
        for button in (self.accept_button, self.reject_button):
            button.setAutoDefault(False)
            button.setEnabled(False)
            footer.addWidget(button)
        return footer

    def use_heights(self, store, changed):
        def arrange(resized):
            self.sorting_layout.setStretchFactor(self.trace, 0 if resized else 3)
            self.sorting_layout.setStretchFactor(self.plots_row, 0 if resized else 2)
            self.sorting_layout.setStretch(self.sorting_layout.count()-1, 1 if resized else 0)
            changed()
        self.heights = Heights(store, arrange)
        self.heights.add('trace', self.trace)
        self.heights.add('plots', self.waveforms, self.pca, self.isi_plot,
                         beside=(self.stability_plot, self.cardiac_plot))
        self.heights.apply()

    def reset_view(self):
        self.trace.setXRange(self.span.start, self.span.end, padding=0)
        self.isi_plot.setXRange(0, self.isi_end, padding=0)
        for plot in (self.trace, self.isi_plot):
            fit_height(plot)
        for plot in (self.waveforms, self.pca, self.stability_plot, self.cardiac_plot):
            plot.enableAutoRange()

    def set_embedded(self, embedded):
        margin = 0 if embedded else 11
        self.layout().setContentsMargins(margin, margin, margin, margin)

    def running(self):
        return self.result is None and not self.unsorted and not self.error

    def has_unsaved(self):
        if self.result is not None and self.saved_cluster is None:
            return bool(len(self.result.times))
        return self.review_notes.toPlainText().strip() != self.shown_review().notes.strip()

    def shown_review(self):
        saved = self.persisted_review if self.cluster.currentData() == self.saved_cluster else None
        return saved or UnitReview()

    def review_data(self):
        previous = self.shown_review()
        return UnitReview(self.review_decision, previous.distinct_waveforms,
                          previous.clear_refractory, previous.cardiac,
                          previous.cardiac_evidence, self.review_notes.toPlainText())

    def set_review(self, review=None, remember=True):
        if remember:
            self.persisted_review = review
        review = review or UnitReview()
        self.review_decision = review.decision
        self.decision_status.setText('Unit: '+review.decision.replace('_', ' '))
        self.review_notes.setPlainText(review.notes)

    def decide(self, decision):
        if self.result is None or self.cluster.currentIndex() < 0:
            return
        self.review_decision = decision
        if self.cluster.currentData() == self.saved_cluster:
            self.reviewRequested.emit(self.review_data())
        else:
            self.applyRequested.emit(self.result, int(self.cluster.currentData()), self.review_data())

    def enable_decisions(self, enabled):
        for button in (self.accept_button, self.reject_button):
            button.setEnabled(enabled)

    def clear_review_plots(self):
        self.isi_plot.clear()
        self.stability_plot.clear()
        self.isi_summary.setText('')

    def set_cardiac_trace(self, name, pieces):
        self.cardiac_plot.clear()
        for piece in pieces:
            draw_curve(self.cardiac_plot, piece['x'], piece['y'], theme.ACCENT)
        self.cardiac_plot.setVisible(bool(pieces))
        if pieces:
            self.cardiac_plot.setLabel('left', name)
            self.cardiac_status.setText(f'Look for spike size changing with {name}.')
        else:
            self.cardiac_status.setText('No ECG or pulse channel')

    def sort_again(self):
        if not self.unsorted:
            self.request_sort(self.filtering.isChecked())

    def forget_sort(self):
        self.result = None
        self.error = ''
        self.saved_cluster = None
        self.cluster.setEnabled(False)
        self.enable_decisions(False)
        self.set_review()
        self.clear_review_plots()
        self.spike_count_warning.hide()
        self.overlay.clear()
        for plot in (self.trace, self.waveforms, self.pca):
            plot.clear()

    def request_sort(self, filtering=False):
        self.unsorted = False
        self.forget_sort()
        self.apply_button.setEnabled(False)
        self.clear_button.setEnabled(True)
        self.status.setText('Sorting…')
        self.rerun.emit(bool(filtering))

    def set_unsorted(self, pieces):
        self.unsorted = True
        self.forget_sort()
        self.draw_trace(pieces)
        self.cluster.clear()
        self.clear_button.setEnabled(False)
        self.status.setText('Not sorted')
        self.apply_button.setEnabled(True)

    def draw_trace(self, pieces):
        for piece in pieces:
            draw_curve(self.trace, piece['x'], piece['y'], theme.ACCENT)
        self.trace.setXRange(self.span.start, self.span.end, padding=0)
        self.trace.enableAutoRange(axis='y')

    def failed(self, message):
        self.result = None
        self.error = message
        self.status.setText(message)
        self.apply_button.setEnabled(True)
        self.cluster.setEnabled(False)
        self.enable_decisions(False)
        self.spike_count_warning.hide()
        self.clear_review_plots()

    def set_result(self, result, saved=False):
        self.unsorted = False
        self.result = result
        self.overlay.clear()
        self.trace.clear()
        self.spike_count_warning.hide()
        self.enable_decisions(False)
        self.clear_review_plots()
        self.saved_cluster = result.selected if saved else None
        self.persisted_review = None
        self.threshold.blockSignals(True)
        self.threshold.setValue(float(result.parameters.get('threshold_sd', 2.)))
        self.threshold.blockSignals(False)
        self.apply_button.setEnabled(True)
        self.clear_button.setEnabled(True)
        self.draw_trace(result.preview)
        self.cluster.blockSignals(True)
        self.cluster.clear()
        for label in np.unique(result.labels):
            self.cluster.addItem(f'Cluster {int(label)+1} · {int(np.sum(result.labels == label))} spikes', int(label))
        self.cluster.setCurrentIndex(self.cluster.findData(result.selected))
        self.cluster.blockSignals(False)
        self.cluster.setEnabled(bool(len(result.times)))
        self.enable_decisions(bool(len(result.times)))
        if not len(result.times):
            self.status.setText('No spikes found')
            return
        self.update_selection()

    def update_selection(self):
        if self.result is None or self.cluster.currentIndex() < 0:
            return
        result = self.result
        selected = self.cluster.currentData()
        mask = result.labels == selected
        self.enable_decisions(True)
        self.set_review(self.shown_review(), remember=False)
        selected_count = int(mask.sum())
        warning = 'Fewer than 1,000 spikes in this cluster.' if selected_count < 1000 else ''
        self.spike_count_warning.setText(warning)
        self.spike_count_warning.setVisible(bool(warning))
        self.status.setText(f'{selected_count:,} of {len(result.times):,} spikes in this cluster')
        self.overlay.show(result.preview, result.times[mask], result.fs, self.span)
        self.draw_clusters(result, selected)
        self.draw_intervals(result.times[mask])
        self.draw_spike_sizes(result.times[mask], result.waveforms[mask])

    def draw_clusters(self, result, selected):
        self.waveforms.clear()
        self.pca.clear()
        time = (np.arange(result.waveforms.shape[1])-waveform_window(result.fs)[0])/result.fs*1000
        for label in np.unique(result.labels):
            waveforms = result.waveforms[result.labels == label]
            color = SPIKE_COLOR if label == selected else '#A8A8A8'
            sample = waveforms[np.linspace(0, len(waveforms)-1, min(100, len(waveforms)), dtype=int)]
            x = np.tile(np.r_[time, np.nan], len(sample))
            y = np.column_stack((sample, np.full(len(sample), np.nan))).ravel()
            self.waveforms.plot(x, y, connect='finite', pen=pg.mkPen(color, width=.5))
            self.waveforms.plot(time, waveforms.mean(axis=0), pen=pg.mkPen(color, width=2))
            features = result.features[result.labels == label]
            features = features[np.linspace(0, len(features)-1, min(2000, len(features)), dtype=int)]
            self.pca.addItem(pg.ScatterPlotItem(features[:, 0], features[:, 1], size=4, pen=None, brush=color))

    def draw_intervals(self, times):
        summary = isi_summary(times)
        self.isi_summary.setText(f'{summary["percent_under_3_ms"]:.2f}% of intervals under 3 ms '
                                 f'({summary["under_3_ms"]:,} of {summary["intervals"]:,})')
        self.isi_plot.clear()
        self.isi_plot.addItem(refractory_band())
        if len(times) < 2:
            return
        intervals = np.diff(times)*1000
        longest = float(np.percentile(intervals, 99))
        edges = np.arange(0, max(10.5, min(100.5, float(np.ceil(longest*2)/2)+.5)), .5)
        counts, _ = np.histogram(intervals, bins=edges)
        self.isi_plot.addItem(pg.BarGraphItem(x=edges[:-1]+.25, height=counts, width=.48,
                                              brush=pg.mkBrush('#92A6C1'), pen=pg.mkPen(None)))
        self.isi_end = max(10, min(100, longest))
        self.isi_plot.setXRange(0, self.isi_end, padding=0)

    def draw_spike_sizes(self, times, waveforms):
        self.stability_plot.clear()
        keep = np.linspace(0, len(waveforms)-1, min(len(waveforms), 5000), dtype=int)
        self.stability_plot.addItem(pg.ScatterPlotItem(times[keep], np.ptp(waveforms[keep], axis=1), size=3, pen=None,
                                                       brush=pg.mkBrush(theme.ACCENT)))

    def apply_selected(self):
        if self.result is not None and self.cluster.currentIndex() >= 0:
            self.applyRequested.emit(self.result, int(self.cluster.currentData()), self.review_data())


CARDIAC_NAMES = ('ecg', 'ekg', 'pulse', 'cardiac')


class Units:
    def spike_channels(self):
        channels = [c for c in self.selected_channels if c.fs >= reader.MIN_FS]
        if is_plx(self.view):
            return [c for c in channels if role_for(c, self.channel_roles) == 'Spike']
        return [c for c in channels if reader.NEURAL.search(c.name) and not reader.EXCLUDE.search(c.name)]

    def select_spike_channel(self, plot):
        if plot in self.traces:
            self.set_spike_channel(getattr(plot, 'spike_channel_key', None))

    def set_spike_channel(self, key):
        if key in {c.key for c in self.spike_channels()} and key != self.active_spike_channel and self.leave_sort():
            self.active_spike_channel = key
            self.cancel_spike_sorting()
            self.cancel_features()
            self.show_hemisphere(self.view)
        self.update_sort_button()

    def update_sort_button(self):
        channels = self.spike_channels()
        if self.active_spike_channel not in {c.key for c in channels}:
            self.active_spike_channel = channels[0].key if channels else None
        for plot, channel in zip(self.traces, self.selected_channels):
            color = theme.ACCENT if channel.key == self.active_spike_channel else theme.TEXT
            plot.setTitle(channel_title(channel), color=color, size='12px')
        self.schedule_fill()

    def refresh_spike_sorts(self):
        self.cancel_features()
        self.spike_results = {}
        self.update_sort_button()
        for plot in self.traces:
            if hasattr(plot, 'spike_overlay'):
                plot.spike_overlay.clear()
        if self.view and not self.span_editor.locked:
            self.cancel_spike_sorting()
        if not self.view or not self.ready or not self.span_editor.locked or self.span_editor.span is None:
            self.span_editor.refresh()
            return
        store = SpikeSortStore(self.flags)
        try:
            for plot, channel in zip(self.traces, self.selected_channels):
                saved = store.load(self.view, channel, self.span_editor.span)
                if saved is None:
                    continue
                self.spike_results[channel.key] = saved
                if not hasattr(plot, 'spike_overlay'):
                    plot.spike_overlay = SpikeOverlay(plot)
                plot.spike_overlay.show(self.loaded_by_channel.get(channel.key, []), saved.spike_times,
                                        channel.fs, saved.span)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            message = f'Could not load saved spike sorting: {error}'
            if message != self.spike_store_error:
                self.spike_store_error = message
                self.note.setText(message)
        self.span_editor.refresh()
        self.update_sort_button()
        self.show_hemisphere(self.view)

    def load_sort(self):
        if self.sort_dialog:
            if (self.sort_dialog.channel.key, self.sort_dialog.span) == (self.active_spike_channel,
                                                                         self.span_editor.span):
                return
            self.cancel_spike_sorting()
        channel = next(c for c in self.spike_channels() if c.key == self.active_spike_channel)
        view = self.view
        span = self.span_editor.span
        pieces = self.loaded_by_channel[channel.key]
        try:
            source_signature(view, self.flags, verify=True)
            saved = SpikeSortStore(self.flags).load(view, channel, span, preview=pieces)
            acceptance = UnitAcceptanceStore(self.flags)
            saved_revision = acceptance.sort_revision(view, channel) if saved is not None else None
            saved_review = acceptance.load(view, channel) if saved is not None else None
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            return (f'Cannot sort spikes: {error}',)
        dialog = SortDialog(channel, span, self)
        self.sort_dialog = dialog
        dialog.use_heights(self.tab_heights['sort'], self.update_resets)

        def run(filtering):
            cancelled = self.superseded('sort')
            threshold_sd = dialog.threshold.value()
            self.submit('sort', lambda: sort_channel(pieces, channel.fs, span, cancelled, filtering=filtering,
                                                     threshold_sd=threshold_sd), dialog.set_result)

        dialog.rerun.connect(run)
        dialog.applyRequested.connect(
            lambda result, selected, review: self.save_sort(dialog, view, channel, span, result, selected, review))
        dialog.reviewRequested.connect(
            lambda review: self.save_unit_review(dialog, view, channel, span, saved, saved_revision, review))
        dialog.clearRequested.connect(lambda: self.clear_sort(dialog, view, channel))
        dialog.finished.connect(lambda result: self.sort_finished(dialog, result))
        if saved is None:
            dialog.set_unsorted(pieces)
        else:
            set_checked_silently(dialog.filtering, bool(saved.parameters.get('filtering', False)))
            dialog.set_result(saved, saved=True)
            dialog.set_review(saved_review)
        self.pages['sort'].mount(dialog)
        self.load_cardiac(dialog, view, span)

    def save_sort(self, dialog, view, channel, span, result, selected, review):
        if self.view is not view or self.span_editor.span != span or not self.span_editor.locked:
            dialog.failed('The recording or span changed. Sort again.')
            return
        try:
            validate_review(review, int(np.count_nonzero(result.labels == selected)))
            applied = SpikeSortStore(self.flags).save(view, channel, span, result, selected)
            UnitAcceptanceStore(self.flags).save(view, channel, applied, review)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(dialog, 'Spike sorting not saved', str(error))
            return
        if review.decision == 'needs_review':
            self.mark_sorted_good(view)
        else:
            self.restore_good()
        self.refresh_spike_sorts()
        self.refresh_sort_progress()
        self.apply_crop_view()
        dialog.accept()
        QTimer.singleShot(0, self.refresh_filtered_list)

    def save_unit_review(self, dialog, view, channel, span, saved, saved_revision, review):
        if self.view is not view or self.span_editor.span != span or saved is None:
            return
        try:
            UnitAcceptanceStore(self.flags).save(view, channel, saved, review, expected_revision=saved_revision)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(dialog, 'Unit review not saved', str(error))
            return
        dialog.set_review(review)
        self.restore_good()
        self.refresh_sort_progress()
        self.show_hemisphere(view)
        dialog.accept()
        QTimer.singleShot(0, self.refresh_filtered_list)

    def clear_sort(self, dialog, view, channel):
        if self.sort_dialog is not dialog or self.view is not view:
            return
        try:
            SpikeSortStore(self.flags).clear(view, channel)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(dialog, 'Spike sorting not cleared', str(error))
            return
        self.refresh_spike_sorts()
        self.refresh_sort_progress()
        self.apply_crop_view()
        dialog.accept()

    def sort_finished(self, dialog, result):
        self.next_revision('sort')
        self.next_revision('sort_cardiac')
        if self.sort_dialog is dialog:
            self.sort_dialog = None
        dialog.deleteLater()
        if result == SortDialog.Accepted and self.current_tab() == 'sort':
            self.show_tab('traces')

    def load_cardiac(self, dialog, view, span):
        cardiac = next((c for c in self.available_channels or view.channels
                        if any(name in c.name.lower() for name in CARDIAC_NAMES)), None)
        if cardiac is None:
            return
        source_cache = self.source_cache
        wave_cache = self.wave_cache

        def load():
            channel = reader.resolve_channels([cardiac], source_cache)[0]
            return reader.read_channel(channel, span.start, span.end, wave_cache)

        def show(pieces):
            if self.sort_dialog is dialog and self.view is view:
                dialog.set_cardiac_trace(cardiac.name, pieces)

        dialog.cardiac_status.setText(f'Loading {cardiac.name}…')
        self.submit('sort_cardiac', load, show)

    def mark_sorted_good(self, view):
        if self.good_saved:
            return
        try:
            self.flags.set_good(view, self.patient, True)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            messages.warn(self, 'Could not mark recording good', str(error))
            return
        self.good_saved = True
        set_checked_silently(self.good_recording, True)
        self.sync_crop_good_recording()

    def leave_sort(self):
        if self.sort_dialog is None or not self.sort_dialog.has_unsaved():
            return True
        question = (f'{self.sort_dialog.channel.name} has not been saved. '
                    'Accept or reject the unit to save it.')
        if messages.ask(self, 'Unsaved sort', question, ('Keep sorting', 'Discard')) != 1:
            return False
        self.cancel_spike_sorting()
        return True

    def cancel_spike_sorting(self):
        self.next_revision('sort')
        if self.sort_dialog:
            self.sort_dialog.reject()
            self.sort_dialog = None

    def load_features(self):
        if self.feature_dialog:
            return
        channel = next(c for c in self.spike_channels() if c.key == self.active_spike_channel)
        view = self.view
        span = self.span_editor.span
        pieces = self.loaded_by_channel[channel.key]
        store = FeatureStore(self.flags)
        try:
            token = store.token(view, channel, span)
            cached = store.load(view, channel, span, token)
            saved = SpikeSortStore(self.flags).load(view, channel, span, preview=[])
            if saved is None:
                raise ValueError('Apply spike sorting before calculating features.')
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            return (f'Cannot calculate features: {error}',)
        dialog = FeatureDialog(channel, span, self, pieces=pieces, saved_sort=saved)
        self.feature_dialog = dialog
        dialog.set_hemisphere(self.recording_hemisphere(view))

        def finished(_):
            self.next_revision('features')
            if self.feature_dialog is dialog:
                self.feature_dialog = None
            dialog.deleteLater()

        def complete(result):
            if self.feature_dialog is not dialog or self.view is not view or self.span_editor.span != span:
                return
            result.update(recording=view.label, channel=channel.name, sort_token=token)
            try:
                store.save(view, channel, span, token, result)
            except (OSError, sqlite3.Error, ValueError, TypeError) as error:
                dialog.set_result(result, saved=False)
                dialog.failed(f'Calculated, but could not save: {error}')
                return
            dialog.set_result(result)

        dialog.finished.connect(finished)
        self.pages['features'].mount(dialog)
        if cached is not None:
            dialog.set_result(cached)
            return
        cancelled = self.superseded('features')
        self.submit('features', lambda: calculate_features(pieces, channel.fs, span, saved, cancelled), complete)

    def cancel_features(self):
        self.next_revision('features')
        if self.feature_dialog:
            self.feature_dialog.reject()
            self.feature_dialog = None

    def unfinished_review(self):
        sort, features = self.sort_dialog, self.feature_dialog
        return bool(sort and (sort.has_unsaved() or sort.running())
                    or features and features.result is None and not features.error)
