"""Pages that hold the review dialogs inside the main window."""

from PySide6.QtCore import Qt, QEvent, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget


class TabPage(QWidget):
    """Shows one review dialog, or a message saying what is needed before it can open."""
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
        """Show a dialog as the content of this page."""
        self.dialog = dialog
        dialog.setWindowModality(Qt.NonModal)
        dialog.finished.connect(lambda _: self.release(dialog))
        dialog.setParent(self, Qt.Widget)
        # Without this, QDialog moves itself to the middle of the page when it is shown.
        dialog.setAttribute(Qt.WA_Moved, True)
        dialog.installEventFilter(self)
        self.layout().addWidget(dialog, 1)
        self.empty.hide()
        if hasattr(dialog, 'set_embedded'):
            dialog.set_embedded(True)
        dialog.show()
        self.changed.emit()

    def release(self, dialog):
        """The dialog has finished."""
        if self.dialog is not dialog:
            return
        dialog.removeEventFilter(self)
        self.layout().removeWidget(dialog)
        dialog.hide()
        self.dialog = None
        self.show_message('')
        self.changed.emit()

    def close_dialog(self):
        """Close the dialog from code. QDialog.close() does not emit finished while its tab is hidden, so reject it."""
        if self.dialog is not None:
            self.dialog.reject()

    def eventFilter(self, watched, event):
        # In a tab, Escape must not close the page and Return must not press a button.
        if (watched is self.dialog and event.type() == QEvent.KeyPress
                and event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter)):
            event.accept()
            return True
        return super().eventFilter(watched, event)
