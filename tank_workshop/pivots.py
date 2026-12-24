"""Authoring pivots: Empty origins, explicit degrees of freedom and atomic rig binding."""
import copy
import numpy as np
from .weapons import ancestor

AXES = ('X', 'Y', 'Z')

def create_axis_empty(scene, axes='XYZ', position=None):
    axes = ''.join(a for a in AXES if a in axes.upper())
    if not axes:
        raise ValueError('Please select X, Y, Z or all axes.')
    node = scene.add_empty('AxisPivot_' + axes)
    node.settings['rotation_pivot'] = {'axes': list(axes), 'purpose': 'unbound'}
    if position is not None:
        node.position = list(map(float, position))
    return node

def bind_rotation_pivot(scene, selected, pivot_uid, purpose):
    """Replace a complete existing station pivot, or attach fresh mesh roots; keep world TRS.

    An existing gun/turret owner is migrated as a whole, including muzzle/child weapons,
    so replacing a pivot never leaves the old motor role empty or detaches its markers.
    """
    if purpose not in ('gun', 'turret', 'custom'):
        raise ValueError('Please select gun, turret or custom pivot use.')
    pivot = scene.nodes[pivot_uid]
    if pivot.mesh_id or pivot.role not in ('empty', 'gun', 'turret'):
        raise ValueError('The last-selected object should be an empty pivot.')
    targets = list(dict.fromkeys(uid for uid in selected if uid != pivot_uid))
    if not targets:
        raise ValueError('Select the model first, then Shift-select the empty.')
    axes = pivot.settings.get('rotation_pivot', {}).get('axes', list('XYZ'))
    expected = {'gun': 'X', 'turret': 'Y'}.get(purpose)
    if expected and expected not in axes:
        raise ValueError('WoT' + ('Gun pitch uses the X axis' if purpose == 'gun' else 'Turret yaw uses the Y axis') + '; please add an empty containing that axis.')
    for uid in targets:
        cursor = pivot.parent
        while cursor:
            if cursor == uid:
                raise ValueError('The pivot is in a child of the selected object; please clear the parent first.')
            cursor = scene.nodes[cursor].parent
    old_nodes = copy.deepcopy(scene.nodes)
    before = {uid: scene.world_matrix(uid).copy() for uid in scene.nodes if uid != pivot_uid}
    try:
        owners = {ancestor(scene, uid, purpose) for uid in targets} if purpose != 'custom' else {None}
        owners.discard(None); owners.discard(pivot_uid)
        if len(owners) > 1:
            raise ValueError('Selected parts belong to multiple weapon components; please set the pivot per component.')
        migrated = next(iter(owners), None)
        if migrated:
            owner = scene.nodes[migrated]
            if not all(ancestor(scene, uid, purpose) == migrated for uid in targets):
                raise ValueError('Do not mix existing weapon component parts with other component parts.')
            scene.reparent(pivot_uid, owner.parent, True)
            pivot.settings['weapon'] = copy.deepcopy(owner.settings.get('weapon', {}))
            children = [n.uuid for n in scene.nodes.values() if n.parent == migrated and n.uuid != pivot_uid]
            for uid in children:
                scene.reparent(uid, pivot_uid, True)
            owner.role = 'mesh' if owner.mesh_id else 'empty'
            owner.settings.pop('weapon', None)
            if owner.mesh_id:
                scene.reparent(migrated, pivot_uid, True)
            moved = children + ([migrated] if owner.mesh_id else [])
        else:
            if purpose == 'gun':
                owners = {ancestor(scene, uid, 'turret') for uid in targets}
                if len(owners) > 1:
                    raise ValueError('Models of the same gun should belong to the same turret.')
                owner = next(iter(owners))
                if owner:
                    scene.reparent(pivot_uid, owner, True)
            moved = []
            for uid in targets:
                cursor = scene.nodes[uid].parent
                while cursor and cursor not in targets:
                    cursor = scene.nodes[cursor].parent
                if cursor:
                    continue
                scene.reparent(uid, pivot_uid, True); moved.append(uid)
        pivot.role = purpose if purpose != 'custom' else 'empty'
        pivot.settings['rotation_pivot'] = {'axes': list(axes), 'purpose': purpose, 'bound': True}
        if purpose in ('gun', 'turret'):
            controls = [n for n in scene.nodes.values() if n.uuid != pivot_uid and n.role == purpose and n.settings.get('weapon', {}).get('control', 'main') == 'main']
            pivot.settings.setdefault('weapon', {}).setdefault('control', 'independent' if controls else 'main')
        for uid, world in before.items():
            if not np.allclose(scene.world_matrix(uid), world, atol=1e-6):
                raise ValueError('Binding will change the original model world transform; the operation has been rolled back.')
        return {'pivot': pivot_uid, 'purpose': purpose, 'moved': moved, 'replaced': migrated,
                'world_position': scene.world_matrix(pivot_uid)[:3, 3].tolist(), 'game_tested': False}
    except Exception:
        scene.nodes = old_nodes
        raise

def mapping_report(scene):
    """Report only mapping that the present translation-only four-model exporter can encode."""
    errors=[]; warnings=[]; pivots=[]
    for node in scene.nodes.values():
        metadata=node.settings.get('rotation_pivot')
        if metadata and metadata.get('bound') and metadata.get('purpose')=='custom':
            errors.append(node.name+': custom pivots have no WoT runtime mapping yet; bind as turret Y or gun X.')
        if node.role not in ('turret','gun'):
            continue
        axis='Y' if node.role=='turret' else 'X'
        world=scene.world_matrix(node.uuid)
        if not np.allclose(world[:3,:3],np.eye(3),atol=1e-6):
            errors.append(node.name+': current four-component export only supports world-axis-aligned, unit-scale weapon pivots; rotation/scale will lose axis direction.')
        if metadata and axis not in metadata.get('axes',[]):
            errors.append(node.name+': pivot does not include the WoT-required '+axis+' axis.')
        pivots.append({'node':node.uuid,'name':node.name,'role':node.role,'axis':axis,
                       'world_matrix':world.tolist(),'world_position':world[:3,3].tolist()})
    if sum(n.role=='turret' for n in scene.nodes.values())>1 or sum(n.role=='gun' for n in scene.nodes.values())>1:
        warnings.append('Extra turret/gun runtime adaptation is not wired; named nodes and description pyc are not the same as a game-movable mechanism.')
    warnings.append('Offline mount mapping check does not represent in-game load, elevation, ballistic or collision acceptance.')
    return {'schema':'tank_workshop.pivot_mapping.v1','pivots':pivots,'errors':errors,'warnings':warnings,'game_tested':False}
