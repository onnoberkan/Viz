from PySide6.QtCore import QEvent, QObject, QRunnable, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout,
                               QWidget, QWidgetAction)

from functions.window import theme


class Signals(QObject):
    done = Signal(str, int, object, str)


class Task(QRunnable):
    def __init__(self, key, revision, fn):
        super().__init__()
        self.key = key
        self.revision = revision
        self.fn = fn
        self.signals = Signals()

    def run(self):
        try:
            self.signals.done.emit(self.key, self.revision, self.fn(), '')
        except Exception as e:
            self.signals.done.emit(self.key, self.revision, None, str(e))


def install_gui_garbage_collection():
    app = QApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        raise RuntimeError('Install GUI garbage collection on the application GUI thread.')
    collector = getattr(app, '_viz_gui_garbage_collector', None)
    if collector is None:
        from pyqtgraph.util.garbage_collector import GarbageCollector
        collector = GarbageCollector(interval=1.)
        collector.timer.setParent(app)
        app._viz_gui_garbage_collector = collector
    return collector


def page():
    w = QWidget()
    layout = QVBoxLayout(w)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(10)
    return w, layout


def channel_title(channel):
    return f'{channel.name} · {channel.fs/1000:g} kHz'


def set_checked_silently(button, checked):
    button.blockSignals(True)
    button.setChecked(checked)
    button.blockSignals(False)


def dot(color):
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(2, 2, 8, 8)
    painter.end()
    return pixmap


def sorted_icon():
    icon = QIcon(dot(QColor(theme.SUCCESS)))
    icon.addPixmap(dot(QColor(Qt.white)), QIcon.Selected)
    return icon


class ChannelList(QListWidget):
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.toggle(self.itemAt(event.position().toPoint())):
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter) and self.toggle(self.currentItem()):
            event.accept()
            return
        super().keyPressEvent(event)

    def toggle(self, item):
        if not item or not item.flags() & Qt.ItemIsUserCheckable:
            return False
        item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)
        return True


class ChannelMenu(QMenu):
    channelToggled = Signal(object, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.list = ChannelList()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setUniformItemSizes(True)
        self.list.setStyleSheet('QListWidget { border: none; outline: none; } '
                                'QListWidget::item { padding: 7px 10px; } '
                                'QListWidget::item:selected { background: #F0F0F0; color: #272727; }')
        action = QWidgetAction(self)
        action.setDefaultWidget(self.list)
        self.addAction(action)
        self.list.itemChanged.connect(
            lambda item: self.channelToggled.emit(item.data(Qt.UserRole), item.checkState() == Qt.Checked))
        self.fit_list()

    def clear(self):
        self.list.clear()

    def add_channel(self, label, key, checked, tooltip='', color=None):
        item = QListWidgetItem(label)
        item.setToolTip(tooltip or label)
        item.setData(Qt.UserRole, key)
        if color:
            item.setForeground(QColor(color))
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.list.addItem(item)

    def add_note(self, label, tooltip=''):
        item = QListWidgetItem(label)
        item.setFlags(Qt.NoItemFlags)
        item.setToolTip(tooltip or label)
        self.list.addItem(item)

    def show_checked(self, keys):
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in keys else Qt.Unchecked)
        self.list.blockSignals(False)

    def available(self):
        return (self.parentWidget() or self).screen().availableGeometry()

    def fit_list(self):
        screen = self.available()
        row = self.list.sizeHintForRow(0) if self.list.count() else self.fontMetrics().height()+14
        rows = max(1, self.list.count())
        self.list.setFixedSize(min(460, screen.width()-24), min(360, screen.height()-40, rows*row+2))
        self.setFixedSize(self.list.width()+2, self.list.height()+2)
        if self.isVisible():
            self.keep_on_screen()

    def keep_on_screen(self):
        screen = self.available()
        self.move(max(screen.left(), min(self.x(), screen.right()-self.width()+1)),
                  max(screen.top(), min(self.y(), screen.bottom()-self.height()+1)))

    def showEvent(self, event):
        super().showEvent(event)
        self.keep_on_screen()
        self.list.setFocus()


class TabPage(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dialog = None
        self.action = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        self.empty = QWidget()
        inner = QVBoxLayout(self.empty)
        inner.addStretch(2)
        self.message = QLabel()
        self.message.setObjectName('empty')
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        inner.addWidget(self.message)
        self.button = QPushButton()
        self.button.clicked.connect(lambda: self.action() if self.action else None)
        inner.addWidget(self.button, 0, Qt.AlignHCenter)
        inner.addStretch(3)
        layout.addWidget(self.empty, 1)
        self.show_message('')

    def show_message(self, text, button='', action=None):
        self.message.setText(text)
        self.action = action
        self.button.setText(button)
        self.button.setVisible(bool(button))
        self.empty.show()

    def mount(self, dialog):
        self.dialog = dialog
        dialog.setWindowModality(Qt.NonModal)
        dialog.finished.connect(lambda _: self.release(dialog))
        dialog.setParent(self, Qt.Widget)
        dialog.setAttribute(Qt.WA_Moved, True)
        dialog.installEventFilter(self)
        self.layout().addWidget(dialog, 1)
        self.empty.hide()
        if hasattr(dialog, 'set_embedded'):
            dialog.set_embedded(True)
        dialog.show()
        self.changed.emit()

    def release(self, dialog):
        if self.dialog is not dialog:
            return
        dialog.removeEventFilter(self)
        self.layout().removeWidget(dialog)
        dialog.hide()
        self.dialog = None
        self.show_message('')
        self.changed.emit()

    def close_dialog(self):
        if self.dialog is not None:
            self.dialog.reject()

    def eventFilter(self, watched, event):
        if (watched is self.dialog and event.type() == QEvent.KeyPress
                and event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter)):
            event.accept()
            return True
        return super().eventFilter(watched, event)
