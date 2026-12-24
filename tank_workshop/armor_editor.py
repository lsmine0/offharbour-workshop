"""Transactional planar-plate collision editor; native assets stay read-only.

Surface contract: id, name, positions Nx3, indices Mx3, material_ids M,
thickness M (mm or None), armor_types M ('armor'/'spaced'/'special_module'),
plate_ids M (stable source planar-plate IDs), matrix 4x4, visible, provenance
and source. Geometry uses column-vector world transforms. Saved overrides
remain per-triangle for compatibility with existing projects.
"""
import copy
import math
import numpy as np
from PySide6.QtCore import Qt, Signal
from .i18n import tr
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QVBoxLayout, QLabel,
    QPushButton, QDoubleSpinBox, QSpinBox, QCheckBox, QComboBox, QFormLayout, QWidget)
from PySide6.QtGui import QKeySequence, QShortcut
import shiboken6
from OpenGL import GL as gl
from .viewport import Viewport


def armor_color(mm):
    """Fixed absolute-mm legend, independent of loaded meshes; unknown is gray."""
    if mm is None:
        return (.45, .47, .50)
    try:
        value = float(mm)
    except (TypeError, ValueError):
        return (.45, .47, .50)
    if not math.isfinite(value) or value < 0:
        return (.45, .47, .50)
    stops = [(0., (0., 1., 0.)), (150., (1., 1., 0.)),
             (225., (1., .5, 0.)), (300., (1., 0., 0.)), (500., (1., 0., 1.))]
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        if value <= b:
            t = (value-a)/(b-a)
            return tuple(float(x+(y-x)*t) for x, y in zip(ca, cb))
    return stops[-1][1]


SPECIAL_MODULE_COLOR=(.12,.65,1.)
SPACED_ARMOR_COLOR=(.78,.82,.88)
PLATE_PURPLE = (.65, .15, 1.)
PLATE_OUTLINE_COLORS = {'armor': (.12, .12, .16), 'spaced': (.28, .32, .40),
                        'special_module': (.035, .20, .50)}


def hit_surface_color(mm,kind='armor'):
    """The hit category selects the fill; thickness colors apply to HP armor only."""
    if kind=='special_module':return SPECIAL_MODULE_COLOR
    if kind=='spaced':return SPACED_ARMOR_COLOR
    return plate_color(mm)


def plate_color(mm):
    """Absolute thickness fill shared by every category; legacy color API stays intact."""
    try:
        value = float(mm)
    except (TypeError, ValueError):
        return armor_color(None)
    if not math.isfinite(value) or value < 0:
        return armor_color(None)
    # The viewer uses purple, rather than the historical magenta upper stop.
    if value <= 300:
        return armor_color(value)
    t = min(1., (value - 300.) / 200.)
    return tuple(a + (b - a) * t for a, b in zip((1., 0., 0.), PLATE_PURPLE))


def _topology_edges(surface):
    """Weld exact collision-coordinate seams without changing native mesh arrays.

    Havok compressed sections can repeat shared vertices under different indices;
    an edge shared at those coordinates is still a real topological neighbor.
    Welding is local to one collision body/instance and uses no render mesh data.
    """
    positions = np.asarray(surface['positions'], dtype=float).reshape(-1, 3)
    _unique, representatives, canonical = np.unique(positions, axis=0, return_index=True, return_inverse=True)
    edges = {}
    for face, triangle in enumerate(surface['indices']):
        ids = canonical[np.asarray(triangle, dtype=int)]
        for a, b in ((ids[0], ids[1]), (ids[1], ids[2]), (ids[2], ids[0])):
            edge = tuple(sorted((int(representatives[a]), int(representatives[b]))))
            edges.setdefault(edge, []).append(face)
    return edges


def build_plate_metadata(surface, angle_degrees=1., plane_tolerance=1e-4):
    """Group connected coplanar collision triangles, never across native bodies.

    Geometry tests use world space (including nonuniform scale). An original
    material/category/thickness boundary is a plate boundary. IDs are stable
    face-root IDs; edits retain them rather than merging adjacent source plates.
    """
    indices = np.asarray(surface['indices'], dtype=np.int64).reshape(-1, 3)
    positions = np.asarray(surface['positions'], dtype=float).reshape(-1, 3)
    matrix = np.asarray(surface.get('matrix', surface.get('matrix4x4', np.eye(4))), dtype=float)
    world = positions @ matrix[:3, :3].T + matrix[:3, 3]
    triangles = world[indices]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    normals = normals / np.where(lengths > 1e-12, lengths, 1.)[:, None]
    edges = _topology_edges(surface)
    parents = list(range(len(indices)))
    def root(face):
        while parents[face] != face:
            parents[face] = parents[parents[face]]
            face = parents[face]
        return face
    cosine = math.cos(math.radians(angle_degrees))
    keys = [(surface['material_ids'][i], surface['armor_types'][i], surface['thickness'][i])
            for i in range(len(indices))]
    # Check against the component's anchor plane too, avoiding gradual curved
    # strips merging merely because each neighboring pair differs by <1 degree.
    def coplanar(a, b):
        return (lengths[a] > 1e-12 and lengths[b] > 1e-12
                and abs(float(normals[a] @ normals[b])) >= cosine
                and np.max(np.abs((triangles[b] - triangles[a, 0]) @ normals[a])) <= plane_tolerance
                and np.max(np.abs((triangles[a] - triangles[b, 0]) @ normals[b])) <= plane_tolerance)
    for neighbors in edges.values():
        if len(neighbors) != 2:
            continue
        a, b = neighbors
        ra, rb = root(a), root(b)
        if keys[a] == keys[b] and coplanar(a, b) and coplanar(ra, rb):
            parents[max(ra, rb)] = min(ra, rb)
    plate_ids = [f"{surface['id']}:plate-{root(i)}" for i in range(len(indices))]
    return plate_ids


