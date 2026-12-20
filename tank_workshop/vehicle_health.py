"""Vehicle HP is the sum of the hull and the installed turret."""
import xml.etree.ElementTree as ET

MAX_COMPONENT_HP = 1_000_000


def validate_health(values):
    hull, turret = values['hull'], values['turret']
    if (type(hull) is not int or type(turret) is not int or
            not 1 <= hull <= MAX_COMPONENT_HP or not 0 <= turret <= MAX_COMPONENT_HP):
        raise ValueError('Hull hit points must be a positive integer, turret hit points must be a non-negative integer, each capped at 1000000.')
    return {'hull': hull, 'turret': turret}


def apply_vehicle_health(vehicle, values):
    values = validate_health(values)
    hull = vehicle.find('hull')
    turrets = vehicle.findall('turrets0/*')
    if hull is None or not turrets:
        raise ValueError('Vehicle hit points are missing hull or main turret definitions.')
    for part, hp in [(hull, values['hull'])] + [(turret, values['turret']) for turret in turrets]:
        field = part.find('maxHealth')
        if field is None:
            field = ET.SubElement(part, 'maxHealth')
        field.text = str(hp)
