"""Detached bilateral landing-gear mirror and local-axis deployment preview."""
import math
import shiboken6
from PySide6.QtCore import Qt, QElapsedTimer, QTimer
from .i18n import tr
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QSlider,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
import numpy as np
from .viewport import Viewport
from .landing_gear import prepare_landing_gear, preview_matrices, validate_landing_gear, calibrate_landing_gear, enable_gear_sequence, assembly_progress, sequence_duration


class LandingGearTestDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.host = parent
        existing = parent.scene.settings.get('fixed_wing', {}).get('landing_gear')
        from .core import compose
        changed = bool(existing) and any(
            a['pivot_id'] in parent.scene.nodes and not np.allclose(
                compose(parent.scene.nodes[a['pivot_id']]),a['base_local_matrix'],atol=1e-7)
            for a in existing['assemblies'])
        self.scene = calibrate_landing_gear(parent.scene) if changed else prepare_landing_gear(parent.scene)
        from .front_landing_gear import prepare_front_gear
        had_front = bool(existing and existing.get('front'))
        self.scene = prepare_front_gear(self.scene)
        sequence_changed = enable_gear_sequence(self.scene)
        self.registry = validate_landing_gear(self.scene)
        self.manual = any(a.get('motion_kind') == 'manual_pose' for a in self.registry['assemblies'])
        self.has_front = bool(self.registry.get('front'))
        self.assemblies = self.registry['assemblies'] + self.registry.get('front', {}).get('assemblies', [])
        self.pending = not bool(existing) or changed or sequence_changed or (self.has_front and not had_front)
        self.base_world = {uid:self.scene.world_matrix(uid) for uid in self.scene.nodes}
        self.pivot_ids = {a['pivot_id'] for a in self.assemblies}
        self.member_ids = {uid for a in self.assemblies for uid in a['members']}
        self.fraction = 0.
        self.setWindowTitle('Fixed-wing · front/rear landing gear synchronized retraction test' if self.has_front else 'Fixed-wing · rear landing gear mirror and retraction test')
        self.resize(1400, 880)
        root = QVBoxLayout(self)
        root.addWidget(QLabel(tr('THE_COVER_MOVES_FIRST_THE_MAIN_STRUT_STARTS_WHEN_ACTUALLY_OP_2')))
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.viewport = Viewport(self)
        self.viewport.gizmo_enabled = False
        self.viewport.selection_locked = True
        self.viewport.yaw = 30.; self.viewport.pitch = -20.
        splitter.addWidget(self.viewport)
        panel = QWidget(); side = QVBoxLayout(panel)
        self.status = QLabel(); self.status.setWordWrap(True); side.addWidget(self.status)
        self.table = QTableWidget(len(self.assemblies), 4)
        self.table.setHorizontalHeaderLabels(['Side', 'Part', 'Pivot', 'Current angle'])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for row, assembly in enumerate(self.assemblies):
            pivot = self.scene.nodes[assembly['pivot_id']]
            values = ['Left' if assembly['side']=='l' else 'Right' if assembly['side']=='r' else 'Front-center', assembly['label'], 'Manual attitude' if assembly.get('motion_kind')=='manual_pose' else 'Local '+assembly.get('axis','Z'), '0°']
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(pivot.name + '\nCoordinates: ' + ', '.join(f'{v:.6f}' for v in self.base_world[pivot.uuid][:3,3]))
                self.table.setItem(row,col,item)
        self.table.resizeColumnsToContents(); side.addWidget(self.table)
        self.progress_label = QLabel(tr('RETRACTED_0')); side.addWidget(self.progress_label)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0,1000)
        self.slider.valueChanged.connect(self.update_preview)
        self.slider.sliderPressed.connect(self.pause)
        side.addWidget(self.slider)
        row = QHBoxLayout()
        self.retract_button = QPushButton(tr('RETRACTED_0_2'))
        self.deploy_button = QPushButton('Down · manual attitude' if self.manual else 'Down · 90°')
        self.retract_button.clicked.connect(lambda:self.set_fraction(0.))
        self.deploy_button.clicked.connect(lambda:self.set_fraction(1.))
        row.addWidget(self.retract_button); row.addWidget(self.deploy_button); side.addLayout(row)
        self.auto_button = QPushButton(tr('AUTO_RETRACTION_2')); self.auto_button.setCheckable(True)
        self.auto_button.toggled.connect(self.toggle_animation); side.addWidget(self.auto_button)
        row = QHBoxLayout()
        full = QPushButton(tr('VIEW_WHOLE_AIRCRAFT')); full.clicked.connect(self.frame_all)
        closeup = QPushButton('Focus all landing gear' if self.has_front else 'Focus rear landing gear'); closeup.clicked.connect(self.frame_gear)
        row.addWidget(full); row.addWidget(closeup); side.addLayout(row)
        self.gear_only = QCheckBox(tr('SHOW_ONLY_BOUND_LANDING_GEAR_AND_PIVOTS_2'))
        self.gear_only.toggled.connect(self.update_items); side.addWidget(self.gear_only)
        unbound = self.registry.get('unbound_members', {})
        names = [self.scene.nodes[uid].name.split(' [')[0].split('#')[-1] for side_ids in unbound.values() for uid in side_ids]
        front_note = 'Front and rear landing gear use the same clock, completing retraction simultaneously.' if self.has_front else 'Front landing gear stays in place.'
        note = QLabel('Unbound parts stay in place: ' + ('、'.join(names) if names else 'None') + '\n' + front_note + 'Preview does not rewrite node coordinates.')
        note.setWordWrap(True); side.addWidget(note)
        self.apply_button = QPushButton(tr('APPLY_LANDING_GEAR_SETTINGS'))
        self.apply_button.setEnabled(self.pending)
        self.apply_button.clicked.connect(self.apply_binding); side.addWidget(self.apply_button)
        close = QPushButton(tr('CLOSE_TEST')); close.clicked.connect(self.reject); side.addWidget(close)
        from PySide6.QtGui import QAction, QKeySequence
        self.save_action = QAction(tr('SAVE_PROJECT'), self)
        self.save_action.setShortcut(QKeySequence('Ctrl+S'))
        self.save_action.triggered.connect(lambda: self.host.guard(self.save_project))
        self.addAction(self.save_action)
        save = QPushButton(tr('SAVE_PROJECT_CTRL_S'))
        save.clicked.connect(lambda: self.host.guard(self.save_project)); side.addWidget(save)
        splitter.addWidget(panel); splitter.setSizes([980,420]); root.addWidget(splitter)
        self.clock = QElapsedTimer(); self.phase = 0.
        self.timer = QTimer(self); self.timer.setInterval(30); self.timer.timeout.connect(self.animate)
        self.update_items(); self.update_preview(0); self.frame_gear()
        self.finished.connect(lambda *_:self.timer.stop())

    def update_items(self, *_):
        items = []
        for uid, node in self.scene.nodes.items():
            visible = node.visible
            ancestor = node.parent
            while ancestor:
                visible = visible and self.scene.nodes[ancestor].visible
                ancestor = self.scene.nodes[ancestor].parent
            if self.gear_only.isChecked():
                visible = visible and uid in self.member_ids | self.pivot_ids
            if not node.mesh_id and uid not in self.pivot_ids:
                visible = False
            item = dict(id=uid, matrix=self.base_world[uid], visible=visible, empty=not node.mesh_id,
                        pivot_axes=node.settings.get('rotation_pivot',{}).get('axes',['Z']))
            if node.mesh_id:
                mesh = self.scene.meshes[node.mesh_id]
                material = self.scene.materials.get(mesh.material)
                item.update(positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs, indices=mesh.indices,
                    color=material.diffuse if material else (.65,.67,.59),
                    texture=node.settings.get('preview_texture') or (material.diffuse_map if material else None),
                    alpha_cutoff=node.settings.get('alpha_cutoff',.1),
                    material_maps=node.settings.get('material_maps',{}),
                    material_settings=node.settings.get('material_settings',{}),
                    source_model=node.settings.get('source_model',''))
            items.append(item)
        self.viewport.selected = self.pivot_ids
        self.viewport.set_items(items)
        self.update_preview(self.slider.value())

    def update_preview(self, value):
        self.fraction = float(value)/1000.
        matrices = preview_matrices(self.scene,self.fraction)
        deltas = {uid:matrices[uid] @ np.linalg.inv(self.base_world[uid])
                  for uid in matrices if not np.allclose(matrices[uid],self.base_world[uid],atol=1e-12)}
        self.viewport.set_preview_transforms(deltas)
        for row, assembly in enumerate(self.assemblies):
            progress = assembly_progress(self.registry, assembly, self.fraction)
            self.table.item(row,3).setText(f"{progress*100:.1f}%" if assembly.get('motion_kind')=='manual_pose' else f"{assembly['deploy_degrees']*progress:+.1f}°")
        endpoint = 'Manual calibration attitude' if self.manual else '90°'
        door = assembly_progress(self.registry, {'label':'Door 2'}, self.fraction)
        main = assembly_progress(self.registry, {'label':'Main strut'}, self.fraction)
        self.progress_label.setText(f'Total progress: {self.fraction*100:.1f}%\nCover open: {door*100:.1f}% · Body down: {main*100:.1f}%\nOne trip {sequence_duration(self.registry):.2f} seconds · Endpoint: {endpoint}')
        state = 'Mirror binding pending apply' if self.pending else 'Mirror binding saved/applied'
        count = len(self.registry['assemblies']) // 2
        front_status = '\nFront wheel bound, front cover mirrored left/right; front and rear complete simultaneously.' if self.has_front else ''
        self.status.setText(f'{state}\nRear landing gear {count}\n source pivot → {count}\n mirrored pivot; reuses the existing opposite-side model.' + front_status)

    def set_fraction(self, fraction):
        self.pause(); self.slider.setValue(round(float(fraction)*1000))

    def toggle_animation(self, playing):
        if playing:
            self.phase = self.fraction
            self.clock.restart(); self.timer.start(); self.auto_button.setText(tr('PAUSE_RETRACTION_2'))
        else:
            self.timer.stop(); self.auto_button.setText(tr('AUTO_RETRACTION_2'))

    def pause(self):
        self.auto_button.setChecked(False)
        self.timer.stop()

    def animate(self):
        if not shiboken6.isValid(self):
            return
        phase = (self.phase + self.clock.elapsed()/1000./sequence_duration(self.registry)) % 2.
        fraction = phase if phase <= 1. else 2.-phase
        self.slider.setValue(round(fraction*1000))

    def frame_all(self):
        self.viewport.frame_all()

    def frame_gear(self):
        self.viewport.frame_all(items=[item for item in self.viewport.items if item['id'] in self.member_ids])

    def save_project(self):
        self.pause()
        if self.pending:
            self.apply_binding()
        return self.host.save()

    def apply_binding(self):
        if not self.pending:
            return False
        self.pause()
        # Mirror configuration is one undoable transaction. The displayed angle
        # remains transient; only the original/retracted base pose is published.
        self.host.snapshot()
        self.host.scene = self.scene
        self.host.refresh()
        self.host.mark_dirty()
        self.pending = False; self.apply_button.setEnabled(False)
        self.update_preview(self.slider.value())
        return True


def run_landing_gear_test(parent, *, auto_play=False):
    dialog = LandingGearTestDialog(parent)
    if auto_play:
        dialog.auto_button.setChecked(True)
    try:
        return dialog.exec()
    finally:
        dialog.timer.stop(); dialog.deleteLater()
