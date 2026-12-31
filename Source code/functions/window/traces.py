import sqlite3

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QStackedWidget, QToolButton,
                               QVBoxLayout, QWidget)

from functions.recordings import reader
from functions.recordings.channels import set_voltage_axis
from functions.recordings.spans import RecordingSpan, SpanStore
from functions.window import messages, theme
from functions.window.parts import channel_title, ChannelMenu
from functions.window.plots import draw_curve, fit_height, HeightGrip, new_plot, PageScroll, ShiftXWheelFilter


class SpanEditor(QToolButton):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.regions = []
        self.may_unlock = lambda: True
        self.clicked.connect(self.toggle_lock)
        self.clear()

    def clear(self):
        self.view = None
        self.store = None
        self.span = None
        self.saved = None
        self.locked = True
        self.load_error = False
        self.set_plots([])
        self.hide()

    def bind(self, flags, view):
        self.clear()
        self.view = view
        self.store = SpanStore(flags)
        try:
            self.span = self.store.load(view)
            self.saved = self.span
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.load_error = True
            messages.warn(self, 'Cannot load span', f'Could not read the saved span from {flags.path}:\n{error}')
        self.refresh()
        self.show()

    def refresh(self):
        if self.regions:
            import pyqtgraph as pg
        self.setEnabled(self.span is not None and not self.load_error)
        self.setText('Unlock span' if self.locked else 'Lock span')
        self.setToolTip('Span unavailable. Reopen the recording.' if self.load_error else
            'Drag the span or its edges, then lock it. Saved for this file.')
        for plot, region in self.regions:
            color = (206, 81, 74) if getattr(plot, 'spike_sort_applied', False) else (44, 151, 102)
            region.setMovable(not self.locked)
            region.setBrush(pg.mkBrush(*color, 6 if self.locked else 28))
            region.setHoverBrush(pg.mkBrush(*color, 6 if self.locked else 36))
            region.setMouseHover(False)
            for line in region.lines:
                line.setPen(pg.mkPen((*color, 18 if self.locked else 180), width=1))
                line.setHoverPen(pg.mkPen((*color, 18 if self.locked else 230), width=1 if self.locked else 2))
            region.update()

    def toggle_lock(self):
        if self.span is None or self.load_error:
            return
        if self.locked and not self.may_unlock():
            return
        if not self.locked and self.span != self.saved:
            self.save()
        self.locked = not self.locked
        self.refresh()
        self.changed.emit()

    def set_plots(self, plots):
        for plot, region in self.regions:
            plot.removeItem(region)
        self.regions = []
        if self.span is None:
            return
        import pyqtgraph as pg
        for plot in plots:
            region = pg.LinearRegionItem((self.span.start, self.span.end), bounds=(0., self.view.duration),
                                         movable=False, swapMode='sort')
            region.setZValue(10)
            region.sigRegionChanged.connect(self.region_changed)
            region.sigRegionChangeFinished.connect(self.region_finished)
            plot.addItem(region, ignoreBounds=True)
            self.regions.append((plot, region))
        self.refresh()

    def sync_regions(self):
        for _, region in self.regions:
            region.blockSignals(True)
            region.setRegion((self.span.start, self.span.end))
            region.blockSignals(False)

    def region_changed(self, region):
        if not self.locked:
            self.span = RecordingSpan(*region.getRegion())
        self.sync_regions()

    def region_finished(self, region):
        self.region_changed(region)
        if not self.locked:
            self.save()

    def save(self):
        if self.locked or self.load_error or self.span is None or self.span == self.saved:
            return
        try:
            self.store.save(self.view, self.span)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.span = self.saved
            self.sync_regions()
            messages.warn(self, 'Span not saved', f'The last saved span was restored.\n{error}')
            return
        self.saved = self.span
        self.changed.emit()


