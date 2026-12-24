"""Real GUI + native XML acceptance for a copy-only IS-7 sky turret test.
Run: py -3.11 -m tank_workshop.is7_sky_gui_audit
Never deploys or writes to client directories.
"""
from pathlib import Path
from datetime import datetime
from dataclasses import asdict
import copy
import hashlib
import json
import traceback
import zipfile
from unittest.mock import patch
import numpy as np
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QTreeWidgetItemIterator
from PySide6.QtTest import QTest
from .app import Window, ROOT
from .core import Scene
from .viewport import configure_gl
from .vehicles import ClientSources
from .native import parse_xml
from .native_assembly import _signature
from .native_mount_export import apply_native_mounts


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def capture_nodes(scene):
    return {uid: {'node': asdict(n), 'world_matrix': scene.world_matrix(uid).tolist()}
            for uid, n in scene.nodes.items()}


def assert_preserved_coordinates(before, after, turret_id):
    """Only the turret parent local Y changes; its complete subtree follows."""
    assert set(before) == set(after)
    moved, stationary = [], []
    for uid, old in before.items():
        node = after[uid]['node']
        expected = copy.deepcopy(old['node'])
        if uid == turret_id:
            expected['position'][1] += 8.0
        def normalized(value):
            value = copy.deepcopy(value)
            settings = value['settings']
            for key in ('preview_texture',):
                if settings.get(key):
                    settings[key] = sha(settings[key])
            for key, path in settings.get('material_maps', {}).items():
                if path:
                    settings['material_maps'][key] = sha(path)
            return value
        assert normalized(node) == normalized(expected), ('unexpected local/node change', uid)
        parent = uid
        descendants = False
        while parent:
            if parent == turret_id:
                descendants = True
                break
            parent = after[parent]['node']['parent']
        target = np.asarray(old['world_matrix']).copy()
        if descendants:
            target[:3, 3] += [0, 8, 0]
            moved.append(uid)
        else:
            stationary.append(uid)
        np.testing.assert_allclose(after[uid]['world_matrix'], target, atol=1e-6, rtol=0)
    return {'turret_subtree_moved_y8': moved, 'non_turret_unchanged': stationary}


