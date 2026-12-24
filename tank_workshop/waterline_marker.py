"""Waterline marker: click the hull where the surface should sit, get draft_m.

The cyan ribbon is the real plane/surface intersection, recomputed for every
mark; the waterline sits at Y = draft_m because the ZBD86 model origin is the
track bottom. Output JSON feeds _23_build_water_entry.py.
"""
from pathlib import Path
import argparse, json, datetime, sys
import numpy as np
from PySide6.QtCore import Qt, Signal
from .i18n import tr
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QDoubleSpinBox, QPushButton, QMessageBox, QPlainTextEdit, QDockWidget)
from OpenGL.GL import glGetDoublev, glGetIntegerv, GL_MODELVIEW_MATRIX, GL_PROJECTION_MATRIX, GL_VIEWPORT
from OpenGL.GLU import gluUnProject
from .viewport import Viewport

ROOT = Path(__file__).resolve().parent.parent
OBJ = ROOT / 'model reference/ZBD86/ZBD86.obj'
OUT = ROOT / 'Technical archive and research/ZBD86 water vehicle_20261202/waterline_mark.json'
RIBBON = .014


def scene_items(scene):
    items, triangles = [], []
    for uid, node in scene.nodes.items():
        item = {'id': uid, 'matrix': scene.world_matrix(uid), 'visible': True,
                'empty': not node.mesh_id, 'color': (.62, .64, .58)}
        if node.mesh_id:
            mesh = scene.meshes[node.mesh_id]
            item.update(positions=mesh.positions, normals=mesh.normals, uvs=mesh.uvs,
                        indices=mesh.indices, color=(.60, .62, .56))
            world = scene.world_matrix(uid)
            p = mesh.positions @ world[:3, :3].T + world[:3, 3]
            triangles.append(p[np.asarray(mesh.indices)])
        items.append(item)
    return items, (np.concatenate(triangles) if triangles else np.zeros((0, 3, 3)))


def contour(triangles, height):
    """Ribbon quads for every triangle crossing Y=height; nothing when it misses."""
    if not len(triangles):
        return None
    d = triangles[:, :, 1] - height
    signed = d > 0.
    inside = signed.all(1) | (~signed).all(1)
    active = triangles[~inside]
    d = d[~inside]
    if not len(active):
        return None
    d = np.where(np.abs(d) < 1e-9, 1e-9, d)
    segments = []
    owners = []
    for k, (a, b) in enumerate(((0, 1), (1, 2), (2, 0))):
        pa, pb = active[:, a], active[:, b]
        da, db = d[:, a], d[:, b]
        cross = (da > 0.) != (db > 0.)
        if not cross.any():
            continue
        pa, pb, da, db = pa[cross], pb[cross], da[cross], db[cross]
        t = da / (db - da)
        segments.append(pa + (pb - pa) * t[:, None])
        owners.append(np.nonzero(cross)[0])
    if not segments:
        return None
    points = np.concatenate(segments)
    owners = np.concatenate(owners)
    order = np.argsort(owners, kind='stable')
    points = points[order]
    if len(points) % 2:
        points = points[:-1]
    quads = []
    for k in range(0, len(points) - 1, 2):
        a, b = points[k], points[k + 1]
        if abs(a[2] - b[2]) < 1e-9 and abs(a[0] - b[0]) < 1e-9:
            continue
        direction = np.array([b[0] - a[0], 0., b[2] - a[2]])
        length = np.linalg.norm(direction)
        if length < 1e-6:
            continue
        side = np.array([-direction[2], 0., direction[0]]) / length * RIBBON
        quads.append([a + side, b + side, b - side, a - side])
    if not quads:
        return None
    quads = np.asarray(quads, dtype=np.float32)
    return quads.reshape(-1, 3)


def quad_item(uid, quads, color):
    count = len(quads) // 4
    positions = quads
    normals = np.tile(np.array([0., 1., 0.], dtype=np.float32), (len(quads), 1))
    uvs = np.zeros((len(quads), 2), dtype=np.float32)
    indices = np.arange(count * 4, dtype=np.uint32).reshape(count, 4)[:, [0, 1, 2, 0, 2, 3]].reshape(-1)
    return {'id': uid, 'matrix': np.eye(4), 'visible': True, 'empty': False,
            'positions': positions, 'normals': normals, 'uvs': uvs, 'indices': indices,
            'color': color, 'solid_color': True}


