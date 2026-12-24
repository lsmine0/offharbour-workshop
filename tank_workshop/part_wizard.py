"""Four-step linear part picker with a live 3D preview.

Step 1 hull, step 2 chassis, step 3 turret (skippable for casemate tank
destroyers), step 4 gun. Each step lists only its own role, and the preview
shows everything chosen so far, positioned with the real source mounts.

The preview doubles as an editor. Everything placed is an instance, so a part
can be picked, moved with G, rotated with R, scaled with S, constrained to
X/Y/Z, and duplicated in place with Shift+D; Esc rolls the current modal edit
back.
"""
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
import copy
import re
import traceback
import time
import posixpath

import numpy as np
import shiboken6
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut, QPainter, QPen, QBrush, QColor, QPolygonF
from PySide6.QtCore import QPointF
from .i18n import tr
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QSlider, QScrollArea, QVBoxLayout, QWidget)

from .component_library import import_part, list_vehicle_parts
from .core import Node, Scene, compose
from .hidden_turret import gun_mount, hull_turret_ring
from .viewport import Viewport

STEPS = (
    ('hull', 'Step 1: pick a body for it', 'Only hulls are listed. Picking one previews the hull on the right immediately.'),
    ('chassis', 'Step 2: pick some shoes for it', 'The same-vehicle tracks are fitted by default; pick another on the left anytime and preview on the right immediately.'),
    ('turret', 'Step 3: what kind of head should it have',
     'Only turrets are listed. For a turretless tank (tank destroyer), tick Skip below; the main gun is still fitted.'),
    ('gun', 'Step 4: fit it with a weapon', 'Only main guns are listed. The preview on the right shows the fully assembled tank.'),
)

SHORTCUT_HINT = ('G move · R rotate · S scale · X/Y/Z axis constraint while transforming · X delete · Ctrl+Z undo'
                 ' · Shift+D duplicate · Esc cancel')

# Stage two of the same linear guide: once a gun exists the barrel starts
# pitching, every part position locks, and only the pivot origin stays editable.
PITCH_STEP = ('pitch', 'Step 5: adjust your gun barrel',
              'Model coordinates can no longer be adjusted at this stage; use the sliders below for elevation, and the coordinate axes in the image for the pivot.')
PITCH_STEP_INDEX = len(STEPS)
TURRET_STEP = ('turret_pivot', 'Step 6: adjust the turret origin',
               'Adjust the turret elevation limits and rotation center.')
TURRET_STEP_INDEX = len(STEPS) + 1
CHASSIS_STEP_INDEX = len(STEPS) + 2
CHASSIS_STEP = ('chassis_turn', 'Step 7: adjust hull traverse speed',
                'The whole vehicle turns in place at the chassis traverse speed; the model and pivot are locked at this stage, but you can still orbit to view.')
MOBILITY_STEP_INDEX = len(STEPS) + 3
MOBILITY_STEP = ('mobility', 'Step 8: adjust tank mobility',
                 'The tank drives straight along a 3D road; roadside trees and houses serve as speed references; values are written to the vehicle speedLimits.')
TURRET_HINT = 'This stage: G only moves the turret pivot origin · left/right limits adjustable (adding up to 360° means free rotation) · other transforms locked'


MOBILITY_HUD = ('Current %(current).1f km/h · set top speed %(maximum).1f km/h · predicted reachable %(reachable).1f km/h · '
               'Acceleration %(accel).2f m/s² · %(mode)s · travelled %(travelled).1f m')


YAW_DEFAULT = (15.0, 15.0)
TURRET_FULL = 180.0
# Slider headroom: the source values are a starting point, not a hard ceiling.
ELEVATION_CAP = 90.0
DEPRESSION_CAP = 30.0
PITCH_HINT = 'This stage: G only moves the main gun pivot origin · sliders adjust elevation/depression · rotate, scale, duplicate, delete locked'
PITCH_DEFAULT = (-8.0, 20.0)


def _source_guns(root, part):
    """Prefer the named source component; older fixtures use a literal <gun>."""
    guns = [gun for container in root.iter('guns') for gun in container]
    guns.extend(gun for gun in root.iter('gun') if gun not in guns)
    label = str((part or {}).get('label') or '')
    matches = [gun for gun in guns if gun.tag == label]
    return matches or guns


def gun_pitch_limits(sources, gun_part):
    """(min, max) pitch in degrees from the source vehicle XML, else safe defaults."""
    low, high = PITCH_DEFAULT
    part = gun_part or {}
    nation, vehicle = part.get('nation'), part.get('vehicle')
    if not nation or not vehicle:
        return low, high
    try:
        root = sources.xml('scripts/item_defs/vehicles/%s/%s.xml' % (nation, vehicle))
    except (OSError, ValueError, AttributeError):
        return low, high
    for element in _source_guns(root, part):
        limits = element.find('pitchLimits')
        if limits is None:
            continue
        try:
            lo = float(limits.findtext('minPitch'))
            hi = float(limits.findtext('maxPitch'))
        except (TypeError, ValueError):
            continue
        if np.isfinite([lo, hi]).all() and lo < 0 < hi:
            return lo, hi
    return low, high


def turret_yaw_limits(sources, gun_part):
    """The turret's rotation limit as (min, max) degrees, or None for a free 360°.

    Every vehicle has a turret in the game data; a casemate tank destroyer just
    has one whose gun carries ``turretYawLimits`` (for example SU-100: -12 12).
    A freely turning turret omits that field entirely.
    """
    part = gun_part or {}
    nation, vehicle = part.get('nation'), part.get('vehicle')
    if not nation or not vehicle:
        return None
    try:
        root = sources.xml('scripts/item_defs/vehicles/%s/%s.xml' % (nation, vehicle))
    except (OSError, ValueError, AttributeError):
        return None
    # Real vehicle XML names each gun after its own component, so the limits are
    # read from every <guns> container rather than from a literal <gun> tag.
    for gun in _source_guns(root, part):
        values = (gun.findtext('turretYawLimits') or '').split()
        if len(values) != 2:
            continue
        try:
            low, high = float(values[0]), float(values[1])
        except ValueError:
            continue
        if not np.isfinite([low, high]).all() or not low < high:
            continue
        if high - low >= 360:
            return None
        return low, high
    return None


def _turret_speed_source(sources, turret_part=None, gun_part=None):
    """Exact component lookup, following at most four nation-local resource hops."""
    part = turret_part or gun_part or {}
    nation, vehicle, label = (part.get('nation'), part.get('vehicle'), part.get('label'))
    fallback = (30.0, 'Source turret traverse speed not read; using default value 30.0°/s.')
    if not nation or not vehicle or not label:
        return fallback
    prefix = 'scripts/item_defs/vehicles/%s/' % nation
    vehicle_path = prefix + vehicle + '.xml'
    cache = {}

    def load(path):
        if path not in cache:
            cache[path] = sources.xml(path)
        return cache[path]

    def exact(root, name):
        if root.tag == name:
            return root
        shared = root.find('shared')
        containers = ([shared] if shared is not None else []) + [root]
        containers.extend(group for group in root if re.fullmatch(r'turrets\d*', group.tag))
        return next((node for container in containers for node in container if node.tag == name), None)

    def chain(node, path, name):
        seen = set()
        registry_path = prefix + 'components/turrets.xml'
        while node is not None and len(seen) < 4 and (path, name) not in seen:
            seen.add((path, name))
            yield node
            reference = (node.get('resource') or node.get('ref') or
                         node.findtext('resource') or node.text or '').strip().replace(chr(92), '/')
            if '.xml' in reference:
                resource, _, component = reference.partition('#')
                for separator in ('.xml:', '.xml/'):
                    if not component and separator in resource:
                        resource, component = resource.split(separator, 1)
                        resource += '.xml'
                resource = (resource if resource.startswith('scripts/') else
                            posixpath.normpath(posixpath.join(posixpath.dirname(path), resource)))
                if not resource.startswith(prefix) or '..' in resource.split('/'):
                    return
                path, name = resource, component or name
            elif reference and reference.replace('_', '').isalnum():
                path, name = registry_path, reference
            elif path != registry_path:
                path = registry_path
            else:
                return
            try:
                node = exact(load(path), name)
            except (OSError, ValueError, AttributeError, KeyError):
                return

    try:
        root = load(vehicle_path)
        turrets = [node for group in root if re.fullmatch(r'turrets\d*', group.tag)
                   for node in group]
        if turret_part:
            turret = next((node for node in turrets if node.tag == label), None)
        else:
            turret = next((node for node in turrets
                           if any(gun.tag == label for block in chain(node, vehicle_path, node.tag)
                                  for gun in block.findall('guns/*'))), None)
        if turret is None:
            return fallback
        speed = None
        for block in chain(turret, vehicle_path, turret.tag):
            try:
                value = float(block.findtext('rotationSpeed'))
                if np.isfinite(value) and value > 0:
                    speed = value
                    break
            except (TypeError, ValueError):
                continue
        if speed is not None:
            return speed, 'Source turret %s / %s: %.3f°/s; switching steps keeps edits.' % (vehicle, turret.tag, speed)
    except (OSError, ValueError, AttributeError, KeyError):
        pass
    return fallback


def _chassis_speed_source(sources, chassis_part=None):
    """Exact component lookup, following at most four nation-local resource hops."""
    part = chassis_part or {}
    nation, vehicle, label = (part.get('nation'), part.get('vehicle'), part.get('label'))
    fallback = (30.0, 'Source chassis traverse speed not read; using default value 30.0°/s.')
    if not nation or not vehicle or not label:
        return fallback
    prefix = 'scripts/item_defs/vehicles/%s/' % nation
    vehicle_path = prefix + vehicle + '.xml'
    cache = {}

    def load(path):
        if path not in cache:
            cache[path] = sources.xml(path)
        return cache[path]

    def exact(root, name):
        if root.tag == name:
            return root
        shared = root.find('shared')
        containers = ([shared] if shared is not None else []) + [root]
        containers.extend(group for group in root if group.tag == 'chassis')
        return next((node for container in containers for node in container if node.tag == name), None)

    def chain(node, path, name):
        seen = set()
        registry_path = prefix + 'components/chassis.xml'
        while node is not None and len(seen) < 4 and (path, name) not in seen:
            seen.add((path, name))
            yield node
            reference = (node.get('resource') or node.get('ref') or
                         node.findtext('resource') or node.text or '').strip().replace(chr(92), '/')
            if '.xml' in reference:
                resource, _, component = reference.partition('#')
                for separator in ('.xml:', '.xml/'):
                    if not component and separator in resource:
                        resource, component = resource.split(separator, 1)
                        resource += '.xml'
                resource = (resource if resource.startswith('scripts/') else
                            posixpath.normpath(posixpath.join(posixpath.dirname(path), resource)))
                if not resource.startswith(prefix) or '..' in resource.split('/'):
                    return
                path, name = resource, component or name
            elif reference and reference.replace('_', '').isalnum():
                path, name = registry_path, reference
            elif path != registry_path:
                path = registry_path
            else:
                return
            try:
                node = exact(load(path), name)
            except (OSError, ValueError, AttributeError, KeyError):
                return

    try:
        root = load(vehicle_path)
        turrets = [node for group in root if group.tag == 'chassis'
                   for node in group]
        turret = next((node for node in turrets if node.tag == label), None)
        if turret is None:
            return fallback
        speed = None
        for block in chain(turret, vehicle_path, turret.tag):
            try:
                value = float(block.findtext('rotationSpeed'))
                if np.isfinite(value) and value > 0:
                    speed = value
                    break
            except (TypeError, ValueError):
                continue
        if speed is not None:
            return speed, 'Source chassis %s / %s: %.3f°/s; switching steps keeps edits.' % (vehicle, turret.tag, speed)
    except (OSError, ValueError, AttributeError, KeyError):
        pass
    return fallback


def turret_rotation_speed(sources, turret_part=None, gun_part=None):
    """Source turret rotationSpeed in degrees/second, or the explicit 30°/s default."""
    return _turret_speed_source(sources, turret_part, gun_part)[0]


def yaw_rotation(pivot, degrees):
    """Rotate about the vertical axis through ``pivot``; positive turns left."""
    angle = np.radians(float(degrees))
    cosine, sine = np.cos(angle), np.sin(angle)
    rotation = np.eye(4)
    rotation[0, 0] = cosine
    rotation[0, 2] = sine
    rotation[2, 0] = -sine
    rotation[2, 2] = cosine
    origin = np.eye(4)
    origin[:3, 3] = np.asarray(pivot, dtype=float)
    inverse = np.eye(4)
    inverse[:3, 3] = -np.asarray(pivot, dtype=float)
    return origin @ rotation @ inverse


def pitch_rotation(pivot, degrees_up):
    """Rotate about the lateral axis through ``pivot``; positive lifts the barrel."""
    angle = np.radians(-float(degrees_up))
    cosine, sine = np.cos(angle), np.sin(angle)
    rotation = np.eye(4)
    rotation[1, 1] = cosine
    rotation[1, 2] = -sine
    rotation[2, 1] = sine
    rotation[2, 2] = cosine
    origin = np.eye(4)
    origin[:3, 3] = np.asarray(pivot, dtype=float)
    inverse = np.eye(4)
    inverse[:3, 3] = -np.asarray(pivot, dtype=float)
    return origin @ rotation @ inverse


def chassis_hull_position(sources, chassis_part):
    """Where the hull sits on the chosen chassis, from its source vehicle XML."""
    nation, vehicle, label = (chassis_part.get('nation'), chassis_part.get('vehicle'),
                              chassis_part.get('label'))
    if not nation or not vehicle:
        return [0.0, 0.0, 0.0]
    try:
        root = sources.xml('scripts/item_defs/vehicles/%s/%s.xml' % (nation, vehicle))
    except (OSError, ValueError):
        return [0.0, 0.0, 0.0]
    chassis = root.find('chassis')
    if chassis is not None:
        for component in chassis:
            if label and component.tag != label:
                continue
            text = component.findtext('hullPosition')
            if text:
                values = [float(v) for v in text.split()]
                if len(values) == 3:
                    return values
    return [0.0, 0.0, 0.0]


def assembly_offsets(sources, chosen):
    """World offsets for each role; a missing turret still mounts the gun.

    chosen: {'chassis': part|None, 'hull': part|None, 'turret': part|None, 'gun': part|None}
    """
    offsets = {'chassis': [0.0, 0.0, 0.0], 'hull': [0.0, 0.0, 0.0],
               'turret': [0.0, 0.0, 0.0], 'gun': [0.0, 0.0, 0.0],
               'hidden_turret': False}
    chassis, hull = chosen.get('chassis'), chosen.get('hull')
    turret, gun = chosen.get('turret'), chosen.get('gun')
    hull_base = chassis_hull_position(sources, chassis) if chassis else [0.0, 0.0, 0.0]
    offsets['hull'] = hull_base
    ring = [0.0, 0.0, 0.0]
    if hull:
        ring = hull_turret_ring(sources, hull)
    if turret:
        turret_world = [hull_base[i] + ring[i] for i in range(3)]
        offsets['turret'] = turret_world
        if gun:
            local = gun_mount(sources, gun, turret.get('label'))
            offsets['gun'] = [turret_world[i] + local[i] for i in range(3)]
    elif gun:
        # No turret body: keep the invisible pivot at the ring and mount the gun there.
        offsets['hidden_turret'] = True
        turret_world = [hull_base[i] + ring[i] for i in range(3)]
        offsets['turret'] = turret_world
        local = gun_mount(sources, gun)
        offsets['gun'] = [turret_world[i] + local[i] for i in range(3)]
    return offsets


def instance_item_id(instance_id, index=0):
    """Viewport item id: the instance id itself for its first node."""
    return str(instance_id) if index == 0 else '%s#%d' % (instance_id, index)


