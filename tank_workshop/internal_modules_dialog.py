"""Internal damage module stage shown after armor editing."""
from copy import deepcopy

import numpy as np

from PySide6.QtCore import QSignalBlocker
from .i18n import tr
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSpinBox,
                               QVBoxLayout, QWidget)
from .viewport import Viewport

LABELS = {'ammoBay': 'Ammo rack', 'engine': 'Engine', 'fuelTank': 'Fuel tank'}
CREW = {'commander': 'Commander', 'gunner': 'Gunner', 'driver': 'Driver',
        'loader': 'Loader', 'radioman': 'Signalman'}


COLORS = {'ammoBay': (1., .46, .10), 'engine': (.95, .21, .27), 'fuelTank': (1., .83, .18),
          'commander': (.29, .65, 1.), 'gunner': (.68, .38, .98), 'driver': (.26, .86, .52),
          'loader': (.21, .85, .88), 'radioman': (.96, .49, .79)}
MODULE_START = {'ammoBay': (.65, .55, -.65), 'engine': (0., .55, -1.55), 'fuelTank': (-.65, .55, -.95)}


def marker_mesh(uid, role, frame, coords):
    size = (.40, .27, .45) if role in LABELS else (.19, .35, .19)
    positions = np.asarray([(x, y, z) for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)], dtype=np.float32) * size
    indices = np.asarray([(0,2,1),(1,2,3),(4,5,6),(5,7,6),(0,1,4),(1,5,4),
                          (2,6,3),(3,6,7),(0,4,2),(2,4,6),(1,3,5),(3,7,5)], dtype=np.uint32)
    matrix = frame.copy()
    matrix[:3, 3] = (frame @ np.r_[coords, 1.])[:3]
    return dict(id=uid, positions=positions, indices=indices, normals=np.zeros_like(positions),
                uvs=np.zeros((len(positions), 2)), matrix=matrix, collision=True, solid_color=True,
                color=COLORS.get(role, (.75, .82, .98)))