def plate_boundary_indices(surface):
    """Return cached-ready index pairs and their plate IDs (no internal diagonals)."""
    edges = _topology_edges(surface)
    boundaries = []
    owners = []
    for edge, faces in edges.items():
        plates = tuple(dict.fromkeys(surface['plate_ids'][i] for i in faces))
        if len(faces) != 2 or len(plates) != 1:
            boundaries.append(edge)
            owners.append(plates)
    return np.ascontiguousarray(boundaries, dtype=np.uint32).reshape(-1, 2), owners


def armor_color_range(surfaces):
    values=[float(mm) for s in surfaces if s.get('visible',True) for i,mm in enumerate(s.get('thickness',[])) if mm is not None and math.isfinite(float(mm)) and s.get('armor_types',['armor']*len(s.get('thickness',[])))[i]!='special_module']
    return (min(values),max(values)) if values else (0.,500.)


def relative_armor_color(mm,minimum,maximum):
    if mm is None:return armor_color(None)
    return armor_color(500. if maximum<=minimum else 500.*(float(mm)-minimum)/(maximum-minimum))


def _json(value):
    if isinstance(value, np.ndarray):
        return _json(value.tolist())
    if isinstance(value, np.generic):
        return _json(value.item())
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def normalize_surfaces(surfaces):
    result = []
    ids = set()
    for number, raw in enumerate(surfaces or []):
        s = copy.deepcopy(raw)
        s['id'] = str(s.get('id', f'surface-{number}'))
        if s['id'] in ids:
            raise ValueError('Collision face id duplicate: '+s['id'])
        ids.add(s['id'])
        s['name'] = str(s.get('name', s['id']))
        s['positions'] = np.array(s.get('positions', []), dtype=float).reshape(-1, 3)
        original_indices = np.asarray(s.get('indices', []))
        if original_indices.size and (not np.issubdtype(original_indices.dtype, np.integer)):
            if not np.equal(original_indices, np.floor(original_indices)).all():
                raise ValueError('Triangle indices must be integers')
        s['indices'] = np.array(original_indices, dtype=np.int64).reshape(-1, 3)
        s['matrix'] = np.array(s.get('matrix', s.get('matrix4x4', np.eye(4))), dtype=float).reshape(4, 4)
        s.pop('matrix4x4', None)
        if not np.isfinite(s['positions']).all() or not np.isfinite(s['matrix']).all():
            raise ValueError('Collision geometry contains non-finite values')
        if not np.allclose(s['matrix'][3], [0, 0, 0, 1]):
            raise ValueError('Collision transform must be an affine matrix')
        if s['indices'].size and (s['indices'].min() < 0 or s['indices'].max() >= len(s['positions'])):
            raise ValueError('Collision triangle index out of range')
        count = len(s['indices'])
        for key, default in [('material_ids', None), ('thickness', None), ('armor_types', 'armor')]:
            values = s.get(key)
            s[key] = list(values) if values is not None else [default]*count
            if len(s[key]) != count:
                raise ValueError(f'{key} length should match the triangle face count')
        for i, value in enumerate(s['thickness']):
            if value is not None:
                value = float(value)
                if not math.isfinite(value) or not 0 <= value <= 2000:
                    raise ValueError('Armor thickness should be 0-2000 mm or None')
                s['thickness'][i] = value
        types={'armor':'armor','Armor':'armor','spaced':'spaced','Spaced armor':'spaced','special_module':'special_module','Special module':'special_module','External module':'special_module'}
        s['armor_types'] = [types.get(t,'armor') for t in s['armor_types']]
        s.setdefault('provenance', 'unknown')
        s.setdefault('source', '')
        s.setdefault('visible', True)
        existing_plates = s.get('plate_ids')
        if existing_plates is None or len(existing_plates) != count:
            s['plate_ids'] = build_plate_metadata(s)
        else:
            s['plate_ids'] = [str(value) for value in existing_plates]
        result.append(s)
    return result


