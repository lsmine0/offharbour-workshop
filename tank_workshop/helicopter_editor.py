"""Transactional helicopter editor using actual scene geometry and Viewport."""
from copy import deepcopy
import time
import numpy as np
import shiboken6
from PySide6.QtCore import Qt, QTimer
from .i18n import tr
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
    QSlider, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from .core import Node, compose
from .viewport import Viewport
from .helicopter_config import default_config, apply_config, validate_config


def descendants(scene, node_id):
    result = []
    for uid, node in scene.nodes.items():
        if not node.mesh_id:
            continue
        current, seen = uid, set()
        while current in scene.nodes and current not in seen:
            if current == node_id:
                result.append(uid)
                break
            seen.add(current)
            current = scene.nodes[current].parent
    return result


def rotor_angle(seconds, speed_rps, spinup_s, start_delay_s=0):
    """Integrated linear spinup; start_delay_s is the prebattle startup lead."""
    t = max(0., seconds + start_delay_s)
    ramp = max(0., spinup_s)
    turns = t if ramp == 0 else (.5*t*t/ramp if t < ramp else t-.5*ramp)
    return 360.*speed_rps*turns


def _rotation(axis, degrees):
    xyz = [0., 0., 0.]
    xyz['XYZ'.index(axis)] = degrees
    return compose(Node('preview', rotation=xyz))


