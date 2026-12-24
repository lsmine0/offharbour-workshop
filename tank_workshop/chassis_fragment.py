"""Apply a reviewed native chassis fragment without replacing the user's tank."""
import copy
import xml.etree.ElementTree as ET
from .scaled_chassis import MERGE_FIELDS


def merge_chassis_fragment(vehicle, fragment):
    """Copy the vehicle and replace only native render/track-driver fields.

    The independent vehicle's component identity, hullPosition, health, price,
    hulls, turret placement, gun selection, and combat stats stay authoritative.
    """
    vehicle=copy.deepcopy(vehicle)
    chassis=vehicle.find('chassis')
    if chassis is None or len(chassis)!=1:
        raise ValueError('Scaled chassis verification currently requires one explicit chassis definition.')
    target=chassis[0]
    forbidden=[node.tag for node in fragment if node.tag not in MERGE_FIELDS]
    if forbidden:raise ValueError('Chassis fragment contains unauthorized override fields: '+', '.join(forbidden))
    supplied={node.tag for node in fragment}
    wheel_nodes = fragment.findall('wheels/wheel')
    if wheel_nodes and all((wheel.findtext('nonTrack') or '').strip().lower() == 'true'
                           for wheel in wheel_nodes):
        # A tracked host must not leak its old track driver into a wheeled chassis.
        supplied.update(MERGE_FIELDS)
    for field in supplied:
        for old in list(target.findall(field)):target.remove(old)
        for new in fragment.findall(field):target.append(copy.deepcopy(new))
    return vehicle
