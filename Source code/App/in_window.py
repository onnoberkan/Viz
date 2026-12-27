"""Messages, questions and progress, shown in a strip across the top of the main window instead of in pop-ups."""

from PySide6.QtCore import QEvent, QEventLoop, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)
from shiboken6 import isValid


class Strip(QWidget):
    """Covers the main window until it is answered. Like a modal dialog, it stops everything behind it from changing."""

    def __init__(self, window, title, text='', choices=(), default=0, escape=0, body=None):
        super().__init__(window)
        self.setObjectName('cover')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.default, self.escape, self.answer = default, escape, None
        self.loop = QEventLoop()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QFrame()
        panel.setObjectName('strip')
        outer.addWidget(panel)
        outer.addStretch(1)
        top = QHBoxLayout(panel)
        top.setContentsMargins(20, 14, 20, 14)
        top.setSpacing(8)
        layout = QVBoxLayout()
        layout.setSpacing(6)
        top.addLayout(layout, 1)
        self.title = QLabel(title)
        self.title.setObjectName('title')
        layout.addWidget(self.title)
        self.text = QLabel(text)
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.PlainText)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text.setVisible(bool(text))
        layout.addWidget(self.text)
        if body is not None:
            layout.addWidget(body)
        top.addSpacing(16)
        self.buttons = []
        for index, choice in enumerate(choices):
            button = QPushButton(choice)
            button.setAutoDefault(True)
            if index == default:
                button.setObjectName('primary')
            button.clicked.connect(lambda _=False, index=index: self.finish(index))
            top.addWidget(button, 0, Qt.AlignVCenter)
            self.buttons.append(button)

    def finish(self, answer):
        if self.answer is None:
            self.answer = answer
            self.loop.quit()

    def run(self):
        window = self.parentWidget()
        focus = QApplication.focusWidget()
        # Disabled menu actions also disable their shortcuts.
        actions = [action for action in window.findChildren(QAction) if action.isEnabled()]
        content = window.centralWidget()
        was_enabled = content.isEnabled()
        for action in actions:
            action.setEnabled(False)
        content.setEnabled(False)
        window.installEventFilter(self)
        window.strips = getattr(window, 'strips', 0) + 1
        self.setGeometry(window.rect())
        self.show()
        self.raise_()
        (self.buttons[self.default] if self.buttons else self).setFocus()
        try:
            if self.answer is None:
                self.loop.exec()
        finally:
            window.strips -= 1
            window.removeEventFilter(self)
            content.setEnabled(was_enabled)
            for action in actions:
                if isValid(action):
                    action.setEnabled(True)
            self.hide()
            self.deleteLater()
            if focus is not None and isValid(focus) and focus.isVisible():
                focus.setFocus()
        return self.answer

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize:
            self.setGeometry(watched.rect())
        return False

    def keyPressEvent(self, event):
        if self.buttons and event.key() == Qt.Key_Escape:
            self.finish(self.escape)
        elif self.buttons and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.finish(self.default)
        event.accept()


def main_window(parent):
    """The open main window that holds this widget, or None before it is on screen."""
    window = parent.window() if parent is not None else None
    return window if isinstance(window, QMainWindow) and window.isVisible() else None


def busy(window):
    return getattr(window, 'strips', 0) > 0


def ask(parent, title, text, choices=('OK',), default=0, escape=0, details=''):
    """Show a message and return the index of the button that was clicked."""
    window = main_window(parent)
    if window is None:
        box = QMessageBox(QMessageBox.Warning, title, text, parent=parent)
        buttons = [box.addButton(choice, QMessageBox.AcceptRole) for choice in choices]
        box.setDefaultButton(buttons[default])
        box.setEscapeButton(buttons[escape])
        box.exec()
        return buttons.index(box.clickedButton())
    body = None
    if details:
        body = QPlainTextEdit(details)
        body.setReadOnly(True)
        body.setFixedHeight(220)
    return Strip(window, title, text, choices, default, escape, body).run()


def warn(parent, title, text):
    ask(parent, title, text)


def choose(parent, title, text, items, index=0):
    """Pick one item from a list. None if cancelled."""
    menu = QComboBox()
    menu.addItems(items)
    menu.setCurrentIndex(index)
    answer = Strip(main_window(parent), title, text, ('Open', 'Cancel'), 0, 1, menu).run()
    return menu.currentText() if answer == 0 else None


def run_dialog(dialog, parent):
    """Run a dialog inside the strip until it finishes, as exec() would in its own window."""
    window = main_window(parent)
    if window is None:
        return dialog.exec()
    dialog.setWindowFlags(Qt.Widget)
    dialog.setAttribute(Qt.WA_Moved, True)  # The strip places it, not QDialog.
    strip = Strip(window, dialog.windowTitle(), body=dialog)
    dialog.finished.connect(strip.finish)
    dialog.show()
    result = strip.run()
    dialog.setParent(None)
    return result