class HelicopterEditor(QDialog):
    def __init__(self, parent, section='rotors', *, scene=None):
        super().__init__(parent)
        self.owner = parent
        self.original_scene = scene if scene is not None else parent.scene
        self.scene = deepcopy(self.original_scene)
        self.config = default_config(self.scene)
        self.setObjectName('helicopter_editor')
        self.setWindowTitle(tr('HELICOPTER_EDITOR_CURRENT_PROJECT'))
        self.setModal(True)
        self.resize(1280, 800)
        self._loading = True
        self._pose = dict(yaw=0., pitch=0., roll=0.)
        self._elapsed = 0.
        self._auto_distance = 0.
        self._flight_origin = None
        self._last_tick = time.monotonic()
        self.committed = False
        self.fields, self.rotor_fields, self.transform_fields = {}, {}, {}
        root = QVBoxLayout(self)
        body = QHBoxLayout()
        root.addLayout(body, 1)
        self.tabs = QTabWidget(self)
        self.tabs.setMinimumWidth(430)
        self.tabs.setMaximumWidth(560)
        body.addWidget(self.tabs)
        self.preview = Viewport(self)
        self.preview.setObjectName('helicopter_preview')
        self.preview.gizmo_enabled = False
        self.preview.picked.connect(self._pick)
        self.preview.extended_picked.connect(lambda uid: self._pick(uid, True))
        body.addWidget(self.preview, 1)
        self._model_page()
        self._rotors_page()
        self._flight_page()
        self._effects_page()
        self.status = QLabel('', self)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply |
                                  QDialogButtonBox.StandardButton.Cancel, self)
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        self.apply_button.setObjectName('helicopter_apply')
        self.apply_button.clicked.connect(self.apply)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        from .mirror_sidebar import MirrorSidebar
        self.mirror_sidebar = MirrorSidebar(self.preview, lambda: self.scene, self.selected_ids,
            self._commit_mirror, active_getter=lambda: self.preview.active)
        self.preview.context_requested.connect(self.mirror_sidebar.context_menu)
        self.preview.mirror_requested.connect(self.mirror_sidebar.open_for_selection)
        self._loading = False
        self._refresh_tree()
        self._refresh_preview()
        self.preview.frame_all()
        self.tabs.currentChanged.connect(self._preview_tab_changed)
        self.animate.setChecked(True)
        self.enter_section(section)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def _page(self, label):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, label)
        return layout

    def _spin(self, name, value, low, high, suffix=''):
        box = QDoubleSpinBox(self)
        box.setObjectName(name)
        box.setDecimals(3)
        box.setRange(low, high)
        box.setSuffix(suffix)
        box.setValue(float(value))
        return box

    def _model_page(self):
        layout = self._page('Model / model')
        self.tree = QTreeWidget(self)
        self.tree.setObjectName('helicopter_hierarchy')
        self.tree.setHeaderLabels(['Current hierarchy', 'Type'])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self._model_selection)
        layout.addWidget(self.tree, 1)
        form = QFormLayout()
        for key, label in [('position', 'Local position XYZ (m)'), ('rotation', 'Local rotation XYZ (°)'), ('scale', 'Local scale XYZ')]:
            row, controls = QWidget(self), []
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            for axis in 'XYZ':
                box = self._spin('model_'+key+'_'+axis.lower(), 1 if key == 'scale' else 0,
                                 -100000, 100000)
                controls.append(box)
                line.addWidget(box)
                box.valueChanged.connect(self._edit_transform)
            self.transform_fields[key] = controls
            form.addRow(label, row)
        layout.addLayout(form)
        button = QPushButton(tr('IMPORT_OBJ_ZIP_INTO_CURRENT_HIERARCHY_2'), self)
        button.clicked.connect(self.import_model)
        layout.addWidget(button)
        layout.addWidget(QLabel(tr('PRESERVE_AIRCRAFT_HIERARCHY_CTRL_MULTI_SELECT_MESH_THEN_BIND'), self))

    def _rotors_page(self):
        layout = self._page('Rotors / rotors')
        for key, title in [('main_rotor', 'Main rotor'), ('tail_rotor', 'Tail rotor')]:
            config = self.config[key]
            group = QGroupBox(title, self)
            form = QFormLayout(group)
            members = QListWidget(self)
            members.setObjectName(key+'_members')
            members.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
            members.setMaximumHeight(130)
            form.addRow('Geometry mesh (multi-select)', members)
            bind = QPushButton(tr('BIND_ON_MODEL_PAGE_VIEWPORT_SELECTION_2'), self)
            bind.clicked.connect(lambda checked=False, k=key: self.bind_selection(k))
            form.addRow(bind)
            axis = QComboBox(self)
            axis.setObjectName(key+'_axis')
            axis.addItems(list('XYZ'))
            axis.setCurrentText(config['axis'])
            form.addRow('Local rotation axis', axis)
            speed = self._spin(key+'_speed_rps', config['speed_rps'], -100, 100, ' rps')
            form.addRow('Signed speed', speed)
            row = QWidget(self)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            uid = config.get('node_id')
            xyz = self.scene.world_matrix(uid)[:3, 3] if uid in self.scene.nodes else [0., 0., 0.]
            pivots = []
            for a, value in zip('XYZ', xyz):
                line.addWidget(QLabel(a, self))
                box = self._spin(key+'_pivot_'+a.lower(), value, -100000, 100000, ' m')
                line.addWidget(box)
                pivots.append(box)
            form.addRow('World pivot XYZ', row)
            self.rotor_fields[key] = dict(members=members, axis=axis, speed_rps=speed, pivot=pivots)
            axis.currentTextChanged.connect(self._refresh_preview)
            speed.valueChanged.connect(self._refresh_preview)
            members.itemSelectionChanged.connect(self._refresh_preview)
            for box in pivots:
                box.valueChanged.connect(self._refresh_preview)
            layout.addWidget(group)
        form = QFormLayout()
        for key, label, default in [('spinup_s', 'Common acceleration time', 4), ('start_delay_s', 'Early start', 5)]:
            box = self._spin(key, self.config.get(key, default), .01 if key == 'spinup_s' else 0, 3600, ' s')
            self.fields[key] = box
            form.addRow(label, box)
        layout.addLayout(form)
        self.animate = QCheckBox(tr('ROTOR_ANIMATION_PREVIEW_BATTLE_START_2'), self)
        self.animate.setObjectName('rotor_animation')
        self.animate.toggled.connect(self._restart_animation)
        layout.addWidget(self.animate)
        reset = QPushButton(tr('RESTART_ROTOR_PREVIEW'), self)
        reset.clicked.connect(self._restart_animation)
        layout.addWidget(reset)
        layout.addStretch()
        self._refresh_members()

    def _flight_page(self):
        layout = self._page('Flight / flight')
        form = QFormLayout()
        labels = [('yaw_rate_deg_s', 'Yaw speed', 30, 720, ' °/s'),
                  ('pitch_rate_deg_s', 'Pitch speed', 15, 720, ' °/s'),
                  ('pitch_limit_deg', 'Pitch limit', 30, 90, '°'),
                  ('roll_rate_deg_s', 'Roll speed', 5, 720, ' °/s'),
                  ('roll_limit_deg', 'Roll limit', 10, 90, '°'),
                  ('yaw_transition_s', 'Yaw transition', .25, 60, ' s'),
                  ('pitch_transition_s', 'Pitch transition', .25, 60, ' s'),
                  ('roll_transition_s', 'Roll transition', .25, 60, ' s'),
                  ('forward_kmh', 'Forward speed', 100, 1000, ' km/h'),
                  ('side_kmh', 'Lateral speed', 30, 1000, ' km/h'),
                  ('climb_m_s', 'Climb speed', 10, 100, ' m/s'),
                  ('descent_m_s', 'Descent speed', 10, 100, ' m/s')]
        for key, label, default, high, suffix in labels:
            low = .01 if key.endswith('_transition_s') else 0
            if key.endswith('_transition_s'):
                high = 120
            elif key.endswith('_limit_deg'):
                high = 89
            elif key.endswith('_rate_deg_s'):
                high = 360
            box = self._spin(key, self.config['flight'].get(key, default), low, high, suffix)
            self.fields[key] = box
            form.addRow(label, box)
        layout.addLayout(form)
        self.pose_sliders = {}
        for key, label, limit in [('yaw', 'Yaw target', 180), ('pitch', 'Pitch target', 30), ('roll', 'Roll target', 10)]:
            layout.addWidget(QLabel(label, self))
            slider = QSlider(Qt.Orientation.Horizontal, self)
            slider.setObjectName('flight_'+key+'_preview')
            slider.setRange(-limit*10, limit*10)
            layout.addWidget(slider)
            self.pose_sliders[key] = slider
        for key in ('pitch', 'roll'):
            self.fields[key+'_limit_deg'].valueChanged.connect(self._pose_limits)
        self.preview_mode = QComboBox(self)
        self.preview_mode.setObjectName('flight_animation_mode')
        for title, mode in [('Manual target', 'manual'), ('Pitch: level flight → forward tilt → level → rearward pitch', 'pitch'),
                            ('Roll: level flight → left tilt → level → right tilt', 'roll'), ('Yaw: rotate in place at traverse speed', 'yaw')]:
            self.preview_mode.addItem(title, mode)
        self.preview_mode.currentIndexChanged.connect(self._animation_mode_changed)
        layout.insertWidget(0, self.preview_mode)
        for axis in ('yaw', 'pitch', 'roll'):
            for suffix in ('_rate_deg_s', '_limit_deg'):
                if axis+suffix in self.fields:
                    self.fields[axis+suffix].valueChanged.connect(
                        lambda value, mode=axis: self.set_preview_mode(mode) if self.tabs.currentIndex() == 2 else None)
        self.pose_label = QLabel(tr('PREVIEW_ATTITUDE_0_0_0'), self)
        layout.insertWidget(1, self.pose_label)
        reset = QPushButton(tr('RESET_ATTITUDE_2'), self)
        reset.clicked.connect(self.reset_pose)
        layout.addWidget(reset)
        layout.addStretch()
        self._pose_limits()

    def _effects_page(self):
        layout = self._page('Downwash / effects')
        form = QFormLayout()
        values = self.config.get('downwash', {})
        self.downwash_enabled = QCheckBox(tr('ENABLE_DOWNWASH_2'), self)
        self.downwash_enabled.setObjectName('downwash_enabled')
        self.downwash_enabled.setChecked(values.get('enabled', True))
        form.addRow(self.downwash_enabled)
        self.effect_fields = {}
        for key, label, default, cap in [('agl_m', 'Ground clearance threshold (m)', 20, 1000),
                ('radius_m', 'Diffusion radius (m)', 30, 1000), ('particle_count', 'Particle count', 160, 2000),
                ('fade_in_s', 'Fade-in time (s)', 2.5, 60), ('fade_out_s', 'Fade-out time (s)', 2, 60)]:
            low, cap = {'agl_m': (.1, 500), 'radius_m': (1, 200),
                        'particle_count': (1, 2000), 'fade_in_s': (.01, 120),
                        'fade_out_s': (.01, 120)}[key]
            box = self._spin('downwash_'+key, values.get(key, default), low, cap)
            if key == 'particle_count':
                box.setDecimals(0)
            self.effect_fields[key] = box
            form.addRow(label, box)
        layout.addLayout(form)
        layout.addWidget(QLabel(tr('DOWNWASH_USES_NATIVE_GAME_PARTICLES_DESKTOP_PREVIEW_SHOWS_AI_2'), self))
        layout.addStretch()

    def enter_section(self, section):
        self.tabs.setCurrentIndex({'model': 0, 'rotors': 1, 'flight': 2, 'effects': 3}.get(section, 1))
        self._preview_tab_changed(self.tabs.currentIndex())

    def _preview_tab_changed(self, index):
        if index != 2:
            self.reset_pose()
        if index == 1:
            self.animate.setChecked(True)
        elif index == 2 and self.preview_mode.currentData() == 'manual':
            self.set_preview_mode('pitch')

    def set_preview_mode(self, mode):
        index = self.preview_mode.findData(mode)
        if index < 0:
            raise ValueError('Unknown flight preview mode: ' + str(mode))
        self.preview_mode.setCurrentIndex(index)

    def _animation_mode_changed(self, *args):
        self._auto_distance = 0.
        self._pose = dict(yaw=0., pitch=0., roll=0.)
        manual = self.preview_mode.currentData() == 'manual'
        for slider in self.pose_sliders.values():
            slider.setEnabled(manual)
        self._refresh_preview()

    def _refresh_tree(self):
        self._loading = True
        self.tree.clear()
        items = {}
        for uid, node in self.scene.nodes.items():
            item = QTreeWidgetItem([node.name, node.role])
            item.setData(0, Qt.ItemDataRole.UserRole, uid)
            items[uid] = item
        for uid, node in self.scene.nodes.items():
            if node.parent in items:
                items[node.parent].addChild(items[uid])
            else:
                self.tree.addTopLevelItem(items[uid])
        self.tree.expandToDepth(1)
        self._loading = False

    def selected_ids(self):
        return [item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()]

    def _pick(self, uid, extend=False):
        if not extend:
            self.tree.clearSelection()
        for item in self.tree.findItems('', Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive):
            if item.data(0, Qt.ItemDataRole.UserRole) == uid:
                item.setSelected(True)
                self.tree.scrollToItem(item)
                break

    def _model_selection(self):
        if self._loading:
            return
        ids = self.selected_ids()
        if ids:
            node = self.scene.nodes[ids[-1]]
            self._loading = True
            for key, controls in self.transform_fields.items():
                for box, value in zip(controls, getattr(node, key)):
                    box.setValue(value)
            self._loading = False
        self._refresh_preview()

    def _edit_transform(self):
        if self._loading:
            return
        ids = self.selected_ids()
        if ids:
            node = self.scene.nodes[ids[-1]]
            for key, controls in self.transform_fields.items():
                setattr(node, key, [box.value() for box in controls])
            self._flight_origin = None
            self._refresh_preview()

    def _refresh_members(self):
        for key, fields in self.rotor_fields.items():
            configured = self.config[key].get('member_ids')
            selected = set()
            for uid in configured or [self.config[key].get('node_id')]:
                selected.update(descendants(self.scene, uid))
            fields['members'].blockSignals(True)
            fields['members'].clear()
            for uid, node in self.scene.nodes.items():
                if node.mesh_id:
                    item = QListWidgetItem(node.name, fields['members'])
                    item.setData(Qt.ItemDataRole.UserRole, uid)
                    item.setSelected(uid in selected)
            fields['members'].blockSignals(False)

    def bind_selection(self, key):
        geometry = set()
        for uid in self.selected_ids():
            geometry.update(descendants(self.scene, uid))
        fields = self.rotor_fields[key]
        fields['members'].blockSignals(True)
        for i in range(fields['members'].count()):
            item = fields['members'].item(i)
            item.setSelected(item.data(Qt.ItemDataRole.UserRole) in geometry)
        fields['members'].blockSignals(False)
        self._refresh_preview()

    def _values(self):
        result = deepcopy(self.config)
        for key, fields in self.rotor_fields.items():
            result[key]['member_ids'] = [item.data(Qt.ItemDataRole.UserRole) for item in fields['members'].selectedItems()]
            result[key]['axis'] = fields['axis'].currentText()
            result[key]['speed_rps'] = fields['speed_rps'].value()
        for key, box in self.fields.items():
            if key in ('spinup_s', 'start_delay_s'):
                result[key] = box.value()
            else:
                result['flight'][key] = box.value()
        result.setdefault('downwash', {}).update({key: (int(box.value()) if key == 'particle_count' else box.value())
                                               for key, box in self.effect_fields.items()})
        result['downwash']['enabled'] = self.downwash_enabled.isChecked()
        return result

    def build_candidate(self):
        candidate = deepcopy(self.scene)
        selections = self._values()
        main_ids = set(selections['main_rotor']['member_ids'])
        if main_ids.intersection(selections['tail_rotor']['member_ids']):
            raise ValueError('Main rotor and tail rotor mesh selections overlap.')
        config = deepcopy(selections)
        for key in ('main_rotor', 'tail_rotor'):
            rotor = config[key]
            selected = set(rotor['member_ids'])
            uid = rotor.get('node_id')
            if uid not in candidate.nodes and selected:
                pivot = candidate.add_empty('Main rotor pivot' if key == 'main_rotor' else 'Tail rotor pivot')
                pivot.position = [box.value() for box in self.rotor_fields[key]['pivot']]
                uid = rotor['node_id'] = pivot.uuid
            if uid in candidate.nodes:
                # Remove deselected geometry while preserving the remaining subtree.
                previous = set(descendants(candidate, uid))
                for member in previous - selected:
                    candidate.reparent(member, candidate.nodes[uid].parent, keep_world=True)
                # Already-bound descendants retain their authored intermediate groups.
                rotor['member_ids'] = [member for member in selected if member not in previous]
        apply_config(candidate, config)
        saved = candidate.settings['helicopter']
        for key in ('main_rotor', 'tail_rotor'):
            saved[key]['member_ids'] = self._values()[key]['member_ids']
        for key, fields in self.rotor_fields.items():
            uid = saved[key].get('node_id')
            if uid in candidate.nodes:
                candidate.move_pivot(uid, [box.value() for box in fields['pivot']])
        candidate.settings['helicopter'] = validate_config(saved, candidate)
        return candidate

    def apply(self):
        if self.mirror_sidebar._source is not None:
            self.status.setText(tr('APPLY_OR_CANCEL_THE_MIRROR_SIDEBAR_FIRST_THEN_APPLY_PROJECT_2'))
            return False
        if getattr(self.owner, 'scene', self.original_scene) is not self.original_scene:
            self.status.setText(tr('THE_CURRENT_PROJECT_HAS_SWITCHED_PLEASE_REOPEN_THE_HELICOPTE_2'))
            return False
        try:
            candidate = self.build_candidate()
        except (ValueError, KeyError, TypeError, np.linalg.LinAlgError) as exc:
            self.status.setText(str(exc))
            return False
        if hasattr(self.owner, 'snapshot'):
            self.owner.snapshot()
        target = self.original_scene
        target.nodes, target.meshes = candidate.nodes, candidate.meshes
        target.materials, target.settings = candidate.materials, candidate.settings
        target._temporary = candidate._temporary
        if hasattr(self.owner, 'mark_dirty'):
            self.owner.mark_dirty()
        if hasattr(self.owner, 'refresh'):
            self.owner.refresh()
        self.committed = True
        self.accept()
        return True

    def _commit_mirror(self, candidate):
        self.scene.nodes = candidate.nodes
        self.scene.settings = candidate.settings
        self._flight_origin = None
        # Rotor axis centres follow reflected pivot groups.
        for key, fields in self.rotor_fields.items():
            uid = self.config[key].get('node_id')
            if uid in self.scene.nodes:
                point = self.scene.world_matrix(uid)[:3,3]
                for box, value in zip(fields['pivot'], point):
                    box.blockSignals(True); box.setValue(float(value)); box.blockSignals(False)
        self._refresh_tree()
        self._refresh_preview()

    def import_model(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('IMPORT_HELICOPTER_GEOMETRY_2'), '', 'Geometry (*.obj *.zip)')
        if not path:
            return
        before = deepcopy(self.scene)
        try:
            selected = self.selected_ids()
            parent = selected[-1] if selected else None
            if path.lower().endswith('.zip'):
                self.scene.import_zip(path, parent)
            else:
                self.scene.import_obj(path, parent)
        except Exception as exc:
            self.scene = before
            self.status.setText(str(exc))
            return
        self.config = self._values()
        self._flight_origin = None
        self._refresh_tree()
        self._refresh_members()
        self._refresh_preview()

    def _pose_limits(self, *args):
        for key in ('pitch', 'roll'):
            limit = round(self.fields[key+'_limit_deg'].value()*10)
            self.pose_sliders[key].setRange(-limit, limit)
            self._pose[key] = float(np.clip(self._pose[key], -limit/10, limit/10))
        if hasattr(self, 'preview_mode') and self.preview_mode.currentData() in ('pitch', 'roll'):
            self._auto_distance = 0.
            self._pose = dict(yaw=0., pitch=0., roll=0.)

    def reset_pose(self):
        self._auto_distance = 0.
        for slider in self.pose_sliders.values():
            slider.setValue(0)
        self._pose = dict(yaw=0., pitch=0., roll=0.)
        self._refresh_preview()

    def _restart_animation(self, *args):
        self._elapsed = 0.
        self._last_tick = time.monotonic()
        self._refresh_preview()

    def advance_preview(self, dt):
        """Deterministic step: rates cap travel to bounded pose targets."""
        dt = max(0., float(dt))
        if self.animate.isChecked():
            self._elapsed += dt
        mode = self.preview_mode.currentData() if self.tabs.currentIndex() == 2 else 'manual'
        if mode == 'manual':
            for key, slider in self.pose_sliders.items():
                target = slider.value()/10.
                step = self.fields[key+'_rate_deg_s'].value()*dt
                self._pose[key] += float(np.clip(target-self._pose[key], -step, step))
        else:
            self._auto_distance += self.fields[mode+'_rate_deg_s'].value()*dt
            self._pose = dict(yaw=0., pitch=0., roll=0.)
            if mode == 'yaw':
                self._pose['yaw'] = self._auto_distance % 360.
            else:
                limit = self.fields[mode+'_limit_deg'].value()
                phase = self._auto_distance % (4.*limit) if limit else 0.
                self._pose[mode] = (phase if phase <= limit else
                                   2.*limit-phase if phase <= 3.*limit else phase-4.*limit)
        self.pose_label.setText('Preview attitude: yaw %.1f° / pitch %.1f° / roll %.1f°' %
                               tuple(self._pose[k] for k in ('yaw', 'pitch', 'roll')))
        self._refresh_preview()

    def _tick(self):
        if not shiboken6.isValid(self):
            return
        now = time.monotonic()
        self.advance_preview(min(.1, now-self._last_tick))
        self._last_tick = now

    def preview_matrices(self):
        matrices = {uid: self.scene.world_matrix(uid) for uid in self.scene.nodes}
        config = self._values()
        if self.animate.isChecked():
            for key, fields in self.rotor_fields.items():
                rotor = config[key]
                pivot = np.eye(4)
                uid = rotor.get('node_id')
                if uid in matrices:
                    pivot = matrices[uid].copy()
                pivot[:3, 3] = [box.value() for box in fields['pivot']]
                angle = rotor_angle(self._elapsed, rotor['speed_rps'], config['spinup_s'], config['start_delay_s'])
                transform = pivot @ _rotation(rotor['axis'], angle) @ np.linalg.inv(pivot)
                for member in rotor['member_ids']:
                    if member in matrices:
                        matrices[member] = transform @ matrices[member]
        flight = (_rotation('Y', self._pose['yaw']) @ _rotation('X', self._pose['pitch']) @ _rotation('Z', self._pose['roll']))
        # Rotate in place even when the imported airframe is offset from world zero.
        if self._flight_origin is None:
            points = []
            for uid, node in self.scene.nodes.items():
                if not node.mesh_id or node.role in ('collision', 'physics', 'trigger'):
                    continue
                positions = self.scene.meshes[node.mesh_id].positions
                if len(positions):
                    low, high = np.min(positions, axis=0), np.max(positions, axis=0)
                    corners = np.array([[x,y,z,1.] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])])
                    points.extend((self.scene.world_matrix(uid) @ corners.T).T[:, :3])
            self._flight_origin = (np.min(points,axis=0)+np.max(points,axis=0))/2. if points else np.zeros(3)
        flight[:3,3] = self._flight_origin - flight[:3,:3] @ self._flight_origin
        return {uid: flight @ matrix for uid, matrix in matrices.items()}

    def _refresh_preview(self, *args):
        if self._loading:
            return
        matrices = self.preview_matrices()
        items = []
        for uid, node in self.scene.nodes.items():
            visible, ancestor = node.visible, node.parent
            while ancestor in self.scene.nodes:
                visible = visible and self.scene.nodes[ancestor].visible
                ancestor = self.scene.nodes[ancestor].parent
            item = dict(id=uid, matrix=matrices[uid], visible=visible, empty=not node.mesh_id,
                        pivot_axes=node.settings.get('rotation_pivot', {}).get('axes', list('XYZ')))
            if node.mesh_id:
                mesh = self.scene.meshes[node.mesh_id]
                material = self.scene.materials.get(mesh.material)
                item.update(positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs,
                    indices=mesh.indices, color=getattr(material, 'diffuse', (.65, .67, .59)),
                    texture=node.settings.get('preview_texture') or getattr(material, 'diffuse_map', None),
                    material_maps=node.settings.get('material_maps', {}), material_settings=node.settings.get('material_settings', {}),
                    alpha_cutoff=node.settings.get('alpha_cutoff', .1), source_model=node.settings.get('source_model', ''),
                    collision=node.role in ('collision', 'physics', 'trigger'))
            items.append(item)
        self.preview.selected = set(self.selected_ids())
        self.preview.active = next(iter(self.preview.selected), None)
        self.preview.set_items(items)

    def done(self, result):
        self.mirror_sidebar.cancel()
        self.timer.stop()
        super().done(result)


def run_helicopter_editor(parent, section='rotors'):
    dialog = HelicopterEditor(parent, section)
    dialog.exec()
    return dialog.committed
