"""Detached procedural sail preview; original scene mesh arrays remain immutable."""
from copy import deepcopy
import time
import numpy as np
import shiboken6
from PySide6.QtCore import Qt, QTimer
from .i18n import tr
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QWidget, QLabel, QPushButton, QListWidget, QListWidgetItem, QSlider,
    QDoubleSpinBox, QCheckBox, QDialogButtonBox)
from .viewport import Viewport
from .sail_cloth import SailBinding, SailCloth, SailClothConfig
from .sail_animation import SailTransition


def scene_preview_items(scene):
    items = []
    for uid, node in scene.nodes.items():
        visible, parent = node.visible, node.parent
        while parent:
            visible = visible and scene.nodes[parent].visible
            parent = scene.nodes[parent].parent
        item = {'id': uid, 'matrix': scene.world_matrix(uid), 'visible': visible,
                'empty': not node.mesh_id}
        if node.mesh_id:
            mesh = scene.meshes[node.mesh_id]
            mat = scene.materials.get(mesh.material)
            texture = node.settings.get('preview_texture') or getattr(mat, 'diffuse_map', '')
            item.update(positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs,
                indices=mesh.indices, color=getattr(mat, 'diffuse', (.65,.67,.59)),
                texture=str(texture) if texture else None,
                alpha_cutoff=node.settings.get('alpha_cutoff', .1),
                material_maps=node.settings.get('material_maps', {}),
                material_settings=node.settings.get('material_settings', {}),
                source_model=node.settings.get('source_model', ''),
                collision=node.role in ('collision','physics','trigger'))
        items.append(item)
    return items


