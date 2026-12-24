"""Workaround for a shiboken 6.12.0 refcount bug on Python < 3.12.

Void-returning bound methods (``QWidget.update``, ``QPainter.drawEllipse``,
``setText``, ...) return a borrowed reference to ``Py_None`` instead of a
new one, so every call decrements ``None``'s refcount by one.  After roughly
5000 such calls the refcount reaches zero and CPython aborts with
``none_dealloc``.  Python 3.12+ makes ``None`` immortal, so this only
affects 3.10 / 3.11.

The drag handlers call ``update()`` on every mouse move and the gizmo
repaints with many ``QPainter`` calls, so a long drag exhausts the budget
and aborts mid-gesture.  Give ``Py_None`` a large refcount headroom by
bumping its ``ob_refcnt`` directly; this is a permanent incref with no
matching decref, so it cannot be undone at shutdown.  ``PyObject``'s
first field is ``ob_refcnt`` (a ``Py_ssize_t``) on every supported CPython.
"""
import ctypes as _ctypes
import sys as _sys

# Sized so the app cannot exhaust it: a modal drag calls selection() on
# every mouse move, which makes ~1 borrowed-None decref per tree item
# plus ~50 widget setters -- tens of thousands per second.  1e9 is
# ~18 hours of continuous dragging, and Py_ssize_t holds it easily.
_BUDGET = 1_000_000_000


def install():
    if _sys.version_info >= (3, 12):
        return  # None is immortal; the borrowed-None decref is harmless.
    try:
        _ptr = _ctypes.cast(id(None), _ctypes.POINTER(_ctypes.c_ssize_t))
        _ptr.contents.value += _BUDGET
    except Exception:
        pass  # Best effort: without the bump the app still works for a while.


install()
