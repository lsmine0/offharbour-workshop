"""Linear appearance -> armor -> review dialogs, independent of the main window.

Entry points: run_armor_stage(parent) and run_review_stage(parent). Qt, the
armor editor and native collision loader are imported only when requested.
"""
from copy import deepcopy
from pathlib import Path
import re

import numpy as np

from .core import Scene
from .i18n import tr

ARMOR_EXPORT_NOTICE = ('Armor per-face edits saved to project; Havok writing not yet wired;'
                       'This round game export does not yet include this part')


def _qt():
    from PySide6 import QtWidgets
    return QtWidgets


def _log(parent, message):
    log = getattr(parent, 'log', None)
    if hasattr(log, 'appendPlainText'):
        log.appendPlainText(message)


def _accepted(dialog):
    return int(dialog.exec()) == 1


def _intro(parent):
    qt = _qt()
    dialog = qt.QDialog(parent)
    dialog.setWindowTitle(tr('DESIGN_YOUR_TANK_PRESENTATION_2'))
    dialog.setObjectName('armor_stage_intro')
    layout = qt.QVBoxLayout(dialog)
    text = qt.QLabel(tr('NEXT_DESIGN_THE_TANK_ARMOR_PROTECTION_VIEW_REAL_COLLISION_AR_2'))
    text.setWordWrap(True)
    layout.addWidget(text)
    buttons = qt.QHBoxLayout()
    back = qt.QPushButton(tr('BACK_TO_APPEARANCE_ADJUSTMENT'))
    back.setObjectName('armor_intro_back')
    enter = qt.QPushButton(tr('ENTER_ARMOR_DESIGN'))
    enter.setObjectName('armor_intro_enter')
    back.clicked.connect(dialog.reject)
    enter.clicked.connect(dialog.accept)
    buttons.addWidget(back)
    buttons.addWidget(enter)
    layout.addLayout(buttons)
    return dialog


def _editor(parent, scene, surfaces):
    from .armor_editor import ArmorEditorDialog
    settings = scene.settings
    client = settings.get('client') or {}
    prepared = settings.get('prepared_base') or {}
    vehicle = settings.get('vehicle') or {}
    defaults = {'hull': 1000, 'turret': 0}
    if not settings.get('vehicle_health'):
        host = client.get('host') or prepared.get('host')
        nation = vehicle.get('nation') or prepared.get('nation')
        if host and nation and client.get('root'):
            from .vehicles import ClientSources
            try:
                source = ClientSources(client['root'], client.get('version') or '2.3.1.2')
                xml = source.xml(f'scripts/item_defs/vehicles/{nation}/{host}.xml')
                defaults['hull'] = int(xml.findtext('hull/maxHealth', '1000'))
                defaults['turret'] = int(xml.findtext('turrets0/*/maxHealth', '0'))
            except (OSError, ValueError):
                pass
        if not settings.get('native_parts'):
            try:
                defaults['hull'] = int(vehicle.get('health', defaults['hull']))
            except (TypeError, ValueError):
                pass
    return ArmorEditorDialog(parent, scene, surfaces=surfaces, health_defaults=defaults)


def _load_native(scene, sources):
    from .havok_mesh import load_vehicle_havok_surfaces
    result = load_vehicle_havok_surfaces(scene, sources)
    report = {}
    if isinstance(result, tuple) and len(result) == 2:
        surfaces, report = result
    elif isinstance(result, dict):
        surfaces = result.get('surfaces', [])
        report = {key: value for key, value in result.items() if key != 'surfaces'}
    else:
        surfaces = result
    if not isinstance(surfaces, list):
        raise ValueError('Native collision reader returned no armor face list.')
    scene.settings['armor_native_load_report'] = deepcopy(report)
    return deepcopy(surfaces)


def _native_status(scene, surfaces):
    report = scene.settings.get('armor_native_load_report', {})
    errors = list(report.get('errors', [])) if isinstance(report, dict) else []
    if isinstance(report, dict):
        errors.extend(str(item.get('model', '')) + '：' + str(item['error'])
                      for item in report.get('details', [])
                      if isinstance(item, dict) and item.get('error'))
    if errors:
        return 'Native collision armor read report: ' + '；'.join(str(error) for error in errors)
    return 'Native collision armor read.' if surfaces else 'Native collision armor is empty; a collision OBJ can be imported.'


