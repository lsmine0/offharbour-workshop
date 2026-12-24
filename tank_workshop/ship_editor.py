"""Transactional six-section Qt editor for offline ship designs."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from xml.etree.ElementTree import Element

import numpy as np
from PySide6.QtCore import Qt
from .i18n import tr
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
    QWidget)

from .viewport import Viewport
from .ship_workflow import (CREW_ROLES, ROLE_AXES, ROLE_LABELS, ROLES, RUNTIME_NOTICE,
    apply_ship_config, default_ship_config, export_ship_project, import_ship_model,
    ship_attachment_context, ship_binding, validate_ship, validate_ship_config)
from .water_config import RANGES
from .vehicle_setup import FIELD_LABELS, make_vehicle_fields, validate_vehicle_settings

SECTIONS = {'model': 0, 'hull': 0, 'water': 1, 'navigation': 1, 'mobility': 1,
            'weapons': 2, 'armor': 3, 'modules': 4, 'review': 5, 'export': 5}
WATER_LABELS = {'draft_m': 'Draft / runtime draft', 'enter_depth_m': 'Take-over depth',
    'max_speed_kmh': 'Water speed limit (km/h)', 'accel_m_s2': 'Acceleration (m/s²)',
    'drag_m_s2': 'Glide drag (m/s²)', 'turn_deg_s': 'Steering speed (°/s)',
    'buoyancy_max': 'Max buoyancy / equilibrium buoyancy', 'probe_front_m': 'Front probe distance (m)',
    'probe_rear_m': 'Rear probe distance (m)', 'probe_half_width_m': 'Probe half-width (m)',
    'probe_y_m': 'Probe height (m)', 'heave_damp_s': 'Heave damping',
    'angular_damp_s': 'Angular damping', 'bank_deg': 'Static roll (°)'}
WEAPON_LABELS = [('caliber_mm', 'Design caliber (mm)', 1, 2000),
    ('reload_s', 'Design reload time (s)', .01, 3600), ('ammo_count', 'Design ammo capacity', 0, 100000),
    ('yaw_min_deg', 'Min yaw (°)', -180, 180), ('yaw_max_deg', 'Max yaw (°)', -180, 180),
    ('pitch_min_deg', 'Min pitch (°)', -90, 90), ('pitch_max_deg', 'Max pitch (°)', -90, 90),
    ('yaw_speed_deg_s', 'Yaw traverse speed (°/s)', .01, 360),
    ('pitch_speed_deg_s', 'Pitch traverse speed (°/s)', .01, 360)]
CREW_LABELS = {'commander': 'Captain', 'gunner': 'Gunner', 'driver': 'Helmsman',
               'loader': 'Loader', 'radioman': 'Signalman'}


class ShipEditor(QDialog):
    def __init__(self, parent, section='model', *, scene=None):
        super().__init__(parent)
        self.owner = parent
        self.original_scene = scene if scene is not None else parent.scene
        self.scene = deepcopy(self.original_scene)
        self.config = default_ship_config(self.scene)
        self.committed = False
        self._loading = True
        self._binding_edit_id = None
        self.setObjectName('ship_editor')
        self.setWindowTitle(tr('SHIP_WORKSHOP_OFFLINE_DESIGN'))
        self.resize(1280, 800)
        root = QVBoxLayout(self)
        body = QHBoxLayout()
        root.addLayout(body, 1)
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName('ship_sections')
        self.tabs.setMinimumWidth(470)
        self.tabs.setMaximumWidth(630)
        body.addWidget(self.tabs)
        self.preview = Viewport(self)
        self.preview.setObjectName('ship_preview')
        self.preview.gizmo_enabled = False
        self.preview.picked.connect(self._pick)
        self.preview.extended_picked.connect(lambda uid: self._pick(uid, True))
        body.addWidget(self.preview, 1)
        self.status = QLabel(self)
        self.status.setObjectName('ship_status')
        self.status.setWordWrap(True)
        self._model_page()
        self._water_page()
        self._weapons_page()
        self._armor_page()
        self._modules_page()
        self._review_page()
        root.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply |
                                   QDialogButtonBox.StandardButton.Cancel, self)
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        self.apply_button.setText(tr('APPLY_TO_CURRENT_PROJECT'))
        self.apply_button.setObjectName('ship_apply')
        self.apply_button.clicked.connect(self.apply)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._loading = False
        self._refresh_tree()
        self._refresh_bindings()
        self._refresh_preview()
        self.preview.frame_all()
        self.tabs.currentChanged.connect(self._section_changed)
        self.enter_section(section)

    def _page(self, label):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, label)
        return layout

    def _spin(self, name, value, low, high, decimals=3):
        field = QDoubleSpinBox(self)
        field.setObjectName(name)
        field.setDecimals(decimals)
        field.setRange(low, high)
        field.setValue(float(value))
        return field

    def _button(self, label, callback, name):
        button = QPushButton(label, self)
        button.setObjectName(name)
        button.clicked.connect(callback)
        return button

    def _model_page(self):
        layout = self._page('Hull & Mounts')
        vehicle = deepcopy(self.scene.settings.get('vehicle') or {})
        vehicle['display_name'] = self.config['vessel_name']
        self.vehicle_fields = make_vehicle_fields(vehicle, self)
        self.vehicle = self.vehicle_fields
        self.vessel_name = self.vehicle_fields['display_name']
        self.vessel_name.setObjectName('ship_vessel_name')
        form = QFormLayout()
        for key, label in FIELD_LABELS.items():
            form.addRow('Ship name' if key == 'display_name' else label, self.vehicle_fields[key])
        layout.addLayout(form)
        self.tree = QTreeWidget(self)
        self.tree.setObjectName('ship_hierarchy')
        self.tree.setHeaderLabels(['Object / original hierarchy', 'Original role'])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self._model_selection)
        self.tree.setMinimumHeight(180)
        layout.addWidget(self.tree)
        self.transform_fields = {}
        transforms = QFormLayout()
        for key, title in [('position', 'Local position XYZ (m)'), ('rotation', 'Local rotation XYZ (°)'),
                           ('scale', 'Local scale XYZ')]:
            row = QWidget(self)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            controls = []
            for axis in 'XYZ':
                field = self._spin('ship_' + key + '_' + axis.lower(), 1 if key == 'scale' else 0, -100000, 100000)
                field.valueChanged.connect(self._edit_transform)
                controls.append(field)
                line.addWidget(field)
            self.transform_fields[key] = controls
            transforms.addRow(title, row)
        layout.addLayout(transforms)
        layout.addWidget(self._button('Add OBJ / ZIP (keep objects & materials)', self.import_model, 'ship_import'))
        self.binding_list = QListWidget(self)
        self.binding_list.setObjectName('ship_bindings')
        self.binding_list.setMinimumHeight(95)
        self.binding_list.currentItemChanged.connect(self._select_binding)
        layout.addWidget(self.binding_list)
        bindings = QFormLayout()
        self.binding_name = QLineEdit(self)
        self.binding_name.setObjectName('ship_binding_name')
        self.binding_role = QComboBox(self)
        self.binding_role.setObjectName('ship_binding_role')
        for role in ROLES:
            self.binding_role.addItem(ROLE_LABELS[role], role)
        self.binding_role.currentIndexChanged.connect(self._binding_role_changed)
        self.binding_parent = QComboBox(self)
        self.binding_parent.setObjectName('ship_binding_parent')
        self.binding_axis = QComboBox(self)
        self.binding_axis.addItems(list('XYZ'))
        self.binding_axis.setCurrentText('Y')
        self.binding_axis.setObjectName('ship_binding_axis')
        bindings.addRow('Mount name', self.binding_name)
        bindings.addRow('Ship role (save settings)', self.binding_role)
        bindings.addRow('Parent mount', self.binding_parent)
        bindings.addRow('Rotation axis', self.binding_axis)
        row = QWidget(self)
        xyz = QHBoxLayout(row)
        xyz.setContentsMargins(0, 0, 0, 0)
        self.pivot_fields = []
        for axis in 'XYZ':
            field = self._spin('ship_pivot_' + axis.lower(), 0, -100000, 100000)
            xyz.addWidget(QLabel(axis, self))
            xyz.addWidget(field)
            self.pivot_fields.append(field)
        bindings.addRow('Explicitly enter world pivot (m)', row)
        self.pivot_confirmed = QCheckBox(tr('CONFIRM_THE_ABOVE_PIVOT_IS_SPECIFIED_BY_ME_DO_NOT_INFER_GRID_2'), self)
        self.pivot_confirmed.setObjectName('ship_pivot_confirmed')
        bindings.addRow(self.pivot_confirmed)
        layout.addLayout(bindings)
        controls = QHBoxLayout()
        controls.addWidget(self._button('Bind / update selected object', self.bind_selection, 'ship_bind_selection'))
        controls.addWidget(self._button('New mount', self.new_binding, 'ship_new_binding'))
        controls.addWidget(self._button('Delete mount', self.remove_binding, 'ship_remove_binding'))
        layout.addLayout(controls)
        note = QLabel(tr('MOUNTS_ARE_SAVED_ONLY_IN_SHIP_BINDINGS_ORIGINAL_NODE_ROLE_ME_2'), self)
        note.setWordWrap(True)
        layout.addWidget(note)

    def _water_page(self):
        layout = self._page('Sailing & Buoyancy')
        note = QLabel(RUNTIME_NOTICE, self)
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.waterline = self._spin('ship_waterline_y_m', self.config['waterline_y_m'], -100000, 100000)
        form.addRow('Offline waterline Y (model world coordinates m)', self.waterline)
        self.waterline.valueChanged.connect(self._refresh_preview)
        self.show_waterline = QCheckBox(tr('SHOW_REAL_MESH_WATERLINE_INTERSECTION_PROBE_POSITIONS_2'), self)
        self.show_waterline.setObjectName('ship_show_waterline')
        self.show_waterline.setChecked(True)
        self.show_waterline.toggled.connect(self._refresh_preview)
        form.addRow(self.show_waterline)
        self.water_fields = {}
        for key, (low, high) in RANGES.items():
            field = self._spin('ship_water_' + key, self.config['water'][key], low, high, 5 if key == 'substep_s' else 3)
            self.water_fields[key] = field
            field.valueChanged.connect(self._refresh_preview)
            form.addRow(WATER_LABELS.get(key, key), field)
        layout.addLayout(form)
        layout.addStretch()

    def _weapons_page(self):
        layout = self._page('Ship Weapons')
        text = QLabel(tr('SELECT_A_MODEL_OBJECT_AND_EXPLICITLY_SPECIFY_THE_TURRET_YAW_2'), self)
        text.setWordWrap(True)
        layout.addWidget(text)
        row = QHBoxLayout()
        row.addWidget(self._button('Bind turret', lambda: self.prepare_binding('turret'), 'ship_bind_turret'))
        row.addWidget(self._button('Bind ship gun', lambda: self.prepare_binding('gun'), 'ship_bind_gun'))
        layout.addLayout(row)
        form = QFormLayout()
        self.weapon_fields = {}
        for key, label, low, high in WEAPON_LABELS:
            field = self._spin('ship_weapon_' + key, self.config['weapon_defaults'][key], low, high,
                               0 if key == 'ammo_count' else 3)
            self.weapon_fields[key] = field
            form.addRow(label, field)
        self.preview_binding = QComboBox(self)
        self.preview_binding.setObjectName('ship_preview_binding')
        self.preview_binding.currentIndexChanged.connect(self._refresh_preview)
        self.preview_angle = self._spin('ship_preview_angle', 0, -360, 360)
        self.preview_angle.valueChanged.connect(self._refresh_preview)
        form.addRow('Mount attitude preview', self.preview_binding)
        form.addRow('Preview yaw / pitch / blade angle (°)', self.preview_angle)
        layout.addLayout(form)
        layout.addWidget(self._button('Preview reset', lambda: self.preview_angle.setValue(0), 'ship_pose_reset'))
        layout.addStretch()

    def _armor_page(self):
        layout = self._page('Armor & Collision')
        form = QFormLayout()
        self.armor_thickness = self._spin('ship_armor_thickness', self.config['armor']['default_thickness_mm'], 0, 2000)
        form.addRow('Initial thickness (mm) for newly imported collision faces', self.armor_thickness)
        layout.addLayout(form)
        self.collision_summary = QLabel(self)
        self.collision_summary.setWordWrap(True)
        layout.addWidget(self.collision_summary)
        layout.addWidget(self._button('Import dedicated collision OBJ', self.import_collision, 'ship_import_collision'))
        layout.addWidget(self._button('Edit collision face thickness / class / position', self.edit_armor, 'ship_edit_armor'))
        note = QLabel(tr('COLLISION_AND_APPEARANCE_ARE_SELECTED_SEPARATELY_ARMOR_FACES_2'), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()

    def _modules_page(self):
        layout = self._page('Crew & Modules')
        form = QFormLayout()
        self.crew_counts = {}
        for role in CREW_ROLES:
            field = QSpinBox(self)
            field.setObjectName('ship_crew_' + role)
            field.setRange(0, 20)
            field.setValue(sum(seat['role'] == role for seat in self.config['crew']))
            self.crew_counts[role] = field
            form.addRow(CREW_LABELS[role] + 'Count', field)
        layout.addLayout(form)
        note = QLabel(tr('DURABILITY_IS_A_SHIP_DESIGN_VALUE_NOT_FROM_THE_HOST_VEHICLE_2'), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addWidget(self._button('Edit module durability, crew positions and follow preview', self.edit_modules, 'ship_edit_modules'))
        self.module_summary = QLabel(self)
        self.module_summary.setWordWrap(True)
        layout.addWidget(self.module_summary)
        layout.addStretch()

    def _review_page(self):
        layout = self._page('Review & Export')
        self.review_text = QPlainTextEdit(self)
        self.review_text.setObjectName('ship_review_text')
        self.review_text.setReadOnly(True)
        layout.addWidget(self.review_text, 1)
        layout.addWidget(self._button('Re-check current design', self.review, 'ship_validate'))
        self.include_obj = QCheckBox(tr('INCLUDE_OBJ_MTL_AND_AVAILABLE_TEXTURES_2'), self)
        self.include_obj.setChecked(True)
        layout.addWidget(self.include_obj)
        layout.addWidget(self._button('Export offline editable design ZIP', self.export_project, 'ship_export_design'))
        note = QLabel(tr('THE_DESIGN_INCLUDES_WOTPROJ_CONFIG_CHECK_REPORT_GAME_RUNTIME_2'), self)
        note.setWordWrap(True)
        layout.addWidget(note)

    def enter_section(self, section):
        if section not in SECTIONS:
            raise ValueError('Unknown ship editor section: ' + str(section))
        self.tabs.setCurrentIndex(SECTIONS[section])
        self._section_changed(self.tabs.currentIndex())

    def _section_changed(self, index):
        if index == 5:
            self.review()
        self._refresh_preview()

    def _refresh_tree(self):
        self._loading = True
        selected = set(self.selected_ids())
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
            items[uid].setSelected(uid in selected)
        self.tree.expandToDepth(1)
        self._loading = False

    def selected_ids(self):
        return [item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()]

    def _pick(self, uid, extend=False):
        if uid not in self.scene.nodes:
            return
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
            self._loading = True
            node = self.scene.nodes[ids[-1]]
            for key, fields in self.transform_fields.items():
                for field, value in zip(fields, getattr(node, key)):
                    field.setValue(value)
            self._loading = False
        self._refresh_preview()

    def _edit_transform(self):
        if self._loading:
            return
        ids = self.selected_ids()
        if ids:
            node = self.scene.nodes[ids[-1]]
            for key, fields in self.transform_fields.items():
                setattr(node, key, [field.value() for field in fields])
            self._refresh_preview()

    def _binding_role_changed(self):
        self.binding_axis.setCurrentText(ROLE_AXES[self.binding_role.currentData()])

    def _refresh_bindings(self):
        current = self.preview_binding.currentData()
        self.binding_list.blockSignals(True)
        self.binding_parent.blockSignals(True)
        self.preview_binding.blockSignals(True)
        self.binding_list.clear()
        self.binding_parent.clear()
        self.binding_parent.addItem(tr('WORLD_COORDINATES_NO_PARENT_MOUNT'), None)
        self.preview_binding.clear()
        self.preview_binding.addItem(tr('NEUTRAL_ATTITUDE'), None)
        for binding in self.config['bindings']:
            text = '%s · %s · %d objects' % (ROLE_LABELS[binding['role']], binding['name'], len(binding['node_ids']))
            item = QListWidgetItem(text, self.binding_list)
            item.setData(Qt.ItemDataRole.UserRole, binding['id'])
            self.binding_parent.addItem(text, binding['id'])
            self.preview_binding.addItem(text, binding['id'])
        self.preview_binding.setCurrentIndex(max(0, self.preview_binding.findData(current)))
        self.binding_list.blockSignals(False)
        self.binding_parent.blockSignals(False)
        self.preview_binding.blockSignals(False)
        self.new_binding()
        self._refresh_summaries()

    def _select_binding(self, current, previous=None):
        if current is None:
            return
        key = current.data(Qt.ItemDataRole.UserRole)
        binding = next(b for b in self.config['bindings'] if b['id'] == key)
        self._binding_edit_id = key
        self.binding_name.setText(binding['name'])
        self.binding_role.setCurrentIndex(self.binding_role.findData(binding['role']))
        self.binding_axis.setCurrentText(binding['axis'])
        self.binding_parent.setCurrentIndex(max(0, self.binding_parent.findData(binding['parent_id'])))
        for field, value in zip(self.pivot_fields, binding['pivot_world_m']):
            field.setValue(value)
        self.pivot_confirmed.setChecked(True)
        self.tree.clearSelection()
        for item in self.tree.findItems('', Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive):
            item.setSelected(item.data(0, Qt.ItemDataRole.UserRole) in binding['node_ids'])

    def new_binding(self):
        self._binding_edit_id = None
        self.binding_name.clear()
        self.binding_parent.setCurrentIndex(0)
        self.pivot_confirmed.setChecked(False)
        self.binding_list.clearSelection()

    def prepare_binding(self, role):
        self.new_binding()
        self.binding_role.setCurrentIndex(self.binding_role.findData(role))
        self.enter_section('model')

    def bind_selection(self):
        if not self.pivot_confirmed.isChecked():
            self.status.setText(tr('CONFIRM_THE_WORLD_PIVOT_YOU_ENTERED_FIRST_THEN_BUILD_THE_MOU_2'))
            return False
        try:
            config = self._values()
            pose_sign = next((binding.get('pose_sign', 1) for binding in config['bindings']
                              if binding['id'] == self._binding_edit_id), 1)
            self.config = ship_binding(self.scene, self.binding_role.currentData(), self.selected_ids(),
                [field.value() for field in self.pivot_fields], name=self.binding_name.text().strip() or None,
                parent_id=self.binding_parent.currentData(), axis=self.binding_axis.currentText(),
                pose_sign=pose_sign, binding_id=self._binding_edit_id, config=config)
        except (ValueError, KeyError, TypeError) as exc:
            self.status.setText(str(exc))
            return False
        self._refresh_bindings()
        self._refresh_preview()
        self.status.setText(tr('EXPLICIT_PIVOTS_AND_COMPONENT_BINDINGS_HAVE_BEEN_WRITTEN_TO_2'))
        return True

    def remove_binding(self):
        key = self._binding_edit_id
        if not key:
            self.status.setText(tr('SELECT_THE_MOUNT_TO_DELETE_FIRST'))
            return False
        if any(binding.get('parent_id') == key for binding in self.config['bindings']):
            self.status.setText(tr('REBIND_OR_DELETE_CHILD_MOUNTS_FIRST'))
            return False
        self.config['bindings'] = [binding for binding in self.config['bindings'] if binding['id'] != key]
        for marker, attachment in list(self.config['modules']['attachments'].items()):
            if attachment == 'ship:' + key:
                self.config['modules']['attachments'][marker] = 'hull'
        self._refresh_bindings()
        self._refresh_preview()
        return True

    def _values(self):
        result = deepcopy(self.config)
        result['vessel_name'] = self.vessel_name.text()
        result['water'].update({key: field.value() for key, field in self.water_fields.items()})
        result['waterline_y_m'] = self.waterline.value()
        result['weapon_defaults'].update({key: int(field.value()) if key == 'ammo_count' else field.value()
                                           for key, field in self.weapon_fields.items()})
        result['armor']['default_thickness_mm'] = self.armor_thickness.value()
        crew, keys = [], set()
        for role, field in self.crew_counts.items():
            saved = [seat for seat in result['crew'] if seat['role'] == role]
            for index in range(field.value()):
                crew.append(deepcopy(saved[index]) if index < len(saved) else {'role': role, 'duties': ''})
                keys.add(role + str(index + 1))
        result['crew'] = crew
        modules = result['modules']
        modules['crew_positions'] = {key: value for key, value in modules['crew_positions'].items() if key in keys}
        modules['attachments'] = {key: value for key, value in modules['attachments'].items()
                                  if not key.startswith('crew:') or key[5:] in keys}
        return result

    def build_candidate(self):
        self.vehicle_fields['level'].interpretText()
        vehicle = deepcopy(self.scene.settings.get('vehicle') or {})
        vehicle.update({key: field.text().strip() for key, field in self.vehicle_fields.items()})
        errors = validate_vehicle_settings(vehicle)
        if errors:
            raise ValueError('\n'.join(tr(error) for error in errors))
        candidate = deepcopy(self.scene)
        candidate.settings['vehicle'] = vehicle
        apply_ship_config(candidate, self._values())
        return candidate

    def preview_matrices(self):
        _, provider = ship_attachment_context(self.scene, self._values())
        key = self.preview_binding.currentData()
        poses = {}
        if key:
            binding = next(b for b in self.config['bindings'] if b['id'] == key)
            name = 'pitch' if binding['role'] == 'gun' else 'angle' if binding['role'] == 'propeller' else 'yaw'
            poses['ship:' + key] = {name: self.preview_angle.value()}
        return provider(poses)

    def _refresh_preview(self, *args):
        if self._loading:
            return
        try:
            matrices = self.preview_matrices()
            items = []
            for uid, node in self.scene.nodes.items():
                visible, ancestor = node.visible, node.parent
                seen = set()
                while ancestor in self.scene.nodes and ancestor not in seen:
                    seen.add(ancestor)
                    visible = visible and self.scene.nodes[ancestor].visible
                    ancestor = self.scene.nodes[ancestor].parent
                item = dict(id=uid, matrix=matrices[uid], visible=visible, empty=not node.mesh_id)
                if node.mesh_id:
                    mesh = self.scene.meshes[node.mesh_id]
                    material = self.scene.materials.get(mesh.material)
                    item.update(positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs,
                        indices=mesh.indices, color=getattr(material, 'diffuse', (.60, .65, .68)),
                        texture=node.settings.get('preview_texture') or getattr(material, 'diffuse_map', None),
                        material_maps=node.settings.get('material_maps', {}),
                        material_settings=node.settings.get('material_settings', {}),
                        alpha_cutoff=node.settings.get('alpha_cutoff', .1),
                        collision=node.role in ('collision', 'physics', 'trigger'))
                items.append(item)
            if self.tabs.currentIndex() == 1 and self.show_waterline.isChecked():
                from .waterline_marker import contour, quad_item
                triangles = []
                for item in items:
                    if item['empty'] or item.get('collision') or not item['visible']:
                        continue
                    matrix = item['matrix']
                    points = item['positions'] @ matrix[:3, :3].T + matrix[:3, 3]
                    triangles.append(points[item['indices']])
                quads = contour(np.concatenate(triangles), self.waterline.value()) if triangles else None
                if quads is not None:
                    item = quad_item('ship:waterline', quads, (.15, .95, 1.))
                    item['indices'] = item['indices'].reshape(-1, 3)
                    items.append(item)
                from .internal_modules_dialog import marker_mesh
                water = self._values()['water']
                for side in (-1, 1):
                    for end in ('front', 'rear'):
                        point = [side * water['probe_half_width_m'], water['probe_y_m'],
                                 water['probe_front_m'] if end == 'front' else -water['probe_rear_m']]
                        marker = marker_mesh('ship:probe:%s:%d' % (end, side), 'probe', np.eye(4), point)
                        marker['viewport_label'] = 'Buoyancy probe'
                        items.append(marker)
            self.preview.selected = set(self.selected_ids())
            self.preview.active = next(iter(self.preview.selected), None)
            self.preview.set_items(items)
        except (ValueError, TypeError, KeyError, np.linalg.LinAlgError) as exc:
            self.status.setText(str(exc))

    def import_model(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('ADD_SHIP_OBJ_ZIP'), '', 'Model (*.obj *.zip)')
        if not path:
            return False
        try:
            imported, _ = import_ship_model(path)
            self.scene.nodes.update(imported.nodes)
            self.scene.meshes.update(imported.meshes)
            self.scene.materials.update(imported.materials)
            self.scene._temporary.extend(imported._temporary)
        except (OSError, ValueError, KeyError) as exc:
            self.status.setText(str(exc))
            return False
        self._refresh_tree()
        self._refresh_preview()
        self.preview.frame_all()
        return True

    def import_collision(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('IMPORT_SHIP_DEDICATED_COLLISION_OBJ'), '', 'Collision OBJ (*.obj)')
        if not path:
            return False
        try:
            from .design_workflow import collision_obj_surfaces
            surfaces = collision_obj_surfaces(path)
            for surface in surfaces:
                surface['thickness'] = [self.armor_thickness.value()] * len(surface['indices'])
            self.scene.settings['armor_surfaces'] = surfaces
            self.scene.settings['armor_design'] = {'schema': 1, 'overrides': {}}
        except (ValueError, OSError, KeyError) as exc:
            self.status.setText(str(exc))
            return False
        self._refresh_summaries()
        return True

    def edit_armor(self):
        if not self.scene.settings.get('armor_surfaces'):
            self.status.setText(tr('IMPORT_A_DEDICATED_COLLISION_OBJ_FIRST_THEN_EDIT_THICKNESS_A_2'))
            return False
        from .armor_editor import ArmorEditorDialog
        working = self.build_candidate()
        dialog = ArmorEditorDialog(self, working, surfaces=working.settings['armor_surfaces'])
        dialog.setWindowTitle(tr('SHIP_OFFLINE_COLLISION_FACE_DESIGN'))
        dialog.native_button.hide()
        dialog.obj_button.hide()
        dialog.native_export.setChecked(False)
        dialog.native_export.hide()
        dialog.save_status_label.setText(tr('THICKNESS_CLASS_AND_POSITION_ARE_SAVED_IN_THE_OFFLINE_PROJEC_2'))
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            self.scene = working
        finally:
            dialog.deleteLater()
        self._refresh_summaries()
        return True

    def edit_modules(self):
        from .internal_modules_dialog import InternalModulesDialog
        try:
            candidate = self.build_candidate()
            config = candidate.settings['ship']
            parts, provider = ship_attachment_context(candidate, config)
        except (ValueError, TypeError, KeyError) as exc:
            self.status.setText(str(exc))
            return False
        crew = []
        for seat in config['crew']:
            element = Element(seat['role'])
            element.text = seat.get('duties', '')
            crew.append(element)
        saved = config['modules']
        health = saved['health']
        references = [item for item in self.preview.items if item['id'] in candidate.nodes]
        dialog = InternalModulesDialog(self, health, crew, saved, references=references,
                                       parts=parts, pose_provider=provider)
        dialog.setWindowTitle(tr('SHIP_CREW_MODULE_DESIGN_INDEPENDENT_OF_CLIENT_2'))
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            values = dialog.values()
            updated = deepcopy(saved)
            updated['health'].update(values['health'])
            for field in ('positions', 'crew_positions', 'attachments'):
                updated[field] = values[field]
            config['modules'] = updated
            self.config = validate_ship_config(config, self.scene)
        finally:
            dialog.deleteLater()
        self._refresh_summaries()
        return True

    def _refresh_summaries(self):
        self.collision_summary.setText('Dedicated collision surfaces: %d; per-face armor edits: %d.' %
            (len(self.scene.settings.get('armor_surfaces') or []),
             sum(len(faces) for faces in self.scene.settings.get('armor_design', {}).get('overrides', {}).values())))
        modules = self.config['modules']
        self.module_summary.setText('Module positions %d · crew positions %d · follow records %d.\nDesign durability: %s' %
            (len(modules['positions']), len(modules['crew_positions']), len(modules['attachments']),
             '；'.join('%s %d/%d' % (key, *values) for key, values in modules['health'].items())))

    def review(self):
        try:
            report = validate_ship(self.build_candidate())
            self.review_text.setPlainText(report['text'])
            return report
        except (ValueError, KeyError, TypeError) as exc:
            self.review_text.setPlainText(str(exc))
            return {'ok': False, 'errors': [str(exc)]}

    def export_project(self):
        folder = QFileDialog.getExistingDirectory(self, tr('SELECT_DESIGN_PACKAGE_PARENT_DIRECTORY_CREATES_AN_EXCLUSIVE_2'))
        if not folder:
            return False
        try:
            candidate = self.build_candidate()
            output = Path(folder) / ('ship_design_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
            archive = export_ship_project(candidate, output, include_obj=self.include_obj.isChecked())
            self.status.setText('Offline design package: ' + str(archive))
            return archive
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.setText(str(exc))
            return False

    def apply(self):
        if getattr(self.owner, 'scene', self.original_scene) is not self.original_scene:
            self.status.setText(tr('THE_CURRENT_PROJECT_HAS_SWITCHED_PLEASE_REOPEN_THE_SHIP_EDIT_2'))
            return False
        try:
            candidate = self.build_candidate()
            report = validate_ship(candidate)
            if not report['ok']:
                self.status.setText('\n'.join(report['errors']))
                return False
        except (ValueError, TypeError, KeyError, np.linalg.LinAlgError) as exc:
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
        super().accept()
        return True


def run_ship_editor(parent, section='model'):
    dialog = ShipEditor(parent, section)
    try:
        dialog.exec()
        return dialog.committed
    finally:
        dialog.deleteLater()