def rectangle(minx, maxx, minz, maxz, height):
    ring = np.array([[minx, height, minz], [maxx, height, minz],
                     [maxx, height, maxz], [minx, height, maxz]], dtype=np.float32)
    quads = []
    for k in range(4):
        a, b = ring[k], ring[(k + 1) % 4]
        direction = np.array([b[0] - a[0], 0., b[2] - a[2]])
        length = np.linalg.norm(direction)
        if length < 1e-6:
            continue
        side = np.array([-direction[2], 0., direction[0]]) / length * RIBBON
        quads.append([a + side, b + side, b - side, a - side])
    return np.asarray(quads, dtype=np.float32).reshape(-1, 3)


class MarkerViewport(Viewport):
    marked = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.triangles = np.zeros((0, 3, 3))
        self.setToolTip(tr('LEFT_CLICK_ON_THE_HULL_PLACE_THE_WATERLINE_AT_THAT_HEIGHT_RI_2'))

    def ray(self, x, y):
        self.makeCurrent()
        self._camera()
        model = glGetDoublev(GL_MODELVIEW_MATRIX)
        proj = glGetDoublev(GL_PROJECTION_MATRIX)
        vp = glGetIntegerv(GL_VIEWPORT)
        ratio = self.devicePixelRatioF()
        near = gluUnProject(x * ratio, (self.height() - y) * ratio, 0., model, proj, vp)
        far = gluUnProject(x * ratio, (self.height() - y) * ratio, 1., model, proj, vp)
        self.doneCurrent()
        near = np.array(near, dtype=float)
        return near, np.array(far, dtype=float) - near

    def surface_height(self, x, y):
        """Nearest triangle hit height under the cursor, or None."""
        if not len(self.triangles):
            return None
        origin, direction = self.ray(x, y)
        v0 = self.triangles[:, 0]
        e1 = self.triangles[:, 1] - v0
        e2 = self.triangles[:, 2] - v0
        pvec = np.cross(direction, e2)
        det = np.einsum('ij,ij->i', e1, pvec)
        valid = np.abs(det) > 1e-9
        if not valid.any():
            return None
        inv = np.where(valid, 1. / np.where(valid, det, 1.), 0.)
        tvec = origin - v0
        u = np.einsum('ij,ij->i', tvec, pvec) * inv
        qvec = np.cross(tvec, e1)
        v = np.einsum('nj,nj->n', qvec, np.tile(direction, (len(qvec), 1))) * inv
        t = np.einsum('ij,ij->i', e2, qvec) * inv
        hit = valid & (u >= 0.) & (v >= 0.) & (u + v <= 1.) & (t > 0.)
        if not hit.any():
            return None
        return float(origin[1] + t[hit].min() * direction[1])

    def pick_at(self, x, y, extend=False):
        """The marker tool selects nothing; the base triangle picker expects a
        uniform index shape and this window ships ribbon overlays of its own."""
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            height = self.surface_height(event.position().x(), event.position().y())
            if height is not None:
                self.marked.emit(height)
                return
        return super().mousePressEvent(event)