def _set_status(editor, text):
    if hasattr(editor, 'set_status'):
        editor.set_status(text)
    else:
        label = getattr(editor, 'status_label', None)
        if hasattr(label, 'setText'):
            label.setText(text)


def _set_surfaces(editor, scene, surfaces):
    if not hasattr(editor, 'set_surfaces'):
        raise AttributeError('Armor editor lacks set_surfaces interface.')
    editor.set_surfaces(deepcopy(surfaces))
    scene.settings['armor_surfaces'] = deepcopy(surfaces)


def _override_count(settings):
    overrides = settings.get('armor_design', {}).get('overrides', {})
    return sum(len(faces) for faces in overrides.values() if isinstance(faces, dict))


def _has_edits(editor, scene):
    changed = bool(_override_count(scene.settings))
    for name in ('has_changes', 'has_unsaved_changes'):
        checker = getattr(editor, name, None)
        if callable(checker):
            changed = changed or bool(checker())
    return changed


def _confirm_reset(parent, editor, scene):
    if not _has_edits(editor, scene):
        return True
    qt = _qt()
    answer = qt.QMessageBox.question(parent, tr('RE_READ_ORIGINAL_COLLISION_ARMOR'),
                                    tr('RE_READING_WILL_CLEAR_THIS_STAGE_PER_FACE_ARMOR_EDITS_CONTIN_2'),
                                    qt.QMessageBox.StandardButton.Yes | qt.QMessageBox.StandardButton.No,
                                    qt.QMessageBox.StandardButton.No)
    return answer == qt.QMessageBox.StandardButton.Yes