def ray_pick(surfaces, origin, direction):
    """Return (surface_id, triangle_index, world_distance), nearest visible hit.

    Vectorized double-sided Moller–Trumbore, evaluated in world space so that
    differently scaled transforms compare distances correctly. No GL context.
    """
    origin = np.asarray(origin, dtype=float)
    direction = np.asarray(direction, dtype=float)
    length = np.linalg.norm(direction)
    if length < 1e-12 or not np.isfinite(length):
        return None
    direction = direction / length
    nearest = None
    for s in surfaces:
        if not s.get('visible', True) or s.get('empty'):
            continue
        p = np.asarray(s['positions'], dtype=float)
        indices = np.asarray(s['indices'], dtype=int)
        if not len(indices):
            continue
        matrix = np.asarray(s.get('matrix', s.get('matrix4x4', np.eye(4))), dtype=float)
        world = p @ matrix[:3, :3].T + matrix[:3, 3]
        triangles = world[indices]
        e1, e2 = triangles[:, 1]-triangles[:, 0], triangles[:, 2]-triangles[:, 0]
        h = np.cross(np.broadcast_to(direction, e2.shape), e2)
        det = np.einsum('ij,ij->i', e1, h)
        good = np.abs(det) > 1e-12
        safe = np.where(good, det, 1.)
        delta = origin-triangles[:, 0]
        u = np.einsum('ij,ij->i', delta, h)/safe
        q = np.cross(delta, e1)
        v = (q @ direction)/safe
        t = np.einsum('ij,ij->i', e2, q)/safe
        good &= (u >= -1e-10) & (v >= -1e-10) & (u+v <= 1+1e-10) & (t > 1e-9)
        candidates = np.flatnonzero(good)
        if len(candidates):
            face = int(candidates[np.argmin(t[candidates])])
            if nearest is None or t[face] < nearest[2]:
                nearest = (str(s['id']), face, float(t[face]))
    return nearest


