"""Non-destructive control-surface preview using the authored hinge bases."""
import math
import numpy as np
from .core import Node, compose


def bindings(scene):
    result = []
    for n in scene.nodes.values():
        name = n.name.split(' ')[0].lower()
        if 'vehicle#aileron_l_' in name: kind, side, channel, axis = 'aileron', 'left', 'roll', 'X'
        elif 'vehicle#aileron_r_' in name: kind, side, channel, axis = 'aileron', 'right', 'roll', 'X'
        elif 'vehicle#elevator0_' in name: kind, side, channel, axis = 'elevator', 'left', 'pitch', 'X'
        elif 'vehicle#elevator1_' in name: kind, side, channel, axis = 'elevator', 'right', 'pitch', 'X'
        elif 'vehicle#rudder_' in name: kind, side, channel, axis = 'rudder', 'center', 'yaw', 'Y'
        else: continue
        if not n.parent or n.parent not in scene.nodes: continue
        p = scene.nodes[n.parent]
        if p.mesh_id or axis not in p.settings.get('rotation_pivot', {}).get('axes', []): continue
        sign = (-1. if side == 'right' else 1.) if kind == 'aileron' else (-1. if kind == 'rudder' else 1.)
        result.append({'node_id': n.uuid, 'pivot_id': p.uuid, 'channel': channel,
                       'axis': axis, 'kind': kind, 'side': side, 'sign': sign, 'max_degrees': 20.})
    return result


def preview_worlds(scene, roll=0., pitch=0., yaw=0.):
    commands = dict(roll=float(roll), pitch=float(pitch), yaw=float(yaw))
    if not all(math.isfinite(v) for v in commands.values()):
        raise ValueError('Expected finite surface inputs')
    adjustments = {}
    for binding in bindings(scene):
        value = max(-1., min(1., commands[binding['channel']]))
        degrees = value * binding['max_degrees'] * binding['sign']
        rotation = [0., 0., 0.]; rotation['XYZ'.index(binding['axis'])] = degrees
        adjustments[binding['pivot_id']] = compose(Node('preview', rotation=rotation))
    worlds, affected = {}, set()
    def evaluate(uid):
        if uid in worlds: return worlds[uid]
        node = scene.nodes[uid]
        parent = evaluate(node.parent) if node.parent else np.eye(4)
        local = compose(node)
        if uid in adjustments: local = local @ adjustments[uid]
        worlds[uid] = parent @ local
        if uid in adjustments or node.parent in affected: affected.add(uid)
        return worlds[uid]
    for uid in scene.nodes: evaluate(uid)
    return {uid: worlds[uid] for uid in scene.nodes if uid in affected}
