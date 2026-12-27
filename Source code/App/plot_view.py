"""How every plot moves and looks. Both follow Perception.

Drag or swipe with two fingers to move, right-drag to stretch, right-click for exact ranges. Scrolling never zooms.
Over an axis, the same gestures change only that axis.
"""

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QPushButton, QSizePolicy, QWidget
import pyqtgraph as pg
from pyqtgraph.graphicsItems.ViewBox.ViewBoxMenu import ViewBoxMenu
from shiboken6 import isValid

import theme


def scroll_distance(pixels, angle):
    """How far a scroll moves, in pixels. A mouse wheel reports only turns."""
    return (pixels.x(), pixels.y()) if not pixels.isNull() else (angle.x() / 2, angle.y() / 2)


class Curve(pg.PlotDataItem):
    """A trace over time, its x increasing. It is thinned to the screen once before each paint, however often the range
    changed since the last one, and not at all while its plot is out of sight."""

    stale = False

    def updateItems(self, styleUpdate=True):
        self.stale = True
        box = self.getViewBox()
        if box is not None:
            box.update()

    def refresh(self):
        if not self.stale:
            return
        self.stale = False
        data = self._dataset
        if data is not None and data._dataRect is None:  # Finding the first and last time by searching takes longest.
            low, high, data.yAllFinite = data._getArrayBounds(data.y, data.yAllFinite)
            data.xAllFinite = True
            data._dataRect = QRectF(QPointF(data.x[0], low), QPointF(data.x[-1], high))
        super().updateItems()

    def dataBounds(self, *args, **kwargs):
        self.refresh()
        return super().dataBounds(*args, **kwargs)


def draw_curve(plot, x, y, color, width=1):
    curve = Curve(x, y, pen=pg.mkPen(color, width=width))
    plot.addItem(curve)
    return curve


class Frame(QObject):
    """Paints the plots that changed together, once. Left to itself, pyqtgraph works out a new range while painting,
    paints again because of it, and does so for one linked plot after the other."""

    due = Signal()

    def __init__(self):
        super().__init__()
        self.views = []
        self.due.connect(self.finish, Qt.QueuedConnection)

    def add(self, view):
        if view is None or view in self.views:
            return
        view.viewport().setUpdatesEnabled(False)  # Until everything that changed before the next pass is known.
        self.views.append(view)
        if len(self.views) == 1:
            self.due.emit()

    def finish(self):
        try:
            for view in self.views:  # Preparing one plot can add the ones linked to it.
                if isValid(view) and on_screen(view):
                    view.getViewBox().prepareForPaint()
                    QCoreApplication.sendPostedEvents(view.scene(), QEvent.MetaCall)  # The scene's own list of changes.
        finally:
            views, self.views = self.views, []
            for view in views:
                if isValid(view):
                    view.viewport().setUpdatesEnabled(True)


def on_screen(view):
    return view.isVisible() and not view.visibleRegion().isEmpty()


frame = Frame()