def instance_of_item_id(item_id):
    """Instance id behind a viewport item id (extra nodes carry a #index suffix)."""
    return str(item_id).split('#', 1)[0]


class PartAssemblyWizard(QDialog):
    """Assemble models, optionally ending before the pitch/performance stages."""

    def __init__(self, parent, sources, nation='ussr', vehicle=None, model_only=False):
        super().__init__(parent)
        self.model_only = model_only
        self.sources = sources
        self.nation = nation
        self.setWindowTitle(tr('PICK_TANK_PARTS_BY_STEP'))
        self.setObjectName('part_assembly_wizard')
        self.resize(1280, 720)
        self._step = 0
        self._chosen = {'hull': None, 'chassis': None, 'turret': None, 'gun': None}
        self._offsets = {}
        self._catalog_cache = {}
        self.skip_turret = False
        self.selected_parts = []
        self._instances = []
        self._instance_nodes = {}
        self._instance_seq = 0
        self._selected_instance = None
        self._transform_snapshot = None
        self._undo_stack = []
        self._scene = Scene()
        self._imported = {}
        # Browsing the list with arrow keys must not import a part per keystroke.
        self._pending_candidate = None
        self._candidate_timer = QTimer(self)
        self._candidate_timer.setSingleShot(True)
        self._candidate_timer.setInterval(220)
        self._candidate_timer.timeout.connect(self._flush_candidate)
        # The chassis step pre-fills the hull's own chassis until the user picks.
        self._auto_chassis_part = None
        self._auto_chassis_vehicle = None
        # Stage two state: preview angle, sweep phase, and the recorded limits.
        self._pitch_deg = 0.0
        self._pitch_phase = 0.0
        self._pitch_bounds = PITCH_DEFAULT
        self._pivot_sync = False
        self.pitch_limits = {}
        self._yaw_deg = 0.0
        self._yaw_phase = 0.0
        self._yaw_bounds = YAW_DEFAULT
        self.turret_limits = {}
        self._turret_speed_source_identity = None
        self._turret_speed_note = ''
        self._chassis_deg = 0.0
        self._chassis_clock = None
        self._chassis_input_editing = set()
        self._chassis_source_identity = None
        self._chassis_performance = {}
        self._chassis_motion = None
        self._chassis_motion_overrides = {}
        self._chassis_motion_active = False
        self._mobility_performance = {}
        self._mobility_source_identity = None
        self._mobility_scene = None
        self._mobility_motion = None
        self._mobility_motion_overrides = {}
        self._mobility_dynamics = None
        self._mobility_elapsed = 0.0
        self._mobility_result = {}
        self._mobility_speed = 0.0
        self._mobility_travelled = 0.0
        self._mobility_clock = None
        self._yaw_clock = None
        self._yaw_direction = 1.0
        self._yaw_input_editing = set()
        self._pivot_settings = {}
        self._pivot_sources = {}
        self._pivot_edited = set()
        self._pivot_undo = []
        self._pivot_edit_state = None
        self._degree_sync = False
        self._closed = False
        # One stable cache root: a part is unpacked once and reused next launch.
        self._cache_root = Path(__file__).resolve().parent.parent / 'artifacts' / 'part_cache'

        root = QVBoxLayout(self)
        self.step_label = QLabel()
        self.step_label.setObjectName('step_label')
        self.step_label.setStyleSheet('font-size:16px;font-weight:600')
        root.addWidget(self.step_label)
        self.hint_label = QLabel()
        self.hint_label.setObjectName('hint_label')
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        body = QHBoxLayout()
        root.addLayout(body, 1)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.candidate_list = QListWidget()
        self.candidate_list.setObjectName('candidate_list')
        self.candidate_list.currentItemChanged.connect(self._on_candidate)
        self.search_row = QWidget()
        self.search_row.setObjectName('candidate_search_row')
        search_layout = QHBoxLayout(self.search_row)
        search_layout.setContentsMargins(0, 0, 0, 0)
        self.search_box = QLineEdit()
        self.search_box.setObjectName('candidate_search')
        self.search_box.setPlaceholderText(tr('SEARCH_VEHICLE_NAME_OR_PART_NAME_2'))
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self._filter_candidates)
        self.search_box.returnPressed.connect(self.select_first_match)
        search_layout.addWidget(self.search_box, 1)
        self.search_status = QLabel('')
        self.search_status.setObjectName('candidate_search_status')
        self.search_status.setMinimumWidth(72)
        search_layout.addWidget(self.search_status)
        left_layout.addWidget(self.search_row)
        left_layout.addWidget(self.candidate_list, 1)
        self.skip_checkbox = QCheckBox(tr('SKIP_THIS_STEP_FOR_A_TURRETLESS_TANK_TANK_DESTROYER_2'))
        self.skip_checkbox.setObjectName('skip_turret_checkbox')
        self.skip_checkbox.toggled.connect(self._on_skip_toggled)
        left_layout.addWidget(self.skip_checkbox)
        self.native_source_checkbox = QCheckBox(tr('KEEP_SAME_VEHICLE_PARTS_ONLY_SWAP_A_SAME_NATION_MAIN_GUN_NAT_2'))
        self.native_source_checkbox.setObjectName('native_source_checkbox')
        left_layout.addWidget(self.native_source_checkbox)

        # Stage two panel: hidden until the gun has been picked.
        self.pitch_panel = QWidget()
        self.pitch_panel.setObjectName('pitch_panel')
        pitch_layout = QVBoxLayout(self.pitch_panel)
        pitch_layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel(tr('GUN_BARREL_ELEVATION_LIVE_PREVIEW_2'))
        title.setStyleSheet('font-weight:600')
        pitch_layout.addWidget(title)
        self.elev_slider, self.elev_value = self._pitch_row(pitch_layout, 'Elevation', 'up', ELEVATION_CAP)
        self.depress_slider, self.depress_value = self._pitch_row(pitch_layout, 'Depression', 'down', DEPRESSION_CAP)
        self.pitch_angle_label = QLabel(tr('CURRENT_ANGLE_0_0'))
        self.pitch_angle_label.setObjectName('pitch_angle_label')
        pitch_layout.addWidget(self.pitch_angle_label)
        self.auto_sweep = QCheckBox(tr('AUTO_SWING_PREVIEW'))
        self.auto_sweep.setObjectName('auto_sweep_checkbox')
        self.auto_sweep.setChecked(True)
        self.auto_sweep.toggled.connect(self._on_auto_sweep)
        pitch_layout.addWidget(self.auto_sweep)
        pivot_row = QHBoxLayout()
        pivot_row.addWidget(QLabel(tr('PIVOT_ORIGIN')))
        self.pivot_spins = []
        for axis in 'XYZ':
            spin = QDoubleSpinBox()
            spin.setRange(-1000.0, 1000.0)
            spin.setDecimals(5)
            spin.setSingleStep(0.01)
            spin.setPrefix(axis + ' ')
            spin.setObjectName('pivot_origin_' + axis.lower())
            spin.valueChanged.connect(lambda value, index=len(self.pivot_spins):
                                      self._on_pivot_changed(index, value))
            pivot_row.addWidget(spin)
            self.pivot_spins.append(spin)
            spin.editingFinished.connect(self._finish_pivot_edit)
        pitch_layout.addLayout(pivot_row)
        self.pitch_hint = QLabel(tr('PART_POSITION_IS_LOCKED_PRESS_G_TO_MOVE_ONLY_THE_MAIN_GUN_PI_2'))
        self.pitch_hint.setWordWrap(True)
        pitch_layout.addWidget(self.pitch_hint)
        self.pitch_panel.setVisible(False)
        left_layout.addWidget(self.pitch_panel)
        self.pitch_timer = QTimer(self)
        self.pitch_timer.setInterval(40)
        self.pitch_timer.timeout.connect(self._advance_pitch)
        # Stage three panel: turret yaw (360°) or casemate traverse limits.
        self.turret_panel = QWidget()
        self.turret_panel.setObjectName('turret_panel')
        turret_layout = QVBoxLayout(self.turret_panel)
        turret_layout.setContentsMargins(0, 0, 0, 0)
        turret_title = QLabel(tr('TURRET_ROTATION_TRAVERSE_LIMITS_SETTABLE_2'))
        turret_title.setStyleSheet('font-weight:600')
        turret_layout.addWidget(turret_title)
        self.yaw_slider, self.yaw_value = self._yaw_row(turret_layout, 'Rotation angle', 'yaw', 0, 3600)
        self.left_slider, self.left_value = self._yaw_row(turret_layout, 'Left limit', 'left', 0, 1800)
        self.right_slider, self.right_value = self._yaw_row(turret_layout, 'Right limit', 'right', 0, 1800)
        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel(tr('TURRET_TRAVERSE_SPEED_2')))
        self.turret_speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.turret_speed_slider.setObjectName('turret_speed_slider')
        self.turret_speed_slider.setRange(1, 1800)
        self.turret_speed_slider.setValue(300)
        self.turret_speed_slider.setSingleStep(1)
        speed_row.addWidget(self.turret_speed_slider, 1)
        self.turret_speed_input = self._degree_box('turret_speed', 1, 1800)
        self.turret_speed_input.setDecimals(3)
        self.turret_speed_input.setSingleStep(0.1)
        self.turret_speed_input.setSuffix('°/s')
        self.turret_speed_input.setFixedWidth(110)
        self.turret_speed_input.setValue(30.0)
        for box in (self.yaw_value, self.left_value, self.right_value, self.turret_speed_input):
            box.installEventFilter(self)
            box.lineEdit().installEventFilter(self)
        speed_row.addWidget(self.turret_speed_input)
        turret_layout.addLayout(speed_row)
        self.turret_speed_note = QLabel('')
        self.turret_speed_note.setWordWrap(True)
        turret_layout.addWidget(self.turret_speed_note)
        self.turret_speed_slider.valueChanged.connect(self._on_turret_speed_slider)
        self.turret_speed_input.valueChanged.connect(self._on_turret_speed_input)
        for slider in (self.yaw_slider, self.left_slider, self.right_slider,
                       self.turret_speed_slider):
            slider.sliderPressed.connect(self._reset_yaw_clock)
            slider.sliderReleased.connect(self._reset_yaw_clock)
        self.yaw_angle_label = QLabel(tr('CURRENT_ANGLE_0_0'))
        self.yaw_angle_label.setObjectName('yaw_angle_label')
        turret_layout.addWidget(self.yaw_angle_label)
        self.yaw_auto = QCheckBox(tr('AUTO_ROTATE_AUTO_SWING'))
        self.yaw_auto.setObjectName('yaw_auto_checkbox')
        self.yaw_auto.setChecked(True)
        self.yaw_auto.toggled.connect(self._on_yaw_auto)
        turret_layout.addWidget(self.yaw_auto)
        turret_row = QHBoxLayout()
        turret_row.addWidget(QLabel(tr('PIVOT_ORIGIN')))
        self.turret_pivot_spins = []
        for axis in 'XYZ':
            spin = QDoubleSpinBox()
            spin.setRange(-1000.0, 1000.0)
            spin.setDecimals(5)
            spin.setSingleStep(0.01)
            spin.setPrefix(axis + ' ')
            spin.setObjectName('turret_pivot_' + axis.lower())
            spin.valueChanged.connect(lambda value, index=len(self.turret_pivot_spins):
                                      self._on_turret_pivot_changed(index, value))
            turret_row.addWidget(spin)
            self.turret_pivot_spins.append(spin)
            spin.editingFinished.connect(self._finish_pivot_edit)
        turret_layout.addLayout(turret_row)
        self.turret_hint = QLabel(tr('PART_POSITION_IS_LOCKED_PRESS_G_TO_MOVE_ONLY_THE_TURRET_PIVO_2'))
        self.turret_hint.setWordWrap(True)
        turret_layout.addWidget(self.turret_hint)
        self.turret_panel.setVisible(False)
        left_layout.addWidget(self.turret_panel)
        self.turret_timer = QTimer(self)
        self.turret_timer.setInterval(40)
        self.turret_timer.timeout.connect(self._advance_turret)
        self.chassis_panel = QWidget()
        self.chassis_panel.setObjectName('chassis_panel')
        chassis_layout = QVBoxLayout(self.chassis_panel)
        chassis_layout.addWidget(QLabel(tr('HULL_TRAVERSE_SPEED_IN_PLACE_TURNING_PREVIEW_2')))
        speed_row = QHBoxLayout()
        self.chassis_speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.chassis_speed_slider.setObjectName('chassis_speed_slider')
        self.chassis_speed_slider.setRange(1, 1800)
        self.chassis_speed_input = self._degree_box('chassis_speed', 1, 1800)
        self.chassis_speed_input.setObjectName('chassis_speed_input')
        self.chassis_speed_input.setDecimals(3)
        self.chassis_speed_input.setSingleStep(0.1)
        self.chassis_speed_input.setSuffix('°/s')
        self.chassis_speed_input.setFixedWidth(110)
        self.chassis_speed_input.installEventFilter(self)
        self.chassis_speed_input.lineEdit().installEventFilter(self)
        speed_row.addWidget(self.chassis_speed_slider, 1)
        speed_row.addWidget(self.chassis_speed_input)
        chassis_layout.addLayout(speed_row)
        self.chassis_speed_note = QLabel()
        self.chassis_speed_note.setWordWrap(True)
        chassis_layout.addWidget(self.chassis_speed_note)
        self.chassis_angle_label = QLabel(tr('CURRENT_ANGLE_0_0'))
        chassis_layout.addWidget(self.chassis_angle_label)
        self.chassis_auto = QCheckBox(tr('AUTO_IN_PLACE_TURNING'))
        self.chassis_auto.setChecked(True)
        self.chassis_auto.setObjectName('chassis_auto_checkbox')
        chassis_layout.addWidget(self.chassis_auto)
        self.chassis_direction = QComboBox()
        self.chassis_direction.setObjectName('chassis_direction')
        self.chassis_direction.addItem(tr('COUNTERCLOCKWISE'), 1.0)
        self.chassis_direction.addItem(tr('CLOCKWISE'), -1.0)
        chassis_layout.addWidget(self.chassis_direction)
        self.chassis_speed_slider.valueChanged.connect(self._on_chassis_speed_slider)
        self.chassis_speed_input.valueChanged.connect(self._on_chassis_speed_input)
        self.chassis_auto.toggled.connect(self._on_chassis_auto)
        self.chassis_direction.currentIndexChanged.connect(self._reset_chassis_clock)
        self.chassis_speed_slider.sliderPressed.connect(self._reset_chassis_clock)
        self.chassis_speed_slider.sliderReleased.connect(self._reset_chassis_clock)
        self.chassis_panel.hide()
        left_layout.addWidget(self.chassis_panel)
        self.chassis_timer = QTimer(self)
        self.chassis_timer.setInterval(40)
        self.chassis_timer.timeout.connect(self._advance_chassis)
        self.mobility_panel = QScrollArea()
        self.mobility_panel.setWidgetResizable(True)
        self.mobility_panel.setObjectName('mobility_panel')
        mobility_content = QWidget()
        self.mobility_panel.setWidget(mobility_content)
        mobility_layout = QVBoxLayout(mobility_content)
        mobility_layout.addWidget(QLabel(tr('MOBILITY_PARAMETERS_DRAG_SLIDERS_FOR_LIVE_PREVIEW')))
        self.mobility_sliders = {}
        self.mobility_inputs = {}
        specs = [('forward', 'Forward top speed', 0, 200, 60, ' km/h', 1),
                 ('backward', 'Reverse top speed', 0, 100, 20, ' km/h', 1),
                 ('power_factor', 'Engine power multiplier', .1, 5, 1, ' ×', 2),
                 ('mass_factor', 'Whole-vehicle mass multiplier', .2, 3, 1, ' ×', 2),
                 ('terrain_factor', 'Ground drag multiplier', .1, 5, 1, ' ×', 2),
                 ('brake_factor', 'Brake force multiplier', .1, 5, 1, ' ×', 2),
                 ('climb_angle', 'Max grade angle / starting traction limit', 1, 60, 25, '°', 1)]
        for key, label, low, high, initial, suffix, decimals in specs:
            mobility_layout.addWidget(QLabel(label))
            row = QHBoxLayout()
            scale = 10 ** decimals
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setObjectName('mobility_' + key + '_slider')
            slider.setRange(round(low * scale), round(high * scale))
            slider.setValue(round(initial * scale))
            box = QDoubleSpinBox()
            box.setObjectName('mobility_' + key)
            box.setRange(low, high); box.setDecimals(decimals)
            box.setSuffix(suffix); box.setValue(initial)
            box.setSingleStep(1 / scale)
            box.setMinimumWidth(100)
            slider.valueChanged.connect(lambda value, target=box, unit=scale: target.setValue(value / unit))
            box.valueChanged.connect(lambda value, target=slider, unit=scale: target.setValue(round(value * unit)))
            box.valueChanged.connect(self._store_mobility)
            self.mobility_sliders[key] = slider
            self.mobility_inputs[key] = box
            row.addWidget(slider, 1); row.addWidget(box)
            mobility_layout.addLayout(row)
        self.mobility_forward = self.mobility_inputs['forward']
        self.mobility_backward = self.mobility_inputs['backward']
        self.mobility_source_note = QLabel()
        self.mobility_source_note.setWordWrap(True)
        mobility_layout.addWidget(self.mobility_source_note)
        self.mobility_ground = QComboBox()
        self.mobility_ground.addItems(['Hard ground / road', 'Medium ground', 'Soft ground'])
        self.mobility_ground.setObjectName('mobility_ground')
        self.mobility_ground.currentIndexChanged.connect(self._mobility_terrain_changed)
        mobility_layout.addWidget(self.mobility_ground)
        self.mobility_reverse = QCheckBox(tr('REVERSE_PREVIEW'))
        mobility_layout.addWidget(self.mobility_reverse)
        self.mobility_reverse.toggled.connect(self._reset_mobility_preview)
        self.mobility_brake = QCheckBox(tr('PRESS_BRAKE_RELEASE_TO_KEEP_ACCELERATING_2'))
        mobility_layout.addWidget(self.mobility_brake)
        restart = QPushButton(tr('RESTART_FROM_STANDSTILL'))
        restart.clicked.connect(self._reset_mobility_preview)
        mobility_layout.addWidget(restart)
        mobility_layout.addWidget(QLabel(tr('CALCULATED_FROM_THE_ORIGINAL_VEHICLE_POWER_MASS_AND_ROLLING_2')))
        mobility_layout.addStretch()
        self.mobility_panel.hide()
        left_layout.addWidget(self.mobility_panel, 1)
        self.mobility_timer = QTimer(self)
        self.mobility_timer.setInterval(40)
        self.mobility_timer.timeout.connect(self._advance_mobility)
        from .gun_performance_panel import GunPerformancePanel
        self.gun_performance_panel = GunPerformancePanel(self)
        self.gun_performance_panel.setObjectName('wizard_gun_performance')
        self.gun_performance_panel.setMinimumHeight(240)
        self.gun_performance_panel.changed.connect(self._on_gun_performance_changed)
        self.gun_performance_panel.hide()
        left_layout.addWidget(self.gun_performance_panel, 1)
        self._gun_performance = {}
        self._performance_source = None
        body.addWidget(left, 1)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        # Parent it to the dialog from birth: a parentless QOpenGLWidget is in
        # a fragile state until the layout reparents it, and a stale wrapper
        # during the modal exec() aborts with "none_dealloc".
        self.preview_viewport = Viewport(self)
        self.preview_viewport.setObjectName('preview_viewport')
        # Unlocks the viewport's S key; only this wizard's handler knows 'S'.
        self.preview_viewport.allow_scale = True
        right_layout.addWidget(self.preview_viewport, 1)
        self.mobility_hud = QLabel(MOBILITY_HUD % dict(current=0.0, maximum=0.0,
                                                       reachable=0.0, accel=0.0,
                                                       mode='Forward', travelled=0.0))
        self.mobility_hud.setObjectName('mobility_hud')
        self.mobility_hud.setWordWrap(True)
        right_layout.addWidget(self.mobility_hud)
        self.mobility_hud.hide()
        self.shortcut_hint = QLabel(SHORTCUT_HINT)
        self.shortcut_hint.setObjectName('shortcut_hint')
        right_layout.addWidget(self.shortcut_hint)
        self.reset_camera_button = QPushButton(tr('CENTER_TO_RESET_VIEW_2'))
        self.reset_camera_button.setObjectName('reset_camera_button')
        self.reset_camera_button.clicked.connect(self.reset_camera)
        right_layout.addWidget(self.reset_camera_button)
        body.addWidget(right, 2)

        self.status_label = QLabel(tr('PLEASE_SELECT_A_HULL'))
        self.status_label.setObjectName('status_label')
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.prev_button = QPushButton(tr('PREVIOUS'))
        self.prev_button.setObjectName('prev_button')
        self.prev_button.clicked.connect(self.previous_step)
        self.next_button = QPushButton(tr('NEXT'))
        self.next_button.setObjectName('next_button')
        self.next_button.clicked.connect(self.next_step)
        self.cancel_button = QPushButton(tr('CANCEL'))
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.prev_button)
        buttons.addWidget(self.next_button)
        buttons.addWidget(self.cancel_button)
        root.addLayout(buttons)

        self.preview_viewport.picked.connect(self._on_picked)
        self.preview_viewport.selection_cleared.connect(self._on_selection_cleared)
        self.preview_viewport.drag_started.connect(self._pivot_drag_started)
        self.preview_viewport.translated.connect(self._pivot_dragged)
        self.preview_viewport.drag_finished.connect(self._pivot_drag_finished)
        self.preview_viewport.transform_requested.connect(self._begin_transform)
        self.preview_viewport.transform_updated.connect(self._apply_transform)
        self.preview_viewport.transform_finished.connect(self._finish_transform)
        self.preview_viewport.installEventFilter(self)
        self._duplicate_shortcut = QShortcut(QKeySequence('Shift+D'), self)
        self._duplicate_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._duplicate_shortcut.activated.connect(self._duplicate_and_move)
        self._refresh_step()

    # ---- instances ---------------------------------------------------------
    @property
    def assembly_instances(self):
        """Every placed instance: role, part, position delta, rotation in degrees.

        world_position is the absolute placement the preview draws: role offset
        plus the instance delta. The editor consumes world_position so copies,
        moves, rotations and scales survive leaving the wizard unchanged.
        """
        return [{'instance_id': inst['instance_id'], 'role': inst['role'],
                 'part': inst['part'], 'position': list(inst['position']),
                 'rotation_deg': list(inst['rotation_deg']),
                 'scale': list(inst['scale']),
                 'world_position': self._instance_world_position(inst),
                 **({'barrel_settings': dict(inst['barrel_settings'])}
                    if 'barrel_settings' in inst else {}),
                 **({'pivot_world_position': list(inst['pivot_world_position'])}
                    if 'pivot_world_position' in inst else {})}
                for inst in self._instances]

    @property
    def pivot_settings(self):
        """JSON-ready world pivots, independent of the neutral assembly TRS."""
        self._ensure_pivot_settings()
        return copy.deepcopy(self._pivot_settings)

    def _ensure_pivot_settings(self):
        for role, axis in (('gun', 'X'), ('turret', 'Y')):
            inst = self._role_instance(role)
            if role == 'gun' and inst is None:
                self._pivot_settings.pop(role, None)
                continue
            iid = inst['instance_id'] if inst else None
            source = (iid, self._signature(inst)) if inst else (None,)
            current = self._pivot_settings.get(role)
            if current is None or self._pivot_sources.get(role) != source:
                self._pivot_edited.discard(role)
                current = {'instance_id': iid, 'world_position': [], 'axis': axis}
                if role == 'turret':
                    current['hidden'] = inst is None
                self._pivot_settings[role] = current
                self._pivot_sources[role] = source
            if role not in self._pivot_edited:
                current['world_position'] = (self._instance_world_position(inst) if inst else
                                             list((self._offsets or assembly_offsets(self.sources, self._chosen))['turret']))
            if inst is not None:
                inst['pivot_world_position'] = list(current['world_position'])

    def _pivot_role(self):
        return 'turret' if self.in_turret_stage() else 'gun'

    def pivot_marker_id(self):
        self._ensure_pivot_settings()
        role = self._pivot_role()
        setting = self._pivot_settings.get(role)
        return 'pivot:%s:%s' % (role, setting['instance_id'] or 'hidden') if setting else None

    def _pivot_position(self, role=None):
        self._ensure_pivot_settings()
        setting = self._pivot_settings.get(role or self._pivot_role())
        return list(setting['world_position']) if setting else [0.0, 0.0, 0.0]

    def _select_pivot_marker(self):
        marker = self.pivot_marker_id()
        self._selected_instance = None
        self.preview_viewport.selected = {marker} if marker else set()
        self.preview_viewport.active = marker
        self.preview_viewport.selectable_ids = {marker} if marker else set()
        self.preview_viewport.selection_locked = True
        self.preview_viewport.update()

    def _begin_pivot_edit(self):
        if self._pivot_edit_state is not None:
            return
        self._pivot_edit_state = (self._pitch_deg, self._yaw_deg,
                                  self.pitch_timer.isActive(), self.turret_timer.isActive())
        self.pitch_timer.stop()
        self.turret_timer.stop()
        self._reset_yaw_clock()
        self._pitch_deg = self._yaw_deg = 0.0
        self._refresh_animated_items()

    def _finish_pivot_edit(self):
        state = self._pivot_edit_state
        self._pivot_edit_state = None
        if state is None:
            return
        self._pitch_deg, self._yaw_deg = state[:2]
        self._reset_yaw_clock()
        self._refresh_animated_items()
        if not self._closed:
            if state[2] and self.in_pitch_stage() and self.auto_sweep.isChecked():
                self.pitch_timer.start()
            if state[3] and self.in_turret_stage() and self.yaw_auto.isChecked():
                self.turret_timer.start()

    def _set_pivot_position(self, position):
        self._ensure_pivot_settings()
        role = self._pivot_role()
        self._pivot_edited.add(role)
        self._pivot_settings[role]['world_position'] = [float(v) for v in position]
        inst = self._role_instance(role)
        if inst is not None:
            inst['pivot_world_position'] = list(self._pivot_settings[role]['world_position'])
        marker = self.pivot_marker_id()
        for item in self.preview_viewport.items:
            if item['id'] == marker:
                item['matrix'][:3, 3] = position
        self._refresh_animated_items()
        self._sync_pivot_spins() if self.in_pitch_stage() else self._sync_turret_pivot_spins()
        self.preview_viewport.update()

    def _change_pivot_coordinate(self, axis, value):
        if self._pivot_sync or not self.in_locked_stage():
            return
        if self._pivot_edit_state is None:
            self._push_undo('Move pivot origin')
        self._begin_pivot_edit()
        position = self._pivot_position()
        position[axis] = float(value)
        self._set_pivot_position(position)

    def _pivot_drag_started(self, uid):
        if not self.in_locked_stage() or uid != self.pivot_marker_id():
            return
        self._push_undo('Move pivot origin')
        self._begin_pivot_edit()
        self._transform_snapshot = {'pivot_role': self._pivot_role(), 'world_position': self._pivot_position()}

    def _pivot_dragged(self, uid, position):
        if self.in_locked_stage() and uid == self.pivot_marker_id() and self._transform_snapshot:
            self._set_pivot_position(position)

    def _pivot_drag_finished(self, uid):
        if self.in_locked_stage() and uid == self.pivot_marker_id():
            self._finish_transform(True)

    def _next_instance_id(self, role):
        self._instance_seq += 1
        return '%s-%d' % (role, self._instance_seq)

    def _add_instance(self, role, part, position=None, rotation_deg=None, scale=None):
        instance = {'instance_id': self._next_instance_id(role), 'role': role, 'part': part,
                    'position': [float(v) for v in (position or (0.0, 0.0, 0.0))],
                    'rotation_deg': [float(v) for v in (rotation_deg or (0.0, 0.0, 0.0))],
                    'scale': [float(v) for v in (scale or (1.0, 1.0, 1.0))]}
        self._instances.append(instance)
        return instance

    def _instance(self, instance_id):
        if instance_id is None:
            return None
        return next((i for i in self._instances if i['instance_id'] == instance_id), None)

    def _instance_of_item(self, item_id):
        return self._instance(instance_of_item_id(item_id))

    def _instances_for_role(self, role):
        return [i for i in self._instances if i['role'] == role]

    def _role_instance(self, role):
        return next((i for i in self._instances if i['role'] == role), None)

    def selected_instance(self):
        return self._instance(self._selected_instance)

    def select_instance(self, instance_id):
        """Select one instance; the viewport gizmo follows the single selection."""
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        if self.in_locked_stage():
            if instance_id != self.pivot_marker_id():
                return False
            self._select_pivot_marker()
            return True
        instance = self._instance(instance_id)
        self._selected_instance = instance['instance_id'] if instance else None
        if instance is None:
            self.preview_viewport.selected = set()
            self.preview_viewport.active = None
        else:
            self.preview_viewport.selected = {instance['instance_id']}
            self.preview_viewport.active = instance['instance_id']
        self.preview_viewport.update()
        return instance is not None

    def _on_picked(self, item_id):
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        if self.in_locked_stage():
            if item_id == self.pivot_marker_id():
                self._select_pivot_marker()
            return
        instance = self._instance_of_item(item_id)
        if instance is None:
            self.select_instance(None)
            return
        self.select_instance(instance['instance_id'])
        self.status_label.setText('Selected %s: %s · %s (G move / R rotate / S scale / Shift+D duplicate)'
                                  % (self._role_name(instance['role']),
                                     self._part_text(instance['part'], 'vehicle'),
                                     self._part_text(instance['part'], 'label')))

    def _on_selection_cleared(self):
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        if self.in_locked_stage():
            self._select_pivot_marker()
            return
        self.select_instance(None)

    # ---- undo / delete -----------------------------------------------------
    UNDO_LIMIT = 50

    def _push_undo(self, label):
        """Snapshot the assembly before a mutation; one drag = one undo step."""
        if self.in_locked_stage():
            self._pivot_undo.append({'stage': self._step, 'settings': self.pivot_settings, 'label': str(label)})
            return
        self._undo_stack.append({'instances': copy.deepcopy(self._instances),
                                 'chosen': copy.deepcopy(self._chosen),
                                 'label': str(label)})
        if len(self._undo_stack) > self.UNDO_LIMIT:
            del self._undo_stack[:len(self._undo_stack) - self.UNDO_LIMIT]

    def undo(self):
        """Restore the last snapshot; returns True when a step was rolled back."""
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        if self.in_locked_stage():
            if self._transform_snapshot is not None:
                self.preview_viewport.modal_transform = None
                self._finish_transform(False)
                return True
            if not self._pivot_undo or self._pivot_undo[-1]['stage'] != self._step:
                return False
            state = self._pivot_undo.pop()
            self._pivot_settings = state['settings']
            self._set_pivot_position(self._pivot_position())
            self._finish_pivot_edit()
            return True
        if not self._undo_stack:
            self.status_label.setText(tr('NO_UNDOABLE_OPERATION_2'))
            return False
        state = self._undo_stack.pop()
        # A live modal holds a snapshot of the instance we are about to replace.
        if self.preview_viewport.modal_transform is not None:
            try:
                self.preview_viewport.finish_transform(False)
            except Exception:
                self.preview_viewport.modal_transform = None
        self._instances = state['instances']
        self._chosen = state['chosen']
        self._transform_snapshot = None
        self.select_instance(None)
        self._rebuild_preview()
        self._sync_candidate_selection()
        self.status_label.setText('Undone: %s (can still undo %d steps)'
                                  % (state['label'], len(self._undo_stack)))
        return True

    def delete_selected(self):
        """Delete the selected instance; killing a role's representative clears that role."""
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        if self.in_locked_stage():
            self.status_label.setText(tr('DELETE_IS_LOCKED_AT_THE_ORIGIN_ADJUST_STAGE_CLICK_PREVIOUS_T_2'))
            return False
        instance = self.selected_instance()
        if instance is None:
            self.status_label.setText(tr('CLICK_A_PART_IN_THE_PREVIEW_FIRST_THEN_PRESS_X_OR_DELETE_2'))
            return False
        role = instance['role']
        instance_id = instance['instance_id']
        chosen = self._chosen.get(role)
        representative = (chosen is not None and instance['part'] == chosen
                          and self._role_instance(role) is instance)
        self._push_undo('Delete %s' % self._role_name(role))
        # Geometry nodes go; the meshes can stay in the scene, nothing references them.
        for node in self._instance_nodes.pop(instance_id, None) or []:
            uuid = getattr(node, 'uuid', None)
            if uuid is not None:
                self._scene.nodes.pop(uuid, None)
        self._imported.pop(instance_id, None)
        self._instances = [i for i in self._instances if i['instance_id'] != instance_id]
        if representative:
            self._chosen[role] = None
        self.select_instance(None)
        self._rebuild_preview()
        self._sync_candidate_selection()
        remaining = len(self._instances_for_role(role))
        self.status_label.setText('Deleted %s: %s · %s%s, %d %s remaining (Ctrl+Z to undo)'
                                  % (self._role_name(role),
                                     self._part_text(instance['part'], 'vehicle'),
                                     self._part_text(instance['part'], 'label'),
                                     '(This step has been cleared)' if representative else '',
                                     remaining, self._role_name(role)))
        return True

    def _sync_candidate_selection(self):
        """Quietly re-point the candidate list at the current step's chosen part."""
        if not hasattr(self, 'candidate_list'):
            return
        current = self._chosen.get(self._role())
        self.candidate_list.blockSignals(True)
        try:
            if current is None:
                self.candidate_list.setCurrentItem(None)
                self.candidate_list.clearSelection()
            else:
                for row in range(self.candidate_list.count()):
                    item = self.candidate_list.item(row)
                    if item is None or not shiboken6.isValid(item):
                        continue
                    if item.data(Qt.ItemDataRole.UserRole) == current:
                        self.candidate_list.setCurrentItem(item)
                        break
        finally:
            self.candidate_list.blockSignals(False)

    @staticmethod
    def _part_text(part, key):
        return str((part or {}).get(key, ''))

    def _instance_world_position(self, instance):
        offsets = self._offsets or assembly_offsets(self.sources, self._chosen)
        base = offsets.get(instance['role'], [0.0, 0.0, 0.0])
        return [float(base[i]) + float(instance['position'][i]) for i in range(3)]

    def _instance_matrix(self, instance):
        """Translation(role offset + position delta) @ rotation @ scale, via core.compose.

        On stage two the main gun additionally pitches about its pivot origin, so
        the barrel swings while everything else stays exactly where it was.
        """
        matrix = compose(Node(name=instance['instance_id'],
                              position=self._instance_world_position(instance),
                              rotation=[float(v) for v in instance['rotation_deg']],
                              scale=[float(v) for v in instance.get('scale', (1.0, 1.0, 1.0))]))
        main_gun = self._role_instance('gun')
        if (self._pitch_deg and main_gun is not None
                and instance['instance_id'] == main_gun['instance_id']):
            matrix = pitch_rotation(self._pivot_position('gun'), self._pitch_deg) @ matrix
        if self._yaw_deg and self._yaws_with_turret(instance):
            matrix = yaw_rotation(self._pivot_position('turret'), self._yaw_deg) @ matrix
        if self._chassis_deg:
            chassis = self._role_instance('chassis')
            origin = self._instance_world_position(chassis) if chassis else [0.0, 0.0, 0.0]
            matrix = yaw_rotation(origin, self._chassis_deg) @ matrix
        return matrix

    def _yaws_with_turret(self, instance):
        """The turret turns, and the gun turns with it; a casemate only has the gun."""
        if instance['role'] == 'turret':
            return True
        if instance['role'] == 'gun':
            return True
        return False

    def _refresh_animated_items(self):
        """Update the matrices of instances moved by the current stage, in place."""
        targets = [instance for instance in self._instances
                   if instance['part'] is not None
                   and (self.in_chassis_stage() or instance['role'] in ('gun', 'turret')
                        or (self._step == MOBILITY_STEP_INDEX and instance['role'] == 'chassis'))]
        if not targets:
            return False
        updated = False
        for instance in targets:
            matrix = self._instance_matrix(instance)
            for item in self.preview_viewport.items:
                if not item.get('pivot_marker') and item.get('instance_id') == instance['instance_id']:
                    item['matrix'] = matrix
                    nodes = self._instance_nodes.get(instance['instance_id'], [])
                    node_index = next((i for i, node in enumerate(nodes)
                                       if item['id'] == instance_item_id(instance['instance_id'], i)), None)
                    if node_index is not None:
                        node = nodes[node_index]
                        item.update(self._chassis_motion_overrides.get(node.uuid, {}))
                        item.update(self._mobility_motion_overrides.get(node.uuid, {}))
                    updated = True
        if updated:
            self.preview_viewport.update()
        return updated

    # ---- modal transform ---------------------------------------------------
    def _begin_transform(self, mode):
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        if self.in_locked_stage():
            if str(mode).upper() != 'G' or self.preview_viewport.active != self.pivot_marker_id():
                return False
            self._finish_pivot_edit()
            self._push_undo('Move pivot origin')
            self._begin_pivot_edit()
            pivot = self._pivot_position()
            self._transform_snapshot = {'pivot_role': self._pivot_role(), 'world_position': pivot}
            try:
                self.preview_viewport.begin_transform('G', pivot)
            except Exception:
                self.preview_viewport.modal_transform = None
            if self.preview_viewport.modal_transform is None:
                self._begin_transform_fallback('G', pivot)
            return True
        instance = self.selected_instance()
        if instance is None:
            self.status_label.setText(tr('CLICK_A_PART_IN_THE_PREVIEW_FIRST_THEN_PRESS_G_R_OR_S_2'))
            return False
        letter = str(mode).upper()[:1]
        mode = 'S' if letter == 'S' else 'R' if letter == 'R' else 'G'
        # Pushed before the snapshot: the whole drag/cancel cycle is one undo step.
        self._push_undo('Transform %s' % self._role_name(instance['role']))
        self._transform_snapshot = {'instance_id': instance['instance_id'],
                                    'position': list(instance['position']),
                                    'rotation_deg': list(instance['rotation_deg']),
                                    'scale': list(instance['scale'])}
        pivot = self._instance_world_position(instance)
        try:
            self.preview_viewport.begin_transform(mode, pivot)
        except Exception:
            self.preview_viewport.modal_transform = None
        if self.preview_viewport.modal_transform is None:
            self._begin_transform_fallback(mode, pivot)
        self.preview_viewport.setFocus()
        self.status_label.setText(
            ('Moving: X/Y/Z axis constraint, type a value directly, Enter or left-click to confirm, Esc to cancel.'
             if mode == 'G' else
             'Rotating: X/Y/Z axis constraint, type an angle directly, Enter or left-click to confirm, Esc to cancel.'
             if mode == 'R' else
             'Scaling: drag left/right or type a ratio (1 = original size), Enter or left-click to confirm, Esc to cancel.'))
        return True

    def _begin_transform_fallback(self, mode, pivot):
        """Modal state without a live GL context (offscreen tests, no surface)."""
        viewport = self.preview_viewport
        viewport.modal_transform = {'mode': mode, 'axis': None,
                                    'start': np.zeros(2), 'cursor': np.zeros(2),
                                    'origin': np.zeros(2), 'basis': np.eye(3) * 32.0,
                                    'right': np.array([1.0, 0.0, 0.0]),
                                    'down': np.array([0.0, 1.0, 0.0]),
                                    'view': np.array([0.0, 0.0, 1.0]),
                                    'text': '', 'pivot': list(pivot)}
        viewport.setFocus()
        viewport.update_modal()

    def _typed_number(self, payload):
        text = str(payload.get('text') or '')
        if payload.get('axis') is None or not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None

    def _apply_transform(self, payload):
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        snapshot = self._transform_snapshot
        if snapshot is None:
            return
        if 'pivot_role' in snapshot:
            if str(payload.get('mode', 'G')).upper() == 'G' and payload.get('translation') is not None:
                self._set_pivot_position(np.asarray(snapshot['world_position']) + np.asarray(payload['translation']))
            return
        instance = self._instance(snapshot['instance_id'])
        if instance is None:
            return
        mode = str(payload.get('mode') or 'G').upper()
        if mode == 'S':
            factor = payload.get('factor')
            if factor is None:
                return
            factor = float(factor)
            instance['scale'] = [float(snapshot['scale'][i]) * factor for i in range(3)]
        elif mode == 'G':
            value = payload.get('translation')
            if value is None:
                return
            instance['position'] = [float(snapshot['position'][i]) + float(value[i])
                                    for i in range(3)]
        else:
            axis = payload.get('axis')
            if axis is None:
                # 'vector' is always an ndarray from the viewport (view
                # direction or a local/world axis row); a truthiness test
                # on it raises "truth value of an array is ambiguous".
                raw_vector = payload.get('vector')
                vector = np.asarray(
                    raw_vector if raw_vector is not None else (0.0, 0.0, 1.0), dtype=float)
                axis = int(np.argmax(np.abs(vector))) \
                    if vector.size == 3 and np.isfinite(vector).all() and np.any(vector) else 1
            axis = int(axis)
            typed = self._typed_number(payload)
            degrees = float(payload.get('degrees') or 0.0)
            # A typed value is taken literally; the drag sign flip stays viewport-local.
            increment = typed if typed is not None else degrees
            rotation = [float(v) for v in snapshot['rotation_deg']]
            rotation[axis] += increment
            instance['rotation_deg'] = rotation
        # Move/rotate/scale only needs new matrices; re-importing geometry here made
        # dragging drop to a fraction of a frame per second.
        self._sync_instance_nodes(instance)
        if self.in_pitch_stage():
            self._sync_pivot_spins()
        if self.in_turret_stage():
            self._sync_turret_pivot_spins()
        self._update_viewport()

    def _sync_instance_nodes(self, instance):
        nodes = self._instance_nodes.get(instance['instance_id']) or []
        position = self._instance_world_position(instance)
        rotation = [float(v) for v in np.radians(instance['rotation_deg'])]
        for node in nodes:
            node.position = [float(v) for v in position]
            node.rotation = list(rotation)

    def _finish_transform(self, confirm):
        snapshot = self._transform_snapshot
        self._transform_snapshot = None
        if snapshot and 'pivot_role' in snapshot:
            if not confirm:
                self._set_pivot_position(snapshot['world_position'])
                if self._pivot_undo and self._pivot_undo[-1]['stage'] == self._step:
                    self._pivot_undo.pop()
            self._finish_pivot_edit()
            return
        instance = self._instance(snapshot['instance_id']) if snapshot else None
        if snapshot is not None and not confirm and instance is not None:
            instance['position'] = list(snapshot['position'])
            instance['rotation_deg'] = list(snapshot['rotation_deg'])
            instance['scale'] = list(snapshot['scale'])
            self._sync_instance_nodes(instance)
            self._update_viewport()
            self.status_label.setText(tr('TRANSFORM_CANCELLED_THE_INSTANCE_RETURNS_TO_ITS_ORIGINAL_POS_2'))
        elif instance is not None:
            position = self._instance_world_position(instance)
            self.status_label.setText('Transform complete: %s world position (%.2f, %.2f, %.2f), rotation (%.1f, %.1f, %.1f)°, scale (%.2f, %.2f, %.2f)'
                                      % (self._role_name(instance['role']), position[0],
                                         position[1], position[2],
                                         instance['rotation_deg'][0], instance['rotation_deg'][1],
                                         instance['rotation_deg'][2],
                                         instance['scale'][0], instance['scale'][1],
                                         instance['scale'][2]))
        if self.in_pitch_stage():
            self._sync_pivot_spins()
        if self.in_turret_stage():
            self._sync_turret_pivot_spins()
        self.preview_viewport.update()

    def duplicate_selected(self):
        """Copy the selected instance in place, then keep the copy selected."""
        if self.in_locked_stage():
            self.status_label.setText(tr('COPY_IS_LOCKED_AT_THE_ORIGIN_ADJUST_STAGE_CLICK_PREVIOUS_TO_2'))
            return None
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return None
        instance = self.selected_instance()
        if instance is None:
            self.status_label.setText(tr('CLICK_A_PART_IN_THE_PREVIEW_FIRST_THEN_PRESS_SHIFT_D_TO_DUPL_2'))
            return None
        self._push_undo('Duplicate %s' % self._role_name(instance['role']))
        clone = self._add_instance(instance['role'], instance['part'],
                                   position=list(instance['position']),
                                   rotation_deg=list(instance['rotation_deg']),
                                   scale=list(instance['scale']))
        # Import only the new copy: rebuilding every instance made Shift+D crawl.
        self._import_instance(clone)
        self._update_viewport()
        self.select_instance(clone['instance_id'])
        count = len(self._instances_for_role(instance['role']))
        self.status_label.setText('Duplicated #%d %s: %s · %s (same position and scale as the original, press G to move directly)'
                                  % (count, self._role_name(instance['role']),
                                     self._part_text(instance['part'], 'vehicle'),
                                     self._part_text(instance['part'], 'label')))
        return clone

    def _duplicate_and_move(self):
        """Shift+D: copy in place and go straight into a move modal on the copy."""
        clone = self.duplicate_selected()
        if clone is not None:
            self._begin_transform('G')
        return clone

    def eventFilter(self, watched, event):
        from shiboken6 import isValid
        chassis_input = getattr(self, 'chassis_speed_input', None)
        if chassis_input is not None and isValid(chassis_input):
            edit = chassis_input.lineEdit()
            if watched is chassis_input or (isValid(edit) and watched is edit):
                if event.type() == QEvent.Type.FocusIn:
                    self._chassis_input_editing.add(watched)
                    self._reset_chassis_clock()
                elif event.type() == QEvent.Type.FocusOut:
                    self._chassis_input_editing.discard(watched)
                    self._reset_chassis_clock()
        yaw_inputs = (getattr(self, 'yaw_value', None), getattr(self, 'left_value', None),
                      getattr(self, 'right_value', None), getattr(self, 'turret_speed_input', None))
        yaw_editing = False
        for box in yaw_inputs:
            if box is None or not isValid(box):
                continue
            edit = box.lineEdit()
            if watched is box or (isValid(edit) and watched is edit):
                yaw_editing = True
                break
        if yaw_editing:
            if event.type() == QEvent.Type.FocusIn:
                self._yaw_input_editing.add(watched)
                self._reset_yaw_clock()
            elif event.type() == QEvent.Type.FocusOut:
                self._yaw_input_editing.discard(watched)
                self._reset_yaw_clock()
        if watched is getattr(self, 'preview_viewport', None) and event.type() == QEvent.Type.KeyPress:
            modal = self.preview_viewport.modal_transform is not None
            modifiers = event.modifiers()
            if event.key() == Qt.Key.Key_Z and modifiers & Qt.KeyboardModifier.ControlModifier:
                # Undo works mid-transform too: roll the modal back first, then undo.
                self.undo()
                return True
            if (not modal and event.key() in (Qt.Key.Key_X, Qt.Key.Key_Delete)
                    and modifiers == Qt.KeyboardModifier.NoModifier):
                self.delete_selected()
                return True
            if (event.key() == Qt.Key.Key_D
                    and modifiers & Qt.KeyboardModifier.ShiftModifier
                    and not modal):
                if self.in_locked_stage():
                    self.status_label.setText(tr('COPY_IS_LOCKED_AT_THE_ORIGIN_ADJUST_STAGE_CLICK_PREVIOUS_TO_2'))
                    return True
                self._duplicate_and_move()
                return True
        return super().eventFilter(watched, event)

    # ---- steps -------------------------------------------------------------
    def _step_info(self):
        if self._step == PITCH_STEP_INDEX:
            return PITCH_STEP
        if self._step == TURRET_STEP_INDEX:
            return TURRET_STEP
        if self._step == CHASSIS_STEP_INDEX:
            return CHASSIS_STEP
        if self._step == MOBILITY_STEP_INDEX:
            return MOBILITY_STEP
        return STEPS[self._step]

    def current_step(self):
        return self._step

    def step_title(self):
        return self._step_info()[1]

    def _role(self):
        return self._step_info()[0]

    def candidates(self):
        role = self._role()
        if role not in ('hull', 'chassis', 'turret', 'gun'):
            return []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from .component_library import parts_index
            cached = (getattr(self.sources, '_parts_index', None) or {}).get(self.nation)
            if cached is None and self.candidates_needed_unpack():
                self.status_label.setText(tr('UNPACKING_THE_FIRST_TIME_BUILDS_THE_PART_CACHE_ONLY_ONCE_SUB_2'))
                QApplication.processEvents()
            # One pass over the nation feeds every step; rescanning per step took
            # tens of seconds on a real client.
            found = list(parts_index(self.sources, self.nation, list_vehicle_parts).get(role, []))
            if getattr(self.sources, '_parts_cache_status', '') == 'unpacked_now':
                self.status_label.setText('Part directory unpacked and written to cache: %s (read directly next launch)'
                                          % (getattr(self.sources, '_parts_cache_path', '') or 'Cache directory'))
        finally:
            QApplication.restoreOverrideCursor()
        return found

    def candidates_needed_unpack(self):
        """True when neither memory nor the on-disk catalog covers this nation yet."""
        from . import package_cache
        try:
            return package_cache.load_parts(self.sources, self.nation) is None
        except Exception:
            return True

    def _apply_chassis_default(self):
        """Pre-install the hull's own chassis; any explicit pick wins from then on."""
        hull = self._chosen.get('hull')
        if hull is None:
            return None
        key = (hull.get('nation'), hull.get('vehicle'))
        current = self._chosen.get('chassis')
        if current is not None and current is not self._auto_chassis_part:
            return None                      # the user chose this one; never override
        if current is not None and self._auto_chassis_vehicle == key:
            return None                      # already defaulted for this hull
        match = next((part for part in self.candidates()
                      if part.get('role') == 'chassis'
                      and part.get('nation') == key[0] and part.get('vehicle') == key[1]), None)
        if match is None:
            return None
        self._auto_chassis_part = match
        self._auto_chassis_vehicle = key
        self.choose(match)
        return match

    def _catalog_names(self):
        if 'names' in self._catalog_cache:
            return self._catalog_cache['names']
        from .component_library import _catalog_names
        try:
            names = _catalog_names(self.sources, self.nation)
        except Exception:
            names = []
        self._catalog_cache['names'] = names
        return names

    def _refresh_step(self):
        if self._step != MOBILITY_STEP_INDEX:
            self._leave_mobility_step()
        if not self.in_chassis_stage():
            self._leave_chassis_step()
        if hasattr(self, 'gun_performance_panel'):
            if self.in_pitch_stage():
                self._prepare_gun_performance()
            else:
                self.gun_performance_panel.hide()
        if self.in_chassis_stage():
            self._leave_pitch_step()
            self._leave_turret_step()
            self._enter_chassis_step()
            return
        if self._step == MOBILITY_STEP_INDEX:
            self._leave_pitch_step()
            self._leave_turret_step()
            self._enter_mobility_step()
            return
        if self._step == PITCH_STEP_INDEX:
            self._leave_turret_step()
            self._enter_pitch_step()
            return
        if self._step == TURRET_STEP_INDEX:
            self._leave_pitch_step()
            self._enter_turret_step()
            return
        self._leave_pitch_step()
        self._leave_turret_step()
        self.mobility_timer.stop()
        self.mobility_panel.hide()
        self.mobility_hud.hide()
        self.preview_viewport.show()
        self.preview_viewport.selection_locked = False
        self.preview_viewport.selectable_ids = None
        self._update_viewport(reframe=False)
        self.select_instance(None)
        role = self._role()
        if role == 'chassis':
            self._apply_chassis_default()
        self.step_label.setText(STEPS[self._step][1])
        self.hint_label.setText(STEPS[self._step][2])
        self.skip_checkbox.setVisible(role == 'turret')
        self.candidate_list.blockSignals(True)
        self.candidate_list.clear()
        current = self._chosen.get(role)
        for part in self.candidates():
            text = '%s · %s' % (part.get('vehicle', ''), part.get('label', ''))
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, part)
            self.candidate_list.addItem(item)
            if current is not None and part == current:
                self.candidate_list.setCurrentItem(item)
        self.candidate_list.blockSignals(False)
        self.search_box.clear()
        self._filter_candidates()
        self.prev_button.setEnabled(self._step > 0)
        self.next_button.setText('Finish model' if self.model_only and self._step == len(STEPS) - 1
                                 else 'Finish' if self._step == TURRET_STEP_INDEX else 'Next')
        self._update_status()

    def _filter_candidates(self, _text=None):
        """Hide rows that do not match the search text; returns how many remain."""
        if not shiboken6.isValid(self) or not hasattr(self, 'search_box'):
            return 0
        if not shiboken6.isValid(getattr(self, 'candidate_list', None)):
            return 0
        needle = self.search_box.text().strip().casefold()
        # QListWidgetItem is owned by the list, not by us, and
        # shiboken6.isValid(None) is True, so a bare validity check cannot
        # be trusted here.  Snapshot (item, part) pairs first, then mutate:
        # a re-entrant refresh (search_box.clear() fires textChanged ->
        # this method) may have deleted a fetched item, and calling a
        # method on one aborts with "none_dealloc".
        rows = []
        for index in range(self.candidate_list.count()):
            item = self.candidate_list.item(index)
            if item is None or not shiboken6.isValid(item):
                continue
            part = item.data(Qt.ItemDataRole.UserRole)
            rows.append((item, part if isinstance(part, dict) else {}))
        visible = 0
        for item, part in rows:
            if item is None or not shiboken6.isValid(item):
                continue
            haystack = ('%s %s' % (part.get('vehicle', ''), part.get('label', ''))).casefold()
            matches = not needle or needle in haystack
            item.setHidden(not matches)
            if matches:
                visible += 1
        total = self.candidate_list.count()
        if shiboken6.isValid(getattr(self, 'search_status', None)):
            self.search_status.setText('%d / %d' % (visible, total) if total else '')
        return visible

    def select_first_match(self):
        """Enter in the search box picks the first row still visible."""
        for index in range(self.candidate_list.count()):
            item = self.candidate_list.item(index)
            if item is None or not shiboken6.isValid(item) or item.isHidden():
                continue
            # Capture the payload before choose(): choosing can rebuild the
            # list (clear() deletes every item), so touching `item` after
            # that would hit a dead wrapper and abort.
            payload = item.data(Qt.ItemDataRole.UserRole)
            self.candidate_list.setCurrentItem(item)
            self.choose(payload)
            return payload
        return None

    def visible_candidates(self):
        result = []
        for i in range(self.candidate_list.count()):
            item = self.candidate_list.item(i)
            if item is not None and shiboken6.isValid(item) and not item.isHidden():
                result.append(item)
        return result

    def _update_status(self):
        role = self._role()
        chosen = self._chosen.get(role)
        if self.skip_turret and role == 'turret':
            self.status_label.setText(tr('SKIPPED_THE_TURRET_THE_MAIN_GUN_WILL_MOUNT_ON_AN_INVISIBLE_M_2'))
        elif chosen is None:
            self.status_label.setText('Please select %s.' % self._role_name(role))
        else:
            self.status_label.setText('Selected %s: %s · %s' % (self._role_name(role),
                                                        chosen.get('vehicle', ''),
                                                        chosen.get('label', '')))

    @staticmethod
    def _role_name(role):
        return {'hull': 'Hull', 'chassis': 'Tracks/chassis', 'turret': 'Turret', 'gun': 'Main gun',
                'pitch': 'Gun barrel elevation', 'turret_pivot': 'Turret origin', 'chassis_turn': 'Hull traverse speed'}[role]

    def _degree_box(self, key, low, high):
        """Exact-entry box next to a slider; both stay in tenths of a degree."""
        box = QDoubleSpinBox()
        box.setObjectName('degree_input_' + key)
        box.setDecimals(1)
        box.setSingleStep(0.5)
        box.setRange(float(low) / 10.0, float(high) / 10.0)
        box.setSuffix('°')
        box.setAlignment(Qt.AlignmentFlag.AlignRight)
        box.setFixedWidth(84)
        return box

    def _yaw_row(self, layout, label, key, low, high):
        """A yaw slider in tenths of a degree with a slider plus exact input pair."""
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setObjectName('yaw_slider_' + key)
        slider.setRange(low, high)
        slider.setSingleStep(5)
        row.addWidget(slider, 1)
        box = self._degree_box(key, low, high)
        row.addWidget(box)
        layout.addLayout(row)
        slider.valueChanged.connect(lambda _v, s=slider: self._on_yaw_changed(s))
        slider.sliderReleased.connect(self._on_yaw_released)
        box.valueChanged.connect(lambda _v, s=slider, b=box: self._on_degree_typed('yaw', s, b))
        return slider, box

    def _pitch_row(self, layout, label, key, cap):
        """One labeled slider in tenths of a degree plus its exact input box."""
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setObjectName('pitch_slider_' + key)
        slider.setRange(0, int(round(cap * 10)))
        slider.setSingleStep(5)
        row.addWidget(slider, 1)
        box = self._degree_box(key, 0, int(round(cap * 10)))
        row.addWidget(box)
        layout.addLayout(row)
        slider.valueChanged.connect(lambda _v, s=slider: self._on_pitch_changed(s))
        slider.sliderReleased.connect(self._on_pitch_released)
        box.valueChanged.connect(lambda _v, s=slider, b=box: self._on_degree_typed('pitch', s, b))
        return slider, box

    def _on_degree_typed(self, panel, slider, box):
        """Typing an exact number drives the slider, then the usual handler."""
        if self._degree_sync or not self.in_locked_stage():
            return
        self._degree_sync = True
        try:
            slider.blockSignals(True)
            slider.setValue(int(round(float(box.value()) * 10)))
            slider.blockSignals(False)
        finally:
            self._degree_sync = False
        if panel == 'pitch':
            self._on_pitch_changed(slider)
        else:
            self._on_yaw_changed(slider)

    def _sync_degree_boxes(self):
        """Mirror slider positions into the input boxes without feedback."""
        self._degree_sync = True
        try:
            pairs = ((getattr(self, 'elev_slider', None), getattr(self, 'elev_value', None)),
                     (getattr(self, 'depress_slider', None), getattr(self, 'depress_value', None)),
                     (getattr(self, 'yaw_slider', None), getattr(self, 'yaw_value', None)),
                     (getattr(self, 'left_slider', None), getattr(self, 'left_value', None)),
                     (getattr(self, 'right_slider', None), getattr(self, 'right_value', None)))
            for slider, box in pairs:
                if slider is None or box is None:
                    continue
                box.blockSignals(True)
                box.setValue(slider.value() / 10.0)
                box.blockSignals(False)
        finally:
            self._degree_sync = False

    def _on_candidate(self, item, _previous=None):
        if item is None:
            return
        # Arrow-key browsing coalesces into one import instead of one per row.
        self._pending_candidate = item.data(Qt.ItemDataRole.UserRole)
        self._candidate_timer.start()

    def _flush_candidate(self):
        """Commit the settled list selection, e.g. before leaving the step."""
        if not shiboken6.isValid(self):
            return
        self._candidate_timer.stop()
        part = self._pending_candidate
        self._pending_candidate = None
        if part is not None and not self._closed and not self.in_locked_stage() and not self.in_chassis_stage():
            self.choose(part)

    def _on_skip_toggled(self, checked):
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        self.skip_turret = bool(checked)
        if checked:
            if self._instances_for_role('turret') or self._chosen.get('turret') is not None:
                self._push_undo('Skip turret')
            self._chosen['turret'] = None
            self._instances = [i for i in self._instances if i['role'] != 'turret']
            if self._instance(self._selected_instance) is None:
                self.select_instance(None)
            self.candidate_list.clearSelection()
        self._rebuild_preview()
        self._update_status()

    def choose(self, part):
        if self.in_chassis_stage():
            self._clear_chassis_selection()
            return False
        role = self._role()
        previous = self._role_instance(role)
        if part is not None and (previous is None or previous['part'] != part):
            self._push_undo('Replace %s' % self._role_name(role))
        self._chosen[role] = part
        if role == 'turret' and part is not None and self.skip_turret:
            self.skip_checkbox.setChecked(False)
        if part is not None:
            existing = self._role_instance(role)
            if existing is None:
                self._add_instance(role, part)
            elif existing['part'] != part:
                # Re-picking a step replaces that role's representative instance only,
                # so manually placed duplicates survive a change of mind.
                existing['part'] = part
                existing['position'] = [0.0, 0.0, 0.0]
                existing['rotation_deg'] = [0.0, 0.0, 0.0]
        self._rebuild_preview()
        self._update_status()

    @property
    def gun_performance(self):
        return copy.deepcopy(self._gun_performance)

    def _on_gun_performance_changed(self, values):
        self._gun_performance = copy.deepcopy(values)

    def _prepare_gun_performance(self):
        if getattr(self, '_sound_catalog_source', None) is not self.sources:
            self._sound_catalog_source = self.sources
            self.gun_performance_panel.set_sound_sources(self.sources)
        gun = self._role_instance('gun')
        if gun is None:
            self.gun_performance_panel.hide()
            return
        source = self._signature(gun)
        if source != self._performance_source:
            self._performance_source = source
            self._gun_performance = {}
            try:
                from .gun_performance import defaults_from_source
                from contextlib import nullcontext
                batch = getattr(self.sources, 'batch', None)
                with batch() if batch is not None else nullcontext():
                    values = defaults_from_source(self.sources, gun['part'])
                self.gun_performance_panel.load_values(values)
                self._gun_performance = self.gun_performance_panel.values()
                self.gun_performance_panel.set_source_note('Initial values taken from the selected main gun: %s / %s; switching steps keeps edits.'
                                                          % (gun['part'].get('vehicle', ''), gun['part'].get('label', '')))
            except (ValueError, KeyError, AttributeError, OSError) as error:
                from .gun_performance_panel import DEFAULTS
                self.gun_performance_panel.load_values(copy.deepcopy(DEFAULTS))
                self.gun_performance_panel.set_source_note('Source gun performance not read: %s. Currently showing build defaults; values are written only after editing.' % error)
        self.gun_performance_panel.show()

    def _end_stage_edit(self):
        if self._transform_snapshot is not None:
            self.preview_viewport.modal_transform = None
            self._finish_transform(False)
        self._finish_pivot_edit()

    def _configure_barrels(self, guns):
        from .barrel_dialog import BarrelSettingsDialog
        from .gun_performance_panel import DEFAULTS
        from .gun_performance import defaults_from_source

        def defaults(gun, index):
            values = gun.get('barrel_settings')
            if values is None:
                low, high = gun_pitch_limits(self.sources, gun['part'])
                try:
                    performance = defaults_from_source(self.sources, gun['part'])
                except (ValueError, KeyError, AttributeError, OSError):
                    performance = DEFAULTS
                values = {'min_pitch': low, 'max_pitch': high, 'damage': performance['shells'][0]['damage']}
            if index == 0 and 'barrel_settings' not in gun:
                values = {**values, **self._pitch_limits_from_sliders()}
            return values

        dialog = BarrelSettingsDialog(self, guns, defaults)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            values = dialog.values()
            for gun in guns:
                gun['barrel_settings'] = values[gun['instance_id']]
            self.native_source_checkbox.setChecked(False)
            return True
        finally:
            dialog.deleteLater()

    def next_step(self):
        self._end_stage_edit()
        if self._candidate_timer.isActive():
            self._flush_candidate()
        if self.in_chassis_stage():
            self._step = MOBILITY_STEP_INDEX
            self._refresh_step()
            return True
        if self._step == MOBILITY_STEP_INDEX:
            self.armor_stage_requested = True
            return self.finish()
        if self._step == TURRET_STEP_INDEX:
            self._step = CHASSIS_STEP_INDEX
            self._refresh_step()
            return True
        if self._step == PITCH_STEP_INDEX:
            if self._role_instance('gun') is None:
                return self.finish()
            guns = self._instances_for_role('gun')
            if len(guns) > 1 and not self._configure_barrels(guns):
                return False
            self._step = TURRET_STEP_INDEX
            self._refresh_step()
            return True
        role = self._role()
        if role == 'hull' and self._chosen['hull'] is None:
            self.status_label.setText(tr('PLEASE_SELECT_A_HULL_FIRST_2'))
            return False
        if self._step == len(STEPS) - 1:
            if self.model_only:
                return self.finish()
            if self._role_instance('gun') is None:
                self._step = CHASSIS_STEP_INDEX
                self._refresh_step()
                return True
            self._step = PITCH_STEP_INDEX
            self._refresh_step()
            return True
        self._step += 1
        self._refresh_step()
        return True

    def previous_step(self):
        self._end_stage_edit()
        if self._step == 0:
            return False
        if self._candidate_timer.isActive():
            self._flush_candidate()
        self._step -= 1
        self._refresh_step()
        return True

    def finish(self):
        parts = [self._chosen[role] for role in ('hull', 'chassis', 'turret', 'gun')
                 if self._chosen.get(role) is not None]
        if not any(p['role'] == 'hull' for p in parts):
            self.status_label.setText(tr('NO_HULL_CANNOT_FINISH'))
            return False
        barrels = self._instances_for_role('gun')
        if len(barrels) > 1 and self.native_source_checkbox.isChecked():
            self.status_label.setText(tr('MULTI_BARREL_USES_FREE_ASSEMBLY_PLEASE_TURN_OFF_NATIVE_GUN_S'))
            return False
        if self.native_source_checkbox.isChecked():
            by_role = {p['role']: p for p in parts}
            same = [by_role[name] for name in ('chassis', 'hull') if name in by_role]
            if len(same) != 2 or same[0]['vehicle'] != same[1]['vehicle'] or same[0]['nation'] != same[1]['nation']:
                self.status_label.setText(tr('NATIVE_GUN_SWAP_REQUIRES_THE_CHASSIS_AND_HULL_TO_COME_FROM_T_2'))
                return False
            turret = by_role.get('turret')
            if turret is not None and (turret['vehicle'] != same[0]['vehicle'] or turret['nation'] != same[0]['nation']):
                self.status_label.setText(tr('NATIVE_GUN_SWAP_REQUIRES_THE_TURRET_AND_HULL_TO_BE_FROM_THE_2'))
                return False
            gun = by_role.get('gun')
            if gun is not None and gun['nation'] != same[0]['nation']:
                self.status_label.setText(tr('NATIVE_GUN_SWAP_REQUIRES_THE_MAIN_GUN_TO_BE_FROM_THE_SAME_NA_2'))
                return False
        self.selected_parts = parts
        if self.model_only:
            self._ensure_pivot_settings()
            self.pitch_timer.stop()
            self.turret_timer.stop()
            self.accept()
            return True
        gun = self._role_instance('gun')
        if gun is not None:
            if self.in_pitch_stage() or self.pitch_limits:
                self.pitch_limits = self._pitch_limits_from_sliders() if self.in_pitch_stage() else dict(self.pitch_limits)
            else:
                low, high = gun_pitch_limits(self.sources, self._chosen.get('gun'))
                self.pitch_limits = {'max_pitch': high, 'min_pitch': low}
            if len(barrels) > 1 and 'barrel_settings' in gun:
                self.pitch_limits = {key: gun['barrel_settings'][key] for key in ('min_pitch', 'max_pitch')}
            gun['pitch_limits'] = dict(self.pitch_limits)
            self.turret_limits = (self._turret_limits_from_sliders() if self.in_turret_stage()
                                  else dict(self.turret_limits) if self.turret_limits
                                  else self._turret_limits_from_sliders())
            pivot = self._role_instance('turret') or gun
            pivot['turret_limits'] = dict(self.turret_limits)
        self.pitch_timer.stop()
        self.turret_timer.stop()
        self.accept()
        return True

    def done(self, result):
        self._leave_mobility_step()
        self._leave_chassis_step()
        self._closed = True
        self._candidate_timer.stop()
        self._pending_candidate = None
        self._pivot_edit_state = None
        self._transform_snapshot = None
        self.preview_viewport.modal_transform = None
        self._pitch_deg = self._yaw_deg = 0.0
        self._refresh_animated_items()
        self.pitch_timer.stop()
        self.turret_timer.stop()
        self.mobility_timer.stop()
        super().done(result)

    # ---- stage eight: forward and reverse mobility -------------------------
    @property
    def mobility_performance(self):
        self._store_mobility()
        return copy.deepcopy(self._mobility_performance)

    def _store_mobility(self, *_args):
        if not hasattr(self, 'mobility_forward'):
            return
        self._mobility_performance = {'version': 1, **{
            key: float(widget.value()) for key, widget in self.mobility_inputs.items()}}
        self._update_mobility_hud()
        self._update_mobility_source_note()

    def _mobility_terrain_changed(self, *_args):
        self._update_mobility_hud()
        self._update_mobility_source_note()

    def _update_mobility_source_note(self):
        if not hasattr(self, 'mobility_source_note') or not getattr(self, '_mobility_source', None):
            return
        from .mobility_dynamics import GROUNDS
        terrain = self.mobility_ground.currentIndex()
        reachable = self._mobility_dynamics.reachable_speed(
            self._mobility_performance, terrain=terrain,
            reverse=self.mobility_reverse.isChecked()) * 3.6
        seconds = self._mobility_dynamics.time_to_speed(
            30.0, self._mobility_performance, terrain=terrain,
            reverse=self.mobility_reverse.isChecked())
        time_text = 'Unreachable' if not np.isfinite(seconds) else '%.1f s' % seconds
        source = self._mobility_source
        self.mobility_source_note.setText(
            'Original: %.0f kg · %.1f HP · rolling resistance %.3f (%s) · 0–30: %s · expected top speed %.1f km/h%s' % (
                source['mass_kg'], source['power_hp'], source['rolling'][terrain],
                GROUNDS[terrain], time_text, reachable,
                (' · ' + '；'.join(source.get('notes', [])) if source.get('notes') else '')))

    def _mobility_limit(self):
        return (self.mobility_backward.value() if self.mobility_reverse.isChecked()
                else self.mobility_forward.value())

    def _update_mobility_hud(self):
        if not hasattr(self, 'mobility_hud'):
            return
        result = getattr(self, '_mobility_result', {})
        self.mobility_hud.setText(MOBILITY_HUD % dict(
            current=result.get('speed_kmh', getattr(self, '_mobility_speed', 0.0)),
            maximum=self._mobility_limit(), reachable=result.get('reachable_speed_kmh', 0.0),
            accel=result.get('acceleration_mps2', 0.0),
            mode='Reverse' if self.mobility_reverse.isChecked() else 'Brake' if self.mobility_brake.isChecked() else 'Forward',
            travelled=getattr(self, '_mobility_travelled', 0.0)))

    def _prepare_mobility_speed(self):
        from .mobility_dynamics import load_mobility_source, MobilityDynamics
        parts = [dict(copy.deepcopy(i['part']), role=i['role'])
                 for i in self._instances if i.get('part')]
        if parts == self._mobility_source_identity and getattr(self, '_mobility_dynamics', None) is not None:
            return
        self._mobility_source_identity = copy.deepcopy(parts)
        self._mobility_source = load_mobility_source(self.sources, parts)
        self._mobility_dynamics = MobilityDynamics(self._mobility_source)
        hull_weight = self._mobility_source.get('hull_weight_kg')
        mass_minimum = .2
        if hull_weight is not None:
            mass_minimum = max(.2, float(np.ceil(
                (1.0 - hull_weight / self._mobility_source['mass_kg']) * 100)) / 100)
        self.mobility_inputs['mass_factor'].setMinimum(mass_minimum)
        self.mobility_sliders['mass_factor'].setMinimum(round(mass_minimum * 100))
        defaults = {'forward': self._mobility_source.get('forward', 60),
                    'backward': self._mobility_source.get('backward', 20),
                    'power_factor': 1, 'mass_factor': 1, 'terrain_factor': 1,
                    'brake_factor': 1, 'climb_angle': self._mobility_source.get('climb_angle', 25)}
        for key, value in defaults.items():
            box = self.mobility_inputs[key]
            box.blockSignals(True)
            box.setValue(value)
            box.blockSignals(False)
            self.mobility_sliders[key].setValue(round(box.value() * 10 ** box.decimals()))
        self._store_mobility()

    def _enter_mobility_step(self):
        self._candidate_timer.stop()
        self._pending_candidate = None
        self._prepare_mobility_speed()
        self._clear_chassis_selection()
        self.preview_viewport.show()
        self.mobility_panel.show()
        self.mobility_hud.show()
        self.step_label.setText(MOBILITY_STEP[1])
        self.hint_label.setText(MOBILITY_STEP[2])
        self.shortcut_hint.setText(tr('3D_ROAD_SCENE_MOUSE_TO_ORBIT_VEHICLE_SPEED_CHANGES_IN_REAL_T_2'))
        for widget in (self.candidate_list, self.search_row, self.skip_checkbox,
                       self.native_source_checkbox, self.pitch_panel, self.turret_panel,
                       self.chassis_panel, self.gun_performance_panel):
            widget.hide()
        self.prev_button.setEnabled(True)
        self.next_button.setText(tr('FINISH_ARMOR_HAVOK'))
        self._store_mobility()
        self._mobility_speed = 0.0
        self._mobility_travelled = 0.0
        self._mobility_clock = None
        self._mobility_elapsed = 0.0
        self._mobility_result = {}
        self._mobility_dynamics.reset()
        self._prepare_mobility_motion()
        self._prepare_mobility_scene()
        self._update_mobility_hud()
        self.mobility_timer.start()
        self.status_label.setText(tr('POWER_MASS_ROLLING_RESISTANCE_DETERMINE_ACCELERATION_AND_REA_2'))

    def _prepare_mobility_motion(self):
        self._mobility_motion = None
        self._mobility_motion_overrides = {}
        chassis = self._role_instance('chassis')
        if chassis is None:
            return
        from .chassis_motion_preview import ChassisMotionPreview
        scale = float(np.mean(np.abs(chassis.get('scale', (1, 1, 1)))))
        self._mobility_motion = ChassisMotionPreview(
            self._scene, self._instance_nodes.get(chassis['instance_id'], []),
            self.sources, chassis['part'], scale=scale)
        self._mobility_motion_overrides = self._mobility_motion.advance_distance(0)

    def _leave_mobility_step(self):
        if not hasattr(self, 'mobility_timer'):
            return
        self.mobility_timer.stop()
        self.mobility_hud.hide()
        self.mobility_panel.hide()
        self._mobility_clock = None
        if self._mobility_motion is not None:
            self._mobility_motion.reset()
            self._mobility_motion = None
        if self._mobility_motion_overrides:
            self._mobility_motion_overrides = {}
            self._update_viewport(reframe=False)

    def _tank_bounds(self):
        """World-space bounding box of the assembled tank, props excluded."""
        corners = []
        for item in self.preview_viewport.items:
            if item.get('scene_prop') or item.get('empty') or not item.get('visible', True):
                continue
            positions = item.get('positions')
            if positions is None or not len(positions):
                continue
            matrix = np.asarray(item['matrix'], dtype=float)
            points = np.c_[positions, np.ones(len(positions))] @ matrix.T
            corners.append(points[:, :3])
        if not corners:
            return None
        merged = np.vstack(corners)
        return merged.min(0), merged.max(0)

    def _prepare_mobility_scene(self):
        from .mobility_scene import MobilityScene
        if getattr(self, '_mobility_scene', None) is None:
            self._mobility_scene = MobilityScene()
        scene = self._mobility_scene
        bounds = self._tank_bounds()
        if bounds is not None:
            low, high = bounds
            scene.origin = (float((low[0] + high[0]) / 2.0), float((low[2] + high[2]) / 2.0))
            scene.floor = float(low[1])
        scene.reset()
        self._update_viewport(reframe=False)
        self._frame_mobility_camera()

    def _frame_mobility_camera(self):
        """Behind-left three-quarter view looking down the road, sized to the tank."""
        viewport = self.preview_viewport
        bounds = self._tank_bounds()
        if bounds is not None:
            low, high = bounds
            centre = (low + high) / 2.0
            size = float(np.linalg.norm(high - low)) or 8.0
        else:
            centre, size = np.zeros(3), 8.0
        viewport.center = centre + np.array([0.0, 0.2, 5.0])
        viewport.distance = max(size * 1.6, 12.0)
        viewport.yaw = 133.0
        viewport.pitch = 15.0
        viewport.update()

    def _reset_mobility_preview(self, *_args):
        self._mobility_speed = 0.0
        self._mobility_travelled = 0.0
        self._mobility_result = {}
        self._mobility_clock = None
        if getattr(self, '_mobility_dynamics', None) is not None:
            self._mobility_dynamics.reset()
        if getattr(self, '_mobility_motion', None) is not None:
            self._mobility_motion.reset()
            self._mobility_motion_overrides = self._mobility_motion.advance_distance(0)
        if getattr(self, '_mobility_scene', None) is not None:
            self._mobility_scene.reset()
            self._update_viewport(reframe=False)
        self._update_mobility_hud()

    def _advance_mobility(self, elapsed_seconds=None):
        if not shiboken6.isValid(self):
            return self._mobility_speed
        now = time.perf_counter()
        previous = getattr(self, '_mobility_clock', None)
        self._mobility_clock = now
        if self._step != MOBILITY_STEP_INDEX or self._closed:
            self.mobility_timer.stop()
            self._mobility_clock = None
            return self._mobility_speed
        elapsed = (max(0.0, min(0.25, now - previous)) if previous is not None else 0.0
                   ) if elapsed_seconds is None else max(0.0, min(1.0, float(elapsed_seconds)))
        if not np.isfinite(elapsed):
            return self._mobility_speed
        self._mobility_result = self._mobility_dynamics.step(
            elapsed, self._mobility_performance,
            reverse=self.mobility_reverse.isChecked(),
            braking=self.mobility_brake.isChecked(),
            terrain=self.mobility_ground.currentIndex())
        self._mobility_speed = self._mobility_result['speed_kmh']
        distance = self._mobility_result['distance_delta_m']
        self._mobility_travelled += distance
        if getattr(self, '_mobility_scene', None) is not None:
            self._mobility_scene.advance_distance(distance)
        if getattr(self, '_mobility_motion', None) is not None:
            self._mobility_motion_overrides = self._mobility_motion.advance_distance(distance)
            self._refresh_animated_items()
        self.preview_viewport.update()
        self._update_mobility_hud()
        return self._mobility_speed

    # ---- stage seven: whole vehicle turn -----------------------------------
    def in_chassis_stage(self):
        return self._step == CHASSIS_STEP_INDEX

    @property
    def chassis_performance(self):
        return copy.deepcopy(self._chassis_performance)

    def _clear_chassis_selection(self):
        viewport = self.preview_viewport
        self._selected_instance = None
        viewport.selected = set()
        viewport.active = None
        viewport.modal_transform = None
        viewport.selection_locked = True
        viewport.selectable_ids = set()
        viewport.gizmo_enabled = False
        self._transform_snapshot = None

    def _prepare_chassis_speed(self):
        chassis = self._role_instance('chassis')
        part = chassis['part'] if chassis else self._chosen.get('chassis')
        identity = copy.deepcopy(part)
        if identity == self._chassis_source_identity and self._chassis_performance:
            return
        self._chassis_source_identity = identity
        speed, note = _chassis_speed_source(self.sources, part)
        speed = min(180.0, max(0.1, speed))
        for widget in (self.chassis_speed_slider, self.chassis_speed_input):
            widget.blockSignals(True)
        self.chassis_speed_slider.setValue(int(round(speed * 10)))
        self.chassis_speed_input.setValue(speed)
        for widget in (self.chassis_speed_slider, self.chassis_speed_input):
            widget.blockSignals(False)
        self.chassis_speed_note.setText(note)
        self._store_chassis_speed()

    def _store_chassis_speed(self):
        chassis = self._role_instance('chassis')
        self._chassis_performance = {'version': 1,
                                     'rotation_speed': float(self.chassis_speed_input.value()),
                                     'source_part': copy.deepcopy(chassis['part'] if chassis else
                                                                  self._chosen.get('chassis'))}
        self._reset_chassis_clock()

    def _on_chassis_speed_slider(self, value):
        self.chassis_speed_input.blockSignals(True)
        self.chassis_speed_input.setValue(value / 10.0)
        self.chassis_speed_input.blockSignals(False)
        self._store_chassis_speed()

    def _on_chassis_speed_input(self, value):
        self.chassis_speed_slider.blockSignals(True)
        self.chassis_speed_slider.setValue(int(round(value * 10)))
        self.chassis_speed_slider.blockSignals(False)
        self._store_chassis_speed()

    def _reset_chassis_clock(self, *_args):
        self._chassis_clock = time.perf_counter()

    def _on_chassis_auto(self, checked):
        self._reset_chassis_clock()
        if self.in_chassis_stage():
            self.chassis_timer.start() if checked else self.chassis_timer.stop()

    def _enter_chassis_step(self):
        entering = not self._chassis_motion_active
        self._candidate_timer.stop()
        self._pending_candidate = None
        self._prepare_chassis_speed()
        self._clear_chassis_selection()
        self.step_label.setText(CHASSIS_STEP[1])
        self.hint_label.setText(CHASSIS_STEP[2])
        self.shortcut_hint.setText(tr('MODEL_AND_PIVOT_LOCKED_MOUSE_TO_ORBIT_ADJUST_THE_TRAVERSE_SP_2'))
        for widget in (self.candidate_list, self.search_row, self.skip_checkbox,
                       self.native_source_checkbox, self.pitch_panel, self.turret_panel):
            widget.hide()
        self.chassis_panel.show()
        self.mobility_panel.hide()
        self.mobility_hud.hide()
        self.preview_viewport.show()
        self.prev_button.setEnabled(True)
        self.next_button.setText(tr('NEXT_ARMOR_HAVOK'))
        if entering:
            self._chassis_deg = 0.0
            self._prepare_chassis_motion()
            self._chassis_motion_active = True
        self._update_viewport(reframe=False)
        self._reset_chassis_clock()
        if self.chassis_auto.isChecked():
            self.chassis_timer.start()
        motion_note = ''
        if self._chassis_motion is not None:
            report = self._chassis_motion.report
            if report.get('wheeled'):
                motion_note = (' Wheeled chassis: %d wheels roll on native bones, left/right reversed; no tracks.'
                               'The preview does not simulate tire grounding and suspension.' % len(report.get('wheel_names') or [])) \
                    if report.get('wheel_animation') else \
                    ' Wheeled chassis: no wheel bones matched: ' + '；'.join(report.get('reasons', []))
            else:
                motion_note = (' Wheel groups are driven by native bones; track rolling is a visual approximation, not terrain suspension physics.'
                               if report.get('wheel_animation') and report.get('track_animation') == 'uv_scroll'
                               else ' Track/wheel dynamic data incomplete: ' + '；'.join(report.get('reasons', [])))
        else:
            motion_note = ' The current chassis has no track/wheel dynamic data loaded.'
        self.status_label.setText('Whole vehicle turns in place; chassis traverse speed %.3f°/s.' % self.chassis_speed_input.value() + motion_note)

    def _leave_chassis_step(self):
        if not hasattr(self, 'chassis_timer'):
            return
        self.chassis_timer.stop()
        self.chassis_panel.hide()
        self._chassis_clock = None
        if self._chassis_motion_active:
            if self._chassis_motion is not None:
                self._chassis_motion.reset()
            self._chassis_motion = None
            self._chassis_motion_overrides = {}
            self._chassis_motion_active = False
            self._chassis_deg = 0.0
            self._update_viewport(reframe=False)
        self.preview_viewport.gizmo_enabled = True

    def _prepare_chassis_motion(self):
        """One-time preview addon preparation hook, called only on entry."""
        self._chassis_motion = None
        self._chassis_motion_overrides = {}
        chassis = self._role_instance('chassis')
        if chassis is None:
            return
        try:
            from .chassis_motion_preview import ChassisMotionPreview
            scale = float(np.mean(np.abs(chassis.get('scale', (1.0, 1.0, 1.0)))))
            self._chassis_motion = ChassisMotionPreview(
                self._scene, self._instance_nodes.get(chassis['instance_id'], []),
                self.sources, chassis['part'], scale=scale)
            self._chassis_motion_overrides = self._chassis_motion.advance(0.0) or {}
        except (ImportError, OSError, ValueError, AttributeError, KeyError) as error:
            self.status_label.setText('Track dynamic preview not loaded: %s' % error)

    def _update_chassis_motion(self, delta_yaw_degrees):
        """Advance addon tracks without reimporting the assembly."""
        if self._chassis_motion is not None:
            self._chassis_motion_overrides = self._chassis_motion.advance(delta_yaw_degrees) or {}

    def _advance_chassis(self, elapsed_seconds=None):
        if not shiboken6.isValid(self):
            return self._chassis_deg
        now = time.perf_counter()
        previous = self._chassis_clock
        self._chassis_clock = now
        if not self.in_chassis_stage() or self._closed:
            self.chassis_timer.stop()
            self._chassis_clock = None
            return self._chassis_deg
        if (not self.chassis_auto.isChecked() or self.chassis_speed_slider.isSliderDown()
                or self._chassis_input_editing):
            return self._chassis_deg
        elapsed = (max(0.0, now - previous) if previous is not None else 0.0
                   ) if elapsed_seconds is None else max(0.0, float(elapsed_seconds))
        if not np.isfinite(elapsed):
            return self._chassis_deg
        delta = self.chassis_speed_input.value() * elapsed * self.chassis_direction.currentData()
        self._chassis_deg = (self._chassis_deg + delta) % 360.0
        self._update_chassis_motion(delta)
        self._refresh_animated_items()
        self.chassis_angle_label.setText('Current angle: %.1f°' % self._chassis_deg)
        return self._chassis_deg

    # ---- stage three: turret yaw / casemate traverse -----------------------
    def in_turret_stage(self):
        return self._step == TURRET_STEP_INDEX

    def in_locked_stage(self):
        """Stages where part positions are locked and only a pivot may move."""
        return self._step in (PITCH_STEP_INDEX, TURRET_STEP_INDEX)

    def has_turret_body(self):
        return self._role_instance('turret') is not None

    def pivot_instance(self):
        """The instance whose origin the current stage lets the user move."""
        if self.in_pitch_stage():
            return self._role_instance('gun')
        if self.in_turret_stage():
            return self._role_instance('turret') or self._role_instance('gun')
        return None

    def _enter_turret_step(self):
        self._pivot_undo = []
        self._ensure_pivot_settings()
        self._prepare_turret_speed()
        limit = (None if self.turret_limits.get('full_rotation') else
                 (self.turret_limits['yaw_min'], self.turret_limits['yaw_max']) if self.turret_limits else
                 turret_yaw_limits(self.sources, self._chosen.get('gun')))
        if limit is None:
            self._yaw_bounds = (-TURRET_FULL, TURRET_FULL)
        else:
            self._yaw_bounds = limit
        self._yaw_deg = 0.0
        self._yaw_phase = 0.0
        self._yaw_direction = 1.0
        self._reset_yaw_clock()
        self.yaw_slider.blockSignals(True)
        self.yaw_slider.setValue(0)
        self.yaw_slider.blockSignals(False)
        low, high = self._yaw_bounds
        # Every tank has a turret in the game data; a casemate one is simply an
        # invisible turret with a rotation limit, so both cases share this panel.
        for slider, box, limit_value in ((self.left_slider, self.left_value, -low),
                                         (self.right_slider, self.right_value, high)):
            slider.blockSignals(True)
            slider.setRange(0, int(TURRET_FULL * 10))
            slider.setValue(int(round(min(TURRET_FULL, max(0.0, limit_value)) * 10)))
            slider.blockSignals(False)
            box.blockSignals(True)
            box.setRange(0.0, float(TURRET_FULL))
            box.setValue(min(TURRET_FULL, max(0.0, limit_value)))
            box.blockSignals(False)
        for widget in (self.yaw_slider, self.yaw_value, self.left_slider, self.left_value,
                       self.right_slider, self.right_value):
            widget.setVisible(True)
        self.step_label.setText(TURRET_STEP[1])
        self.hint_label.setText(TURRET_STEP[2])
        self.shortcut_hint.setText(TURRET_HINT)
        self.candidate_list.setVisible(False)
        self.search_row.setVisible(False)
        self.skip_checkbox.setVisible(False)
        self.native_source_checkbox.setVisible(False)
        self.pitch_panel.setVisible(False)
        self.turret_panel.setVisible(True)
        self.prev_button.setEnabled(True)
        self.next_button.setText(tr('NEXT'))
        pivot = self.pivot_instance()
        if pivot is not None:
            self._sync_turret_pivot_spins()
        self.turret_limits = self._turret_limits_from_sliders()
        self._update_yaw_slider_range()
        self._update_viewport(reframe=False)
        self._select_pivot_marker()
        self._apply_yaw_preview()
        if self.yaw_auto.isChecked():
            self.turret_timer.start()
        self.status_label.setText(self._turret_stage_text())

    def _turret_stage_text(self):
        limits = self._turret_limits_from_sliders()
        if limits['full_rotation']:
            return 'Turret rotates 360° at %.3f°/s: only the turret pivot origin can be adjusted. %s' % (limits['rotation_speed'], self._turret_speed_note)
        note = '(Invisible turret, rotated by the same limit)' if not self.has_turret_body() else ''
        return ('Turret rotation limit %+.1f° ~ %+.1f°%s: only the turret pivot origin can be adjusted.'
                % (limits['yaw_min'], limits['yaw_max'], note)) + ' Traverse speed %.3f°/s. %s' % (limits['rotation_speed'], self._turret_speed_note)

    def _leave_turret_step(self):
        if not hasattr(self, 'turret_panel'):
            return
        self.turret_timer.stop()
        self.turret_panel.setVisible(False)
        self._reset_yaw_clock()
        self._yaw_deg = 0.0

    def _turret_limits_from_sliders(self):
        left = self.left_slider.value() / 10.0
        right = self.right_slider.value() / 10.0
        if left + right >= 360.0 - 1e-6:
            return {'full_rotation': True, 'yaw_min': -TURRET_FULL, 'yaw_max': TURRET_FULL,
                    'rotation_speed': self.turret_speed_input.value()}
        return {'full_rotation': False, 'yaw_min': -left, 'yaw_max': right,
                'rotation_speed': self.turret_speed_input.value()}

    def _full_rotation_now(self):
        return self.left_slider.value() + self.right_slider.value() >= 3600

    def _on_yaw_changed(self, slider):
        if not self.in_turret_stage():
            return
        if slider is self.yaw_slider:
            low, high = self._turret_bounds_now()
            self._yaw_deg = (slider.value() / 10.0 if self._full_rotation_now() else
                             max(low, min(high, slider.value() / 10.0)))
        else:
            self.turret_limits = self._turret_limits_from_sliders()
            low, high = self._turret_bounds_now()
            signed_angle = (self._yaw_deg + 180.0) % 360.0 - 180.0 if self._yaw_deg > 180.0 else self._yaw_deg
            self._yaw_deg = (self._yaw_deg % 360.0 if self._full_rotation_now() else
                             max(low, min(high, signed_angle)))
            self.status_label.setText(self._turret_stage_text())
        self._sync_degree_boxes()
        self._update_yaw_slider_range()
        self._yaw_phase = 0.0
        self._reset_yaw_clock()
        self._apply_yaw_preview()

    def _on_yaw_released(self):
        self._yaw_phase = 0.0
        self._reset_yaw_clock()

    def _on_yaw_auto(self, checked):
        self._reset_yaw_clock()
        if not self.in_turret_stage():
            return
        if checked:
            self.turret_timer.start()
        else:
            self.turret_timer.stop()
            self._apply_yaw_preview()

    def set_yaw_preview(self, degrees):
        """Show one exact turret angle, clamped to the current rotation limit."""
        degrees = float(degrees)
        low, high = self._turret_bounds_now()
        if self._full_rotation_now():
            self._yaw_deg = degrees % 360.0
        else:
            self._yaw_deg = max(low, min(high, degrees))
        self._apply_yaw_preview()
        return self._yaw_deg

    def _turret_bounds_now(self):
        return (-self.left_slider.value() / 10.0, self.right_slider.value() / 10.0)

    def _reset_yaw_clock(self):
        self._yaw_clock = time.perf_counter()

    def _prepare_turret_speed(self):
        turret, gun = self._chosen.get('turret'), self._chosen.get('gun')
        identity = tuple(tuple((part or {}).get(key) for key in ('nation', 'vehicle', 'label', 'model'))
                         for part in (turret, gun))
        if identity == self._turret_speed_source_identity:
            return
        self._turret_speed_source_identity = identity
        speed, self._turret_speed_note = _turret_speed_source(self.sources, turret, gun)
        speed = min(180.0, max(0.1, speed))
        self.turret_limits = {}
        self.turret_speed_slider.blockSignals(True)
        self.turret_speed_input.blockSignals(True)
        self.turret_speed_slider.setValue(int(round(speed * 10)))
        self.turret_speed_input.setValue(speed)
        self.turret_speed_slider.blockSignals(False)
        self.turret_speed_input.blockSignals(False)
        self.turret_speed_note.setText(self._turret_speed_note)

    def _on_turret_speed_slider(self, value):
        self.turret_speed_input.blockSignals(True)
        self.turret_speed_input.setValue(value / 10.0)
        self.turret_speed_input.blockSignals(False)
        self._store_turret_speed()

    def _on_turret_speed_input(self, value):
        self.turret_speed_slider.blockSignals(True)
        self.turret_speed_slider.setValue(int(round(value * 10)))
        self.turret_speed_slider.blockSignals(False)
        self._store_turret_speed()

    def _store_turret_speed(self):
        self._reset_yaw_clock()
        self.turret_limits = self._turret_limits_from_sliders()
        if self.in_turret_stage():
            self.status_label.setText(self._turret_stage_text())

    def _advance_turret(self, elapsed_seconds=None):
        """Integrate real seconds at °/s; reflect a limited sweep at constant speed."""
        # The yaw timer can fire while the dialog is being torn down; touching
        # a deleted preview viewport aborts with "none_dealloc".
        if not shiboken6.isValid(self) or not shiboken6.isValid(getattr(self, 'preview_viewport', None)):
            return self._yaw_deg
        now = time.perf_counter()
        previous = self._yaw_clock
        self._yaw_clock = now
        if not self.in_turret_stage():
            self.turret_timer.stop()
            return self._yaw_deg
        sliders = (self.yaw_slider, self.left_slider, self.right_slider,
                   self.turret_speed_slider)
        if (not self.yaw_auto.isChecked() or self._pivot_edit_state is not None or
                self._yaw_input_editing or
                any(slider.isSliderDown() for slider in sliders)):
            return self._yaw_deg
        elapsed = (max(0.0, now - previous) if previous is not None else 0.0
                   ) if elapsed_seconds is None else max(0.0, float(elapsed_seconds))
        distance = self.turret_speed_input.value() * elapsed
        if self._full_rotation_now():
            self._yaw_deg = (self._yaw_deg + distance) % 360.0
            self._yaw_direction = 1.0
        else:
            low, high = self._turret_bounds_now()
            width = high - low
            if width <= 0:
                self._yaw_deg = low
            else:
                angle = max(low, min(high, self._yaw_deg)) - low
                phase = angle if self._yaw_direction > 0 else 2.0 * width - angle
                phase = (phase + distance) % (2.0 * width)
                self._yaw_deg = low + (phase if phase <= width else 2.0 * width - phase)
                self._yaw_direction = 1.0 if phase < width else -1.0
        self._apply_yaw_preview()
        return self._yaw_deg

    def _update_yaw_slider_range(self):
        self.yaw_slider.blockSignals(True)
        if self._full_rotation_now():
            low, high = 0, 3600
        else:
            bounds = self._turret_bounds_now()
            low, high = int(round(bounds[0] * 10)), int(round(bounds[1] * 10))
        self.yaw_slider.setRange(low, high)
        self.yaw_slider.blockSignals(False)
        if hasattr(self, 'yaw_value'):
            self.yaw_value.blockSignals(True)
            self.yaw_value.setRange(low / 10.0, high / 10.0)
            self.yaw_value.blockSignals(False)

    def _apply_yaw_preview(self, reframe=False):
        self.yaw_angle_label.setText('Current angle: %+.1f°' % self._yaw_deg)
        # Keep the slider and the exact-entry box on the current angle even while
        # the panel is hidden (offscreen tests and stage transitions).
        self.yaw_slider.blockSignals(True)
        angle = self._yaw_deg % 360.0 if self._full_rotation_now() else self._yaw_deg
        self.yaw_slider.setValue(int(round(angle * 10)))
        self.yaw_slider.blockSignals(False)
        self._sync_degree_boxes()
        if not self._refresh_animated_items():
            self._update_viewport(reframe=reframe)

    def _sync_turret_pivot_spins(self):
        pivot = self.pivot_instance()
        if pivot is None:
            return
        self._pivot_sync = True
        try:
            for spin, value in zip(self.turret_pivot_spins, self._pivot_position('turret')):
                spin.setValue(float(value))
        finally:
            self._pivot_sync = False

    def _on_turret_pivot_changed(self, axis, value):
        """Only the turret pivot origin may move on stage three."""
        if self._pivot_sync or not self.in_turret_stage():
            return
        pivot = self.pivot_instance()
        if pivot is None:
            return
        self._change_pivot_coordinate(axis, value)
        self.status_label.setText('Turret pivot origin %s = %.5f m (the turret body does not move, only the rotation center moves)'
                                  % ('XYZ'[axis], float(value)))

    # ---- stage two: barrel pitch -------------------------------------------
    def in_pitch_stage(self):
        return self._step == PITCH_STEP_INDEX

    def _enter_pitch_step(self):
        self._pivot_undo = []
        self._ensure_pivot_settings()
        low, high = ((self.pitch_limits['min_pitch'], self.pitch_limits['max_pitch']) if self.pitch_limits else
                     gun_pitch_limits(self.sources, self._chosen.get('gun')))
        self._pitch_bounds = (low, high)
        self._pitch_deg = 0.0
        self._pitch_phase = 0.0
        for slider, box, limit, cap in ((self.elev_slider, self.elev_value, high, ELEVATION_CAP),
                                        (self.depress_slider, self.depress_value, -low, DEPRESSION_CAP)):
            value = min(cap, max(0.0, float(limit)))
            slider.blockSignals(True)
            slider.setRange(0, int(round(cap * 10)))
            slider.setValue(int(round(value * 10)))
            slider.blockSignals(False)
            box.blockSignals(True)
            box.setRange(0.0, float(cap))
            box.setValue(value)
            box.blockSignals(False)
        self.step_label.setText(PITCH_STEP[1])
        self.hint_label.setText(PITCH_STEP[2])
        self.shortcut_hint.setText(PITCH_HINT)
        self.candidate_list.setVisible(False)
        self.search_row.setVisible(False)
        self.skip_checkbox.setVisible(False)
        self.native_source_checkbox.setVisible(False)
        self.pitch_panel.setVisible(True)
        self.prev_button.setEnabled(True)
        self.next_button.setText(tr('NEXT'))
        gun = self._role_instance('gun')
        if gun is not None:
            self._sync_pivot_spins()
        self._pitch_limits_from_sliders()
        self._update_viewport(reframe=False)
        self._select_pivot_marker()
        self._apply_pitch_preview()
        if self.auto_sweep.isChecked():
            self.pitch_timer.start()
        self.status_label.setText(
            tr('GUN_BARREL_STARTS_SWINGING_DRAG_THE_ELEVATION_DEPRESSION_SLI_2'))

    def _leave_pitch_step(self):
        if not hasattr(self, 'pitch_panel'):
            return
        self.pitch_timer.stop()
        self.pitch_panel.setVisible(False)
        self.candidate_list.setVisible(True)
        if hasattr(self, 'search_row'):
            self.search_row.setVisible(True)
        self.native_source_checkbox.setVisible(True)
        self.shortcut_hint.setText(SHORTCUT_HINT)
        self._pitch_deg = 0.0

    def _pitch_limits_from_sliders(self):
        self._pitch_limits = {'max_pitch': self.elev_slider.value() / 10.0,
                              'min_pitch': -self.depress_slider.value() / 10.0}
        self.pitch_limits = dict(self._pitch_limits)
        return dict(self._pitch_limits)

    def _on_pitch_changed(self, slider):
        if not self.in_pitch_stage():
            return
        self._pitch_limits_from_sliders()
        self._pitch_deg = (slider.value() / 10.0 if slider is self.elev_slider
                           else -slider.value() / 10.0)
        self._sync_degree_boxes()
        self._pitch_phase = 0.0
        self._apply_pitch_preview()

    def _on_pitch_released(self):
        self._pitch_phase = 0.0

    def _on_auto_sweep(self, checked):
        if not self.in_pitch_stage():
            return
        if checked:
            self.pitch_timer.start()
        else:
            self.pitch_timer.stop()
            self._apply_pitch_preview()

    def set_pitch_preview(self, degrees):
        """Show one exact angle within the slider limits; returns the clamped value."""
        high = self.elev_slider.value() / 10.0
        low = -self.depress_slider.value() / 10.0
        self._pitch_deg = max(low, min(high, float(degrees)))
        self._apply_pitch_preview()
        return self._pitch_deg

    def _advance_pitch(self):
        """One sweep tick: swing between the depression and elevation limits."""
        if not shiboken6.isValid(self):
            return self._pitch_deg
        if not self.in_pitch_stage():
            self.pitch_timer.stop()
            return self._pitch_deg
        if self._pivot_edit_state is not None:
            return self._pitch_deg
        if self.elev_slider.isSliderDown() or self.depress_slider.isSliderDown():
            return self._pitch_deg
        high = self.elev_slider.value() / 10.0
        low = -self.depress_slider.value() / 10.0
        middle = (high + low) / 2.0
        span = (high - low) / 2.0
        self._pitch_phase += 0.08
        self._pitch_deg = middle + span * np.sin(self._pitch_phase)
        self._apply_pitch_preview()
        return self._pitch_deg

    def _apply_pitch_preview(self, reframe=False):
        self.pitch_angle_label.setText(
            'Current angle: %+.1f° (elevation limit %.1f° / depression limit %.1f°)'
            % (self._pitch_deg, self.elev_slider.value() / 10.0,
               self.depress_slider.value() / 10.0))
        # Only the gun matrix changes per frame; rewriting every item here made
        # the live sweep needlessly heavy on a full tank.
        if not self._refresh_gun_items():
            self._update_viewport(reframe=reframe)
        else:
            self._sync_degree_boxes()

    def _refresh_gun_items(self):
        """Update the gun's matrices in place; returns False when the view is stale."""
        gun = self._role_instance('gun')
        if gun is None:
            return False
        matrix = self._instance_matrix(gun)
        found = False
        for item in self.preview_viewport.items:
            if item.get('instance_id') == gun['instance_id']:
                item['matrix'] = matrix
                found = True
        if found:
            self.preview_viewport.update()
        return found

    def _sync_pivot_spins(self):
        gun = self._role_instance('gun')
        if gun is None:
            return
        self._pivot_sync = True
        try:
            for spin, value in zip(self.pivot_spins, self._pivot_position('gun')):
                spin.setValue(float(value))
        finally:
            self._pivot_sync = False

    def _on_pivot_changed(self, axis, value):
        """The pivot origin is the only translation still allowed on stage two."""
        if self._pivot_sync or not self.in_pitch_stage():
            return
        gun = self._role_instance('gun')
        if gun is None:
            return
        self._change_pivot_coordinate(axis, value)
        self.status_label.setText('Pivot origin %s = %.5f m (the part body does not move, only the swing center moves)'
                                  % ('XYZ'[axis], float(value)))

    # ---- preview -----------------------------------------------------------
    def _cache_dir(self, instance):
        """Shared per-model cache root: extraction is keyed by model, so copies share it."""
        return self._cache_root

    def _import_instance(self, instance):
        """Import one instance into the existing preview scene (used by Shift+D)."""
        part = instance['part']
        if part is None:
            return []
        try:
            nodes = import_part(self._scene, self.sources, part, self._cache_dir(instance))
        except Exception as error:
            self.status_label.setText('Preview import failed (%s): %s' % (instance['role'], error))
            traceback.print_exc()
            self._instance_nodes[instance['instance_id']] = []
            self._imported[instance['instance_id']] = self._signature(instance)
            return []
        position = self._instance_world_position(instance)
        rotation = [float(v) for v in np.radians(instance['rotation_deg'])]
        for node in nodes:
            node.position = [float(v) for v in position]
            node.rotation = list(rotation)
        self._instance_nodes[instance['instance_id']] = nodes
        self._imported[instance['instance_id']] = self._signature(instance)
        return nodes

    def _rebuild_preview(self, force=False):
        """Import only what changed; full re-imports made every step take seconds."""
        if force or self._scene is None:
            self._scene = Scene()
            self._instance_nodes = {}
            self._imported = {}
        self._offsets = assembly_offsets(self.sources, self._chosen)
        alive = {inst['instance_id']: inst for inst in self._instances if inst['part'] is not None}
        # Drop nodes of deleted instances or of instances whose part was replaced.
        for instance_id in list(self._instance_nodes):
            current = alive.get(instance_id)
            if current is None or self._imported.get(instance_id) != self._signature(current):
                self._drop_instance_nodes(instance_id)
        for instance in alive.values():
            if self._instance_nodes.get(instance['instance_id']):
                self._sync_instance_nodes(instance)
            else:
                self._import_instance(instance)
        self._update_viewport()
        if self._offsets.get('hidden_turret'):
            self.status_label.setText(tr('TURRETLESS_MODE_THE_MOUNT_POSITION_HAS_A_MAIN_GUN_BUT_NO_TUR_2'))

    def _drop_instance_nodes(self, instance_id):
        for node in self._instance_nodes.pop(instance_id, None) or []:
            self._scene.nodes.pop(getattr(node, 'uuid', None), None)
        self._imported.pop(instance_id, None)

    @staticmethod
    def _signature(instance):
        part = instance.get('part') or {}
        return (part.get('nation'), part.get('vehicle'), part.get('model'),
                part.get('label'), part.get('role'))

    def _update_viewport(self, reframe=True):
        # Refresh entry point for the yaw/pitch timers; bail if the dialog or
        # its preview viewport is already torn down.
        if not shiboken6.isValid(self) or not shiboken6.isValid(getattr(self, 'preview_viewport', None)):
            return
        items = []
        scene = self._scene
        for instance in self._instances:
            nodes = self._instance_nodes.get(instance['instance_id']) or []
            matrix = self._instance_matrix(instance)
            for index, node in enumerate(nodes):
                item = {'id': instance_item_id(instance['instance_id'], index),
                        'matrix': matrix, 'visible': node.visible,
                        'empty': not node.mesh_id,
                        'pivot_axes': node.settings.get('rotation_pivot', {}).get('axes', list('XYZ')),
                        'instance_id': instance['instance_id'],
                        'role': instance['role']}
                if node.mesh_id:
                    mesh = scene.meshes[node.mesh_id]
                    material = scene.materials.get(mesh.material)
                    texture = node.settings.get('preview_texture') or (
                        getattr(material, 'diffuse_map', None) if material else None)
                    item.update(positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs,
                                indices=mesh.indices, color=(.65, .67, .59),
                                texture=str(texture) if texture else None,
                                alpha_cutoff=node.settings.get('alpha_cutoff', .1),
                                material_maps=node.settings.get('material_maps', {}),
                                material_settings=node.settings.get('material_settings', {}),
                                source_model=node.settings.get('source_model', ''),
                                collision=False)
                item.update(self._chassis_motion_overrides.get(node.uuid, {}))
                item.update(self._mobility_motion_overrides.get(node.uuid, {}))
                items.append(item)
        if self.in_locked_stage():
            marker = np.eye(4)
            marker[:3, 3] = self._pivot_position()
            items.append({'id': self.pivot_marker_id(), 'matrix': marker, 'visible': True,
                          'empty': True, 'pivot_marker': True,
                          'pivot_axes': [self._pivot_settings[self._pivot_role()]['axis']]})
        if self._step == MOBILITY_STEP_INDEX and getattr(self, '_mobility_scene', None) is not None:
            items.extend(self._mobility_scene.apply())
        self.preview_viewport.set_items(items)
        # Framing on every modal update would fight the pivot the gizmo is anchored to.
        if reframe and items and self.preview_viewport.modal_transform is None:
            self.preview_viewport.frame_all()

    def reset_camera(self):
        if self._step == MOBILITY_STEP_INDEX:
            self._frame_mobility_camera()
            return
        self.preview_viewport.yaw = 35.0
        self.preview_viewport.pitch = 18.0
        self.preview_viewport.frame_all()
        self.preview_viewport.update()
