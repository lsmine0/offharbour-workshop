"""Scene assembly and export metadata for wizard barrel instances."""
import numpy as np
from .app import instance_world_position


def create_barrel_groups(scene, groups, instances, imported):
    """Keep one pitch node and one muzzle for each rigid gun instance."""
    result = {}
    for index, instance in enumerate(instances):
        uid = instance['instance_id']
        pivot = instance_world_position(instance)
        if index == 0:
            gun = groups['gun']
            muzzle = next(n for n in scene.nodes.values() if n.parent == gun.uuid and n.role == 'muzzle')
        else:
            gun = scene.add_empty(f'Gun pitch {index + 1}')
            gun.role = 'gun'
            gun.position = list(pivot)
            gun.settings['rotation_pivot'] = {'axes': ['X'], 'purpose': 'gun'}
            gun.settings['weapon'] = {'control': 'independent'}
            scene.reparent(gun.uuid, groups['turret'].uuid, True)
            muzzle = scene.add_empty(f'Muzzle marker {index + 1}')
            muzzle.role = 'muzzle'
            scene.reparent(muzzle.uuid, gun.uuid, False)
        # No native marker is carried by the rigid import; estimate the front
        # center from the assembled mesh and leave the point editable.
        points = []
        for node in imported:
            if node.settings.get('instance_id') != uid or not node.mesh_id:
                continue
            matrix = scene.world_matrix(node.uuid)
            points.append(scene.meshes[node.mesh_id].positions @ matrix[:3, :3].T + matrix[:3, 3])
        if points:
            points = np.concatenate(points)
            front = points[:, 2].max()
            end = points[points[:, 2] >= front - max(0.0001, np.ptp(points[:, 2]) * 0.005)]
            target = np.r_[end.mean(axis=0)[:2], front, 1.0]
            muzzle.position = (np.linalg.inv(scene.world_matrix(gun.uuid)) @ target)[:3].tolist()
        gun.settings['instance_id'] = uid
        values = instance.get('barrel_settings')
        if values is not None:
            gun.settings['barrel_settings'] = dict(values)
            gun.settings.setdefault('weapon', {}).update(pitch_min=values['min_pitch'], pitch_max=values['max_pitch'])
        result[uid] = gun
    return result