class InternalModulesDialog(QDialog):
    def __init__(self, parent, health, crew, saved=None, *, references=(), frame=None,
                 parts=None, pose_provider=None, hull_id=None):
        super().__init__(parent)
        self.setObjectName('internal_modules_dialog')
        self.setWindowTitle(tr('BUILD_WIZARD_CREW_AND_INTERNAL_MODULES_2'))
        self.defaults = dict(health)
        self.fields = {}
        self.positions = {}
        self.position_defaults = deepcopy(saved or {})
        self.crew = list(crew)
        crew = self.crew
        self._marker_items = {}
        self._marker_fields = {}
        self._frame = np.eye(4) if frame is None else np.asarray(frame, dtype=float)
        self._parts = dict(parts or {})
        self._parts.setdefault('hull', ('Hull', 'hull', hull_id))
        self._pose_provider = pose_provider
        self._matrices = pose_provider({}) if pose_provider else {}
        self._attachment_boxes = {}
        self._pose_fields = {}
        root = QHBoxLayout(self)
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(510)
        scroll.setWidget(panel)
        self.preview = Viewport(self)
        self.preview.setObjectName('internal_module_preview')
        self.preview.setMinimumSize(520, 390)
        self.preview.mode = 'hangar'
        self.preview.gizmo_local = True
        self.preview.selection_locked = True
        self.preview.selectable_ids = set()
        self.preview.picked.connect(self._select_marker)
        self.preview.extended_picked.connect(self._select_marker)
        self.preview.translated.connect(self._move_marker)
        root.addWidget(self.preview, 1)
        root.addWidget(scroll)
        self.resize(1120, 680)
        if self._pose_provider:
            pose_form = QFormLayout()
            for key, (name, role, _) in self._parts.items():
                if role not in ('turret', 'gun'):
                    continue
                spin = QDoubleSpinBox(panel)
                limit = 180 if role == 'turret' else 90
                spin.setRange(-limit, limit)
                spin.setSuffix('°')
                spin.valueChanged.connect(self._refresh_pose)
                self._pose_fields[key] = spin
                pose_form.addRow(name + (' yaw preview' if role == 'turret' else ' pitch preview'), spin)
            if self._pose_fields:
                reset = QPushButton(tr('RESET_PREVIEW_2'), panel)
                reset.clicked.connect(self._reset_pose)
                pose_form.addRow(reset)
                layout.addLayout(pose_form)
        layout.addWidget(QLabel(tr('XYZ_IS_THE_LOCAL_COORDINATE_METERS_OF_THE_SELECTED_FOLLOW_PA'), panel))
        group = QGroupBox(tr('MODULE_DURABILITY_AND_POSITION'), self)
        form = QFormLayout(group)
        for key, label in LABELS.items():
            if key not in health:
                form.addRow(label, QLabel(tr('CURRENT_TEMPLATE_HAS_NO_READABLE_DURABILITY_DATA_2'), group))
            else:
                row = QWidget(group)
                controls = QHBoxLayout(row)
                controls.setContentsMargins(0, 0, 0, 0)
                maximum, repair = QSpinBox(row), QSpinBox(row)
                maximum.setObjectName(key + '_max_health')
                repair.setObjectName(key + '_max_regen_health')
                values = self.position_defaults.get('health', {}).get(key, health[key])
                maximum.setRange(1, max(65535, values[0]))
                maximum.setValue(values[0])
                repair.setRange(0, maximum.value())
                repair.setValue(values[1])
                maximum.valueChanged.connect(repair.setMaximum)
                for caption, control in (('Max durability', maximum), ('Repair durability', repair)):
                    controls.addWidget(QLabel(caption, row))
                    controls.addWidget(control)
                self.fields[key] = (maximum, repair)
                form.addRow(label, row)
            position_row = QWidget(group)
            xyz = QHBoxLayout(position_row)
            xyz.setContentsMargins(0, 0, 0, 0)
            position = (self.position_defaults.get('positions', {}).get(key)
                        if isinstance(self.position_defaults.get('positions', {}), dict) else None) or MODULE_START[key]
            controls_xyz = []
            for axis, value in zip('XYZ', position):
                control = QDoubleSpinBox(position_row)
                control.setObjectName(key + '_position_' + axis.lower())
                control.setRange(-200.0, 200.0)
                control.setDecimals(3)
                control.setSuffix(' m')
                control.setValue(float(value))
                xyz.addWidget(QLabel(axis, position_row));xyz.addWidget(control)
                controls_xyz.append(control)
            self.positions[key] = controls_xyz
            form.addRow(label + 'Position', position_row)
            form.addRow(label + 'Follow', self._attachment_box('module:' + key))
        layout.addWidget(group)
        names = [CREW.get(seat.tag, seat.tag) +
                 ('(also serves as ' + '、'.join(CREW.get(role, role) for role in seat.text.split()) + '）'
                  if seat.text and seat.text.strip() else '') for seat in crew]
        roster = QLabel('Crew: ' + ('、'.join(names) if names else 'Current template has no crew data'), self)
        roster.setWordWrap(True)
        layout.addWidget(roster)
        crew_group = QGroupBox(tr('CREW_SEAT_AND_FOLLOW_PART_2'), self)
        crew_form = QFormLayout(crew_group)
        self.crew_positions = {}
        crew_names = {}
        stored = self.position_defaults.get('crew_positions', {})
        for index, seat in enumerate(crew):
            role = seat.tag
            ordinal = sum(1 for before in crew[:index + 1] if before.tag == role)
            key = role + str(ordinal)
            start = ((index % 3 - 1) * .50, .85, .9 + (index // 3) * .55)
            coords = stored.get(key, start) if isinstance(stored, dict) else start
            row = QWidget(crew_group); row_layout = QHBoxLayout(row); row_layout.setContentsMargins(0, 0, 0, 0)
            controls = []
            for axis, value in zip('XYZ', coords):
                spin = QDoubleSpinBox(row); spin.setObjectName('crew_' + key + '_' + axis.lower())
                spin.setRange(-200.0, 200.0); spin.setDecimals(3); spin.setSuffix(' m'); spin.setValue(float(value))
                row_layout.addWidget(QLabel(axis, row)); row_layout.addWidget(spin); controls.append(spin)
            self.crew_positions[key] = controls
            name = CREW.get(role, role)
            if sum(other.tag == role for other in crew) > 1:
                name += f' {ordinal}'
            crew_names[key] = name
            crew_form.addRow(name, row)
            crew_form.addRow(name + 'Follow', self._attachment_box('crew:' + key))
        layout.addWidget(crew_group)
        note = QLabel(tr('POSITION_AND_FOLLOW_RELATION_ARE_SAVED_TO_THE_PROJECT_FOR_WO_2'), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(self)
        buttons.addButton('Finish', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton('Skip', QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._references = [dict(item, reference_opacity=.20, color=(.73,.81,.90),
                                 reference_outline=(.69,.88,1.)) for item in references
                            if item.get('visible', True) and not item.get('empty') and not item.get('collision')]
        for key, fields in self.positions.items():
            self._add_marker('module:' + key, key, LABELS[key], fields)
        for key, fields in self.crew_positions.items():
            self._add_marker('crew:' + key, key.rstrip('0123456789'), crew_names[key], fields)
        self.preview.selectable_ids = set(self._marker_items)
        self.preview.set_items(self._references + list(self._marker_items.values()))
        self._refresh_pose()
        self.preview.frame_all()

    def _attachment_box(self, uid):
        box = QComboBox(self)
        saved = self.position_defaults.get('attachments', {}).get(uid, 'hull')
        for key, (name, _, _) in self._parts.items():
            box.addItem(name, key)
        if box.findData(saved) < 0:
            box.addItem(tr('ORIGINAL_FOLLOW_PART_IS_MISSING_2'), saved)
        box.setCurrentIndex(box.findData(saved))
        box.currentIndexChanged.connect(lambda _index: self._change_attachment(uid))
        self._attachment_boxes[uid] = box
        return box

    def _marker_frame(self, uid):
        key = self._attachment_boxes[uid].currentData()
        part = self._parts.get(key, self._parts['hull'])
        return self._matrices.get(part[2], self._frame)

    def _change_attachment(self, uid):
        # Convert the previous world center into the new parent's posed coordinates.
        self._move_marker(uid, self._marker_items[uid]['matrix'][:3, 3].copy())

    def _reset_pose(self):
        for spin in self._pose_fields.values():
            with QSignalBlocker(spin):
                spin.setValue(0)
        self._refresh_pose()

    def _refresh_pose(self, *_):
        if self._pose_provider:
            poses = {}
            for key, spin in self._pose_fields.items():
                _, role, node_id = self._parts[key]
                poses[node_id] = {'yaw' if role == 'turret' else 'pitch': spin.value()}
            self._matrices = self._pose_provider(poses)
            for item in self._references:
                if item['id'] in self._matrices:
                    item['matrix'] = self._matrices[item['id']]
        for uid in self._marker_items:
            self._sync_marker(uid)
        self.preview.update()

    def _add_marker(self, uid, role, name, fields):
        self._marker_fields[uid] = fields
        item = marker_mesh(uid, role, self._marker_frame(uid), [field.value() for field in fields])
        item['viewport_label'] = name
        self._marker_items[uid] = item
        for field in fields:
            field.setStyleSheet('QDoubleSpinBox { border-bottom: 2px solid rgb(%d,%d,%d); }' %
                                tuple(int(c*255) for c in self._marker_items[uid]['color']))
            field.valueChanged.connect(lambda _value, uid=uid: self._sync_marker(uid))

    def _select_marker(self, uid):
        if uid in self._marker_items:
            self.preview.selected = {uid}
            self.preview.active = uid
            self.preview.update()

    def _sync_marker(self, uid):
        coords = [field.value() for field in self._marker_fields[uid]]
        frame = self._marker_frame(uid)
        matrix = frame.copy()
        matrix[:3, 3] = (frame @ np.r_[coords, 1.])[:3]
        self._marker_items[uid]['matrix'] = matrix
        self.preview.update()

    def _move_marker(self, uid, world):
        if uid in self._marker_fields:
            local = np.linalg.solve(self._marker_frame(uid), np.r_[world, 1.])
            for field, value in zip(self._marker_fields[uid], local):
                with QSignalBlocker(field):
                    field.setValue(float(value))
            self._sync_marker(uid)

    def changes(self):
        return {key: list(values) for key, fields in self.fields.items()
                if (values := tuple(field.value() for field in fields)) != tuple(self.defaults[key])}
    def values(self):
        return {'health': self.changes(),
                'attachments': {uid: box.currentData() for uid, box in self._attachment_boxes.items()},
                'positions': {key: [field.value() for field in fields]
                              for key, fields in self.positions.items()},
                'crew_positions': {key: [field.value() for field in fields]
                                   for key, fields in self.crew_positions.items()}}


def run_internal_modules_stage(parent):
    from .internal_modules import module_health
    from .internal_module_frames import attachment_context
    sources = parent.wizard_sources()
    nation = parent.vehicle['nation'].text().strip()
    host = parent.host_vehicle.currentText().strip()
    vehicle = sources.xml(f'scripts/item_defs/vehicles/{nation}/{host}.xml')
    current = parent.scene.settings.get('internal_module_health', {})
    crew = vehicle.find('crew')
    items = parent.viewport.items
    # The damage statistics still come from the base template. Attachment
    # mounts belong to the actual edited vehicle, not that donor's geometry.
    attachment_vehicle = None
    own_name = parent.vehicle['name'].text().strip()
    if own_name:
        try:
            attachment_vehicle = sources.xml(f'scripts/item_defs/vehicles/{nation}/{own_name}.xml')
        except FileNotFoundError:
            pass
    parts, pose_provider = attachment_context(parent.scene, attachment_vehicle)
    dialog = InternalModulesDialog(parent, module_health(sources, nation, vehicle),
                                   list(crew) if crew is not None else [], current,
                                   references=items, parts=parts, pose_provider=pose_provider)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        values = dialog.values()
        updated = deepcopy(current)
        for key in dialog.fields:
            updated.get('health', {}).pop(key, None)
        updated['health'] = {**updated.get('health', {}), **values['health']}
        updated['positions'] = values['positions']
        updated['crew_positions'] = values['crew_positions']
        updated['attachments'] = values['attachments']
        updated = {key: value for key, value in updated.items() if value}
    finally:
        dialog.deleteLater()
    if updated != current:
        parent.snapshot()
        if updated:
            parent.scene.settings['internal_module_health'] = updated
        else:
            parent.scene.settings.pop('internal_module_health', None)
        parent.mark_dirty()
    return True