def main():
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    run = ROOT/'artifacts'/('IS7_sky_gui_'+stamp)
    run.mkdir()
    source = ROOT/'artifacts'/'native_skin_preview_update'/'IS-7 180 hit modules.wotproj'
    # Timestamp selection is restricted to user IS-7 saved designs, excluding audit fixtures.
    candidates = list(source.parent.glob('IS-7 180*.wotproj'))
    source = max(candidates, key=lambda p: p.stat().st_mtime_ns)
    name = 'Workshop_IS7_Sky_'+stamp
    project = run/(name+'.wotproj')
    result = {'passed': False, 'run': str(run), 'source_project': str(source),
              'source_sha256': sha(source), 'source_mtime_ns': source.stat().st_mtime_ns,
              'internal_name': name, 'display_name': 'IS-7 180 Sky Turret',
              'game_tested': False, 'deployed': False}
    configure_gl()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    w = Window()

    def execute():
        try:
            w.open_project(str(source))
            w.show()
            app.processEvents()
            scene = w.scene
            original = capture_nodes(scene)
            source_armor = copy.deepcopy(scene.settings.get('armor_design', {}))
            armor_path = run/'source_armor_design.json'
            armor_path.write_text(json.dumps(source_armor, ensure_ascii=False, indent=2), encoding='utf-8')
            scene.settings['sky_test_source_armor_design'] = source_armor
            scene.settings['sky_test_audit'] = {'source_project': str(source), 'source_sha256': result['source_sha256'],
                'source_armor_design_audit': str(armor_path), 'policy': 'position_only_inherited_original_collision',
                'active_overrides_explicitly_cleared': True, 'preserved_source_coordinates': True}
            scene.settings.setdefault('armor_design', {})['overrides'] = {}
            sources = ClientSources(w.client_root.text(), w.client_version.text())
            installed = [{'path': str(p), 'sha256': sha(p)} for p in sources.mods]
            prefix = 'scripts/item_defs/vehicles/'+w.vehicle['nation'].text()+'/'
            host = sources.xml(prefix+w.host_vehicle.currentText()+'.xml')
            baseline_vehicle = copy.deepcopy(host)
            baseline_mount = apply_native_mounts(scene, baseline_vehicle, host_root=host)
            turret = [n for n in scene.nodes.values() if n.role == 'turret' and not n.settings.get('source_role')]
            assert len(turret) == 1
            turret = turret[0]
            guns = [n for n in scene.nodes.values() if n.role == 'gun']
            assert len(guns) == 1 and guns[0].parent == turret.uuid
            for spins in w.transforms.values():
                for spin in spins:
                    spin.setDecimals(12)
            # Select the actual tree row by mouse, then edit the actual property spin and apply button.
            iterator = QTreeWidgetItemIterator(w.tree)
            while iterator.value():
                item = iterator.value()
                if item.data(0, Qt.ItemDataRole.UserRole) == turret.uuid:
                    break
                iterator += 1
            else:
                raise AssertionError('missing turret GUI row')
            w.tree.scrollToItem(item)
            app.processEvents()
            QTest.mouseClick(w.tree.viewport(), Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier, w.tree.visualItemRect(item).center())
            assert w.selected_ids() == [turret.uuid]
            w.tabs.setCurrentIndex(0)
            y = w.transforms['position'][1]
            old_y = float(turret.position[1])
            y.setFocus()
            QTest.keyClick(y, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClicks(y, format(old_y+8, '.8f'))
            QTest.keyClick(y, Qt.Key.Key_Tab)
            apply_button = next(b for b in w.findChildren(QPushButton) if b.text() == 'Apply object properties')
            QTest.mouseClick(apply_button, Qt.MouseButton.LeftButton)
            app.processEvents()
            # GUI spin has four decimals; test scene source uses six, so preserve full precision via its real control.
            # The spin is configured before input below if needed; never round source positions silently.
            np.testing.assert_allclose(turret.position, np.asarray(original[turret.uuid]['node']['position'])+[0,8,0], atol=1e-6, rtol=0)
            current = capture_nodes(scene)
            preservation = assert_preserved_coordinates(original, current, turret.uuid)
            w.vehicle['name'].setText(name)
            w.vehicle['display_name'].setText('IS-7 180 Sky Turret')
            w.viewport.frame_all()
            app.processEvents()
            assert not w.viewport.shader_error
            w.viewport.grabFramebuffer().save(str(run/'sky_viewport.png'))
            w.grab().save(str(run/'sky_editor.png'))
            with patch('tank_workshop.app.QFileDialog.getSaveFileName', return_value=(str(project), '')):
                w.save(True)
            with patch('tank_workshop.app.QFileDialog.getExistingDirectory', return_value=str(run)), \
                    patch.object(QMessageBox, 'information', return_value=QMessageBox.StandardButton.Ok):
                w.export_tap()
            record = copy.deepcopy(scene.settings['last_export'])
            tap_path = run/name/'tap_manifest.json'
            tap = json.loads(tap_path.read_text(encoding='utf-8'))
            native_path = Path(record['native_manifest'])
            native = json.loads(native_path.read_text(encoding='utf-8'))
            mount = native['mount_edit']
            xml_path = Path(record['resource'])/(prefix+name+'.xml')
            vehicle = parse_xml(xml_path.read_bytes(), item_defs=True)
            xml_values = {'chassis/hullPosition': [float(v) for v in vehicle.find('chassis')[0].findtext('hullPosition').split()],
                'hull/turretPositions/'+vehicle.find('hull/turretPositions')[0].tag: [float(v) for v in vehicle.find('hull/turretPositions')[0].text.split()],
                'turret/gunPosition': [float(v) for v in vehicle.find('turrets0')[0].findtext('gunPosition').split()]}
            for key, value in baseline_mount['after'].items():
                expected = np.asarray(value)+([0,8,0] if key.startswith('hull/turretPositions/') else [0,0,0])
                np.testing.assert_allclose(mount['after'][key], expected, atol=1e-6, rtol=0)
                np.testing.assert_allclose(xml_values[key], expected, atol=1e-6, rtol=0)
            for role in ('turret', 'gun'):
                np.testing.assert_allclose(np.asarray(mount['scene_origins'][role])-baseline_mount['scene_origins'][role], [0,8,0], atol=1e-6, rtol=0)
            for role in ('chassis', 'hull'):
                np.testing.assert_allclose(mount['scene_origins'][role], baseline_mount['scene_origins'][role], atol=1e-6, rtol=0)
            diagnostics_path = run/name/'load_diagnostics.json'
            diagnostics = json.loads(diagnostics_path.read_text(encoding='utf-8'))
            findings = diagnostics if isinstance(diagnostics, list) else diagnostics['findings']
            assert all(f['status'] == 'pass' for f in findings if f['code'] != 'native.runtime'), findings
            assert native['original_listing_stable'] and native['original_registries_stable']
            # Compare every pre-existing listing and component registry entry in the emitted package.
            with zipfile.ZipFile(record['wotmod']) as archive:
                for rel in [prefix+'list.xml']+[prefix+'components/'+k+'.xml' for k in ('chassis','turrets','guns','shells')]:
                    old = sources.xml(rel, True)
                    exported = parse_xml(archive.read('res/'+rel), item_defs=True)
                    if rel.endswith(('/list.xml', '/shells.xml')):
                        for entry in old:
                            assert _signature(exported.find(entry.tag)) == _signature(entry), (rel, entry.tag)
                    else:
                        for section in old:
                            for entry in section:
                                assert _signature(exported.find(section.tag+'/'+entry.tag)) == _signature(entry), (rel, section.tag, entry.tag)
            dependencies = []
            for dependency in native['dependencies']:
                raw, origin = sources.read(dependency['path'])
                assert hashlib.sha256(raw).hexdigest() == dependency['sha256']
                dependencies.append(dict(dependency, verified_origin=origin, unchanged=True))
            for entry in installed:
                assert sha(entry['path']) == entry['sha256']
            assert sha(source) == result['source_sha256']
            w.save()
            reloaded = Scene.load(project)
            assert reloaded.settings['sky_test_source_armor_design'] == source_armor
            assert reloaded.settings['armor_design']['overrides'] == {}
            assert_preserved_coordinates(original, capture_nodes(reloaded), turret.uuid)
            (run/'scene_matrices.json').write_text(json.dumps({'before': original, 'after': current}, ensure_ascii=False, indent=2), encoding='utf-8')
            (run/'native_resource_hashes.json').write_text(json.dumps(dependencies, ensure_ascii=False, indent=2), encoding='utf-8')
            result.update(passed=True, project=str(project), project_sha256=sha(project), export=record,
                tap_manifest=str(tap_path), native_manifest=str(native_path), diagnostics=str(diagnostics_path),
                baseline_mount_edit=baseline_mount, sky_mount_edit=mount, exported_xml_values=xml_values,
                preservation=preservation, source_armor_design=str(armor_path), source_armor_preserved=True,
                native_dependency_count=len(dependencies), native_hashes_unchanged=True,
                installed_packages_unchanged=installed, existing_registration_entries_preserved=True,
                turret_y_delta=8.0, gun_mount_unchanged_local=True, source_gun_mesh_local_z=[n.position[2] for n in scene.nodes.values() if n.mesh_id and n.settings.get('source_role')=='gun'],
                wotmod_sha256=sha(record['wotmod']))
        except Exception:
            result['error'] = traceback.format_exc()
        (run/'gui_acceptance.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k:v for k,v in result.items() if k not in ('installed_packages_unchanged','baseline_mount_edit','sky_mount_edit')}, ensure_ascii=False), flush=True)
        w.force_close = True
        w.close()
        app.exit(0 if result['passed'] else 1)
    QTimer.singleShot(500, execute)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