class FreeBox(pg.ViewBox):
    """A plot area that zooms and moves freely in both directions."""

    ready = Signal()  # The range is final and the plot is about to be painted.

    def __init__(self, *args, **kwargs):
        kwargs['enableMenu'] = False
        super().__init__(*args, **kwargs)
        self.state['enableMenu'] = True
        self.partners = tuple  # The plots that share this one's time axis.

    def update(self, *args):
        super().update(*args)
        frame.add(self.getViewWidget())

    def prepareForPaint(self):
        self.refresh_curves()
        super().prepareForPaint()
        self.refresh_curves()
        self.ready.emit()

    def refresh_curves(self):
        for item in self.addedItems:
            if isinstance(item, Curve):
                item.refresh()

    def _applyMenuEnabled(self):
        """The menu is built when it is first opened. Building it with each plot takes most of the time a plot needs."""
        if not self.state.get('enableMenu', True):
            self.menu = None

    def getMenu(self, ev=None):
        if self.menu is None and self.menuEnabled():
            self.menu = ViewBoxMenu(self)
            self.updateViewLists()
        return self.menu

    def raiseContextMenu(self, ev):
        # Without the scene's own entries, whose Export opens another window.
        menu = self.getMenu(ev)
        if menu is not None:
            menu.popup(ev.screenPos().toPoint())

    def hold(self):
        """Keep each vertical range while the shared time axis moves, instead of fitting it to what is in view."""
        for box in {self, *self.partners()}:
            box.disableAutoRange(axis='y')

    def slide(self, x=0, y=0):
        self.hold()
        width, height = self.viewPixelSize()
        self.translateBy(x=-x * width if x else None, y=y * height if y else None)

    def wheelEvent(self, ev, axis=None):
        turn = QPoint(ev.delta(), 0) if ev.orientation() == Qt.Horizontal else QPoint(0, ev.delta())
        x, y = scroll_distance(ev.pixelDelta(), turn)
        self.slide(x if axis != 1 else 0, y if axis != 0 else 0)
        ev.accept()

    def mouseDragEvent(self, ev, axis=None):
        if ev.isStart():
            self.hold()
        super().mouseDragEvent(ev, axis)


def new_plot(box=None):
    plot = pg.PlotWidget(background=theme.BACKGROUND, viewBox=box if box is not None else FreeBox())
    plot.setAttribute(Qt.WA_OpaquePaintEvent)  # The viewport covers it, so Qt can move it without painting it again.
    ink = pg.mkPen(theme.TEXT, width=1)
    item = plot.getPlotItem()
    item.getViewBox().setBorder(ink)
    for name in ('left', 'bottom'):
        axis = item.getAxis(name)
        axis.enableAutoSIPrefix(False)
        axis.setStyle(tickLength=6, maxTickLevel=0)
        axis.setPen(pg.mkPen(0, 0, 0, 0))
        axis.setTickPen(ink)
        axis.setTextPen(ink)
    return plot


def fit_height(plot):
    """Fit the vertical range to the data again. A flat line has no height of its own, so it would keep the last zoom."""
    box = plot.getViewBox()
    # Turning the automatic range off for this, as setYRange does, would fit the old contents once more.
    box.setRange(yRange=(0, 1), padding=0, disableAutoRange=False)
    box.enableAutoRange(axis='y')
    box.queueUpdateAutoRange()


class PageScroll(QObject):
    """Scrolling up or down on a plot moves the page it is on. Swiping sideways moves the plot."""

    def __init__(self, area):
        super().__init__(area)
        self.area = area
        self.sideways = None

    def watch(self, plot):
        plot.viewport().installEventFilter(self)
        page = self.area.widget()
        page.ensurePolished()  # The style sheet turns the next setting off when it is first applied.
        page.setAutoFillBackground(True)  # A page without holes scrolls without painting its plots again.

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Wheel or event.modifiers() & Qt.ShiftModifier:
            return False
        x, y = scroll_distance(event.pixelDelta(), event.angleDelta())
        # A trackpad gesture keeps the direction it started in.
        if event.phase() in (Qt.NoScrollPhase, Qt.ScrollBegin):
            self.sideways = None
        if self.sideways is None and (x or y):
            self.sideways = abs(x) > abs(y)
        if self.sideways:
            watched.parentWidget().getViewBox().slide(x=x)
        else:
            bar = self.area.verticalScrollBar()
            bar.setValue(bar.value() - round(y))
        event.accept()
        return True