class SailPreviewDialog(QDialog):
    def __init__(self, owner, *, scene=None, auto_play=True):
        super().__init__(owner)
        self.owner = owner
        self.scene = scene if scene is not None else owner.scene
        self.config = deepcopy(self.scene.settings.get('sail_cloth', {}))
        self.config.setdefault('schema', 'tank_workshop.sail_cloth.v1')
        self.config.setdefault('bindings', {})
        self.bindings, self.models, self.sail_progress = {}, {}, {}
        self.wind_time = 0.0
        self.playing = bool(auto_play)
        self.target_progress = None
        self._transition = None
        self._transition_elapsed = 0.0
        self._transition_seed = int(self.config.get('animation_seed', 0))
        self._last_tick = time.monotonic()
        self.setObjectName('sail_preview_dialog')
        preview_revision = int(self.config.get('preview_revision', 2))
        title = 'Staggered ease retraction preview' if preview_revision >= 5 else 'Strong wind billow preview'
        self.setWindowTitle('Ship sail · {} v{}'.format(title, preview_revision))
        self.resize(1360, 860)
        layout = QVBoxLayout(self)
        note = QLabel(tr('EACH_SAIL_TOP_EDGE_FIXED_UNFURL_DOWNWARD_FURL_UPWARD_PREVIEW_2'), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        body = QHBoxLayout(); layout.addLayout(body, 1)
        panel = QWidget(self); panel.setMaximumWidth(340)
        controls = QVBoxLayout(panel); body.addWidget(panel)
        self.sail_list = QListWidget(self)
        self.sail_list.setObjectName('sail_binding_list')
        controls.addWidget(self.sail_list, 1)
        self.selected_only = QCheckBox(tr('ADJUST_SELECTED_SAIL_ONLY_2'), self)
        controls.addWidget(self.selected_only)
        row = QHBoxLayout(); controls.addLayout(row)
        self.deploy_button = QPushButton(tr('UNFURL_2'), self)
        self.furl_button = QPushButton(tr('FURL_2'), self)
        self.deploy_button.clicked.connect(lambda: self.animate_to(1.0))
        self.furl_button.clicked.connect(lambda: self.animate_to(0.0))
        row.addWidget(self.deploy_button); row.addWidget(self.furl_button)
        self.pause_button = QPushButton(tr('PAUSE'), self)
        self.pause_button.clicked.connect(self.toggle_play)
        controls.addWidget(self.pause_button)
        self.loop = QCheckBox(tr('PING_PONG_RETRACTION_LOOP_2'), self)
        self.loop.setChecked(bool(self.config.get('loop', False)))
        self.loop.toggled.connect(self._loop_changed)
        controls.addWidget(self.loop)
        self.natural_stagger = QCheckBox(tr('NATURAL_STAGGER_2'), self)
        self.natural_stagger.setChecked(bool(self.config.get('natural_stagger', True)))
        controls.addWidget(self.natural_stagger)
        self.progress_label = QLabel(self)
        controls.addWidget(self.progress_label)
        self.progress_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.progress_slider.setObjectName('sail_deploy_progress')
        self.progress_slider.setRange(0, 1000)
        self.progress_slider.valueChanged.connect(lambda value: self._manual_progress(value / 1000.0))
        controls.addWidget(self.progress_slider)
        form = QFormLayout(); controls.addLayout(form)
        self.duration = QDoubleSpinBox(self)
        self.duration.setObjectName('sail_deploy_duration')
        self.duration.setRange(.2, 60); self.duration.setSuffix(' s')
        self.duration.setValue(float(self.config.get('duration_s', 4.0)))
        form.addRow('Unfurl time', self.duration)
        self.furl_duration = QDoubleSpinBox(self)
        self.furl_duration.setObjectName('sail_furl_duration')
        self.furl_duration.setRange(.2, 120); self.furl_duration.setSuffix(' s')
        self.furl_duration.setValue(float(self.config.get('furl_duration_s', self.duration.value() * 1.6)))
        form.addRow('Furl time', self.furl_duration)
        self.wind_strength = QDoubleSpinBox(self)
        self.wind_strength.setRange(0, 30); self.wind_strength.setSuffix(' m/s')
        self.wind_strength.setValue(float(self.config.get('wind_strength', 6.0)))
        self.wind_strength.valueChanged.connect(lambda value: self.render_frame())
        form.addRow('Wind force', self.wind_strength)
        self.billow_strength = QDoubleSpinBox(self)
        self.billow_strength.setObjectName('sail_billow_ratio')
        self.billow_strength.setRange(0, 1.5)
        self.billow_strength.setSingleStep(.05)
        self.billow_strength.setSuffix(' ratio')
        self.billow_strength.setValue(float(self.config.get('billow_ratio', .65)))
        self.billow_strength.valueChanged.connect(lambda value: self._billow_changed(value))
        form.addRow('Sail billow', self.billow_strength)
        self.status = QLabel(self); self.status.setWordWrap(True)
        controls.addWidget(self.status)
        focus = QPushButton(tr('FOCUS_SELECTED_SAIL_2'), self)
        focus.clicked.connect(self.focus_selected); controls.addWidget(focus)
        whole = QPushButton(tr('VIEW_WHOLE_SHIP_2'), self)
        whole.clicked.connect(lambda: self.viewport.frame_all()); controls.addWidget(whole)
        self.viewport = Viewport(self)
        self.viewport.setObjectName('sail_preview_viewport')
        self.viewport.gizmo_enabled = False
        self.viewport.picked.connect(self._picked)
        body.addWidget(self.viewport, 1)
        self.items = scene_preview_items(self.scene)
        self._items_by_id = {item['id']: item for item in self.items}
        errors = []
        for uid, spec in self.config['bindings'].items():
            node = self.scene.nodes.get(uid)
            if node is None or not node.mesh_id or uid not in self._items_by_id:
                errors.append(str(uid) + ': object does not exist'); continue
            try:
                mesh = self.scene.meshes[node.mesh_id]
                matrix = self.scene.world_matrix(uid)
                positions = np.asarray(mesh.positions, dtype=float)
                world = positions @ matrix[:3,:3].T + matrix[:3,3]
                anchor_indices = spec.get('top_anchor_indices')
                anchor_mask = None
                if anchor_indices is not None:
                    anchor_mask = np.zeros(len(world), dtype=bool)
                    anchor_mask[np.asarray(anchor_indices, dtype=int)] = True
                binding = SailBinding.from_mesh(uid, world, np.asarray(mesh.indices).reshape(-1,3),
                    top_anchor_mask=anchor_mask, uvs=mesh.uvs, sail_kind=spec.get('kind'))
                self.bindings[uid] = binding
                self.models[uid] = SailCloth(binding, SailClothConfig(billow_ratio=float(self.config.get('billow_ratio', .65))))
                self.sail_progress[uid] = float(spec.get('progress', self.config.get('progress', 1.0)))
                item = QListWidgetItem(spec.get('name', node.name), self.sail_list)
                item.setData(Qt.ItemDataRole.UserRole, uid)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if spec.get('enabled', True) else Qt.CheckState.Unchecked)
            except Exception as exc:
                errors.append(node.name + ': ' + str(exc))
        self.errors = errors
        self.sail_list.itemChanged.connect(lambda item: self.render_frame())
        self.sail_list.currentItemChanged.connect(self._selection_changed)
        if self.sail_list.count(): self.sail_list.setCurrentRow(0)
        self.progress = float(np.clip(self.config.get('progress', 1.0), 0, 1))
        self.set_progress(self.progress, update_sails=False)
        self.viewport.frame_all()
        buttons = QDialogButtonBox(self)
        save = buttons.addButton('Apply sail settings to current project', QDialogButtonBox.ButtonRole.ApplyRole)
        save.setObjectName('sail_save_settings')
        save.clicked.connect(self.save_settings)
        close = buttons.addButton('Close preview', QDialogButtonBox.ButtonRole.RejectRole)
        close.clicked.connect(self.reject)
        layout.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._sync_pause_text()

    def enabled_ids(self):
        return [self.sail_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.sail_list.count())
                if self.sail_list.item(i).checkState() == Qt.CheckState.Checked]

    def affected_ids(self):
        ids = self.enabled_ids()
        current = self.sail_list.currentItem()
        if self.selected_only.isChecked():
            uid = current.data(Qt.ItemDataRole.UserRole) if current else None
            return [uid] if uid in ids else []
        return ids

    def _billow_changed(self, value):
        ratio = float(np.clip(value, 0.0, 1.5))
        for uid, binding in self.bindings.items():
            self.models[uid] = SailCloth(binding, SailClothConfig(billow_ratio=ratio))
        self.render_frame()

    def _set_progress_display(self):
        values = list(self.sail_progress.values())
        self.progress = float(np.mean(values)) if values else 1.0
        self.progress_slider.blockSignals(True)
        self.progress_slider.setValue(round(self.progress * 1000))
        self.progress_slider.blockSignals(False)
        self.progress_label.setText('Unfurl rate {:.1f}% (0 furled / 100 down)'.format(self.progress * 100))

    def _manual_progress(self, value):
        self.target_progress = None
        self._transition = None
        self._transition_elapsed = 0.0
        self.set_progress(value, update_sails=True)

    def set_progress(self, value, *, update_sails=True):
        self.progress = float(np.clip(value, 0.0, 1.0))
        if update_sails:
            for uid in self.affected_ids(): self.sail_progress[uid] = self.progress
        self._set_progress_display()
        self.render_frame()

    def animate_to(self, value):
        target = float(np.clip(value, 0.0, 1.0))
        ids = self.affected_ids()
        if not ids:
            return
        starts = {uid: self.sail_progress[uid] for uid in ids}
        self._transition_seed += 1
        transition_duration = self.duration.value() if target >= self.progress else self.furl_duration.value()
        self._transition = SailTransition(starts, target, transition_duration,
            stagger=self.natural_stagger.isChecked(), seed=self._transition_seed)
        self._transition_elapsed = 0.0
        self.target_progress = target
        self.playing = True
        self._last_tick = time.monotonic()
        self._sync_pause_text()
        self._tick_transition(0.0)

    def _loop_changed(self, checked):
        if checked and self._transition is None:
            self.animate_to(0.0 if self.progress >= .5 else 1.0)

    def toggle_play(self):
        self.playing = not self.playing
        self._last_tick = time.monotonic()
        self._sync_pause_text()

    def _sync_pause_text(self):
        self.pause_button.setText('Pause (wind and retraction)' if self.playing else 'Resume (wind and retraction)')

    def _tick_transition(self, dt):
        if not shiboken6.isValid(self):
            return
        if self._transition is None:
            return
        self._transition_elapsed += dt
        values = self._transition.sample(self._transition_elapsed)
        self.sail_progress.update(values)
        self._set_progress_display()
        if self._transition.finished(self._transition_elapsed):
            target = self._transition.target
            self._transition = None
            self.target_progress = None
            if self.loop.isChecked():
                self.animate_to(1.0 - target)
        self.render_frame()

    def _tick(self):
        if not shiboken6.isValid(self):
            return
        now = time.monotonic(); dt = min(max(now - self._last_tick, 0), .1)
        self._last_tick = now
        if not self.playing: return
        self.wind_time += dt
        if self._transition is not None:
            self._tick_transition(dt)
        else:
            self.render_frame()

    def render_frame(self):
        enabled = set(self.enabled_ids())
        for uid, model in self.models.items():
            item = self._items_by_id[uid]
            if uid not in enabled:
                node = self.scene.nodes[uid]; mesh = self.scene.meshes[node.mesh_id]
                item.update(positions=mesh.positions, normals=mesh.normals, matrix=self.scene.world_matrix(uid))
                continue
            frame = model.sample(self.wind_time, progress=self.sail_progress[uid], wind=(0,0,self.wind_strength.value()))
            item.update(positions=frame.positions, normals=frame.normals, matrix=np.eye(4))
        self.viewport._outline_cache.clear()
        self.viewport.set_items(self.items)
        self.status.setText('Bound {} sails · enabled {} sails\nSimplified procedural cloth, workshop preview only.{}'.format(
            len(self.bindings), len(enabled), '\n' + '\n'.join(self.errors) if self.errors else ''))

    def _selection_changed(self, current, previous=None):
        uid = current.data(Qt.ItemDataRole.UserRole) if current else None
        self.viewport.selected = {uid} if uid else set()
        self.viewport.active = uid
        self.viewport.update()

    def _picked(self, uid):
        for i in range(self.sail_list.count()):
            if self.sail_list.item(i).data(Qt.ItemDataRole.UserRole) == uid:
                self.sail_list.setCurrentRow(i); break

    def focus_selected(self):
        current = self.sail_list.currentItem()
        if current:
            uid = current.data(Qt.ItemDataRole.UserRole)
            self.viewport.frame_all([self._items_by_id[uid]])

    def save_settings(self):
        config = deepcopy(self.config)
        config.update(schema='tank_workshop.sail_cloth.v1', progress=self.progress,
            duration_s=self.duration.value(), furl_duration_s=self.furl_duration.value(),
            wind_strength=self.wind_strength.value(),
            billow_ratio=self.billow_strength.value(), loop=self.loop.isChecked(),
            natural_stagger=self.natural_stagger.isChecked(), animation_seed=self._transition_seed)
        enabled = set(self.enabled_ids())
        config['bindings'] = {uid: dict(config['bindings'].get(uid, {}),
            enabled=uid in enabled, progress=self.sail_progress[uid]) for uid in self.bindings}
        if hasattr(self.owner, 'snapshot'): self.owner.snapshot()
        self.scene.settings['sail_cloth'] = config
        if hasattr(self.owner, 'refresh'): self.owner.refresh()
        self.status.setText(tr('SAIL_SETTINGS_APPLIED_USE_SAVE_PROJECT_IN_THE_WORKSHOP_TO_WR_2'))

    def done(self, result):
        if hasattr(self, 'timer'): self.timer.stop()
        super().done(result)


def run_sail_preview(owner, *, auto_play=True):
    dialog = SailPreviewDialog(owner, auto_play=auto_play)
    owner._sail_preview_dialog = dialog
    return dialog.exec()
