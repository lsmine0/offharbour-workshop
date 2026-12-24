"""Transactional secondary editing through the original assembly wizard.

``run_existing_project_editor(window, section)`` is the Window integration API.
The dialog edits a detached scene; accepting builds and validates a candidate
before publishing it into the *same* Scene object. No project bootstrap runs.
"""
from copy import deepcopy
import numpy as np
import shiboken6
from PySide6.QtWidgets import QDialog, QPushButton, QComboBox, QMenu

from .core import Node, compose, set_matrix
from .i18n import tr
from .part_wizard import (PartAssemblyWizard, PITCH_STEP_INDEX, TURRET_STEP_INDEX,
                          CHASSIS_STEP_INDEX, MOBILITY_STEP_INDEX, instance_item_id)

ROLES = ('hull', 'chassis', 'turret', 'gun')
STAGES = {'model': 0, 'weapons': PITCH_STEP_INDEX, 'mobility': CHASSIS_STEP_INDEX,
          'pitch': PITCH_STEP_INDEX, 'yaw': TURRET_STEP_INDEX,
          'chassis': CHASSIS_STEP_INDEX, 'speed': MOBILITY_STEP_INDEX}


def _frame(instance):
    return compose(Node('placement', position=instance['position'],
                        rotation=instance['rotation_deg'], scale=instance['scale']))


def _role(scene, node):
    seen = set()
    while node is not None and node.uuid not in seen:
        seen.add(node.uuid)
        role = node.settings.get('assembly_role') or node.settings.get('source_role') or node.role
        if role in ROLES:
            return role
        node = scene.nodes.get(node.parent)
    return 'hull'


