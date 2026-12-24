"""Detached fixed-wing attitude/surface and independent airbrake previews."""
from copy import deepcopy
import math
import numpy as np
import shiboken6
from PySide6.QtCore import Qt, QElapsedTimer, QTimer
from PySide6.QtGui import QAction, QKeySequence
from .i18n import tr
from PySide6.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider, QSplitter,
    QVBoxLayout, QWidget)
from .viewport import Viewport
from .fixed_wing_roll import (default_config, deployed_preview_matrices,
    geometric_center, is_model_visible, roll_matrix, validate_config)
from .airbrake_preview import preview_worlds as airbrake_preview_worlds
from .fixed_wing_surfaces import preview_worlds as surface_preview_worlds


class RollPivotDialog(QDialog):
    AIRBRAKE_OPEN_SECONDS = 1.
    AIRBRAKE_HOLD_SECONDS = 1.
    AIRBRAKE_CLOSE_SECONDS = 1.
    SURFACE_PREVIEW_DEGREES = 25.

    def __init__(self, parent):
        super().__init__(parent)
        self.host = parent
        self.scene = parent.scene
        saved = self.scene.settings.get('fixed_wing', {}).get('roll_pivot')
        config = validate_config(saved) if saved is not None else default_config(self.scene)
        self.base_world = {uid: self.scene.world_matrix(uid) for uid in self.scene.nodes}
        self.deployed_world = deployed_preview_matrices(self.scene)
        self.angle = 0.
        self.airbrake_fraction = 0.
        self.airbrake_position = 0.
        self.airbrake_target = None
        self.airbrake_start_fraction = 0.
        self._ctrl_preview_active = False
        self._updating = True
        self.setWindowTitle(tr('FIXED_WING_ROLL_PITCH_YAW_AND_SPEED_BRAKE_PREVIEW_2'))
        self.resize(1400, 880)
        root = QVBoxLayout(self)
        intro = QLabel(tr('WHOLE_AIRCRAFT_ATTITUDE_WITH_BOUND_AILERONS_ELEVATORS_RUDDER_2'))
        intro.setWordWrap(True); root.addWidget(intro)
        export_note = QLabel(tr('AFTER_APPLY_AND_SAVE_J_5_NATIVE_EXPORT_CONVERTS_TO_GAME_LOCA_2'))
        export_note.setWordWrap(True); root.addWidget(export_note)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.viewport = Viewport(self)
        self.viewport.gizmo_enabled = False
        self.viewport.selection_locked = True
        self.viewport.yaw = 25.; self.viewport.pitch = -15.
        splitter.addWidget(self.viewport)
        panel = QWidget(); side = QVBoxLayout(panel)
        self.animation_mode = QComboBox()
        self.animation_mode.setObjectName('fixedWingAnimationMode')
        for title, axis in [('Roll · roll / ailerons', 'roll'),
                            ('Pitch · pitch / elevators', 'pitch'),
                            ('Yaw · yaw / rudders', 'yaw')]:
            self.animation_mode.addItem(title, axis)
        self.animation_mode.currentIndexChanged.connect(self.animation_mode_changed)
        side.addWidget(self.animation_mode)
        form = QFormLayout(); self.pivot_spins = []
        for axis, value in zip('XYZ', config['pivot']):
            spin = QDoubleSpinBox()
            spin.setObjectName('rollPivot' + axis)
            spin.setRange(-100000., 100000.); spin.setDecimals(6); spin.setSingleStep(.01)
            spin.setValue(value); spin.valueChanged.connect(self.pivot_changed)
            form.addRow(axis + ' (m)', spin); self.pivot_spins.append(spin)
        self.x_spin, self.y_spin, self.z_spin = self.pivot_spins
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(.01, 10000.); self.speed_spin.setDecimals(2)
        self.speed_spin.setValue(config['roll_rate']); self.speed_spin.setSuffix(' °/s')
        self.speed_spin.valueChanged.connect(self.restart_clock)
        form.addRow('Preview speed / saved roll speed', self.speed_spin)
        self.direction = QComboBox(); self.direction.addItems(['Right (+)', 'Left (-)'])
        self.direction.currentIndexChanged.connect(self.restart_clock)
        form.addRow('Direction', self.direction)
        side.addLayout(form)
        reset = QPushButton(tr('RESET_TO_WHOLE_AIRCRAFT_GEOMETRIC_CENTER_2')); reset.clicked.connect(self.reset_center); side.addWidget(reset)
        self.angle_label = QLabel(); side.addWidget(self.angle_label)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName('attitudePreviewSlider')
        self.slider.setRange(-72000, 72000)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.valueChanged.connect(self.scrub)
        side.addWidget(self.slider)
        self.angle_spin = QDoubleSpinBox(); self.angle_spin.setRange(-720., 720.)
        self.angle_spin.setDecimals(2); self.angle_spin.setSuffix(' °')
        self.angle_spin.valueChanged.connect(self.scrub_degrees); side.addWidget(self.angle_spin)
        row = QHBoxLayout()
        self.auto_button = QPushButton(tr('START_ROLLING_2')); self.auto_button.setCheckable(True)
        self.auto_button.setObjectName('attitudePlayButton')
        self.auto_button.toggled.connect(self.toggle_animation)
        self.zero_button = QPushButton(tr('RESET_ATTITUDE_2'))
        self.zero_button.clicked.connect(lambda: self.set_angle(0., pause=True))
        row.addWidget(self.auto_button); row.addWidget(self.zero_button); side.addLayout(row)
        note = QLabel(tr('ROLL_KEEPS_CONTINUOUS_ROLLING_PITCH_YAW_GO_BACK_AND_FORTH_25_2'))
        note.setWordWrap(True); side.addWidget(note)
        self.airbrake_label = QLabel(tr('SPEED_BRAKE_CLOSED_0_2')); side.addWidget(self.airbrake_label)
        self.airbrake_slider = QSlider(Qt.Orientation.Horizontal); self.airbrake_slider.setRange(0, 100)
        self.airbrake_slider.setObjectName('airbrakePreviewSlider')
        self.airbrake_slider.sliderPressed.connect(self.pause_airbrake)
        self.airbrake_slider.valueChanged.connect(self.scrub_airbrake)
        side.addWidget(self.airbrake_slider)
        row = QHBoxLayout()
        self.airbrake_button = QPushButton(tr('PLAY_SPEED_BRAKE_ANIMATION_2')); self.airbrake_button.setCheckable(True)
        self.airbrake_button.setObjectName('airbrakePlayButton')
        self.airbrake_button.toggled.connect(self.toggle_airbrake_animation)
        self.airbrake_close_button = QPushButton(tr('CLOSE_RESET_2'))
        self.airbrake_close_button.setObjectName('airbrakeCloseButton')
        self.airbrake_close_button.clicked.connect(self.reset_airbrake)
        row.addWidget(self.airbrake_button); row.addWidget(self.airbrake_close_button); side.addLayout(row)
        self.airbrake_ctrl = QPushButton(tr('HOLD_PREVIEW_CTRL_TO_DECELERATE'))
        self.airbrake_ctrl.setObjectName('airbrakeCtrlPreviewButton')
        self.airbrake_ctrl.pressed.connect(self.begin_ctrl_preview)
        self.airbrake_ctrl.released.connect(self.end_ctrl_preview)
        side.addWidget(self.airbrake_ctrl)
        note = QLabel(tr('SPEED_BRAKE_PLAYS_INDEPENDENTLY_WHEN_THE_OUTER_COVER_OPENS_T_2'))
        note.setWordWrap(True); side.addWidget(note)
        frame = QPushButton(tr('VIEW_WHOLE_AIRCRAFT_2')); frame.clicked.connect(lambda: self.viewport.frame_all()); side.addWidget(frame)
        self.airbrake_focus_button = QPushButton(tr('FOCUS_SPEED_BRAKE_REAR_SIDE_VIEW_2'))
        self.airbrake_focus_button.clicked.connect(self.frame_airbrakes); side.addWidget(self.airbrake_focus_button)
        self.axes_note = QLabel(tr('GRAY_XYZ_WORLD_ORIGIN_REFERENCE_HIGHLIGHTED_XYZ_EDITABLE_WHO_3'))
        self.axes_note.setWordWrap(True); side.addWidget(self.axes_note)
        self.status = QLabel(); self.status.setWordWrap(True); side.addWidget(self.status)
        self.apply_button = QPushButton(tr('APPLY_ROLL_ORIGIN_2')); self.apply_button.clicked.connect(self.apply_config)
        side.addWidget(self.apply_button)
        save = QPushButton(tr('SAVE_ORIGIN_CTRL_S')); save.clicked.connect(self.guarded_save); side.addWidget(save)
        close = QPushButton(tr('CLOSE')); close.clicked.connect(self.reject); side.addWidget(close)
        side.addStretch(1)
        self.side_scroll = QScrollArea(); self.side_scroll.setWidgetResizable(True)
        self.side_scroll.setWidget(panel); self.side_scroll.setMinimumWidth(360)
        splitter.addWidget(self.side_scroll); splitter.setSizes([1020, 380]); root.addWidget(splitter)
        self.save_action = QAction(tr('SAVE_PROJECT'), self)
        self.save_action.setShortcut(QKeySequence('Ctrl+S'))
        self.save_action.triggered.connect(self.guarded_save); self.addAction(self.save_action)
        self.clock = QElapsedTimer(); self.phase = 0.
        self.airbrake_clock = QElapsedTimer(); self.airbrake_phase = 0.
        self.timer = QTimer(self); self.timer.setInterval(16); self.timer.timeout.connect(self.animate)
        self.airbrake_timer = QTimer(self); self.airbrake_timer.setInterval(16); self.airbrake_timer.timeout.connect(self.animate_airbrake)
        self.finished.connect(self.stop_previews)
        self._updating = False
        self.update_items(); self.update_preview(); self.viewport.frame_all()

    @property
    def pivot(self):
        return [spin.value() for spin in self.pivot_spins]

    @property
    def animation_axis(self):
        return self.animation_mode.currentData()

    def current_config(self):
        return {'version': 1, 'pivot': self.pivot, 'roll_rate': self.speed_spin.value()}

    def update_items(self):
        items = []
        for uid, node in self.scene.nodes.items():
            if not node.mesh_id:
                continue
            mesh = self.scene.meshes[node.mesh_id]
            material = self.scene.materials.get(mesh.material)
            items.append(dict(id=uid, matrix=self.base_world[uid],
                visible=is_model_visible(self.scene, uid), empty=False,
                positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs, indices=mesh.indices,
                color=material.diffuse if material else (.65, .67, .59),
                texture=node.settings.get('preview_texture') or (material.diffuse_map if material else None),
                alpha_cutoff=node.settings.get('alpha_cutoff', .1),
                material_maps=node.settings.get('material_maps', {}),
                material_settings=node.settings.get('material_settings', {}),
                source_model=node.settings.get('source_model', '')))
        marker = np.eye(4); marker[:3, 3] = self.pivot
        axis = {'roll': 'Z', 'pitch': 'X', 'yaw': 'Y'}[self.animation_axis]
        longitudinal = marker.copy(); index = 'XYZ'.index(axis); longitudinal[index, index] = 15.
        items.extend([
            dict(id='__roll_world_origin__', matrix=np.eye(4), empty=True, visible=True, pivot_axes=list('XYZ')),
            dict(id='__roll_pivot__', matrix=marker, empty=True, visible=True, pivot_axes=list('XYZ')),
            dict(id='__roll_axis__', matrix=longitudinal, empty=True, visible=True, pivot_axes=[axis])])
        self.viewport.selected = {'__roll_pivot__', '__roll_axis__'}
        self.viewport.set_items(items)

    def pivot_changed(self, *_):
        if self._updating:
            return
        self.update_items(); self.update_preview()

    def reset_center(self):
        self._updating = True
        for spin, value in zip(self.pivot_spins, geometric_center(self.scene)):
            spin.setValue(value)
        self._updating = False
        self.pivot_changed()

    def animation_mode_changed(self, *_):
        if self._updating:
            return
        labels = {'roll': ('Right (+)', 'Left (-)', 'Long Z axis: longitudinal roll axis'),
                  'pitch': ('Pitch up (+)', 'Pitch down (-)', 'Long X axis: lateral pitch axis'),
                  'yaw': ('Right (+)', 'Left (-)', 'Long Y axis: vertical yaw axis')}
        positive, negative, note = labels[self.animation_axis]
        self.direction.setItemText(0, positive); self.direction.setItemText(1, negative)
        self.axes_note.setText('Gray XYZ: world origin reference\nHighlighted XYZ: editable whole-aircraft pivot origin\n' + note)
        self.phase = 0.; self.clock.restart()
        self.update_items(); self.set_angle(0.)
        self.update_animation_button()

    def attitude_matrix(self):
        if self.animation_axis == 'roll':
            return roll_matrix(self.pivot, self.angle)
        angle = math.radians(-self.angle if self.animation_axis == 'pitch' else self.angle)
        c, s = math.cos(angle), math.sin(angle)
        matrix = np.eye(4)
        if self.animation_axis == 'pitch':
            matrix[1:3, 1:3] = [[c, -s], [s, c]]
        else:
            matrix[:3, :3] = [[c, 0., s], [0., 1., 0.], [-s, 0., c]]
        pivot = np.asarray(self.pivot)
        matrix[:3, 3] = pivot - matrix[:3, :3] @ pivot
        return matrix

    def update_preview(self):
        commands = dict(roll=0., pitch=0., yaw=0.)
        commands[self.animation_axis] = max(-1., min(1., self.angle / self.SURFACE_PREVIEW_DEGREES))
        worlds = dict(self.deployed_world)
        worlds.update(surface_preview_worlds(self.scene, **commands))
        worlds.update(airbrake_preview_worlds(self.scene, self.airbrake_fraction))
        attitude = self.attitude_matrix()
        deltas = {uid: attitude @ world @ np.linalg.inv(self.base_world[uid])
                  for uid, world in worlds.items() if uid in self.base_world}
        self.viewport.set_preview_transforms(deltas)
        title = {'roll': 'Roll', 'pitch': 'Pitch', 'yaw': 'Yaw'}[self.animation_axis]
        self.angle_label.setText(f'{title}Angle: {self.angle:+.2f}°')
        self.airbrake_label.setText(f'Speed brake: {self.airbrake_fraction * 100:.0f}% ' + ('Deploy' if self.airbrake_fraction > 0.01 else 'Close'))
        pending = self.current_config() != self.host.scene.settings.get('fixed_wing', {}).get('roll_pivot')
        self.apply_button.setEnabled(pending)
        self.status.setText('Origin setting pending apply' if pending else 'Origin setting applied')

    def set_angle(self, degrees, *, pause=False):
        if pause:
            self.pause()
        self.angle = float(degrees)
        for control, value in ((self.slider, round(self.angle * 100)), (self.angle_spin, self.angle)):
            blocked = control.blockSignals(True); control.setValue(value); control.blockSignals(blocked)
        self.update_preview()

    def scrub(self, value):
        self.scrub_degrees(value / 100.)

    def scrub_degrees(self, value):
        self.pause(); self.set_angle(value)

    def restart_clock(self, *_):
        if self._updating:
            return
        self.phase = self.angle; self.clock.restart(); self.update_preview()

    def update_animation_button(self):
        title = {'roll': 'Roll', 'pitch': 'Pitch', 'yaw': 'Yaw'}[self.animation_axis]
        self.auto_button.setText(('Pause' if self.auto_button.isChecked() else 'Start') + title)

    def toggle_animation(self, playing):
        if playing:
            self.phase = self.angle; self.clock.restart(); self.timer.start()
        else:
            self.timer.stop()
        self.update_animation_button()

    def pause(self):
        self.auto_button.setChecked(False); self.timer.stop()

    def animate(self):
        if not shiboken6.isValid(self):
            return
        direction = 1. if self.direction.currentIndex() == 0 else -1.
        angle = self.phase + direction * self.speed_spin.value() * self.clock.elapsed() / 1000.
        if self.animation_axis == 'roll':
            self.set_angle((angle + 720.) % 1440. - 720.)
        else:
            amplitude = self.SURFACE_PREVIEW_DEGREES
            self.set_angle(amplitude - abs((angle + amplitude) % (4. * amplitude) - 2. * amplitude))

    def scrub_airbrake(self, value):
        """The slider is percent; the public fraction setter always uses [0, 1]."""
        self.set_airbrake_fraction(float(value) / 100., pause=True)

    def set_airbrake_fraction(self, value, pause=False):
        if pause:
            self.pause_airbrake()
        self.airbrake_fraction = max(0., min(1., float(value)))
        self.airbrake_position = self.airbrake_fraction * self.AIRBRAKE_OPEN_SECONDS
        blocked = self.airbrake_slider.blockSignals(True)
        self.airbrake_slider.setValue(round(self.airbrake_fraction * 100))
        self.airbrake_slider.blockSignals(blocked)
        self.update_preview()

    def pause_airbrake(self):
        self.airbrake_button.setChecked(False); self.airbrake_timer.stop()
        self.airbrake_target = None

    def toggle_airbrake_animation(self, playing):
        self.airbrake_target = None
        if playing:
            self.airbrake_phase = self.airbrake_position
            self.airbrake_clock.restart(); self.airbrake_timer.start()
        else:
            self.airbrake_timer.stop()
        self.airbrake_button.setText('Pause speed-brake animation' if playing else 'Play speed-brake animation')

    def animate_airbrake(self):
        if not shiboken6.isValid(self):
            return
        if self.airbrake_target is not None:
            target = self.airbrake_target
            opening = target > self.airbrake_start_fraction
            duration = self.AIRBRAKE_OPEN_SECONDS if opening else self.AIRBRAKE_CLOSE_SECONDS
            elapsed = max(0., self.airbrake_clock.elapsed() / 1000.)
            distance = abs(target - self.airbrake_start_fraction)
            if elapsed >= distance * duration:
                self.set_airbrake_fraction(target)
                self.airbrake_timer.stop(); self.airbrake_target = None
            else:
                direction = 1. if opening else -1.
                self.set_airbrake_fraction(self.airbrake_start_fraction + direction * elapsed / duration)
            return
        position = self.airbrake_phase + self.airbrake_clock.elapsed() / 1000.
        hold_end = self.AIRBRAKE_OPEN_SECONDS + self.AIRBRAKE_HOLD_SECONDS
        end = hold_end + self.AIRBRAKE_CLOSE_SECONDS
        if position >= end:
            self.reset_airbrake()
            return
        if position <= self.AIRBRAKE_OPEN_SECONDS:
            fraction = position / self.AIRBRAKE_OPEN_SECONDS
        elif position <= hold_end:
            fraction = 1.
        else:
            fraction = 1. - (position - hold_end) / self.AIRBRAKE_CLOSE_SECONDS
        self.set_airbrake_fraction(fraction)
        self.airbrake_position = position

    def reset_airbrake(self):
        self.set_airbrake_fraction(0., pause=True)

    def start_airbrake_target(self, target):
        self.pause_airbrake()
        self.airbrake_start_fraction = self.airbrake_fraction
        if self.airbrake_fraction != target:
            self.airbrake_target = target
            self.airbrake_clock.restart(); self.airbrake_timer.start()

    def begin_ctrl_preview(self):
        self._ctrl_preview_active = True
        self.start_airbrake_target(1.)

    def end_ctrl_preview(self):
        if self._ctrl_preview_active:
            self._ctrl_preview_active = False
            self.start_airbrake_target(0.)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Control and not event.isAutoRepeat():
            self.airbrake_ctrl.setDown(True); self.begin_ctrl_preview(); event.accept()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Control and not event.isAutoRepeat():
            self.airbrake_ctrl.setDown(False); self.end_ctrl_preview(); event.accept()
        else:
            super().keyReleaseEvent(event)

    def frame_airbrakes(self):
        members = airbrake_preview_worlds(self.scene, self.airbrake_fraction)
        items = [item for item in self.viewport.items if item['id'] in members and not item.get('empty')]
        self.viewport.yaw = 145.; self.viewport.pitch = -12.
        self.viewport.frame_all(items=items or None)

    def stop_previews(self, *_):
        self.pause(); self.pause_airbrake()
        self.airbrake_ctrl.setDown(False); self._ctrl_preview_active = False

    def closeEvent(self, event):
        self.stop_previews(); super().closeEvent(event)

    def apply_config(self):
        self.pause()
        config = validate_config(self.current_config())
        if config == self.host.scene.settings.get('fixed_wing', {}).get('roll_pivot'):
            return False
        self.host.snapshot()
        self.host.scene.settings.setdefault('fixed_wing', {})['roll_pivot'] = deepcopy(config)
        self.host.mark_dirty(); self.update_preview()
        return True

    def guarded_save(self):
        self.stop_previews()
        return self.host.guard(self.save_project)

    def save_project(self):
        self.stop_previews(); self.apply_config()
        return self.host.save()


def run_roll_pivot_editor(parent, auto_play=False):
    dialog = RollPivotDialog(parent)
    if auto_play:
        dialog.auto_button.setChecked(True)
    try:
        return dialog.exec()
    finally:
        dialog.stop_previews(); dialog.deleteLater()
