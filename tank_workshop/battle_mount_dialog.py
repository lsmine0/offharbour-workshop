"""GUI panel for battle mounts, which live in the visuals rather than the XML.

Garage placement reads the vehicle XML (turretPositions, gunPosition); battle
placement reads the node matrices inside each part's processed visual.  Editing
only the XML therefore moves the tank in the hangar and leaves battle untouched.
This panel exposes both battle joints, can read the current client values, and
can copy the garage mounts so hangar and battle agree.
"""
from PySide6.QtWidgets import (QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                               QLabel, QPushButton, QVBoxLayout)

from .battle_mount import battle_turret_joint_visual, JOINTS
from .component_library import _resource_path
from .native import parse_xml
from .i18n import tr


def _part_models(scene):
    """Return {'hull': model, 'turret': model} from the recorded native parts."""
    parts = scene.settings.get('native_parts') or []
    if isinstance(parts, dict):
        parts = list(parts.values())
    found = {}
    for part in parts:
        if not isinstance(part, dict):
            continue
        role, model = part.get('role'), part.get('model')
        if role in ('hull', 'turret') and model:
            found[role] = model
    return found


def garage_mounts(sources, nation, host):
    """Read the XML mounts that drive the hangar pose."""
    root = sources.xml('scripts/item_defs/vehicles/%s/%s.xml' % (nation, host))
    hull = root.find('hull')
    turret = root.find('turrets0')
    result = {'turret_joint': None, 'gun_joint': None, 'notes': []}
    if hull is not None:
        node = hull.find('turretPositions')
        if node is not None and len(node):
            try:
                result['turret_joint'] = [float(v) for v in (node[0].text or '').split()]
            except ValueError:
                result['notes'].append('Hangar turret mount cannot be parsed.')
        else:
            result['notes'].append('Hangar definition has no turretPositions.')
    if turret is not None and len(turret):
        text = turret[0].findtext('gunPosition')
        if text:
            try:
                result['gun_joint'] = [float(v) for v in text.split()]
            except ValueError:
                result['notes'].append('Hangar gun mount cannot be parsed.')
    return result


