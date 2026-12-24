"""Async progress reporting for heavy asset loading and export.

Heavy work (part import, export) runs in a ``QThread`` worker so the GUI /
render thread never stalls.  The worker emits ``progress`` signals which are
delivered on the GUI thread, and a ``ProgressDialog`` shows a bar plus a status
label.  Results and errors are delivered back through signals, so callers never
block the event loop.
"""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout

from .i18n import tr


class ProgressWorker(QThread):
    """Run ``work(progress_cb)`` in a background thread.

    ``progress_cb(value, message)`` reports a 0..100 percent and an optional
    status message.  ``finished_ok`` carries the return value of ``work``;
    ``finished_err`` carries the exception text.
    """

    progress = Signal(int, str)
    finished_ok = Signal(object)
    finished_err = Signal(object)  # the exception object, re-raised on the GUI thread

    def __init__(self, work, parent=None):
        super().__init__(parent)
        self._work = work

    def run(self):
        def progress(value, message=''):
            self.progress.emit(max(0, min(100, int(value))), str(message))

        try:
            result = self._work(progress)
        except Exception as exc:  # deliver the exception object on the GUI thread
            self.finished_err.emit(exc)
            return
        self.finished_ok.emit(result)


class ProgressDialog(QDialog):
    """Modeless dialog with a progress bar and a status label."""

    def __init__(self, parent=None, title=None):
        super().__init__(parent)
        self.setObjectName('progress_dialog')
        self.setModal(False)
        self.setWindowTitle(title or tr('MSG_LOADING'))
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        self.label = QLabel(self)
        self.label.setObjectName('progress_label')
        layout.addWidget(self.label)
        self.bar = QProgressBar(self)
        self.bar.setObjectName('progress_bar')
        self.bar.setRange(0, 0)  # busy/indeterminate until progress is reported
        layout.addWidget(self.bar)

    def set_progress(self, value, message=''):
        if self.bar.maximum() == 0:
            self.bar.setRange(0, 100)  # switch from busy to determinate
        self.bar.setValue(value)
        if message:
            self.label.setText(message)


def run_blocking_with_progress(parent, title, work):
    """Run ``work(progress_cb)`` in a worker thread but keep the GUI responsive.

    A local ``QEventLoop`` processes events (so the progress dialog updates and
    the render thread never stalls) until the worker finishes, then the result
    is returned synchronously.  Exceptions are re-raised with their original
    type so existing ``except`` clauses keep working.
    """
    from PySide6.QtCore import QEventLoop
    dialog = ProgressDialog(parent, title)
    worker = ProgressWorker(work, parent)
    loop = QEventLoop()
    outcome = {}

    def _progress(value, message):
        dialog.set_progress(value, message)

    def _ok(result):
        outcome['ok'] = result
        loop.quit()

    def _err(exc):
        outcome['err'] = exc
        loop.quit()

    worker.progress.connect(_progress)
    worker.finished_ok.connect(_ok)
    worker.finished_err.connect(_err)
    dialog.show()
    worker.start()
    loop.exec()
    dialog.hide()
    worker.wait()
    if 'err' in outcome:
        raise outcome['err']
    return outcome.get('ok')


def run_async_with_progress(parent, title, work, on_done, on_error=None):
    """Run ``work(progress_cb)`` in a worker thread with a progress dialog.

    ``on_done(result)`` and ``on_error(message)`` are invoked on the GUI thread.
    The worker and dialog are kept alive on the parent until completion.
    """
    dialog = ProgressDialog(parent, title)
    worker = ProgressWorker(work, parent)
    dialog.setAttribute(108)  # WA_DeleteOnClose is not needed; we hide instead

    def _progress(value, message):
        dialog.set_progress(value, message)

    def _ok(result):
        dialog.hide()
        if on_done:
            on_done(result)

    def _err(message):
        dialog.hide()
        if on_error:
            on_error(message)

    worker.progress.connect(_progress)
    worker.finished_ok.connect(_ok)
    worker.finished_err.connect(_err)
    # Keep references so they are not garbage-collected mid-run.
    parent._async_progress = (dialog, worker)
    dialog.show()
    worker.start()
    return dialog, worker