class RecordingWindow(QWidget):
    closed = Signal()

    def __init__(self, recording, channel, pieces, duration, source_plot, parent=None, crop_span=None):
        super().__init__(parent)
        self.channel = channel
        self.duration = duration
        self.crop_span = crop_span
        self.initial_range = source_plot.getViewBox().viewRange()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        header = QHBoxLayout()
        self.back_button = QToolButton(text='‹ All traces')
        self.back_button.setToolTip('Escape')
        self.back_button.clicked.connect(self.closed)
        header.addWidget(self.back_button)
        title = QLabel(f'{channel.name} · {channel.fs / 1000:g} kHz')
        title.setObjectName('title')
        title.setToolTip(recording)
        header.addWidget(title, 1)
        self.full_button = QToolButton(text='Full crop' if crop_span else 'Full recording')
        self.full_button.clicked.connect(self.show_full_recording)
        header.addWidget(self.full_button)
        layout.addLayout(header)

        self.plot = new_plot()
        self.shift_zoom_filter = ShiftXWheelFilter(self.plot)
        self.plot.setClipToView(True)
        self.plot.setDownsampling(auto=True, mode='peak')
        self.plot.getAxis('left').setWidth(70)
        self.plot.setLabel('bottom', 'Recorded time (s)')
        set_voltage_axis(self.plot, channel)
        for piece in pieces:
            draw_curve(self.plot, piece['x'], piece['y'], theme.ACCENT)
        self.plot.getViewBox().disableAutoRange()
        layout.addWidget(self.plot, 1)

        self.restore_view()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.closed.emit()
        else:
            super().keyPressEvent(event)

    def restore_view(self):
        x_range, y_range = self.initial_range
        self.plot.getViewBox().disableAutoRange()
        self.plot.getViewBox().setRange(xRange=x_range, yRange=y_range, padding=0)

    def show_full_recording(self):
        start = self.crop_span.start if self.crop_span else 0
        end = self.crop_span.end if self.crop_span else max(self.duration, 1 / self.channel.fs)
        self.plot.setXRange(start, end, padding=0)
        self.plot.enableAutoRange(axis='y')


TIME_LABEL = 'Recorded time (s)'
SPACING = 12
NO_MAXIMUM = 16777215
TRACE_CACHE_BYTES = 1_000_000_000
SPARE_PLOTS = 64

pg.setConfigOptions(antialias=False, background='w', foreground=theme.TEXT)


