"""Helicopter profile review and explicit Z10 candidate export."""
from pathlib import Path
import tempfile
from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QFileDialog, QMessageBox
from .helicopter_config import default_config, validate_config
from .i18n import tr


def run_helicopter_review(parent):
    config = validate_config(default_config(parent.scene), parent.scene)
    dialog = QDialog(parent)
    dialog.setObjectName('helicopter_review')
    dialog.setWindowTitle(tr('HELICOPTER_REVIEW_EXPORT'))
    dialog.resize(680, 460)
    layout = QVBoxLayout(dialog)
    lines = ['Helicopter-specific config']
    for key, label in (('main_rotor', 'Main rotor'), ('tail_rotor', 'Tail rotor')):
        rotor = config[key]
        node = parent.scene.nodes.get(rotor.get('node_id'))
        lines.append('%s: %s; %s axis; %g rev/sec' % (label, node.name if node else 'Pending bind', rotor['axis'], rotor['speed_rps']))
    flight = config['flight']
    lines.extend(['yaw：%g °/s' % flight['yaw_rate_deg_s'],
                  'pitch: %g °/s, limit ±%g °' % (flight['pitch_rate_deg_s'], flight['pitch_limit_deg']),
                  'roll: %g °/s, limit ±%g °' % (flight['roll_rate_deg_s'], flight['roll_limit_deg']),
                  'Project saving includes rotor bindings, axes and flight control parameters.',
                  'Z10 candidate export includes configured rotors and flight runtime scripts; in-game performance still needs testing.'])
    label = QLabel('\n\n'.join(lines)); label.setWordWrap(True); layout.addWidget(label)
    save = QPushButton(tr('SAVE_CURRENT_PROJECT')); save.clicked.connect(lambda: parent.guard(parent.save)); layout.addWidget(save)
    export = QPushButton(tr('EXPORT_Z10_FLIGHT_CANDIDATE_PACKAGE'))
    vehicle = parent.scene.settings.get('vehicle', {})
    is_z10 = vehicle.get('name') == 'Ch_Z10ME'
    export.setEnabled(is_z10)
    if not is_z10:
        export.setToolTip(tr('THIS_EXPORTER_USES_Z10_VEHICLE_REGISTRATION_AND_RUNTIME_IDEN_2'))
    def build():
        folder = QFileDialog.getExistingDirectory(dialog, tr('SELECT_A_NEW_CANDIDATE_PACKAGE_OUTPUT_DIRECTORY'))
        if not folder:
            return
        import datetime
        output = Path(folder) / ('helicopter_' + datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        client = parent.client_root.text().strip() or parent.scene.settings.get('client', {}).get('root')
        if not client:
            raise ValueError('Set the client directory first, to read Z10 base resources.')
        from .z10me_build import build as build_z10
        from .helicopter_config import apply_config
        from copy import deepcopy
        candidate = deepcopy(parent.scene)
        apply_config(candidate, config)
        with tempfile.TemporaryDirectory(prefix='helicopter_export_') as scratch:
            path = Path(scratch) / 'candidate.wotproj'
            candidate.save(path)
            package = build_z10(path, output, client)
        parent.log.appendPlainText('Helicopter candidate package: ' + str(package))
        QMessageBox.information(dialog, tr('CANDIDATE_PACKAGE_EXPORTED'), str(package))
    export.clicked.connect(lambda: parent.guard(build)); layout.addWidget(export)
    close = QPushButton(tr('BACK_TO_HELICOPTER_WORKSHOP_2')); close.clicked.connect(dialog.accept); layout.addWidget(close)
    return dialog.exec()