class BattleMountDialog(QDialog):
    def __init__(self, parent, scene, sources, nation, host):
        super().__init__(parent)
        self.setWindowTitle(tr('BATTLE_MOUNTS_BATTLE_POSITIONS_OF_TURRET_GUN_2'))
        self.setObjectName('battle_mount_dialog')
        self.scene = scene
        self.sources = sources
        self.nation, self.host = nation, host
        self.models = _part_models(scene)
        self._original = dict(scene.settings.get('battle_mount') or {})

        root = QVBoxLayout(self)
        note = QLabel(tr('HANGAR_POSITION_READS_THE_VEHICLE_XML_BATTLE_POSITION_READS_2'))
        note.setWordWrap(True)
        root.addWidget(note)

        form = QFormLayout()
        self.hull_spins = [self._spin() for _ in range(3)]
        self.gun_spins = [self._spin() for _ in range(3)]
        form.addRow('Turret mount X', self.hull_spins[0])
        form.addRow('Turret mount Y (height)', self.hull_spins[1])
        form.addRow('Turret mount Z (forward/back)', self.hull_spins[2])
        form.addRow('Gun mount X', self.gun_spins[0])
        form.addRow('Gun mount Y (height)', self.gun_spins[1])
        form.addRow('Gun mount Z (forward/back)', self.gun_spins[2])
        root.addLayout(form)

        self.status_label = QLabel(tr('NOT_READ_YET'))
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        buttons = QHBoxLayout()
        read = QPushButton(tr('READ_CURRENT_BATTLE_MOUNTS'))
        read.setObjectName('battle_mount_read')
        read.clicked.connect(self.read_current)
        buttons.addWidget(read)
        garage = QPushButton(tr('SAME_AS_HANGAR_MOUNTS_2'))
        garage.setObjectName('battle_mount_match_garage')
        garage.clicked.connect(self.match_garage)
        buttons.addWidget(garage)
        clear = QPushButton(tr('CLEAR_USE_ORIGINAL_2'))
        clear.setObjectName('battle_mount_clear')
        clear.clicked.connect(self.clear_request)
        buttons.addWidget(clear)
        root.addLayout(buttons)

        bottom = QHBoxLayout()
        bottom.addStretch()
        cancel = QPushButton(tr('CANCEL'))
        cancel.clicked.connect(self.reject)
        save = QPushButton(tr('SAVE_BATTLE_MOUNTS'))
        save.setObjectName('battle_mount_save')
        save.clicked.connect(self.accept)
        bottom.addWidget(cancel)
        bottom.addWidget(save)
        root.addLayout(bottom)

        self._apply(self._original)
        self.read_current()
        self.status_values = {'turret_joint': self._values(self.hull_spins),
                              'gun_joint': self._values(self.gun_spins)}

    def _spin(self):
        spin = QDoubleSpinBox()
        spin.setDecimals(6)
        spin.setRange(-1000.0, 1000.0)
        return spin

    def _set(self, spins, values):
        if values is None:
            return False
        for spin, value in zip(spins, values):
            spin.setValue(float(value))
        return True

    def _values(self, spins):
        return [spin.value() for spin in spins]

    def _apply(self, request):
        if request.get('turret_joint'):
            self._set(self.hull_spins, request['turret_joint'])
        elif 'turret_joint_y' in request:
            self.hull_spins[1].setValue(float(request['turret_joint_y']))
        if request.get('gun_joint'):
            self._set(self.gun_spins, request['gun_joint'])
        elif 'gun_joint_y' in request:
            self.gun_spins[1].setValue(float(request['gun_joint_y']))

    def read_current(self):
        if not self.models:
            self.status_label.setText(tr('PROJECT_HAS_NO_RECORDED_NATIVE_PART_MODELS_CANNOT_READ_BATTL_2'))
            return
        lines = []
        for role in ('hull', 'turret'):
            model = self.models.get(role)
            if not model:
                continue
            try:
                data = battle_turret_joint_visual(self.sources, model, JOINTS[role])
            except (OSError, ValueError) as error:
                lines.append(role + '：' + str(error))
                continue
            spins = self.hull_spins if role == 'hull' else self.gun_spins
            self._set(spins, data['row3'])
            lines.append('%s %s = %s' % (role, data['identifier'],
                                         ' '.join('%.6f' % v for v in data['row3'])))
        self.status_label.setText('Current client battle mounts:\n' + '\n'.join(lines) if lines
                                  else 'No readable mounts.')

    def match_garage(self):
        try:
            mounts = garage_mounts(self.sources, self.nation, self.host)
        except (OSError, ValueError) as error:
            self.status_label.setText('Failed to read hangar mounts: ' + str(error))
            return
        filled = []
        if self._set(self.hull_spins, mounts['turret_joint']):
            filled.append('Turret')
        if self._set(self.gun_spins, mounts['gun_joint']):
            filled.append('Gun')
        text = 'Aligned to hangar mounts: ' + ('、'.join(filled) if filled else 'No usable value')
        if mounts['notes']:
            text += '\n' + '；'.join(mounts['notes'])
        self.status_label.setText(text)

    def clear_request(self):
        self.scene.settings.pop('battle_mount', None)
        self._original = {}
        self.status_label.setText(tr('BATTLE_MOUNT_EDITS_CLEARED_EXPORT_WILL_USE_ORIGINAL_SHARED_V_2'))

    def request(self):
        """Return the settings payload, or {} when battle matches the original."""
        current = {}
        for role, spins, key in (('hull', self.hull_spins, 'turret_joint'),
                                 ('turret', self.gun_spins, 'gun_joint')):
            model = self.models.get(role)
            if not model:
                raise ValueError('Project is missing %s native model, cannot confirm battle mount baseline.' % role)
            current[key] = battle_turret_joint_visual(self.sources, model, JOINTS[role])['row3']
        payload = {}
        for key, spins in (('turret_joint', self.hull_spins), ('gun_joint', self.gun_spins)):
            values = self._values(spins)
            if any(abs(values[index] - current[key][index]) > 1e-9 for index in range(3)):
                payload[key] = values
        return payload

    def accept(self):
        try:
            payload = self.request()
        except (OSError, ValueError) as error:
            self.status_label.setText('Cannot save: ' + str(error))
            return
        if payload:
            self.scene.settings['battle_mount'] = payload
        else:
            self.scene.settings.pop('battle_mount', None)
        super().accept()


def show_battle_mount(parent, scene=None, sources=None, nation=None, host=None):
    """Open the panel; wiring lives here so app code stays thin."""
    scene = scene if scene is not None else parent.scene
    if sources is None:
        from .vehicles import ClientSources
        sources = ClientSources(parent.client_root.text().strip(), parent.client_version.text())
    nation = nation or parent.vehicle['nation'].text()
    host = host or parent.host_vehicle.currentText().strip()
    if not host:
        raise ValueError('Please select the original host vehicle first.')
    dialog = BattleMountDialog(parent, scene, sources, nation, host)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dict(scene.settings.get('battle_mount') or {})