class Traces:
    def build_traces(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.channel_button = QToolButton(text='Channels')
        self.channel_button.setObjectName('menu')
        self.channel_button.setToolTip('Channels to show for this patient.')
        self.channel_button.setPopupMode(QToolButton.InstantPopup)
        self.channel_menu = ChannelMenu(self.channel_button)
        self.channel_menu.aboutToShow.connect(self.load_available_channels)
        self.channel_button.setMenu(self.channel_menu)
        self.channel_menu.channelToggled.connect(self.toggle_channel)
        self.channel_button.hide()
        tools.addWidget(self.channel_button)
        self.span_editor = SpanEditor(self)
        self.span_editor.may_unlock = self.leave_sort
        for update in (self.refresh_spike_sorts, self.refresh_sort_progress, self.span_range_changed):
            self.span_editor.changed.connect(update)
        tools.addWidget(self.span_editor)
        tools.addStretch(1)
        layout.addLayout(tools)
        self.trace_area = QScrollArea()
        self.trace_area.setWidgetResizable(True)
        self.trace_area.setFrameShape(QFrame.NoFrame)
        self.trace_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.page_scroll = PageScroll(self.trace_area)
        trace_holder = QWidget()
        self.plots_layout = QVBoxLayout(trace_holder)
        self.plots_layout.setContentsMargins(0, 0, 0, 0)
        self.plots_layout.setSpacing(SPACING)
        self.trace_layout = QVBoxLayout()
        self.trace_layout.setSpacing(SPACING)
        self.plots_layout.addLayout(self.trace_layout, 1)
        self.trace_area.setWidget(trace_holder)
        layout.addWidget(self.trace_area, 1)
        self.trace_stack = QStackedWidget()
        self.trace_stack.addWidget(tab)
        return self.trace_stack

    def plot(self):
        p = new_plot()
        p.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        p.setMinimumHeight(50)
        p.getAxis('left').setWidth(70)
        p.getViewBox().partners = lambda: [trace.getViewBox() for trace in self.traces]
        p.viewport().installEventFilter(self)
        self.page_scroll.watch(p)
        p.height_key = None
        p.height_grip = HeightGrip(p, self.set_plot_height)
        p.scene().sigMouseClicked.connect(lambda event, plot=p: self.select_spike_channel(plot)
                                          if event.button() == Qt.LeftButton else None)
        return p

    def ensure_plots(self):
        if self.trace is not None:
            return
        self.trace = self.plot()
        self.trace.setLabel('left', 'Amplitude')
        self.trace.setLabel('bottom', TIME_LABEL)
        self.trace_layout.addWidget(self.trace, 1)
        self.traces = [self.trace]
        self.depth = self.plot()
        self.depth.setLabel('left', 'Depth (mm)')
        self.depth.setLabel('bottom', TIME_LABEL)
        self.depth.setXLink(self.trace)
        self.depth.height_key = ('depth',)
        self.plots_layout.addWidget(self.depth, 1)
        self.plots_layout.addStretch(0)
        self.depth.hide()

    def rebuild_traces(self, reset=False):
        self.ensure_plots()
        self.trace_timer.stop()
        self.span_editor.set_plots([])
        x_range = self.trace.getViewBox().viewRange()[0]
        self.next_revision('trace')
        self.ready = False
        self.error = ''
        self.cancel_features()
        self.plots_layout.setStretchFactor(self.trace_layout, max(1, len(self.selected_channels)))
        self.trace_layout.setSpacing(SPACING)
        if reset:
            self.trace_area.verticalScrollBar().setValue(0)
            self.trace.setXRange(0, max(self.view.duration, 1e-9), padding=0)
        if not self.selected_channels:
            self.show_no_channels()
            return
        self.plots_layout.setEnabled(False)
        created = self.arrange_plots()
        self.update_depth()
        self.plots_layout.setEnabled(True)
        self.plots_layout.activate()
        if reset:
            self.reset_view()
        else:
            self.trace.setXRange(*x_range, padding=0)
        for trace in created:
            trace.enableAutoRange(axis='y')
            trace.getViewBox().setAutoVisible(y=True)
        self.span_editor.set_plots(self.traces)
        signature = self.quality_signature(self.view)
        waiting = [c for c in self.selected_channels if c.pending and (signature, c.key) not in self.trace_cache]
        if waiting and not self.decoded(waiting):
            self.note.setText(self.trace_loading_message(self.selected_channels))
            self.trace_timer.start()
        else:
            self.load_trace()

    def show_no_channels(self):
        self.clear_traces()
        self.depth.clear()
        self.depth.hide()
        self.trace.setMinimumHeight(0)
        self.trace.setMaximumHeight(NO_MAXIMUM)
        self.loaded_by_channel = {}
        self.ready = self.pending_channel_selection is None and not self.quality_pending
        self.span_editor.set_plots(self.traces)
        self.refresh_spike_sorts()
        self.note.setText(self.view.sources[0].issue or 'No channels chosen. Open Channels.')

    def arrange_plots(self):
        previous = dict(zip(self.plot_keys, self.traces))
        blank = self.trace if not self.plot_keys else None
        traces = []
        created = []
        for i, channel in enumerate(self.selected_channels):
            trace = previous.pop(channel.key, None)
            if trace is None:
                trace = blank or (self.spare_plots.pop() if self.spare_plots else self.plot())
                blank = None
                created.append(trace)
                trace.setLabel('bottom', TIME_LABEL)
            traces.append(trace)
            self.trace_layout.insertWidget(i, trace, 1)
            trace.show()
            trace.height_key = channel.name
            trace.spike_channel_key = channel.key
            trace.setTitle(channel_title(channel), color=theme.TEXT, size='12px')
            set_voltage_axis(trace, channel)
        for trace in traces:
            trace.setXLink(None)
        self.depth.setXLink(None)
        self.trace = traces[0]
        self.traces = traces
        self.plot_keys = [c.key for c in self.selected_channels]
        for trace in previous.values():
            self.put_away(trace)
        for trace in traces[1:]:
            trace.setXLink(self.trace)
        self.depth.setXLink(self.trace)
        return created

    def update_depth(self):
        self.depth.clear()
        x, y = [], []
        intervals = sorted({(p.start, p.end, p.depth) for c in self.selected_channels for p in c.parts
                            if p.depth is not None})
        for start, end, depth in intervals:
            x.extend([start, end, np.nan])
            y.extend([depth, depth, np.nan])
        self.depth.setVisible(bool(x))
        if x:
            self.depth.plot(x, y, connect='finite', pen=pg.mkPen(theme.AMBER, width=2))
            self.depth.enableAutoRange(axis='y')
        for trace in self.traces:
            trace.showAxis('bottom')
            trace.getAxis('bottom').showLabel(trace is self.traces[-1] and not x)
        self.size_trace_panels()

    def put_away(self, trace):
        trace.setXLink(None)
        self.trace_layout.removeWidget(trace)
        trace.hide()
        if len(self.spare_plots) >= SPARE_PLOTS or trace.getViewBox().menu is not None:
            trace.close()
            trace.deleteLater()
            return
        if hasattr(trace, 'spike_overlay'):
            trace.spike_overlay.clear()
        trace.clear()
        trace.recording_pieces = None
        trace.height_key = None
        self.spare_plots.append(trace)

    def clear_traces(self):
        if self.trace is None:
            return
        self.span_editor.set_plots([])
        for trace in self.traces:
            if hasattr(trace, 'spike_overlay'):
                trace.spike_overlay.clear()
        for trace in self.traces[1:]:
            self.put_away(trace)
        self.traces = [self.trace]
        self.plot_keys = []
        self.trace.clear()
        self.trace.recording_pieces = None
        self.trace.setTitle('')
        self.trace.showAxis('bottom')
        self.trace.height_key = None

    def size_trace_panels(self):
        space = self.trace_area.viewport().height()
        height = max(180, (space-3*SPACING)//4)
        plots = self.traces+([self.depth] if self.depth is not None else [])
        shown = [plot for plot in plots if not plot.isHidden()]
        resized = any(plot.height_key in self.plot_heights for plot in shown)
        usual = max(height, (space-SPACING*(len(shown)-1))//max(1, len(shown)))
        for plot in plots:
            custom = self.plot_heights.get(plot.height_key)
            if custom:
                plot.setFixedHeight(custom)
            elif resized:
                plot.setFixedHeight(usual)
            else:
                plot.setMinimumHeight(height)
                plot.setMaximumHeight(NO_MAXIMUM)
            plot.height_grip.reset.setVisible(bool(custom))
        self.plots_layout.setStretchFactor(self.trace_layout, 0 if resized else max(1, len(self.selected_channels)))
        self.plots_layout.setStretch(self.plots_layout.count()-1, 1 if resized else 0)
        self.update_resets()
        self.trace_area.verticalScrollBar().setSingleStep(max(20, height//3))

    def set_plot_height(self, plot, height):
        if plot.height_key is None:
            return
        if height is None:
            self.plot_heights.pop(plot.height_key, None)
        else:
            self.plot_heights[plot.height_key] = height
        self.size_trace_panels()

    def reset_view(self):
        if not self.view or not self.selected_channels:
            return
        if self.crop_span:
            start, end = self.crop_span.start, self.crop_span.end
        else:
            start, end = 0., max(self.view.duration, 1/min(c.fs for c in self.selected_channels))
        self.trace.setXRange(start, end, padding=0)
        for trace in self.traces:
            fit_height(trace)
            trace.getViewBox().setAutoVisible(y=True)
        fit_height(self.depth)

    def decoded(self, channels):
        parts = [(p.source, p.channel_id) for c in channels for p in c.parts]
        parts.extend((s, c.key[1]) for c in channels for s, _ in c.pending)
        return bool(self.wave_cache and parts and all(self.wave_cache.contains(s, ch) for s, ch in parts))

    def trace_loading_message(self, channels):
        return 'Opening cached traces…' if self.decoded(channels) else 'Preparing traces…'

    def load_trace(self):
        if not self.view or not self.selected_channels:
            return
        channels = list(self.selected_channels)
        duration = self.view.duration
        try:
            signature = self.quality_signature(self.view)
            for source in self.view.sources:
                stat = source.path.stat()
                if not reader.same_file((stat.st_size, stat.st_mtime_ns), (source.size, source.mtime_ns)):
                    raise ValueError('Recording changed on disk; refresh the patient')
        except (OSError, ValueError) as error:
            self.error = str(error)
            self.note.setText(self.error)
            return
        cached = self.cached_traces(signature, channels)
        for trace, channel in zip(self.traces, channels):
            if channel.key in cached:
                self.draw_trace(trace, cached[channel.key])

        def loaded(pieces):
            resolved = {c.key: reader.Channel(c.name, c.fs, [p['part'] for p in data], identity=c.key)
                        for c, data in zip(channels, pieces)}
            self.selected_channels = [resolved[c.key] for c in channels]
            self.available_channels = [resolved.get(c.key, c) for c in self.available_channels]
            self.update_depth()
            self.loaded_by_channel = {c.key: p for c, p in zip(channels, pieces)}
            self.draw(pieces)
            self.keep_traces(((signature, c.key), p) for c, p in zip(channels, pieces))

        missing = [c for c in channels if c.key not in cached]
        if not missing:
            loaded([cached[c.key] for c in channels])
            return
        self.note.setText(self.trace_loading_message(missing))
        wave_cache = self.wave_cache
        source_cache = self.source_cache
        cancelled = self.superseded('trace')

        def load():
            fresh = {}
            for channel in reader.resolve_channels(missing, source_cache, cancelled):
                if cancelled():
                    raise InterruptedError('Channel selection changed')
                fresh[channel.key] = reader.read_channel(channel, 0., duration, wave_cache)
            return [cached[c.key] if c.key in cached else fresh[c.key] for c in channels]

        self.submit('trace', load, loaded)

    def cached_traces(self, signature, channels):
        cached = {}
        for channel in channels:
            cache_key = (signature, channel.key)
            if channel.key in self.loaded_by_channel:
                cached[channel.key] = self.loaded_by_channel[channel.key]
            elif cache_key in self.trace_cache:
                self.trace_cache.move_to_end(cache_key)
                cached[channel.key] = self.trace_cache[cache_key]
        return cached

    def keep_traces(self, loaded):
        for key, pieces in loaded:
            self.trace_cache[key] = pieces
            self.trace_cache.move_to_end(key)
        while self.trace_cache_size() > TRACE_CACHE_BYTES:
            self.trace_cache.popitem(last=False)

    def trace_cache_size(self):
        arrays = {id(a): a.nbytes for pieces in self.trace_cache.values() for p in pieces for a in (p['x'], p['y'])}
        return sum(arrays.values())

    def draw(self, channel_pieces):
        for trace, pieces in zip(self.traces, channel_pieces):
            self.draw_trace(trace, pieces)
        self.ready = self.pending_channel_selection is None and not self.quality_pending
        if not any(channel_pieces):
            self.note.setText('No samples in this recording.')
        else:
            self.note.setText('Depth unavailable' if self.depth.isHidden() else '')
        self.refresh_spike_sorts()
        if self.crop_span:
            self.reset_view()

    def draw_trace(self, trace, pieces):
        if getattr(trace, 'recording_pieces', None) is pieces:
            return
        if not pieces:
            trace.setTitle(trace.getPlotItem().titleLabel.text+' · no recorded samples', color=theme.TEXT, size='12px')
        for item in list(trace.listDataItems()):
            trace.removeItem(item)
        trace.setClipToView(True)
        trace.setDownsampling(auto=True, mode='peak')
        for p in pieces:
            draw_curve(trace, p['x'], p['y'], theme.ACCENT)
        trace.recording_pieces = pieces

    def open_recording_from_trace(self, plot):
        if plot not in self.traces or not self.ready:
            return False
        channel = self.selected_channels[self.traces.index(plot)]
        if channel.key in {c.key for c in self.spike_channels()}:
            return False
        self.open_recording_window(plot, channel)
        return True

    def open_recording_window(self, plot, channel):
        if self.view is None or not self.ready:
            return
        pieces = self.loaded_by_channel.get(channel.key)
        if not pieces:
            return
        self.close_enlarged()
        window = RecordingWindow(self.view.label, channel, pieces, self.view.duration, plot, crop_span=self.crop_span)
        self.recording_windows[channel.key] = window
        window.closed.connect(self.close_enlarged)
        self.trace_stack.addWidget(window)
        self.trace_stack.setCurrentWidget(window)
        window.plot.setFocus()
        self.update_resets()

    def close_enlarged(self):
        self.trace_stack.setCurrentIndex(0)
        for window in self.recording_windows.values():
            self.trace_stack.removeWidget(window)
            window.hide()
            window.deleteLater()
        self.recording_windows.clear()
        self.update_resets()