class ExistingProjectEditor(PartAssemblyWizard):
    """Original linear UI, seeded with actual current geometry, not catalog imports.

    ``enter_stage`` permits direct navigation; ``build_candidate`` is side-effect
    free and useful to callers that need to inspect an edit before committing.
    Native-reference exports are converted to free assembly only when placements,
    membership or pivots change, since that export path ignores custom geometry.
    """
    def __init__(self, parent, sources=None, section='model', *, scene=None):
        self.original_scene = scene if scene is not None else parent.scene
        self._baseline = deepcopy(self.original_scene)
        self._ready = False
        self._locals = {}
        self._mirror_edited = False
        self._mirror_source = None
        self.mirror_sidebar = None
        self._seed_nodes = {}
        self._seed_instances = {}
        self._visited = set()
        nation = self.original_scene.settings.get('vehicle', {}).get('nation', 'ussr')
        super().__init__(parent, sources, nation=nation)
        self._scene = deepcopy(self._baseline)
        self._hydrate()
        self._ready = True
        self.native_source_checkbox.hide()
        self.setWindowTitle(tr('EDIT_CURRENT_PROJECT_PARTS_AND_PERFORMANCE'))
        self.stage_picker = QComboBox(self)
        self.stage_picker.setObjectName('existing_project_stage')
        for label, stage in [('Model · Hull', 0), ('Model · Chassis', 1), ('Model · Turret', 2),
                             ('Model · Main gun', 3), ('Gun barrel / mechanism / ammo', PITCH_STEP_INDEX),
                             ('Turret / elevation limits', TURRET_STEP_INDEX), ('Chassis traverse', CHASSIS_STEP_INDEX),
                             ('Driving mobility', MOBILITY_STEP_INDEX)]:
            self.stage_picker.addItem(label, stage)
        self.stage_picker.currentIndexChanged.connect(
            lambda index: self.enter_stage(self.stage_picker.itemData(index)))
        self.layout().insertWidget(0, self.stage_picker)
        self.apply_button = QPushButton(tr('APPLY_EDITS'), self)
        self.apply_button.setObjectName('existing_project_apply')
        self.apply_button.clicked.connect(self.finish)
        self.layout().itemAt(self.layout().count() - 1).layout().insertWidget(0, self.apply_button)
        self.preview_viewport.context_requested.connect(self._mirror_context_menu)
        self.preview_viewport.mirror_requested.connect(self.open_mirror_sidebar)
        self.enter_stage(section)
        self.reset_camera()

    def candidates(self):
        return super().candidates() if self._ready and self.sources is not None else []

    def _apply_chassis_default(self):
        # Secondary editing never inserts a source chassis implicitly.
        return

    def _hydrate(self):
        settings = self._baseline.settings
        records = deepcopy(settings.get('assembly_instances') or [])
        parts = {p.get('role'): p for p in settings.get('native_parts', [])}
        owners = {}
        used = set()
        for index, record in enumerate(records):
            iid = str(record.get('instance_id') or 'existing-%d' % index)
            if iid in used:
                raise ValueError('Duplicate assembly instance ID: ' + iid)
            used.add(iid)
            ids = set(record.get('editor_node_ids') or [])
            ids.update(uid for uid, n in self._scene.nodes.items()
                       if str(n.settings.get('instance_id') or '') == iid)
            ids.intersection_update(self._scene.nodes)
            if ids:
                owners[iid] = (record, ids)
        assigned = set().union(*(ids for _, ids in owners.values())) if owners else set()
        # Native and external projects have no assembly tags. Include every node,
        # including collision meshes and non-role external geometry.
        for uid, node in self._scene.nodes.items():
            if uid in assigned:
                continue
            role = _role(self._scene, node)
            iid = 'existing-' + role
            while iid in used:
                iid += '-scene'
            if iid not in owners:
                part = deepcopy(parts.get(role) or {'role': role, 'label': 'Current project ' + role,
                                                   'existing_project': True})
                owners[iid] = ({'role': role, 'part': part}, set())
            owners[iid][1].add(uid)
        for iid, (record, ids) in owners.items():
            role = record.get('role')
            if role not in ROLES:
                role = _role(self._scene, self._scene.nodes[next(iter(ids))])
            part = deepcopy(record.get('part') or {'role': role, 'label': role, 'existing_project': True})
            position = record.get('world_position', record.get('position', [0., 0., 0.]))
            instance = {'instance_id': iid, 'role': role, 'part': part,
                        'position': list(position), 'rotation_deg': list(record.get('rotation_deg', [0., 0., 0.])),
                        'scale': list(record.get('scale', [1., 1., 1.]))}
            for key in ('barrel_settings', 'pivot_world_position'):
                if key in record:
                    instance[key] = deepcopy(record[key])
            self._instances.append(instance)
            self._chosen[role] = self._chosen[role] or part
            self._instance_nodes[iid] = [self._scene.nodes[uid] for uid in sorted(ids)]
            self._seed_nodes[iid] = sorted(ids)
            self._seed_instances[iid] = deepcopy(instance)
            inverse = np.linalg.inv(_frame(instance))
            self._locals[iid] = {uid: inverse @ self._scene.world_matrix(uid) for uid in ids}
            self._imported[iid] = self._signature(instance)
        self._instance_seq = len(self._instances) + 1000
        self._offsets = {role: [0., 0., 0.] for role in ROLES}
        self.pitch_limits = deepcopy(settings.get('gun_pitch_limits') or {})
        self.turret_limits = deepcopy(settings.get('turret_limits') or {})
        self._gun_performance = deepcopy(settings.get('gun_performance') or {})
        self._chassis_performance = deepcopy(settings.get('chassis_performance') or {})
        self._mobility_performance = deepcopy(settings.get('mobility_performance') or {})
        self._ensure_pivot_settings()
        for role in ('gun', 'turret'):
            saved = deepcopy((settings.get('wizard_pivots') or {}).get(role))
            if not saved:
                group = next((n for n in self._scene.nodes.values() if n.role == role and not n.mesh_id), None)
                if group:
                    saved = {'world_position': self._scene.world_matrix(group.uuid)[:3, 3].tolist(),
                             'axis': 'X' if role == 'gun' else 'Y'}
            if saved and role in self._pivot_settings:
                saved['instance_id'] = self._pivot_settings[role]['instance_id']
                self._pivot_settings[role].update(saved)
                self._pivot_edited.add(role)
        self._initial_pivots = deepcopy(self.pivot_settings)

    def _instance_world_position(self, instance):
        return [float(v) for v in instance['position']]

    def _sync_instance_nodes(self, instance):
        # Geometry remains in its original hierarchy; matrices are composed below.
        return

    def _import_instance(self, instance):
        iid = instance['instance_id']
        seed = self._seed_instances.get(iid)
        if seed and self._signature(seed) == self._signature(instance):
            nodes = [self._scene.nodes[uid] for uid in self._seed_nodes[iid]]
            self._instance_nodes[iid] = nodes
            self._imported[iid] = self._signature(instance)
            return nodes
        original = next((key for key, value in self._seed_instances.items()
                         if value['part'] == instance['part']), None)
        if instance['part'].get('existing_project') or (seed is None and original is not None):
            # Duplicates use actual edited geometry, even for catalog-backed parts.
            if original is None:
                raise ValueError('Missing source geometry for external instance')
            from .core import uid
            nodes = []
            self._locals[iid] = {}
            for source_id in self._seed_nodes[original]:
                node = deepcopy(self._baseline.nodes[source_id])
                node.uuid = uid(); node.parent = None
                self._scene.nodes[node.uuid] = node
                self._locals[iid][node.uuid] = self._locals[original][source_id].copy()
                nodes.append(node)
            self._instance_nodes[iid] = nodes
            self._imported[iid] = self._signature(instance)
            return nodes
        nodes = super()._import_instance(instance)
        if not nodes:
            raise ValueError('Part import produced no geometry: ' + iid)
        self._locals[iid] = {n.uuid: np.eye(4) for n in nodes}
        return nodes

    def _drop_instance_nodes(self, instance_id):
        # Keep detached source nodes available for undo/re-picking.
        self._instance_nodes.pop(instance_id, None)
        self._imported.pop(instance_id, None)

    def _rebuild_preview(self, force=False):
        self._offsets = {role: [0., 0., 0.] for role in ROLES}
        alive = {i['instance_id']: i for i in self._instances}
        for iid in list(self._instance_nodes):
            if iid not in alive or self._imported.get(iid) != self._signature(alive[iid]):
                self._drop_instance_nodes(iid)
        for instance in self._instances:
            if not self._instance_nodes.get(instance['instance_id']):
                self._import_instance(instance)
        self._update_viewport()

    def _update_viewport(self, reframe=True):
        super()._update_viewport(reframe=False)
        for instance in self._instances:
            iid = instance['instance_id']
            nodes = self._instance_nodes.get(iid, [])
            items = {instance_item_id(iid, index): node for index, node in enumerate(nodes)}
            for item in self.preview_viewport.items:
                node = items.get(item['id'])
                if node is not None:
                    item['matrix'] = self._instance_matrix(instance) @ self._locals.get(iid, {}).get(node.uuid, np.eye(4))
        if reframe and self.preview_viewport.items:
            self.preview_viewport.frame_all()
        self.preview_viewport.update()

    def _mirror_id_map(self):
        """Translate actual scene IDs to the wizard's synthetic render IDs."""
        mapping = {}
        for instance in self._instances:
            iid = instance['instance_id']
            for index, node in enumerate(self._instance_nodes.get(iid, [])):
                mapping.setdefault(node.uuid, []).append(instance_item_id(iid, index))
        return mapping

    def _mirror_node_ids(self, render_ids):
        selected = set(render_ids)
        return [node.uuid for instance in self._instances
                for index, node in enumerate(self._instance_nodes.get(instance['instance_id'], []))
                if (instance['instance_id'] in selected or node.uuid in selected
                    or instance_item_id(instance['instance_id'], index) in selected)]

    def _mirror_selection(self):
        selected = self._mirror_node_ids(self.preview_viewport.selected)
        if not selected and self.selected_instance() is not None:
            selected = self._mirror_node_ids([self.selected_instance()['instance_id']])
        return selected

    def _mirror_active(self):
        ids = self._mirror_node_ids([self.preview_viewport.active])
        return next(iter(ids), None)

    def _mirror_context_menu(self, position):
        if self._step >= PITCH_STEP_INDEX:
            return
        menu = QMenu(self.preview_viewport)
        action = menu.addAction('Mirror')
        action.setEnabled(bool(self._mirror_selection()))
        action.triggered.connect(self.open_mirror_sidebar)
        menu.exec(position)

    def open_mirror_sidebar(self):
        if self._step >= PITCH_STEP_INDEX or not self._mirror_selection():
            return False
        from .mirror_sidebar import MirrorSidebar
        if self.mirror_sidebar is not None:
            self.mirror_sidebar.cancel()
        selected = set(self.preview_viewport.selected)
        active = self.preview_viewport.active
        self._end_stage_edit()
        self._flush_candidate()
        # Flushing a list choice selects its entire instance; preserve an explicit
        # render-node selection for the mirror operator.
        self.preview_viewport.selected = selected
        self.preview_viewport.active = active
        self._mirror_source = self.build_candidate()
        if self.mirror_sidebar is None:
            self.mirror_sidebar = MirrorSidebar(
                self.preview_viewport, lambda: self._mirror_source,
                self._mirror_selection, self._commit_mirror,
                active_getter=self._mirror_active, id_map=self._mirror_id_map)
        return self.mirror_sidebar.open_for_selection()

    def _commit_mirror(self, candidate):
        """Store reflected worlds in instance-local space for every later rebuild."""
        updates = {}
        for instance in self._instances:
            iid = instance['instance_id']
            inverse = np.linalg.inv(_frame(instance))
            updates[iid] = {}
            for node in self._instance_nodes.get(iid, []):
                world = candidate.world_matrix(node.uuid)
                if not np.isfinite(world).all():
                    raise ValueError('Non-finite mirror transform: ' + node.uuid)
                updates[iid][node.uuid] = inverse @ world
        self._push_undo('Mirror')
        self._locals.update(updates)
        self._mirror_edited = True
        self._update_viewport(reframe=False)
        return True

    def _push_undo(self, label):
        super()._push_undo(label)
        if not self.in_locked_stage() and self._undo_stack:
            self._undo_stack[-1]['editor_locals'] = deepcopy(self._locals)
            self._undo_stack[-1]['mirror_edited'] = self._mirror_edited

    def undo(self):
        if self.mirror_sidebar is not None:
            self.mirror_sidebar.cancel()
        if not self.in_locked_stage() and self._undo_stack:
            state = self._undo_stack[-1]
            if 'editor_locals' in state:
                self._locals = deepcopy(state['editor_locals'])
                self._mirror_edited = state['mirror_edited']
        return super().undo()

    def done(self, result):
        if self.mirror_sidebar is not None:
            self.mirror_sidebar.cancel()
        super().done(result)

    def _refresh_animated_items(self):
        # Called from the yaw timer; if the dialog (or its preview viewport)
        # is being torn down, touching it aborts with "none_dealloc".
        if not shiboken6.isValid(self) or not shiboken6.isValid(getattr(self, 'preview_viewport', None)):
            return False
        self._update_viewport(reframe=False)
        return bool(self._instances)

    def choose(self, part):
        # Catalog selection adds another part rather than replacing current work.
        if self._role() not in ROLES or part is None:
            return False
        self._push_undo('Add part')
        instance = self._add_instance(self._role(), deepcopy(part))
        if self._chosen[self._role()] is None:
            self._chosen[self._role()] = instance['part']
        self._rebuild_preview()
        self.select_instance(instance['instance_id'])
        return True

    def _prepare_gun_performance(self):
        saved = deepcopy(self._gun_performance)
        super()._prepare_gun_performance()
        if saved:
            self.gun_performance_panel.load_values(saved)
            self._gun_performance = saved

    def _prepare_turret_speed(self):
        saved = deepcopy(self.turret_limits)
        super()._prepare_turret_speed()
        if saved:
            self.turret_limits = saved
            for widget, value in ((self.turret_speed_input, saved.get('rotation_speed', 30.)),
                                  (self.turret_speed_slider, round(saved.get('rotation_speed', 30.) * 10))):
                widget.blockSignals(True); widget.setValue(value); widget.blockSignals(False)

    def _prepare_chassis_speed(self):
        saved = deepcopy(self._chassis_performance)
        super()._prepare_chassis_speed()
        if saved:
            for widget, value in ((self.chassis_speed_input, saved['rotation_speed']),
                                  (self.chassis_speed_slider, round(saved['rotation_speed'] * 10))):
                widget.blockSignals(True); widget.setValue(value); widget.blockSignals(False)
            self._chassis_performance = saved

    def _prepare_mobility_speed(self):
        saved = deepcopy(self._mobility_performance)
        super()._prepare_mobility_speed()
        if saved:
            for key, widget in self.mobility_inputs.items():
                if key in saved:
                    widget.blockSignals(True); widget.setValue(saved[key]); widget.blockSignals(False)
                    slider = self.mobility_sliders[key]
                    slider.blockSignals(True); slider.setValue(round(widget.value() * 10 ** widget.decimals())); slider.blockSignals(False)
            self._mobility_performance = saved

    def enter_stage(self, stage):
        stage = STAGES.get(stage, stage) if isinstance(stage, str) else stage
        if stage not in range(MOBILITY_STEP_INDEX + 1):
            raise ValueError('Unknown editor stage: %s' % stage)
        if self.mirror_sidebar is not None:
            self.mirror_sidebar.cancel()
        self._end_stage_edit()
        self._flush_candidate()
        self._step = stage
        self._visited.add(stage)
        self._refresh_step()
        if stage < PITCH_STEP_INDEX:
            self.candidate_list.show(); self.search_row.show()
        self.native_source_checkbox.hide()
        index = self.stage_picker.findData(stage)
        self.stage_picker.blockSignals(True); self.stage_picker.setCurrentIndex(index); self.stage_picker.blockSignals(False)

    def next_step(self):
        if self._step == MOBILITY_STEP_INDEX:
            return self.finish()
        self.enter_stage(self._step + 1)
        return True

    def previous_step(self):
        if self._step:
            self.enter_stage(self._step - 1)
            return True
        return False

    def finish(self):
        if (self.mirror_sidebar is not None and not self.mirror_sidebar.isHidden()
                and not self.mirror_sidebar.apply()):
            return False
        self._end_stage_edit()
        self._flush_candidate()
        self.selected_parts = [deepcopy(i['part']) for i in self._instances]
        self.accept()
        return True

    @property
    def assembly_instances(self):
        records = super().assembly_instances
        for record in records:
            record['editor_node_ids'] = [n.uuid for n in self._instance_nodes.get(record['instance_id'], [])]
        return records

    def build_candidate(self):
        """Build a complete scene, or raise without touching the live scene."""
        candidate = deepcopy(self._baseline)
        desired = {}
        keep = set()
        changed = self._mirror_edited
        for instance in self._instances:
            iid = instance['instance_id']
            matrix = _frame(instance)
            if not np.isfinite(matrix).all():
                raise ValueError('Non-finite instance transform: ' + iid)
            seed = self._seed_instances.get(iid)
            changed |= seed is None or any(seed.get(key) != instance.get(key)
                                           for key in ('part', 'position', 'rotation_deg', 'scale', 'barrel_settings'))
            for node in self._instance_nodes.get(iid, []):
                keep.add(node.uuid)
                if node.uuid not in candidate.nodes:
                    candidate.nodes[node.uuid] = deepcopy(node)
                    candidate.nodes[node.uuid].parent = None
                desired[node.uuid] = matrix @ self._locals[iid][node.uuid]
        removed = set().union(*map(set, self._seed_nodes.values())) - keep if self._seed_nodes else set()
        changed |= bool(removed)
        for uid in removed:
            candidate.nodes.pop(uid, None)
        for node in candidate.nodes.values():
            if node.parent not in candidate.nodes:
                node.parent = None
        candidate.meshes.update(deepcopy(self._scene.meshes))
        candidate.materials.update(deepcopy(self._scene.materials))
        # Compute all local matrices against desired parent worlds before writing.
        for uid, world in desired.items():
            node = candidate.nodes[uid]
            parent_world = desired.get(node.parent)
            if node.parent and parent_world is None:
                parent_world = candidate.world_matrix(node.parent)
            local = np.linalg.inv(parent_world) @ world if parent_world is not None else world
            if not np.allclose(compose(node), local, atol=1e-12, rtol=0):
                set_matrix(node, local)
        settings = candidate.settings
        if changed:
            settings['assembly_instances'] = deepcopy(self.assembly_instances)
            for instance in self._instances:
                for node in self._instance_nodes.get(instance['instance_id'], []):
                    candidate.nodes[node.uuid].settings.update(instance_id=instance['instance_id'],
                                                               assembly_role=instance['role'])
        pivots = self.pivot_settings
        pivot_changed = pivots != self._initial_pivots
        changed |= pivot_changed
        if changed and settings.get('native_parts'):
            settings['assembly_instances'] = deepcopy(self.assembly_instances)
            settings['existing_editor_native_origin'] = settings.pop('native_parts')
            settings['native_pitch_policy'] = 'custom'
        if pivot_changed:
            settings['wizard_pivots'] = deepcopy(pivots)
        if PITCH_STEP_INDEX in self._visited:
            settings['gun_pitch_limits'] = {**settings.get('gun_pitch_limits', {}), **deepcopy(self.pitch_limits)}
            if self._gun_performance:
                from .gun_performance import validate_performance
                settings['gun_performance'] = validate_performance(self._gun_performance)
        if TURRET_STEP_INDEX in self._visited:
            settings['turret_limits'] = {**settings.get('turret_limits', {}), **deepcopy(self.turret_limits)}
        if CHASSIS_STEP_INDEX in self._visited:
            from .chassis_performance import validate_chassis_performance
            validate_chassis_performance(self._chassis_performance)
            settings['chassis_performance'] = {**settings.get('chassis_performance', {}), **deepcopy(self._chassis_performance)}
        if MOBILITY_STEP_INDEX in self._visited:
            from .mobility_performance import validate_mobility_performance
            values = validate_mobility_performance(self._mobility_performance)
            settings['mobility_performance'] = {**settings.get('mobility_performance', {}), 'version': 1, **values}
        # Retarget existing component groups while preserving neutral mesh poses.
        if pivot_changed:
            for role in ('turret', 'gun'):
                if role not in pivots:
                    continue
                group = next((n for n in candidate.nodes.values() if n.role == role and not n.mesh_id), None)
                if group is None:
                    group = candidate.add_empty('Edit pivot ' + role)
                    group.role = role
                    members = [uid for iid, ids in self._instance_nodes.items()
                               if self._instance(iid) and self._instance(iid)['role'] == role
                               for uid in (n.uuid for n in ids)]
                    for uid in members:
                        if candidate.nodes[uid].parent not in members:
                            candidate.reparent(uid, group.uuid, True)
                candidate.move_pivot(group.uuid, pivots[role]['world_position'])
                group.settings['rotation_pivot'] = {'axes': [pivots[role]['axis']], 'purpose': role}
        for node in candidate.nodes.values():
            if node.mesh_id and node.mesh_id not in candidate.meshes:
                raise ValueError('Missing mesh: ' + node.mesh_id)
            if not np.isfinite(candidate.world_matrix(node.uuid)).all():
                raise ValueError('Non-finite node transform: ' + node.name)
        return candidate

    def commit(self, parent=None):
        candidate = self.build_candidate()
        if (candidate.settings == self.original_scene.settings
                and candidate.nodes == self.original_scene.nodes
                and candidate.meshes.keys() == self.original_scene.meshes.keys()
                and candidate.materials == self.original_scene.materials):
            return self.original_scene
        if parent is not None:
            if parent.scene is not self.original_scene:
                raise RuntimeError('The active project changed while editing')
            parent.snapshot()
        target = self.original_scene
        target.nodes, target.meshes, target.materials, target.settings = (
            candidate.nodes, candidate.meshes, candidate.materials, candidate.settings)
        if parent is not None:
            parent.dirty = True
            parent.refresh()
            parent.update_title()
        return target


def run_existing_project_editor(parent, section='model'):
    """Return True after Apply, False after Cancel; preserve project/vehicle identity."""
    if section not in STAGES:
        raise ValueError('Unknown editor section: ' + str(section))
    from pathlib import Path
    from .vehicles import ClientSources
    client = parent.scene.settings.get('client') or {}
    root = client.get('root') or (parent.client_root.text().strip() if hasattr(parent, 'client_root') else '')
    version = client.get('version') or (parent.client_version.text() if hasattr(parent, 'client_version') else '2.3.1.2')
    sources = ClientSources(root, version) if root and (Path(root) / 'res/packages/scripts.pkg').is_file() else None
    dialog = ExistingProjectEditor(parent, sources, section)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        dialog.commit(parent)
        return True
    finally:
        dialog.deleteLater()
