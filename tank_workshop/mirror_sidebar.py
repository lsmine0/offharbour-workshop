"""Blender-style live mirror operator sidebar for scene-backed viewports."""
from copy import deepcopy
import shiboken6
from PySide6.QtCore import QEvent, Qt
from .i18n import tr
from PySide6.QtWidgets import (QFrame, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox,
    QComboBox, QPushButton, QScrollArea, QWidget, QMenu)
from .mirror_transform import build_mirror_candidate, mirror_preview_transforms


class MirrorSidebar(QFrame):
    def __init__(self, viewport, scene_getter, selected_getter, commit_callback,
                 active_getter=None, id_map=None):
        # Never parent a Qt widget to a QOpenGLWidget: children are composited
        # inside the GL surface and their QPainter calls abort with
        # "none_dealloc" when another GL context is current (modal dialogs).
        # Be a sibling of the viewport instead, positioned against the
        # viewport's parent (falling back to the viewport itself only while
        # it is still parentless, e.g. during construction).
        anchor = viewport.parent() if viewport.parent() is not None else viewport
        super().__init__(anchor)
        self.viewport = viewport
        self.scene_getter = scene_getter
        self.selected_getter = selected_getter
        self.commit_callback = commit_callback
        self.active_getter = active_getter
        self.id_map = id_map
        self._source = None
        self._ids = []
        self._active = None
        self._candidate = None
        self.setObjectName('mirror_sidebar')
        self.setStyleSheet('#mirror_sidebar { background:#29313d; color:#eeeeee; border:1px solid #66768a; border-radius:5px; }')
        self.setFrameShape(QFrame.Shape.StyledPanel)
        root = QVBoxLayout(self)
        self.heading = QLabel(tr('MIRROR_2'), self)
        root.addWidget(self.heading)
        scroll = QScrollArea(self); scroll.setWidgetResizable(True)
        content = QWidget(scroll); form = QVBoxLayout(content)
        axes = QHBoxLayout()
        self.axes = {}
        for axis in 'XYZ':
            box = QCheckBox(axis, self); box.setObjectName('mirror_axis_'+axis.lower())
            box.setChecked(axis == 'X'); axes.addWidget(box); self.axes[axis] = box
            box.toggled.connect(self.update_preview)
        form.addWidget(QLabel(tr('MIRROR_AXIS_COMBINABLE'), self)); form.addLayout(axes)
        self.space = QComboBox(self); self.space.setObjectName('mirror_space')
        self.space.addItem(tr('WORLD_COORDINATE_AXIS'), tr('WORLD_2')); self.space.addItem(tr('ACTIVE_OBJECT_LOCAL_AXIS'), tr('LOCAL_2'))
        form.addWidget(self.space)
        self.pivot = QComboBox(self); self.pivot.setObjectName('mirror_pivot')
        for label, value in [('Midpoint of selected object axes', 'median'), ('Active object pivot', 'active'), ('World origin', 'world')]:
            self.pivot.addItem(label, value)
        form.addWidget(self.pivot)
        self.space.currentIndexChanged.connect(self.update_preview)
        self.pivot.currentIndexChanged.connect(self.update_preview)
        self.error = QLabel('', self); self.error.setWordWrap(True); form.addWidget(self.error)
        form.addStretch(); scroll.setWidget(content); root.addWidget(scroll, 1)
        buttons = QHBoxLayout()
        self.apply_button = QPushButton(tr('APPLY_MIRROR'), self); self.apply_button.setObjectName('mirror_apply')
        cancel = QPushButton(tr('CANCEL'), self)
        buttons.addWidget(self.apply_button); buttons.addWidget(cancel); root.addLayout(buttons)
        self.apply_button.clicked.connect(self.apply)
        cancel.clicked.connect(self.cancel)
        self.viewport.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        if watched is self.viewport and event.type() == QEvent.Type.Resize \
                and shiboken6.isValid(self.viewport):
            self._position()
        return super().eventFilter(watched, event)

    def _position(self):
        if not shiboken6.isValid(self.viewport):
            return
        # Sibling of the viewport: coordinates are in the shared parent's
        # space, so offset by the viewport's position when the sidebar was
        # not parented to the viewport itself.
        offset = self.viewport.pos() if self.parent() is not self.viewport \
            else type(self.viewport.pos())(0, 0)
        self.setGeometry(max(0, self.viewport.width()-278) + offset.x(), 140 + offset.y(),
                         min(270, self.viewport.width()), max(150, self.viewport.height()-148))
        self.raise_()

    def context_menu(self, global_pos):
        if not shiboken6.isValid(self.viewport) or not self.selected_getter():
            return
        menu = QMenu(self.viewport)
        menu.addAction('Mirror…').triggered.connect(self.open_for_selection)
        menu.exec(global_pos)

    def open_for_selection(self):
        self.cancel()
        self._source = self.scene_getter()
        self._snapshot_nodes = deepcopy(self._source.nodes)
        self._snapshot_settings = deepcopy(self._source.settings)
        self._ids = list(dict.fromkeys(self.selected_getter()))
        if not self._ids:
            return False
        self._active = self.active_getter() if self.active_getter else self._ids[-1]
        if self._active not in self._source.nodes:
            self._active = self._ids[-1]
        self.heading.setText('Mirror · %d selected objects' % len(self._ids))
        self.show(); self._position(); self.update_preview()
        return True

    def update_preview(self, *args):
        if self._source is None or not shiboken6.isValid(self.viewport):
            return
        self._candidate = None
        try:
            source = self.scene_getter()
            if source is not self._source:
                raise ValueError('Project has switched; please reopen the mirror sidebar.')
            if source.nodes != self._snapshot_nodes or source.settings != self._snapshot_settings:
                raise ValueError('Model has been modified; please reopen the mirror sidebar.')
            chosen = [axis for axis, box in self.axes.items() if box.isChecked()]
            candidate = build_mirror_candidate(source, self._ids, chosen,
                pivot=self.pivot.currentData(), active_id=self._active, space=self.space.currentData())
            transforms = mirror_preview_transforms(source, candidate)
            if self.id_map:
                mapping = self.id_map()
                mapped = {}
                for uid, delta in transforms.items():
                    targets = mapping.get(uid, [])
                    if isinstance(targets, str):
                        targets = [targets]
                    for target in targets:
                        mapped[target] = delta
                transforms = mapped
            self.viewport.set_preview_transforms(transforms)
            self._candidate = candidate
            self.apply_button.setEnabled(bool(chosen))
            self.error.setText(tr('PREVIEW_NOT_YET_WRITTEN_TO_PROJECT_APPLY_AFTER_CHECKING_THE_2'))
            return True
        except (ValueError, KeyError, TypeError) as exc:
            if shiboken6.isValid(self.viewport):
                self.viewport.set_preview_transforms({})
            self.error.setText(str(exc)); self.apply_button.setEnabled(False)
            return False

    def apply(self):
        if not shiboken6.isValid(self.viewport):
            return False
        if not self.update_preview() or self._candidate is None:
            return False
        if not any(box.isChecked() for box in self.axes.values()):
            return False
        self.viewport.set_preview_transforms({})
        try:
            self.commit_callback(self._candidate)
        except (ValueError, KeyError, TypeError) as exc:
            self.error.setText(str(exc))
            return False
        self._source = None; self._candidate = None; self.hide()
        return True

    def cancel(self):
        if shiboken6.isValid(self.viewport):
            self.viewport.set_preview_transforms({})
        self._source = None; self._candidate = None
        self.hide()