class HeightGrip(QWidget):
    """The bar under a plot. Drag it to change that plot's height only."""

    def __init__(self, plot, changed, measured=None):
        super().__init__(plot)
        self.plot = plot
        self.measured = measured or plot  # The plot whose height is being set, for a plot that shares a row.
        self.changed = changed
        self.origin = None
        self.hover = False
        self.setCursor(Qt.SplitVCursor)
        self.setFixedHeight(10)
        self.setToolTip('Drag to resize. Double-click to reset.')
        self.reset = QPushButton('Reset height', plot)
        self.reset.setObjectName('link')
        self.reset.setCursor(Qt.PointingHandCursor)
        self.reset.setFocusPolicy(Qt.NoFocus)
        self.reset.clicked.connect(lambda: self.changed(self.plot, None))
        self.reset.hide()
        plot.installEventFilter(self)
        self.place()

    def place(self):
        margins = self.plot.getPlotItem().layout.getContentsMargins()
        if self.plot.getAxis('bottom').labelText and margins[3] < 9:  # Keep the bar clear of the axis title.
            self.plot.getPlotItem().layout.setContentsMargins(*margins[:3], 9)
        self.setGeometry(0, self.plot.height() - self.height(), self.plot.width(), self.height())
        self.raise_()
        self.reset.adjustSize()
        self.reset.move(self.plot.width() - self.reset.width() - 2, 0)
        self.reset.raise_()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize:
            self.place()
        return False

    def paintEvent(self, event):
        active = self.hover or self.origin is not None
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.ACCENT if active else theme.BORDER_STRONG))
        painter.drawRoundedRect((self.width() - 44) // 2, self.height() - 5, 44, 4, 2, 2)

    def enterEvent(self, event):
        self.hover = True
        self.update()

    def leaveEvent(self, event):
        self.hover = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.origin = (event.globalPosition().y(), self.measured.height())
            event.accept()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.changed(self.plot, max(80, round(self.origin[1] + event.globalPosition().y() - self.origin[0])))

    def mouseReleaseEvent(self, event):
        self.origin = None
        self.update()

    def mouseDoubleClickEvent(self, event):
        self.origin = None
        self.changed(self.plot, None)


class Heights:
    """The heights chosen for the panels of one tab. While one is set, the others keep the height they had."""

    def __init__(self, store, changed):
        self.custom = store.setdefault('custom', {})
        self.usual = store.setdefault('usual', {})
        self.changed = changed
        self.panels = {}

    def add(self, key, *plots, beside=()):
        """Plots in a row share one height. Those beside them fill the height the row has."""
        for plot in (*plots, *beside):
            if not hasattr(plot, 'height_grip'):  # A plot kept for the next recording is added again, perhaps while resized.
                plot.own_limits = (plot.minimumHeight(), plot.maximumHeight(), plot.sizePolicy().verticalPolicy())
                plot.height_grip = HeightGrip(plot, lambda _plot, height, key=key: self.set(key, height), plots[0])
        self.panels[key] = (plots, beside[:1])

    def resized(self):
        return any(key in self.custom for key in self.panels)

    def set(self, key, height):
        if height is None:
            self.custom.pop(key, None)
        else:
            if not self.resized():
                self.usual.update({name: plots[0].height() for name, (plots, _) in self.panels.items()})
            self.custom[key] = height
        self.apply()

    def reset(self):
        self.custom.clear()
        self.apply()

    def apply(self):
        resized = self.resized()
        for key, (plots, beside) in self.panels.items():
            height = self.custom.get(key) or (self.usual.get(key, 120) if resized else None)
            for plot in plots:
                low, high, policy = plot.own_limits
                plot.setMinimumHeight(height or low)
                plot.setMaximumHeight(height or high)
                # A layout gives a plot whose size is ignored no room of its own unless it may stretch.
                plot.setSizePolicy(plot.sizePolicy().horizontalPolicy(), QSizePolicy.Preferred if height else policy)
            row = (*plots, *beside)
            for plot in row:
                left, _, right, bottom = plot.getPlotItem().layout.getContentsMargins()
                plot.getPlotItem().layout.setContentsMargins(left, 17 if key in self.custom else 1, right, bottom)
            row[-1].height_grip.reset.setVisible(key in self.custom)
        self.changed(resized)
