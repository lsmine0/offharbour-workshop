"""Draggable, clickable Y-up orientation gizmo for the shared viewport."""
import numpy as np
from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget
import shiboken6
from .i18n import tr


class AxisNavigator(QWidget):
    def __init__(self, viewport):
        super().__init__(viewport)
        self.viewport = viewport
        self.setObjectName('viewport_axis_navigator')
        # NOTE: this widget is reparented to the Viewport's *parent* (see
        # Viewport._layout_navigation), never left as a child of the
        # QOpenGLWidget.  A QWidget parented to a QOpenGLWidget is composited
        # inside the GL surface, and repainting it while another GL widget's
        # context is current (e.g. during a modal dialog's event loop)
        # corrupts the refcount and aborts with "none_dealloc".
        self.setFixedSize(88, 88)
        self.setToolTip(tr('DRAG_TO_ORBIT_VIEW_CLICK_X_Y_Z_ENDPOINTS_TO_SWITCH_TO_PRECIS_2'))
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._press = self._last = None
        self._dragged = False

    def handles(self):
        # A queued paint/mouse event can arrive after Qt deleted this widget
        # or its viewport (e.g. the modal part wizard creates a second
        # Viewport).  Calling a method on a dead shiboken wrapper corrupts
        # the refcount and aborts with "none_dealloc"; bail out instead.
        if not shiboken6.isValid(self) or not shiboken6.isValid(getattr(self, 'viewport', None)):
            return []
        _, forward, right, up = self.viewport.camera_basis()
        result = []
        for axis, name, opposite, color in [('X', 'right', 'left', '#e96b72'),
                                           ('Y', 'top', 'bottom', '#83c85a'),
                                           ('Z', 'front', 'back', '#669fea')]:
            vector = np.eye(3)['XYZ'.index(axis)]
            for sign, view in ((1, name), (-1, opposite)):
                offset = vector * sign
                point = QPointF(44 + float(offset @ right) * 29, 44 - float(offset @ up) * 29)
                result.append((float(offset @ -forward), point, axis if sign == 1 else '−'+axis, view, color))
        return sorted(result, key=lambda item: item[0])

    def paintEvent(self, event):
        if not shiboken6.isValid(self):
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(30, 36, 45, 175)); painter.drawEllipse(QPointF(44,44), 42,42)
            for depth, point, text, view, color in self.handles():
                shade = QColor(color)
                if depth < 0:
                    shade = shade.darker(150)
                painter.setPen(QPen(shade, 2)); painter.drawLine(QPointF(44,44), point)
                painter.setBrush(shade); painter.drawEllipse(point, 9,9)
                painter.setPen(QColor('#151b22'))
                painter.drawText(int(point.x()-10), int(point.y()-10), 20,20, Qt.AlignmentFlag.AlignCenter, text)
        finally:
            painter.end()

    def mousePressEvent(self, event):
        if not shiboken6.isValid(self):
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = self._last = event.position()
            self._dragged = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        if not shiboken6.isValid(self):
            return
        if self._last is None:
            return
        if not shiboken6.isValid(getattr(self, 'viewport', None)):
            return
        if (event.position()-self._press).manhattanLength() > 3:
            self._dragged = True
        if self._dragged:
            delta = event.position()-self._last
            self.viewport.orbit_camera(yaw=-delta.x()*.6, pitch=delta.y()*.6)
            self.update()
        self._last = event.position()
        event.accept()

    def mouseReleaseEvent(self, event):
        if not shiboken6.isValid(self):
            return
        if event.button() != Qt.MouseButton.LeftButton or self._last is None:
            return
        if not shiboken6.isValid(getattr(self, 'viewport', None)):
            self._press = self._last = None
            return
        if not self._dragged:
            hits = [item for item in self.handles() if (item[1]-event.position()).manhattanLength() <= 16]
            if hits:
                self.viewport.set_axis_view(hits[-1][3])
        self._press = self._last = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.viewport.setFocus()
        self.update()
        event.accept()
