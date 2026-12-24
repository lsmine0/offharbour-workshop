"""Turretless (casemate) assembly: a gun with no visible turret.

Tank destroyers still carry a gun; only the turret body is missing. The game
expresses that with a turret pivot whose visual has nothing to draw. This module
creates the equivalent editor node so the gun has a real parent at the hull's
turret ring instead of floating at the hull origin.
"""
from pathlib import PurePosixPath

from .component_library import _resource_path


def _numbers(text, fallback=(0.0, 0.0, 0.0)):
    if not text:
        return list(fallback)
    try:
        values = [float(token) for token in str(text).split()]
    except ValueError:
        return list(fallback)
    return values if len(values) == 3 else list(fallback)


def hull_turret_ring(sources, hull_part):
    """Hull turret ring position from the hull source vehicle XML."""
    nation = hull_part.get('nation')
    vehicle = hull_part.get('vehicle')
    if not nation or not vehicle:
        return [0.0, 0.0, 0.0]
    path = 'scripts/item_defs/vehicles/%s/%s.xml' % (nation, vehicle)
    try:
        root = sources.xml(path)
    except (OSError, ValueError):
        return [0.0, 0.0, 0.0]
    return _numbers(root.findtext('hull/turretPositions/turret'))


def gun_mount(sources, gun_part, turret_label=None):
    """Gun offset inside its turret, from the gun's source vehicle XML.

    The mount belongs to the turret entry, so a chosen turret's label wins over
    the gun's own name (guns are named after the barrel, not the turret).
    """
    nation = gun_part.get('nation')
    vehicle = gun_part.get('vehicle')
    if not nation or not vehicle:
        return [0.0, 0.0, 0.0]
    path = 'scripts/item_defs/vehicles/%s/%s.xml' % (nation, vehicle)
    try:
        root = sources.xml(path)
    except (OSError, ValueError):
        return [0.0, 0.0, 0.0]
    turrets = root.find('turrets0')
    if turrets is None or not len(turrets):
        return [0.0, 0.0, 0.0]
    label = turret_label or gun_part.get('label')
    match = next((turret for turret in turrets if turret.tag == label), None)
    if match is None:
        match = next(iter(turrets))
    return _numbers(match.findtext('gunPosition'))


def hidden_turret_offset(sources, hull_part, gun_part):
    """World offset of the invisible turret plus the gun's local offset."""
    ring = hull_turret_ring(sources, hull_part)
    return {'turret_position': ring, 'gun_local': gun_mount(sources, gun_part)}


def attach_hidden_turret(scene, gun_nodes, position, name='Turret_Hidden'):
    """Create the invisible turret node and parent the gun under it.

    gun_nodes keep their own local transforms; the wrapper carries the ring
    position so the gun lands where the hull expects a turret.
    """
    if not gun_nodes:
        raise ValueError('No main gun node; cannot build an invisible turret.')
    parents = {node.parent for node in gun_nodes}
    if len(parents) != 1:
        raise ValueError('Main gun node comes from different parents; cannot uniformly mount under the invisible turret.')
    parent = parents.pop()
    turret = scene.add_empty(name)
    turret.role = 'turret'
    turret.position = [float(value) for value in position]
    turret.settings.update(hidden_turret=True,
                           note='Turretless tank: the turret body is not displayed, the main gun still mounts on this seat.')
    if parent:
        scene.reparent(turret.uuid, parent, keep_world=False)
    for node in gun_nodes:
        scene.reparent(node.uuid, turret.uuid, keep_world=False)
    return turret