class ArmorViewport(Viewport):
    face_picked = Signal(object, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.face_selection = set()
        self.object_selection = set()
        self.object_mode = True
        self.references = []
        self.show_reference = True
        self.selection_mode = 'plate'
        self.gizmo_enabled = False
        self.setToolTip(tr('LEFT_CLICK_SELECT_CTRL_LEFT_CLICK_MULTI_SELECT_A_SELECT_ALL'))

    def set_items(self, items):
        # Bail before touching buffers when this widget is a dead wrapper;
        # the base class already guards itself, but the buffer rebuild below
        # would still run and abort with "none_dealloc".
        if not shiboken6.isValid(self):
            return
        super().set_items(items)
        self._face_buffers = {}
        self._plate_buffers = {}
        for s in self.items:
            if 'plate_ids' not in s:
                s['plate_ids'] = build_plate_metadata(s)
            edges, owners = plate_boundary_indices(s)
            self._plate_buffers[s['id']] = {
                'vertices': np.ascontiguousarray(s['positions'], dtype=np.float32),
                'edges': edges, 'owners': owners,
                'triangle_edges': np.ascontiguousarray(
                    s['indices'][:, [[0, 1], [1, 2], [2, 0]]], dtype=np.uint32),
                'plate_faces': {plate: [] for plate in s['plate_ids']}}
            for face, plate in enumerate(s['plate_ids']):
                self._plate_buffers[s['id']]['plate_faces'][plate].append(face)
        self.refresh_colors()

    def refresh_colors(self):
        """Refresh fills/outline styles on edits; topology is cached by set_items."""
        self.color_range = (0., 500.)
        for s in self.items:
            vertices = np.ascontiguousarray(s['positions'][s['indices']].reshape(-1, 3), dtype=np.float32)
            face_colors = np.asarray([hit_surface_color(mm,kind) for mm,kind in zip(s['thickness'],s['armor_types'])], dtype=np.float32).reshape(-1, 3)
            colors = np.ascontiguousarray(np.repeat(face_colors, 3, axis=0))
            spaced = np.flatnonzero(np.asarray(s['armor_types']) == 'spaced')
            self._face_buffers[s['id']] = (vertices, colors, spaced)
            cache = self._plate_buffers[s['id']]
            groups = {kind: [] for kind in PLATE_OUTLINE_COLORS}
            for edge, owners in zip(cache['edges'], cache['owners']):
                kinds = [s['armor_types'][cache['plate_faces'][owner][0]] for owner in owners]
                kind = 'special_module' if 'special_module' in kinds else 'spaced' if 'spaced' in kinds else 'armor'
                groups[kind].append(edge)
            cache['by_kind'] = {kind: np.ascontiguousarray(values, dtype=np.uint32).reshape(-1, 2)
                                for kind, values in groups.items()}
        self.refresh_selection()

    def refresh_selection(self):
        """Cache the highlighted edges only when selection changes, not per frame."""
        for s in self.items:
            cache = self._plate_buffers[s['id']]
            if self.object_mode and s['id'] in self.object_selection:
                cache['selected'] = cache['edges']
                continue
            selected = {face for sid, face in self.face_selection if sid == s['id']}
            if self.object_mode:
                selected.clear()
            plates = {s['plate_ids'][face] for face in selected}
            if self.selection_mode == 'triangle' and selected:
                cache['selected'] = np.ascontiguousarray(
                    cache['triangle_edges'][sorted(selected)].reshape(-1, 2), dtype=np.uint32)
            else:
                cache['selected'] = np.ascontiguousarray(
                    [edge for edge, owners in zip(cache['edges'], cache['owners']) if plates.intersection(owners)],
                    dtype=np.uint32).reshape(-1, 2)
        self.update()

    def frame_all(self):
        super().frame_all(self.items + (self.references if self.show_reference else []))

    def paintGL(self):
        if not shiboken6.isValid(self):
            return
        gl.glClearColor(.10, .115, .14, 1)
        gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)
        self._camera()
        gl.glEnable(gl.GL_DEPTH_TEST)
        gl.glDisable(gl.GL_LIGHTING)
        gl.glDisable(gl.GL_TEXTURE_2D)
        gl.glDisable(gl.GL_CULL_FACE)
        gl.glUseProgram(0)
        if self.show_reference and self.references:
            self._draw_references(self.references)
        for s in self.items:
            if not s.get('visible', True):
                continue
            gl.glPushMatrix()
            gl.glMultMatrixf(np.asarray(s['matrix'].T, dtype=np.float32))
            self._draw(s)
            gl.glPopMatrix()

    def _draw(self, s):
        if s.get('reference_opacity'):
            return super()._draw(s)
        vertices, colors, _spaced = self._face_buffers[s['id']]
        gl.glEnableClientState(gl.GL_VERTEX_ARRAY)
        gl.glEnableClientState(gl.GL_COLOR_ARRAY)
        gl.glVertexPointer(3, gl.GL_FLOAT, 0, vertices)
        gl.glColorPointer(3, gl.GL_FLOAT, 0, colors)
        gl.glDrawArrays(gl.GL_TRIANGLES, 0, len(vertices))
        gl.glDisableClientState(gl.GL_COLOR_ARRAY)
        gl.glDisableClientState(gl.GL_VERTEX_ARRAY)
        gl.glDepthFunc(gl.GL_LEQUAL)
        gl.glDepthMask(gl.GL_FALSE)
        gl.glDepthRange(0, .9999)
        cache = self._plate_buffers[s['id']]
        gl.glEnableClientState(gl.GL_VERTEX_ARRAY)
        gl.glVertexPointer(3, gl.GL_FLOAT, 0, cache['vertices'])
        gl.glLineWidth(1)
        for kind, edges in cache['by_kind'].items():
            if edges.size:
                gl.glColor3f(*PLATE_OUTLINE_COLORS[kind])
                gl.glDrawElements(gl.GL_LINES, int(edges.size), gl.GL_UNSIGNED_INT, edges)
        if cache['selected'].size:
            gl.glLineWidth(3)
            gl.glColor3f(1., 1., 0.)
            gl.glDrawElements(gl.GL_LINES, int(cache['selected'].size), gl.GL_UNSIGNED_INT, cache['selected'])
        gl.glDisableClientState(gl.GL_VERTEX_ARRAY)
        gl.glDepthRange(0, 1)
        gl.glDepthMask(gl.GL_TRUE)
        gl.glDepthFunc(gl.GL_LESS)
        gl.glLineWidth(1)

    def screen_ray(self, x, y):
        a, b = math.radians(self.yaw), math.radians(self.pitch)
        outward = np.array([math.sin(a)*math.cos(b), math.sin(b), math.cos(a)*math.cos(b)])
        eye = self.center+self.distance*outward
        forward = -outward
        right = np.cross(forward, [0., 1., 0.]); right /= np.linalg.norm(right)
        up = np.cross(right, forward)
        nx, ny = 2*x/max(1, self.width())-1, 1-2*y/max(1, self.height())
        aspect = self.width()/max(1, self.height())
        if self.ortho:
            return eye + self.distance*.4*(nx*aspect*right+ny*up), forward
        direction = forward+math.tan(math.radians(21))*(nx*aspect*right+ny*up)
        return eye, direction/np.linalg.norm(direction)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            origin, direction = self.screen_ray(event.position().x(), event.position().y())
            hit = ray_pick(self.items, origin, direction)
            self.face_picked.emit(None if hit is None else hit[:2], bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            self.last = event.position(); self.press = event.position()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ArmorEditorDialog(QDialog):
    native_load_requested = Signal()
    obj_import_requested = Signal()

    def __init__(self, parent, scene, surfaces=None, *, health_defaults=None):
        super().__init__(parent)
        self.scene = scene
        self.setWindowTitle(tr('STEP_8_ARMOR_HAVOK_EDITING_2'))
        self.resize(1140, 760)
        self.surfaces = []
        self.overrides = {}
        self.selected_faces = set()
        self.selected_objects = set()
        self.edit_mode = False
        self._active_face = None
        root = QVBoxLayout(self)
        root.addWidget(QLabel(tr('3D_PROTECTION_DESIGN_ARMOR_PLATES_EXTERNAL_MODULE_HIT_BODIES_2')))
        self.load_notice=QLabel();self.load_notice.setWordWrap(True);root.addWidget(self.load_notice)
        tools = QHBoxLayout()
        self.native_button = QPushButton(tr('READ_NATIVE_HAVOK_2'))
        self.obj_button = QPushButton(tr('IMPORT_EXTERNAL_COLLISION_OBJ_2'))
        self.mode_button = QPushButton()
        self.mode_button.clicked.connect(self.toggle_mode)
        self.reference_toggle = QCheckBox(tr('ORIGINAL_MODEL_REFERENCE_20_OPACITY_2'))
        self.reference_toggle.setChecked(True)
        for widget in (self.native_button, self.obj_button, self.mode_button, self.reference_toggle):
            tools.addWidget(widget)
        tools.addStretch()
        root.addLayout(tools)
        self.native_export = QCheckBox(tr('EXPORT_NATIVE_HAVOK_WITH_THE_VEHICLE_PACKAGE_EVEN_WITHOUT_AR_2'))
        self.native_export.setChecked(scene.settings.get('armor_native_enabled') is True)
        self.native_export.setToolTip(tr('WHEN_CHECKED_REBIND_THE_SELECTED_PART_NATIVE_COLLISION_WHEN_2'))
        root.addWidget(self.native_export)
        from .vehicle_health import MAX_COMPONENT_HP
        saved_health = scene.settings.get('vehicle_health')
        hp = saved_health or health_defaults or {'hull': 1000, 'turret': 0}
        health_row = QHBoxLayout(); root.addLayout(health_row)
        self.health_override = QCheckBox(tr('CUSTOM_VEHICLE_HP_2'))
        self.health_override.setChecked(saved_health is not None)
        self.hull_health = QSpinBox(); self.hull_health.setRange(1, MAX_COMPONENT_HP)
        self.turret_health = QSpinBox(); self.turret_health.setRange(0, MAX_COMPONENT_HP)
        self.hull_health.setValue(hp['hull']); self.turret_health.setValue(hp['turret'])
        self.total_health = QLabel()
        health_row.addWidget(self.health_override)
        for label, spin in [('Hull HP', self.hull_health), ('Turret HP', self.turret_health)]:
            health_row.addWidget(QLabel(label)); health_row.addWidget(spin)
            spin.setEnabled(self.health_override.isChecked())
            self.health_override.toggled.connect(spin.setEnabled)
            spin.valueChanged.connect(self._update_total_health)
        health_row.addWidget(self.total_health); health_row.addStretch()
        self.health_override.toggled.connect(self._update_total_health)
        self._update_total_health()
        self.native_button.clicked.connect(self.native_load_requested.emit)
        self.obj_button.clicked.connect(self.obj_import_requested.emit)
        body = QHBoxLayout(); root.addLayout(body, 1)
        self.viewport = ArmorViewport(self); body.addWidget(self.viewport, 1)
        for node in scene.nodes.values():
            if not node.mesh_id or not node.visible:
                continue
            ancestor = node.parent
            while ancestor is not None and scene.nodes[ancestor].visible:
                ancestor = scene.nodes[ancestor].parent
            if ancestor is not None:
                continue
            mesh = scene.meshes[node.mesh_id]
            if len(mesh.indices):
                self.viewport.references.append(dict(
                    id=node.uuid, positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs,
                    indices=mesh.indices, matrix=scene.world_matrix(node.uuid), reference_opacity=.20))
        self.reference_toggle.setEnabled(bool(self.viewport.references))
        self.reference_toggle.toggled.connect(self._toggle_reference)
        self._shortcuts = []
        for key, action in (('Tab', self.toggle_mode), ('A', self.select_all)):
            shortcut = QShortcut(QKeySequence(key), self.viewport)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(action)
            self._shortcuts.append(shortcut)
        side = QWidget(); side.setMaximumWidth(330); panel = QVBoxLayout(side); body.addWidget(side)
        self.surface_status = QLabel(); self.surface_status.setWordWrap(True); panel.addWidget(self.surface_status)
        self.status_label = self.surface_status
        self.selection_label = QLabel(tr('NO_FACE_SELECTED_2')); self.selection_label.setWordWrap(True); panel.addWidget(self.selection_label)
        self.object_panel = QWidget()
        object_form = QFormLayout(self.object_panel)
        object_form.setContentsMargins(0, 0, 0, 0)
        self.object_hint = QLabel(tr('LEFT_CLICK_SELECT_PARTS_CTRL_MULTI_SELECT_A_SELECT_ALL_ENTER_2'))
        self.object_hint.setWordWrap(True)
        object_form.addRow(self.object_hint)
        self.offset_fields = []
        for axis in 'XYZ':
            field = QDoubleSpinBox()
            field.setRange(-10000, 10000)
            field.setDecimals(4)
            field.setSingleStep(.1)
            field.setSuffix(' m')
            self.offset_fields.append(field)
            object_form.addRow('Δ' + axis, field)
        self.move_button = QPushButton(tr('TRANSLATE_SELECTED_COLLISION_PARTS_2'))
        self.move_button.clicked.connect(self.move_selection)
        object_form.addRow(self.move_button)
        panel.addWidget(self.object_panel)
        self.edit_panel = QWidget()
        edit_layout = QVBoxLayout(self.edit_panel)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        panel.addWidget(self.edit_panel)
        form = QFormLayout()
        self.thickness_spin = QDoubleSpinBox(); self.thickness_spin.setRange(0, 2000)
        self.thickness_spin.setDecimals(2); self.thickness_spin.setSuffix(' mm')
        self.selection_mode_combo = QComboBox()
        self.selection_mode_combo.addItem(tr('BY_ARMOR_PLATE'), 'plate')
        self.selection_mode_combo.addItem(tr('BY_TRIANGLE_FACE'), 'triangle')
        form.addRow('Selection mode', self.selection_mode_combo)
        self.selection_mode_combo.currentIndexChanged.connect(self._selection_mode_changed)
        self.armor_type_combo = QComboBox()
        self.armor_type_combo.addItem(tr('ARMOR_TAKES_DAMAGE_2'), 'armor')
        self.armor_type_combo.addItem(tr('SPACED_ARMOR_NO_DAMAGE_2'), 'spaced')
        self.armor_type_combo.addItem(tr('EXTERNAL_MODULE_NO_DAMAGE_2'), 'special_module')
        self.thickness_label=QLabel(tr('ARMOR_THICKNESS'));form.addRow(self.thickness_label, self.thickness_spin); form.addRow('Type', self.armor_type_combo); edit_layout.addLayout(form)
        self.hit_behavior_label=QLabel();self.hit_behavior_label.setWordWrap(True);edit_layout.addWidget(self.hit_behavior_label)
        self.armor_type_combo.currentIndexChanged.connect(self._update_hit_behavior)
        self.apply_button = QPushButton(tr('APPLY_SELECTED_FACES_2')); edit_layout.addWidget(self.apply_button)
        self.apply_button.clicked.connect(self.apply_selected)
        self.reset_button = QPushButton(tr('RESET_HIT_BODY_DRAFT')); panel.addWidget(self.reset_button)
        self.reset_button.clicked.connect(self.reset_draft)
        legend = QLabel(tr('HIT_TYPE_FILL_COLORS_EXTERNAL_MODULE_DOES_NOT_DEDUCT_HULL_HP_2'))
        legend.setWordWrap(True); panel.addWidget(legend); panel.addStretch()
        self.save_status_label = QLabel(tr('PROJECT_SAVE_NOT_EXPORTED_VERIFY_SEPARATELY_AT_EXPORT_ORIGIN_2'))
        note = self.save_status_label
        note.setWordWrap(True); root.addWidget(note)
        bottom = QHBoxLayout(); bottom.addStretch()
        self.back_button = QPushButton(tr('BACK_TO_ASSEMBLY')); self.finish_button = QPushButton(tr('FINISH_ARMOR_DESIGN'))
        bottom.addWidget(self.back_button); bottom.addWidget(self.finish_button); root.addLayout(bottom)
        self.back_button.clicked.connect(self.reject); self.finish_button.clicked.connect(self.accept)
        self.viewport.face_picked.connect(self._pick)
        self.set_surfaces(scene.settings.get('armor_surfaces', []) if surfaces is None else surfaces)
        self._restore_overrides(scene.settings.get('armor_design', {}).get('overrides', {}))
        self._baseline_surfaces = copy.deepcopy(self.surfaces)
        self._baseline_overrides = copy.deepcopy(self.overrides)
        self._sync_mode()
        self.viewport.setFocus()

    def _toggle_reference(self, checked):
        self.viewport.show_reference = checked
        self.viewport.update()

    def toggle_mode(self):
        self.edit_mode = not self.edit_mode
        self._sync_mode()
        self.viewport.setFocus()

    def _sync_mode(self):
        self.viewport.object_mode = not self.edit_mode
        self.mode_button.setText(('Edit mode' if self.edit_mode else 'Object mode') + ' · Tab switch')
        self.object_panel.setVisible(not self.edit_mode)
        self.edit_panel.setVisible(self.edit_mode)
        self._update_selection()

    def _pick(self, face, extend):
        if self.edit_mode:
            self.select_face(face, extend)
            return
        if not extend:
            self.selected_objects.clear()
        if face is not None:
            sid = face[0]
            surface = next(s for s in self.surfaces if s['id'] == sid)
            part = surface.get('part_name')
            ids = {sid} if part is None else {
                s['id'] for s in self.surfaces if s.get('part_name') == part and s['visible']}
            if extend and ids <= self.selected_objects:
                self.selected_objects.difference_update(ids)
            else:
                self.selected_objects.update(ids)
        self._update_selection()

    def select_all(self):
        if self.edit_mode:
            self.selected_faces.clear()
            self.selected_faces.update((s['id'], i) for s in self.surfaces if s['visible']
                                       for i in range(len(s['indices'])))
            self._active_face = next(((s['id'], 0) for s in self.surfaces
                                     if s['visible'] and len(s['indices'])), None)
        else:
            self.selected_objects.clear()
            self.selected_objects.update(s['id'] for s in self.surfaces if s['visible'])
        self._update_selection()

    def _move_targets(self):
        return [s for s in self.surfaces if s['id'] in self.selected_objects
                and s['provenance'] == 'collision_obj']

    def move_selection(self):
        if self.edit_mode:
            return
        offset = np.array([field.value() for field in self.offset_fields])
        for surface in self._move_targets():
            surface['matrix'][:3, 3] += offset
        for field in self.offset_fields:
            field.setValue(0.)
        self._update_selection()
        self.viewport.setFocus()

    def _update_total_health(self, *_args):
        total = self.hull_health.value() + self.turret_health.value()
        self.total_health.setText(f'Total HP: {total} HP' if self.health_override.isChecked() else 'Keep original settings')

    def set_status(self,text):
        self.load_notice.setText(str(text))

    def set_surfaces(self, surfaces):
        """Loader entry point. Ownership is copied; scene remains unchanged."""
        from .hit_categories import migrate_hit_categories
        self.surfaces = normalize_surfaces(migrate_hit_categories(surfaces))
        self.overrides = {}
        self.selected_faces.clear(); self._active_face = None
        self.selected_objects.clear()
        self.viewport.object_selection = self.selected_objects
        self.viewport.set_items(self.surfaces)
        self.viewport.face_selection = self.selected_faces
        self.viewport.frame_all()
        self._baseline_surfaces = copy.deepcopy(self.surfaces)
        self._baseline_overrides = {}
        self._update_surface_status()
        self._update_selection()

    def _update_surface_status(self):
        if not self.surfaces:
            self.surface_status.setText(tr('NO_COLLISION_GEOMETRY_READ_NATIVE_HAVOK_OR_IMPORT_A_COLLISIO'))
            self.surface_status.setToolTip('')
            return
        total = sum(len(s['indices']) for s in self.surfaces)
        module_faces=sum(kind=='special_module' for s in self.surfaces for kind in s['armor_types'])
        spaced_faces=sum(kind=='spaced' for s in self.surfaces for kind in s['armor_types'])
        known = sum(value is not None for s in self.surfaces for value in s['thickness'])
        sources = {}
        details = []
        for s in self.surfaces:
            provenance = str(s['provenance'])
            sources[provenance] = sources.get(provenance, 0) + 1
            details.append(f"{s['name']} · {len(s['indices'])} faces · source {provenance} · {s['source']}")
        native = sources.get('havok', 0)
        obj = sources.get('collision_obj', 0)
        other = len(self.surfaces) - native - obj
        self.surface_status.setText(
            f'Collision body {len(self.surfaces)} · triangle faces {total} (armor {total-module_faces-spaced_faces} / spaced armor {spaced_faces} / external module {module_faces}）\n'
            f'Source: Havok {native} / OBJ {obj} / other {other}\n'
            f'Known thickness {known} / unknown {total-known}\n'
            f'Armor plate {sum(len(set(s["plate_ids"])) for s in self.surfaces)} · color legend: external module blue / spaced silver-gray / deducting armor green→purple; see details on hover')
        self.surface_status.setToolTip('\n'.join(details))

    def _restore_overrides(self, overrides):
        for s in self.surfaces:
            for face, values in overrides.get(s['id'], {}).items():
                try:
                    i = int(face); thickness = values.get('thickness')
                    if not 0 <= i < len(s['indices']):
                        continue
                    if thickness is not None and (not math.isfinite(float(thickness)) or not 0 <= float(thickness) <= 2000):
                        continue
                    s['thickness'][i] = None if thickness is None else float(thickness)
                    kind=values.get('armor_type',s['armor_types'][i])
                    s['armor_types'][i] = kind if kind in ('armor','spaced','special_module') else 'armor'
                    self.overrides.setdefault(s['id'], {})[str(i)] = {'thickness': s['thickness'][i], 'armor_type': s['armor_types'][i]}
                except (ValueError, TypeError, AttributeError):
                    continue
        self._sync_hit_behaviors()
        self.viewport.refresh_colors()
        self._update_surface_status()

    def select_face(self, face, extend=False):
        if face is not None:
            face = (str(face[0]), int(face[1]))
            s = next((s for s in self.surfaces if s['id'] == face[0]), None)
            if s is None or not 0 <= face[1] < len(s['indices']):
                return
        if not extend:
            self.selected_faces.clear()
        if face is not None:
            targets = {face}
            if self.selection_mode_combo.currentData() == 'plate':
                plate = s['plate_ids'][face[1]]
                targets = {(s['id'], i) for i, value in enumerate(s['plate_ids']) if value == plate}
            if extend and targets.issubset(self.selected_faces):
                self.selected_faces.difference_update(targets)
            else:
                self.selected_faces.update(targets)
        self._active_face = face if face in self.selected_faces else next(iter(self.selected_faces), None)
        self._update_selection()

    def _selection_mode_changed(self, *_args):
        self.viewport.selection_mode = self.selection_mode_combo.currentData()
        if self._active_face is not None:
            self.select_face(self._active_face)
        else:
            self._update_selection()

    def _sync_hit_behaviors(self):
        from .hit_categories import hit_behavior
        for surface in self.surfaces:
            surface['face_behaviors']=[hit_behavior(kind,surface.get('module_kind','')) for kind in surface['armor_types']]

    def _update_hit_behavior(self,*_args):
        kind = self.armor_type_combo.currentData()
        special = kind == 'special_module'
        self.thickness_label.setText('Module blocking thickness' if special else 'Armor thickness')
        self.hit_behavior_label.setText('External module: participates in collision; module can be damaged; hitting this face does not directly deduct hull HP. Thickness indicates the module blocking thickness.' if special else 'Spaced armor: participates in protection determination; does not deduct hull HP.' if kind == 'spaced' else 'Armor: participates in protection determination; deducts hull HP.')

    def _update_selection(self):
        targets = self._move_targets()
        self.move_button.setEnabled(bool(targets))
        for field in self.offset_fields:
            field.setEnabled(bool(targets))
        self.apply_button.setEnabled(bool(self.selected_faces))
        if self._active_face:
            sid, face = self._active_face
            s = next(s for s in self.surfaces if s['id'] == sid)
            thickness = s['thickness'][face]
            names={'gun':'Gun barrel','gun_breech':'Gun tail','track_left':'Left track','track_right':'Right track','suspension':'Suspension'}
            module=names.get(s.get('module_kind'),s.get('module_kind') or 'General hit body')
            kind=s['armor_types'][face]
            category='External module / '+module if kind=='special_module' else 'Spaced armor (no damage)' if kind=='spaced' else 'Armor (takes damage)'
            instance = s.get('instance_id', s.get('node_id', sid))
            self.selection_label.setText(f"{s['name']}\nInstance: {instance}\nSource: {s['provenance']} / {s['source']}\nPlate id: {s['plate_ids'][face]}\nTriangle faces: {face} / material: {s['material_ids'][face]}\nType: {category}\nThickness: {'Unknown' if thickness is None else str(thickness)+' mm'}\nSelected {len(self.selected_faces)} faces")
            self.thickness_spin.setValue(0 if thickness is None else thickness)
            self.armor_type_combo.setCurrentIndex(max(0,self.armor_type_combo.findData(kind)))
        else:
            self.selection_label.setText(tr('NO_FACE_SELECTED_2'))
        if self.viewport.object_mode:
            names = list(dict.fromkeys(s.get('part_name', s['name']) for s in self.surfaces
                                       if s['id'] in self.selected_objects))
            summary = f'Selected {len(names)} collision parts' if names else 'No collision part selected'
            if names:
                summary += '\n' + '、'.join(names[:4]) + ('…' if len(names) > 4 else '')
            if targets:
                matrix = targets[0]['matrix']
                summary += '\n' + 'Position XYZ  ' + ' / '.join(f'{v:.4f}' for v in matrix[:3, 3])
            elif names:
                summary += '\\nNative collision position follows the assembly part.'
            self.selection_label.setText(summary)
        self._update_hit_behavior()
        self.apply_button.setText('Apply selected plates' if self.selection_mode_combo.currentData() == 'plate' else 'Apply selected faces')
        self.viewport.refresh_selection()

    def apply_selected(self):
        thickness, kind = self.thickness_spin.value(), self.armor_type_combo.currentData()
        for sid, face in self.selected_faces:
            s = next(s for s in self.surfaces if s['id'] == sid)
            s['thickness'][face] = thickness; s['armor_types'][face] = kind
            self.overrides.setdefault(sid, {})[str(face)] = {'thickness': thickness, 'armor_type': kind}
        self._sync_hit_behaviors()
        self.viewport.refresh_colors()
        self._update_surface_status()
        self._update_selection()

    def reset_draft(self):
        self.surfaces = copy.deepcopy(self._baseline_surfaces)
        self.overrides = copy.deepcopy(self._baseline_overrides)
        self.selected_faces.clear()
        self.selected_objects.clear()
        self._active_face = None
        self.viewport.face_selection = self.selected_faces
        self.viewport.set_items(self.surfaces)
        self._update_surface_status()
        self._update_selection()

    def has_changes(self):
        """Whether face edits differ from the most recent loader/reset baseline."""
        return _json(self.surfaces) != _json(self._baseline_surfaces) or self.overrides != self._baseline_overrides

    @property
    def dirty(self):
        return self.has_changes()

    def accept(self):
        # Prepare all serializable values before the single settings update.
        values = {'armor_surfaces': _json(self.surfaces),
                  'armor_design': {'schema': 1, 'overrides': _json(self.overrides)},
                  'armor_native_enabled': self.native_export.isChecked(),
                  'workflow_stage': 'armor'}
        if self.health_override.isChecked():
            values['vehicle_health'] = {'hull': self.hull_health.value(), 'turret': self.turret_health.value()}
        else:
            self.scene.settings.pop('vehicle_health', None)
        self.scene.settings.update(values)
        super().accept()
