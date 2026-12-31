import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from functions.emg.spans import SPAN_TYPES
from functions.spikes.sorting import channel_identity
from functions.window import emg_overlay, theme
from functions.window.plots import draw_curve, fit_height, FreeBox, new_plot, ShiftXWheelFilter
from functions.window.sort_tab import SpikeOverlay


SHORT = {'rest': 'Rest', 'tremor': 'Tremor', 'voluntary': 'Voluntary', 'erase': 'Erase',
         None: 'No type'}
TOUCHING = 1e-3


def titled(name, detail):
    return f'<b>{name}</b> &nbsp; <span style="color:{theme.MUTED}">{detail}</span>'


class SpanBox(FreeBox):
    dragged = Signal(float, float, bool)
    editing = False
    moving_view = False

    def mouseDragEvent(self, event, axis=None):
        if event.isStart():
            self.moving_view = bool(event.modifiers() & Qt.ShiftModifier)
        marks = self.editing and not self.moving_view
        if not marks or axis is not None or event.button() != Qt.LeftButton:
            return super().mouseDragEvent(event, axis)
        event.accept()
        self.dragged.emit(self.mapToView(event.buttonDownPos()).x(), self.mapToView(event.pos()).x(), event.isFinish())


class TracePanel(QWidget):
    INK = theme.ACCENT

    def __init__(self, dialog, channel=None, box=None):
        super().__init__()
        self.dialog = dialog
        self.channel = channel
        self.curves = []
        self.extent = (0., 0.)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(4)
        self.row = QHBoxLayout()
        self.title = QLabel()
        self.row.addWidget(self.title, 1)
        layout.addLayout(self.row)
        self.plot = new_plot(box)
        self.shift_zoom = ShiftXWheelFilter(self.plot)
        self.plot.setMinimumHeight(182)
        self.plot.setMaximumHeight(320)
        self.plot.hideAxis('left')
        self.plot.hideButtons()
        self.plot.setDownsampling(auto=True, mode='peak')
        self.plot.setClipToView(True)
        self.plot.getViewBox().sigXRangeChanged.connect(dialog.match_range)
        layout.addWidget(self.plot, 1)
        self.load_status = QLabel('Loading…')
        layout.addWidget(self.load_status)

    def apply_range(self):
        span = self.dialog.store.effective_crop(self.dialog.view, self.dialog.review)
        start, end = (span.start, span.end) if span else (0., max(self.dialog.view.duration, 1e-6))
        self.extent = (start, end)
        self.plot.setXRange(start, end, padding=0)
        self.fit()
        return start, end

    def fit(self):
        fit_height(self.plot)

    def draw(self, pieces, ink=None):
        for curve in self.curves:
            self.plot.removeItem(curve)
        self.curves = [draw_curve(self.plot, piece['x'], piece['y'], ink or self.INK) for piece in pieces]

    def set_pieces(self, pieces, error=None):
        self.draw(pieces)
        self.apply_range()
        self.load_status.setText(f'Could not load this trace: {error}' if error else '')
        self.load_status.setVisible(bool(error))


class NeuronPanel(TracePanel):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.saved = None
        self.overlay = SpikeOverlay(self.plot)
        self.plot.setFixedHeight(130)

    def set_channel(self, channel, saved, decision):
        self.channel = channel
        self.saved = saved
        self.overlay.clear()
        detail = 'No spike channel'
        if channel is not None:
            detail = channel.name.replace('ContinuousChannel', 'Channel ')
            detail += f' · {len(saved.spike_times):,} spikes · {decision}' if saved else ' · not sorted'
        self.title.setText(titled('Neuron', detail))

    def set_pieces(self, pieces, error=None):
        self.overlay.clear()
        super().set_pieces(pieces, error)
        if pieces and self.saved:
            self.overlay.show(pieces, self.saved.spike_times, self.channel.fs, self.saved.span)