def _collision_part(name):
    words = set(re.findall(r'[a-z]+', re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', name).casefold()))
    if words & {'gun', 'barrel', 'cannon', 'gunbarrel'} or any(x in name for x in ('Gun barrel', 'Gun')):
        return 'gun', 'special_module', 'gun'
    if (words & {'suspension', 'chassis', 'track', 'tracks', 'wheel', 'wheels', 'lefttrack', 'righttrack'}
            or any(x in name for x in ('Suspension', 'Track', 'Road wheel', 'Chassis'))):
        if words & {'left', 'lefttrack'} or 'Left' in name:
            module = 'track_left'
        elif words & {'right', 'righttrack'} or 'Right' in name:
            module = 'track_right'
        else:
            module = 'suspension'
        return 'chassis', 'special_module', module
    if 'turret' in words or 'Turret' in name:
        return 'turret', 'armor', ''
    if words & {'hull', 'body', 'fuselage'} or any(x in name for x in ('Hull', 'Airframe')):
        return 'hull', 'armor', ''
    return 'collision', 'armor', ''


def collision_obj_surfaces(path):
    """Import explicitly chosen collision OBJ; never relabel appearance as Havok."""
    temporary = Scene()
    temporary.import_obj(path, use_groups=True)
    surfaces = []
    for node in temporary.nodes.values():
        if not node.mesh_id:
            continue
        mesh = temporary.meshes[node.mesh_id]
        points = np.asarray(mesh.positions, dtype=float)
        homogeneous = np.column_stack((points, np.ones(len(points))))
        world = (homogeneous @ temporary.world_matrix(node.uuid).T)[:, :3]
        count = len(mesh.indices)
        part_name = mesh.name
        role, category, module_kind = _collision_part(part_name)
        surfaces.append(dict(id='collision_obj:' + node.uuid, name=node.name,
                             positions=world.tolist(), indices=np.asarray(mesh.indices).tolist(),
                             material_ids=[None] * count, thickness=[None] * count,
                             armor_types=[category] * count, matrix=np.eye(4).tolist(), visible=True,
                             provenance='collision_obj', source=str(Path(path)),
                             role=role, category=category, module_kind=module_kind, part_name=part_name))
    if not surfaces:
        raise ValueError('Collision OBJ has no triangular faces.')
    return surfaces


def scene_pose(scene):
    """Frozen assembly: uuid -> (parent, position, rotation, scale).

    The armor stage designs surfaces, never the assembly tree, so this is the
    snapshot that proves entering and cancelling it left the appearance alone.
    """
    return {uuid: (node.parent, [float(v) for v in node.position],
                   [float(v) for v in node.rotation], [float(v) for v in node.scale])
            for uuid, node in scene.nodes.items()}


def _same_pose(node, parent, position, rotation, scale):
    """Numeric comparison that tolerates list/ndarray placement values."""
    return (node.parent == parent
            and np.array_equal(np.asarray(node.position, dtype=float), np.asarray(position, dtype=float))
            and np.array_equal(np.asarray(node.rotation, dtype=float), np.asarray(rotation, dtype=float))
            and np.array_equal(np.asarray(node.scale, dtype=float), np.asarray(scale, dtype=float)))


def restore_scene_pose(scene, pose, drop_extra=False):
    """Put recorded nodes back exactly where they were; True when it had to.

    drop_extra also removes nodes the stage added, so a rebuild cannot leave
    duplicates of the placed assembly behind.
    """
    moved = False
    if drop_extra:
        for uuid in [key for key in scene.nodes if key not in pose]:
            del scene.nodes[uuid]
            moved = True
    for uuid, (parent, position, rotation, scale) in pose.items():
        node = scene.nodes.get(uuid)
        if node is None:
            continue
        if not _same_pose(node, parent, position, rotation, scale):
            node.parent = parent
            node.position = list(position)
            node.rotation = list(rotation)
            node.scale = list(scale)
            moved = True
    return moved


def _restore_assembly(parent, scene, pose):
    changed = restore_scene_pose(scene, pose, drop_extra=True)
    if changed:
        _log(parent, 'Armor stage does not change assembly: restored nodes and transforms from before armor.')
    return changed


def sync_native_surface_poses(surfaces, scene):
    """Keep cached collision geometry aligned after appearance placement edits."""
    for surface in surfaces:
        if surface.get('provenance')!='havok' or 'body_matrix' not in surface:continue
        instance_id=surface.get('instance_id')
        if instance_id:
            matches=[node for node in scene.nodes.values() if node.settings.get('instance_id')==instance_id]
            meshes=[node for node in matches if node.mesh_id]
            if meshes:matches=meshes
            if matches:
                matrices=[scene.world_matrix(node.uuid) for node in matches]
                if any(not np.allclose(matrices[0],matrix,atol=1e-6,rtol=0) for matrix in matrices[1:]):
                    raise ValueError('Same armor instance material meshes moved separately: '+str(instance_id))
                surface['matrix']=(matrices[0]@np.asarray(surface['body_matrix'],dtype=float)).tolist()
                continue
        role=str(surface.get('id','')).split(':',1)[0]
        parts=[p for p in scene.settings.get('native_parts',[]) if p.get('role')==role]
        if len(parts)!=1:continue
        model=parts[0].get('model')
        matches=[n for n in scene.nodes.values() if n.settings.get('source_resource_model')==model or n.settings.get('source_part',{}).get('model')==model]
        meshes=[n for n in matches if n.mesh_id]
        if meshes:matches=meshes
        if not matches:continue
        matrices=[scene.world_matrix(n.uuid) for n in matches]
        if any(not np.allclose(matrices[0],m,atol=1e-6) for m in matrices[1:]):
            raise ValueError('Child meshes of the same native part moved separately; armor collision body should follow the whole part: '+role)
        surface['matrix']=(matrices[0]@np.asarray(surface['body_matrix'],dtype=float)).tolist()
    return surfaces


def run_armor_stage(parent, *, show_intro=True, load_native=True):
    """Return True on completed armor edit; cancellation leaves scene untouched.

    Only settings are ever committed. The placed assembly (nodes, parents and
    their local transforms) is frozen on entry and restored on every exit, so
    entering or cancelling this stage cannot rebuild or re-place the model.
    """
    if show_intro and not _accepted(_intro(parent)):
        return False
    original = parent.scene
    pose = scene_pose(original)
    working = deepcopy(original)
    surfaces = sync_native_surface_poses(deepcopy(working.settings.get('armor_surfaces', [])),working)
    status = ''
    if not surfaces and load_native:
        try:
            surfaces = _load_native(working, parent.wizard_sources())
            working.settings['armor_surfaces'] = deepcopy(surfaces)
            status = _native_status(working, surfaces)
            _log(parent, status)
        except Exception as error:
            # Native loaders and sources may mutate their input before failing.
            working = deepcopy(original)
            status = 'Native collision armor read failed: ' + str(error)
            _log(parent, status)
    try:
        editor = _editor(parent, working, surfaces)
    except Exception as error:
        _restore_assembly(parent, original, pose)
        _log(parent, 'Armor editor open failed: ' + str(error))
        return False
    if status:
        _set_status(editor, status)

    def reload_native(*_args):
        if not _confirm_reset(editor, editor, working):
            return
        try:
            candidate = deepcopy(working)
            loaded = _load_native(candidate, parent.wizard_sources())
            _set_surfaces(editor, working, loaded)
            working.settings['armor_native_load_report'] = deepcopy(candidate.settings.get('armor_native_load_report', {}))
            working.settings.setdefault('armor_design', {})['overrides'] = {}
            text = _native_status(working, loaded)
            _set_status(editor, text)
            _log(parent, text)
        except Exception as error:
            text = 'Native collision armor read failed: ' + str(error)
            _log(parent, text)
            _set_status(editor, text)

    def import_obj(*_args):
        path, _filter = _qt().QFileDialog.getOpenFileName(editor, tr('IMPORT_COLLISION_OBJ'), '', 'Collision OBJ (*.obj)')
        if not path:
            return
        if not _confirm_reset(editor, editor, working):
            return
        try:
            loaded = collision_obj_surfaces(path)
            _set_surfaces(editor, working, loaded)
            working.settings.setdefault('armor_design', {})['overrides'] = {}
            _set_status(editor, 'Collision OBJ assigned by part name; categories can be adjusted in edit mode.')
        except Exception as error:
            text = 'Collision OBJ import failed: ' + str(error)
            _log(parent, text)
            _set_status(editor, text)

    editor.native_load_requested.connect(reload_native)
    editor.obj_import_requested.connect(import_obj)
    if not _accepted(editor):
        _restore_assembly(parent, original, pose)
        return False
    committed = deepcopy(working.settings)
    if (any(s.get('provenance')=='havok' for s in committed.get('armor_surfaces',[]))
            and _override_count(committed)):
        committed['armor_native_enabled'] = True
    committed['workflow_stage'] = 'armor_done'
    _restore_assembly(parent, original, pose)
    parent.snapshot()
    original.settings = committed
    parent.mark_dirty()
    parent.refresh()
    _log(parent, 'Armor design saved to current project.')
    return True


def review_summary(parent):
    """Build read-only review text and export capability before displaying UI."""
    scene = parent.scene
    settings = scene.settings
    vehicle = settings.get('vehicle', {})
    project = getattr(parent, 'project', None)
    name = vehicle.get('display_name') or vehicle.get('name') or (Path(project).stem if project else 'Untitled project')
    counts = {}
    for part in settings.get('native_parts', []):
        role = part.get('role', 'unknown')
        counts[role] = counts.get(role, 0) + 1
    if not counts:
        for node in scene.nodes.values():
            counts[node.role] = counts.get(node.role, 0) + 1
    override_count = _override_count(settings)
    collision_obj = any(surface.get('provenance') == 'collision_obj'
                        for surface in settings.get('armor_surfaces', []))
    lines = ['Project: ' + name, 'Parts: ' + ('、'.join('%s %s' % item for item in sorted(counts.items())) or '0'),
             'Armor per-face edits: %d' % override_count]
    gun_performance = settings.get('gun_performance', {})
    if 'max_ammo' in gun_performance:
        lines.append('Total ammo: %s rounds' % gun_performance['max_ammo'])
    mobility = settings.get('mobility_performance', {})
    if mobility:
        lines.append('Mobility: forward %s km/h / reverse %s km/h' %
                     (mobility.get('forward', '—'), mobility.get('backward', '—')))
    mounts = settings.get('native_mounts', {})
    lines.append('Mount support: ' + ('、'.join(sorted(mounts)) if mounts else 'Project does not record native mounts'))
    try:
        from .tap import prerequisite_status
        prerequisites = prerequisite_status(parent.wizard_sources())
        lines.extend('Prerequisite: %s — %s' % (item['filename'], 'Installed' if item.get('installed') else 'To install')
                     for item in prerequisites)
    except Exception as error:
        lines.append('Prerequisite check failed: ' + str(error))
        lines.append('Prerequisite: nosecrettanks.wotmod + offline_limiter_remover.wotmod')
    last_export = settings.get('last_export', {})
    compatibility = last_export.get('compatibility', settings.get('compatibility', {}))
    disabled = compatibility.get('installation', {}).get('disable', [])
    lines.append('Install hint: after export, back up and remove old packages per the compatibility report; this step does not install or launch the game.')
    if disabled:
        lines.append('Old packages to remove: ' + '、'.join(str(item) for item in disabled))
    native_enabled=settings.get('armor_native_enabled') is True
    complete_recipe = bool(settings.get('collision_geometry_recipe'))
    if override_count:
        if collision_obj and complete_recipe:
            lines.append('Per-face edits will be written by zones in the complete collision writer, with thickness, class and module source verified per-face on read-back.')
        else:
            lines.append('Original-fit Havok region edits will be verified by the native collision exporter; same-material region splitting, changed module binding and unknown shapes will block export.' if native_enabled else ARMOR_EXPORT_NOTICE)
    if collision_obj:
        lines.append('Collision OBJ: rebuild collision/physics/trigger completely from bound local geometry inputs; same-vehicle update merges into the original package.' if complete_recipe else 'Collision OBJ: bind complete three-branch physics inputs first, then export collision patch single package; do not reuse host residual shapes.')
    return dict(text='\n'.join(lines), can_export=not ((collision_obj and not complete_recipe) or (override_count and not native_enabled and not complete_recipe)),
                override_count=override_count, collision_obj=collision_obj)


def _review_dialog(parent, report):
    qt = _qt()
    dialog = qt.QDialog(parent)
    dialog.setWindowTitle(tr('REVIEW_EXPORT_2'))
    dialog.setObjectName('design_review')
    layout = qt.QVBoxLayout(dialog)
    summary = qt.QLabel(report['text'])
    summary.setWordWrap(True)
    layout.addWidget(summary)
    buttons = qt.QHBoxLayout()
    back, save, export = (qt.QPushButton(text) for text in ('Back to armor design', 'Save project', 'Export vehicle'))
    back.setObjectName('review_back')
    save.setObjectName('review_save')
    export.setObjectName('review_export')
    back.clicked.connect(dialog.reject)
    save.clicked.connect(lambda _checked=False: parent.save())
    export.setEnabled(report['can_export'])
    export.clicked.connect(dialog.accept)
    if report.get('collision_obj') and hasattr(parent, 'export_collision_havok'):
        collision = qt.QPushButton(tr('EXPORT_COLLISION_PATCH_SINGLE_PACKAGE_2'))
        collision.setObjectName('review_collision_export')
        def repair_collision(_checked=False):
            parent.guard(parent.export_collision_havok)
        collision.clicked.connect(repair_collision)
        buttons.addWidget(collision)
    for button in (back, save, export):
        buttons.addWidget(button)
    layout.addLayout(buttons)
    return dialog


def run_review_stage(parent):
    """Return True after invoking export; review never discards armor overrides."""
    report = review_summary(parent)
    if not _accepted(_review_dialog(parent, report)):
        return False
    # Recheck state after the modal dialog, even when a test/future UI accepts it.
    from .armor_export import ensure_armor_exportable
    try:
        ensure_armor_exportable(parent.scene)
    except ValueError as error:
        _log(parent,str(error))
        return False
    parent.export_tap()
    return True
