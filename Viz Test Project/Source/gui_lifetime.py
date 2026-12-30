"""Keep Python's cyclic cleanup of Qt wrappers on the GUI thread."""
import gc

from PySide6.QtCore import QCoreApplication, QEvent, QThread, QThreadPool
from PySide6.QtWidgets import QApplication


def install_gui_garbage_collection():
    """Install once per application, before starting any background tasks.

    Automatic cyclic GC may run on whichever Python thread allocates objects.
    Widget/menu cycles must instead be collected on Qt's GUI thread. Use
    pyqtgraph's maintained timer collector; normal reference counting continues.
    Keep it on the application, so closing a Viewer cannot drop this protection
    while another window or a background calculation is still alive.
    """
    app=QApplication.instance()
    if app is None or QThread.currentThread()!=app.thread():
        raise RuntimeError('Install GUI garbage collection on the application GUI thread.')
    collector=getattr(app,'_viz_gui_garbage_collector',None)
    if collector is None:
        from pyqtgraph.util.garbage_collector import GarbageCollector
        collector=GarbageCollector(interval=1.)
        collector.timer.setParent(app)
        app._viz_gui_garbage_collector=collector
    return collector

def shutdown_gui_application(app, window=None):
    """Destroy the widget tree before PySide's interpreter-exit cleanup."""
    collector = getattr(app, '_viz_gui_garbage_collector', None)
    if collector is not None:
        collector.timer.stop()
    try:
        if window is not None:
            window.close()
            window.shutdown()
        pool = QThreadPool.globalInstance()
        pool.clear()
        pool.waitForDone()
        if window is not None:
            window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        gc.collect()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    finally:
        app.shutdown()