class Window(QMainWindow):
    def __init__(self, scene, triangles, draft):
        super().__init__()
        self.setWindowTitle(tr('ZBD86_DRAFT_LINE_MARKER_WORKSHOP_2'))
        self.scene, self.triangles = scene, triangles
        self.base_items, self.base_triangles = scene_items(scene)
        self.viewport = MarkerViewport(self)
        self.viewport.triangles = triangles
        self.setCentralWidget(self.viewport)
        lo = triangles.reshape(-1, 3).min(0) if len(triangles) else np.zeros(3)
        hi = triangles.reshape(-1, 3).max(0) if len(triangles) else np.ones(3)
        self.footprint = (float(lo[0]) - .35, float(hi[0]) + .35, float(lo[2]) - .35, float(hi[2]) + .35)
        self.bounds = (lo, hi, float(lo[1]), float(hi[1]))

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.addWidget(QLabel(tr('LEFT_CLICK_THE_HULL_THE_WATERLINE_LANDS_AT_THE_CLICK_WHEEL_T_2')))
        self.height_spin = QDoubleSpinBox()
        self.height_spin.setDecimals(4)
        self.height_spin.setSingleStep(.005)
        self.height_spin.setRange(-1., 3.)
        self.height_spin.setValue(draft)
        self.height_spin.setSuffix(' m')
        row = QHBoxLayout()
        row.addWidget(QLabel(tr('DRAFT_LINE_Y_MODEL_COORDINATES')))
        row.addWidget(self.height_spin)
        layout.addLayout(row)
        self.readout = QLabel()
        layout.addWidget(self.readout)
        self.hint = QLabel(tr('ORIGINAL_GROUND_CORRESPONDS_TO_Y_0_TRACK_BOTTOM_Y_0_00001_DR_2'))
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        for label, slot, tip in (('Move waterline down 5mm', lambda: self.bump(-.005), ''),
                                 ('Move waterline up 5mm', lambda: self.bump(.005), ''),
                                 ('Save marker', self.save, ''),
                                 ('Copy draft_m', self.copy, '')):
            button = QPushButton(label)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            layout.addWidget(button)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(200)
        layout.addWidget(self.log, 1)
        dock = QDockWidget('Draft line', self)
        dock.setWidget(panel)
        dock.setMinimumWidth(300)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self.height_spin.valueChanged.connect(self.apply_height)
        self.viewport.marked.connect(self.on_mark)
        self.apply_height(draft)
        self.viewport.frame_all()
        self.viewport.set_axis_view('front')

    def bump(self, delta):
        self.height_spin.setValue(self.height_spin.value() + delta)

    def on_mark(self, height):
        self.height_spin.setValue(round(height, 4))

    def apply_height(self, height):
        quads = contour(self.triangles, height)
        items = list(self.base_items)
        items.append(quad_item('footprint', rectangle(*self.footprint, height), (.28, .52, .72)))
        if quads is not None:
            items.append(quad_item('waterline', quads, (.25, .95, 1.)))
        else:
            self.log.appendPlainText(tr('THIS_HEIGHT_DOES_NOT_INTERSECT_THE_HULL_THE_WATERLINE_IS_INV_2'))
        self.viewport.set_items(items)
        lo, hi, bottom, top = self.bounds
        self.readout.setText('draft_m = %.4f m    (hull Y %.3f … %.3f)' % (height, bottom, top))
        return quads

    def save(self):
        height = float(self.height_spin.value())
        quads = contour(self.triangles, height)
        if quads is None:
            QMessageBox.warning(self, tr('DRAFT_LINE'), tr('THIS_HEIGHT_DOES_NOT_INTERSECT_THE_HULL_FIRST_PLACE_THE_WATE_2'))
            return
        payload = {'draft_m': round(height, 4), 'source_obj': str(OBJ),
                   'method': 'plane/vertex intersection of the native ZBD86 mesh; origin is the track bottom',
                   'vehicle': 'china:Ch_ZBD86A', 'previous_draft_m': .62,
                   'created_at': datetime.datetime.now().astimezone().isoformat(),
                   'intersection_points': int(len(quads) // 4)}
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        self.log.appendPlainText('Saved %s  draft_m=%.4f' % (OUT.name, height))
        QApplication.clipboard().setText('%.4f' % height)

    def copy(self):
        QApplication.clipboard().setText('%.4f' % float(self.height_spin.value()))
        self.log.appendPlainText(tr('DRAFT_M_COPIED_TO_CLIPBOARD'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--obj', type=Path, default=OBJ)
    parser.add_argument('--draft', type=float, default=.62)
    args = parser.parse_args()
    import tank_workshop.app as app_module
    app_module.configure_gl()
    from tank_workshop.core import Scene
    scene = Scene()
    scene.import_obj(args.obj, use_groups=True)
    unused, triangles = scene_items(scene)
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    window = Window(scene, triangles, args.draft)
    window.resize(1500, 950)
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