class EmgPanel(TracePanel):
    COLORS = {'rest': (120, 120, 120, 28), 'tremor': (235, 104, 52, 85), 'voluntary': (42, 120, 214, 75),
              'erase': (255, 255, 255, 200)}
    INK = theme.TEXT
    FAINT = '#C4C4C4'
    LEVEL = '#111111'
    THRESHOLD = '#D0342C'

    def __init__(self, dialog, channel):
        self.box = SpanBox()
        super().__init__(dialog, channel, self.box)
        self.key = channel_identity(channel)
        self.auto = False
        self.filtered = False
        self.raw = ()
        self.found = None
        self.stages = None
        self.power = None
        self.regions = []
        self.marks = []
        self.lines = []
        self.overlays = []
        self.preview = None
        self.moving = None
        self.box.dragged.connect(self.drag)
        self.plot.scene().sigMouseClicked.connect(self.pick)
        for interval in dialog.review.tremors.get(self.key, []):
            self.make_region(*interval)
        self.apply_range()
        self.refresh()

    def set_pieces(self, pieces, error=None):
        self.raw = pieces
        self.found = None
        self.stages = None
        self.show_trace(self.filtered)
        super().set_pieces(pieces, error)
        self.show_spans(self.auto)
        if self.dialog.overlaying():
            self.show_trace(self.filtered)

    def show_trace(self, filtered):
        self.filtered = filtered
        for line in (*self.lines, *self.overlays):
            self.plot.removeItem(line)
        self.lines = []
        self.overlays = []
        if self.power:
            self.power.show(False)
        if filtered and self.found:
            self.draw_filtered()
        elif self.dialog.overlaying():
            self.draw_overlay()
        else:
            self.draw(self.raw)
        for span in (*self.regions, *self.marks):
            span.setZValue(self.depth())
        self.fit()
        self.refresh()

    def draw_filtered(self):
        self.draw([{**piece, 'y': np.abs(piece['y'])} for piece in self.found.pieces], self.FAINT)
        self.lines = [draw_curve(self.plot, level['x'], level['y'], self.LEVEL, 2) for level in self.found.levels]
        if self.found.threshold is not None:
            pen = pg.mkPen(self.THRESHOLD, width=2, style=Qt.DashLine)
            threshold = pg.InfiniteLine(self.found.threshold, angle=0, pen=pen)
            self.plot.addItem(threshold, ignoreBounds=True)
            self.lines.append(threshold)
        for line in self.lines:
            line.setZValue(10)

    def draw_overlay(self):
        choice = self.dialog.viewer.emg_overlay
        show = choice['show']
        wanted, _ = emg_overlay.settings(choice)
        raw = self.raw if show['raw'] else ()
        self.draw([{**piece, 'y': piece['y']-np.mean(piece['y'], dtype=float)} for piece in raw],
                  emg_overlay.COLORS['raw'])
        if not self.stages or not emg_overlay.covers(self.stages[0], wanted):
            return
        _, pieces, warnings = self.stages
        self.overlays = emg_overlay.draw_stages(self.plot, pieces, show)
        if wanted[3] and pieces:
            if self.power is None:
                self.power = emg_overlay.PowerTrace(self.plot)
            self.power.draw(pieces)
        self.load_status.setText(' '.join(warnings))
        self.load_status.setVisible(bool(warnings))

    def depth(self):
        return 1 if self.lines else -10

    def fit(self):
        if not self.lines:
            super().fit()
            return
        top = max(float(level['y'].max()) for level in self.found.levels)
        self.plot.setYRange(0, max(top*2, (self.found.threshold or 0)*3), padding=0)

    def show_spans(self, auto):
        self.auto = auto
        for mark in self.marks:
            self.plot.removeItem(mark)
        self.marks = []
        for region in self.regions:
            region.setVisible(not auto)
        for start, end, kind in self.auto_spans() if auto else ():
            mark = pg.LinearRegionItem((start, end), movable=False, pen=pg.mkPen(None), brush=self.COLORS[kind])
            mark.setZValue(self.depth())
            self.plot.addItem(mark, ignoreBounds=True)
            self.marks.append(mark)
        self.refresh()

    def auto_spans(self):
        return self.found.spans if self.found else []

    def spans(self):
        if self.auto:
            return self.auto_spans()
        return [(*region.getRegion(), region.kind) for region in self.regions]

    def refresh(self):
        editing = self.box.editing = not self.dialog.locked
        plain = Qt.CrossCursor if editing else Qt.ArrowCursor
        self.plot.viewport().setCursor(plain)
        if self.auto:
            self.describe(self.totals() or self.why_no_spans())
            return
        chosen = None
        for region in self.regions:
            start, end = region.saved = region.getRegion()
            if region is self.dialog.selected:
                chosen = f'Selected: {SHORT[region.kind]}, {start:.3f}–{end:.3f} s'
            region.setCursor(Qt.OpenHandCursor if self.can_move(region) else plain)
            self.style_edges(region, plain)
        self.describe(chosen or self.totals() or 'not marked')

    def style_edges(self, region, cursor):
        first, last = self.extent
        if not self.box.editing:
            pen = pg.mkPen(None)
        elif region is self.dialog.selected:
            pen = pg.mkPen(theme.TEXT, width=3)
        else:
            pen = pg.mkPen('#8A8A8A', width=1)
        for line in region.lines:
            line.setPen(pen)
            line.setMovable(self.box.editing and first+TOUCHING < line.value() < last-TOUCHING)
            line.setCursor(Qt.SizeHorCursor if line.movable else cursor)

    def why_no_spans(self):
        if not self.found:
            return ''
        return 'no clear movement' if self.found.threshold else 'barely changes (rest or steady contraction)'

    def totals(self):
        seconds = {}
        for start, end, kind in self.spans():
            seconds[kind] = seconds.get(kind, 0)+end-start
        return ' · '.join(f'{SHORT[kind]} {seconds[kind]:.0f} s' for kind in (*SPAN_TYPES, None)
                          if kind in seconds)

    def name(self):
        return self.channel.name.replace('ContinuousChannel', 'EMG channel ')

    def describe(self, text):
        self.title.setText(titled(self.name(), text))

    def make_region(self, start, end, kind=None):
        region = pg.LinearRegionItem((start, end), bounds=(0., self.dialog.view.duration), movable=False)
        region.kind = kind
        region.saved = (start, end)
        self.paint(region)
        region.setZValue(self.depth())
        self.plot.addItem(region)
        self.regions.append(region)
        region.sigRegionChangeFinished.connect(self.move_region)
        return region

    def paint(self, region):
        if region.kind is not None:
            region.setBrush(self.COLORS[region.kind])
            region.update()

    def drop(self, region):
        self.regions.remove(region)
        self.plot.removeItem(region)

    def save_regions(self, undoing=False, select=None):
        if not undoing:
            select = self.join(select)
        self.regions.sort(key=lambda r: r.getRegion()[0])
        before = self.dialog.review.tremors.get(self.key, [])
        intervals = [[*map(float, r.getRegion()), *([r.kind] if r.kind else [])] for r in self.regions]
        intervals = [interval for interval in intervals if interval[1] > interval[0]]
        if intervals != before:
            if not undoing:
                self.dialog.history.append((self, before))
            self.dialog.review.tremors[self.key] = intervals
            if self.dialog.save():
                self.dialog.message.setText('Saved')
        self.dialog.select_span(select)

    def restore(self, intervals):
        for region in list(self.regions):
            self.drop(region)
        for interval in intervals:
            self.make_region(*interval)
        self.save_regions(undoing=True)

    def blank(self, apart_from=None):
        first, last = self.extent
        return not any(a < last and b > first
                       for a, b in (r.getRegion() for r in self.regions if r is not apart_from))

    def set_times(self, region, start, end):
        with QSignalBlocker(region):
            region.setRegion((start, end))

    def make_room(self, region, before=None):
        start, end = region.getRegion()
        for other in [r for r in self.regions if r is not region]:
            a, b = other.getRegion()
            if before and abs(b-before[0]) < 1e-6:
                b = start
            if before and abs(a-before[1]) < 1e-6:
                a = end
            pieces = [(x, y) for x, y in ((a, min(b, start)), (max(a, end), b)) if y-x > TOUCHING]
            if not pieces:
                self.drop(other)
                continue
            self.set_times(other, *pieces[0])
            if len(pieces) > 1:
                self.make_region(*pieces[1], other.kind)

    def uncover(self, start, end):
        free = [(start, end)]
        for a, b in [r.getRegion() for r in self.regions]:
            free = [(x, y) for low, high in free for x, y in ((low, min(high, a)), (max(low, b), high))
                    if y-x > TOUCHING]
        for x, y in free:
            left = [r.kind for r in self.regions if abs(r.getRegion()[1]-x) <= TOUCHING]
            right = [r.kind for r in self.regions if abs(r.getRegion()[0]-y) <= TOUCHING]
            self.make_region(x, y, left[0] if left and left == right else 'rest')

    def join(self, select=None):
        last = None
        for region in sorted(self.regions, key=lambda r: r.getRegion()[0]):
            if last and last.kind == region.kind and region.getRegion()[0]-last.getRegion()[1] <= TOUCHING:
                self.set_times(last, last.getRegion()[0], max(last.getRegion()[1], region.getRegion()[1]))
                self.drop(region)
                if region is select:
                    select = last
            else:
                last = region
        return select

    def mark(self, start, end, kind, select=False):
        blank = self.blank()
        region = self.make_region(start, end, kind)
        self.make_room(region)
        if kind == 'erase':
            self.drop(region)
        elif blank and kind != 'rest':
            self.uncover(*self.extent)
        self.save_regions(select=region if select else None)

    def remove(self, region):
        self.drop(region)
        if not self.blank():
            self.uncover(*region.saved)
        self.save_regions()

    def move_to(self, region, start, end):
        selected = region is self.dialog.selected
        self.drop(region)
        if not self.blank():
            self.uncover(*region.saved)
        self.mark(start, end, region.kind, selected)

    def move_region(self, region):
        before = region.saved
        self.make_room(region, before)
        if region.getRegion()[1]-region.getRegion()[0] <= TOUCHING:
            self.remove(region)
            return
        if region.kind != 'rest':
            self.uncover(*(self.extent if self.blank(region) else before))
        self.save_regions()

    def can_move(self, region):
        return not self.dialog.locked and region.kind != 'rest' and (region is self.dialog.selected
                                                                     or region.kind == self.dialog.kind)

    def pick(self, event):
        if self.dialog.locked or event.button() != Qt.LeftButton:
            return
        x = self.box.mapSceneToView(event.scenePos()).x()
        self.dialog.select_span(next((region for region in self.regions if region.kind != 'rest'
                                      and region.saved[0] <= x <= region.saved[1]), None))

    def shown(self):
        (low, high), (first, last) = self.box.viewRange()[0], self.extent
        return max(low, first), min(high, last)

    def reach(self, pixels):
        low, high = self.box.viewRange()[0]
        return pixels*(high-low)/max(self.plot.width(), 1)

    def nearest_edge(self, x, skip=()):
        low, high = self.shown()
        edges = [low, high, *(e for region in self.regions for e in region.getRegion())]
        edge = min((e for e in edges if low <= e <= high and all(abs(e-old) > 1e-6 for old in skip)),
                   key=lambda e: abs(e-x), default=x)
        return edge if abs(edge-x) <= self.reach(6) else x

    def drag(self, a, b, done):
        if self.preview is None:
            low, high = self.shown()
            if high <= low:
                return
            self.start_drag(a)
        kind = self.preview.kind
        if self.moving:
            start, end = self.moved_times(a, b)
        else:
            low, high = self.shown()
            start, end = sorted(self.nearest_edge(min(max(x, low), high)) for x in (a, b))
        self.preview.setRegion((start, end))
        self.describe(f'{SHORT[kind]}, {start:.1f}–{end:.1f} s')
        if not done:
            return
        self.plot.removeItem(self.preview)
        self.preview = None
        region, self.moving = self.moving, None
        if region:
            region.show()
        if region and abs(start-region.saved[0]) > TOUCHING:
            self.move_to(region, start, end)
        elif not region and end-start > self.reach(4):
            self.mark(start, end, kind)
        else:
            self.refresh()

    def start_drag(self, a):
        self.moving = next((r for r in self.regions if r.saved[0] <= a <= r.saved[1] and self.can_move(r)), None)
        if self.moving is None:
            self.dialog.select_span(None)
        else:
            self.moving.hide()
        self.preview = pg.LinearRegionItem((a, a), movable=False, pen=pg.mkPen(theme.TEXT, width=1))
        self.preview.kind = self.moving.kind if self.moving else self.dialog.kind
        self.paint(self.preview)
        self.preview.setZValue(self.depth()+5)
        self.plot.addItem(self.preview, ignoreBounds=True)

    def moved_times(self, a, b):
        first, last = self.extent
        old = self.moving.saved
        width = old[1]-old[0]
        start = old[0]+b-a
        shift = min((self.nearest_edge(x, old)-x for x in (start, start+width)), key=lambda d: abs(d) or 1e9)
        start = min(max(start+shift, min(first, old[0])), max(last, old[1])-width)
        return start, start+width
