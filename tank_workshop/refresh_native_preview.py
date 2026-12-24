"""Refresh native proxy geometry without disturbing in-memory scene edits."""
from copy import deepcopy
import re

from .core import Scene, uid
from .native_preview import PROXY_NOTE, build_native_preview


def _part_key(part):
    if not isinstance(part, dict):
        return None
    fields = ('nation', 'vehicle', 'role', 'label', 'model')
    if not all(part.get(field) for field in fields):
        return None
    return tuple(part[field] for field in fields)


def _keys(node):
    return {_part_key(node.settings.get(field))
            for field in ('source_part', 'native_part_ref')} - {None}


def _group_name(name):
    name = name.replace('[' + PROXY_NOTE + ']', '').replace(PROXY_NOTE, '')
    name = re.sub(r'native_preview_proxy|proxy', '', name, flags=re.IGNORECASE)
    return name.strip() or 'Native part'


def refresh_native_preview(scene, sources, cache_root):
    """Build all selected parts off-scene, then replace only existing proxies.

    Exceptions propagate before any scene dictionary is assigned. Existing
    proxies become transform-preserving groups retaining their original UUID.
    Triangle counts describe newly attached geometry, not the complete scene.
    """
    proxies = [node for node in scene.nodes.values()
               if node.settings.get('native_preview_proxy')]
    report = dict(replaced=0, replaced_nodes=0, triangles=0,
                  pending_proxies=len(proxies), replaced_parts=[],
                  pending_details=[], preview_notes=[])
    if not proxies:
        report['preview_notes'] = deepcopy(scene.settings.get('native_preview_notes', []))
        return report
    parts = deepcopy(scene.settings.get('native_parts', []))
    temporary = Scene()
    built = build_native_preview(temporary, sources, parts, cache_root)
    selected = {_part_key(part) for part in parts} - {None}
    candidates = {}
    for node in temporary.nodes.values():
        for key in _keys(node) & selected:
            candidates.setdefault(key, []).append(node)

    # Unrelated hull/turret objects retain identity. Only replacements are edited.
    nodes, meshes, materials = dict(scene.nodes), dict(scene.meshes), dict(scene.materials)
    settings = deepcopy(scene.settings)
    old_meshes, successful = set(), set()
    native_materials = {}
    for proxy in proxies:
        matches = _keys(proxy) & selected
        key = next(iter(matches)) if len(matches) == 1 else None
        generated = candidates.get(key, [])
        reason = None
        if not generated:
            reason = 'Corresponding selected part has no real preview node generated'
        elif any(node.settings.get('native_preview_proxy') for node in generated):
            reason = 'Decoded result is still a preview placeholder'
        elif not all(node.mesh_id in temporary.meshes for node in generated):
            reason = 'Corresponding part preview is missing a mesh'
        if reason:
            report['pending_details'].append(dict(uuid=proxy.uuid, name=proxy.name, reason=reason))
            continue
        group = deepcopy(proxy)
        group.name = _group_name(group.name)
        group.mesh_id = None
        for field in list(group.settings):
            if field.startswith('native_preview_'):
                del group.settings[field]
        nodes[group.uuid] = group
        if proxy.mesh_id:
            old_meshes.add(proxy.mesh_id)
        for original in generated:
            node = deepcopy(original)
            node.uuid = uid()
            node.parent = group.uuid
            node.position, node.rotation, node.scale = [0., 0., 0.], [0., 0., 0.], [1., 1., 1.]
            node.role = proxy.role
            mesh = deepcopy(temporary.meshes[original.mesh_id])
            mesh.id = uid()
            if mesh.material:
                material_key = mesh.material
                if material_key not in temporary.materials:
                    raise ValueError('Real preview mesh material is missing: ' + material_key)
                if material_key not in native_materials:
                    material = deepcopy(temporary.materials[material_key])
                    destination = material_key if material_key not in materials else material_key + ':' + uid()
                    material.name = destination
                    materials[destination] = material
                    native_materials[material_key] = destination
                mesh.material = native_materials[material_key]
            node.mesh_id = mesh.id
            meshes[mesh.id], nodes[node.uuid] = mesh, node
            report['replaced_nodes'] += 1
            report['triangles'] += len(mesh.indices)
        successful.add(key)
        report['replaced'] += 1

    referenced = {node.mesh_id for node in nodes.values() if node.mesh_id}
    for mesh_id in old_meshes - referenced:
        meshes.pop(mesh_id, None)
    prefixes = {key[1] + ' / ' + key[3] + '：' for key in successful}
    notes = [note for note in settings.get('native_preview_notes', [])
             if not isinstance(note, str) or not any(note.startswith(prefix) for prefix in prefixes)]
    pending_keys = set()
    for node in nodes.values():
        if node.settings.get('native_preview_proxy'):
            pending_keys.update(_keys(node))
    pending_prefixes = {key[1] + ' / ' + key[3] + '：' for key in pending_keys}
    for note in built.get('preview_notes', []):
        if any(note.startswith(prefix) for prefix in pending_prefixes) and note not in notes:
            notes.append(note)
    for detail in report['pending_details']:
        references = _keys(scene.nodes[detail['uuid']])
        reference = next(iter(references)) if len(references) == 1 else None
        label = reference[1] + ' / ' + reference[3] if reference else detail['name']
        note = label + '：' + detail['reason']
        if note not in notes:
            notes.append(note)
    report['replaced_parts'] = [deepcopy(part) for part in parts if _part_key(part) in successful]
    report['pending_proxies'] = sum(bool(node.settings.get('native_preview_proxy')) for node in nodes.values())
    report['preview_notes'] = deepcopy(notes)
    if report['replaced'] or notes != settings.get('native_preview_notes', []):
        settings['native_preview_notes'] = notes
        scene.nodes, scene.meshes, scene.materials, scene.settings = nodes, meshes, materials, settings
    return report
