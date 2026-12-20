"""Editor categories from confirmed native bodies; not runtime damage simulation."""
from copy import deepcopy

CATEGORIES = ('armor', 'spaced', 'special_module')
_NATIVE_MODULES = {
    ('chassis', 's_leftTrack'): 'track_left',
    ('chassis', 's_rightTrack'): 'track_right',
    ('gun', 's_gun'): 'gun',
    ('gun', 's_gunBreech'): 'gun_breech',
}
_ALIASES = {'Armor': 'armor', 'Spaced armor': 'spaced', 'Special module': 'special_module', 'External module': 'special_module'}


def _category(value):
    value = _ALIASES.get(value, value)
    return value if value in CATEGORIES else None


def hit_behavior(kind, module_kind=''):
    """Derive editor semantics; armor HP is not a verified runtime damage rule."""
    kind = _category(kind) or 'armor'
    special = kind == 'special_module'
    return {'vehicle_hp_damage': kind == 'armor', 'module_damage': special,
            'collidable': True, 'module_kind': (module_kind or '') if special else None}


def _native_identity(surface, role=None):
    metadata = surface.get('metadata') or surface.get('meta') or {}
    if not isinstance(metadata, dict):
        metadata = {}
    shape_name = surface.get('shape_name', metadata.get('shape_name'))
    source_part = surface.get('source_part') or {}
    if not isinstance(source_part, dict):
        source_part = {}
    role = role or surface.get('role') or source_part.get('role') or metadata.get('role')
    if not role:
        # Old loader IDs store the native part role, never an appearance label.
        prefix = str(surface.get('id', '')).partition(':')[0]
        role = prefix if prefix in ('chassis', 'gun', 'hull', 'turret') else None
    provenance = surface.get('provenance', metadata.get('provenance'))
    return provenance, role, shape_name


def classify_hit_surface(surface, role=None):
    """Classify a default surface without labels or damage-factor heuristics."""
    provenance, role, shape_name = _native_identity(surface, role)
    module_kind = _NATIVE_MODULES.get((role, shape_name)) if provenance == 'havok' else None
    explicit = _category(surface.get('category'))
    types = list(surface.get('armor_types', []))
    uniform = _category(types[0]) if types and all(t == types[0] for t in types) else None
    if explicit == 'spaced' or uniform == 'spaced':
        kind, source = 'spaced', 'existing_explicit_spaced'
    elif module_kind:
        kind, source = 'special_module', 'native_body_name'
    elif explicit == 'special_module' or uniform == 'special_module':
        kind, source = 'special_module', 'existing_explicit_special_module'
        module_kind = surface.get('module_kind') or ''
    else:
        kind, source = 'armor', 'editor_default'
    return dict(category=kind, classification_source=source,
                **hit_behavior(kind, module_kind))


def derive_face_behaviors(surfaces):
    """Deep-copy surfaces and replace behavior metadata from final enums."""
    result = deepcopy(list(surfaces or []))
    for surface in result:
        surface['face_behaviors'] = [hit_behavior(kind, surface.get('module_kind', ''))
                                     for kind in surface.get('armor_types', [])]
    return result


def migrate_hit_categories(surfaces, overrides=None):
    """Deep-copy caches; explicit face category wins over native module defaults.

    Overrides: {surface_id: {face_index: {armor_type, thickness}}}.
    A thickness-only override retains native defaults and resistance thickness.
    """
    result = deepcopy(list(surfaces or []))
    overrides = overrides or {}
    for surface in result:
        default = classify_hit_surface(surface)
        surface.update({key: default[key] for key in ('category', 'module_kind', 'classification_source')})
        count = len(surface.get('indices', surface.get('armor_types', [])))
        types = list(surface.get('armor_types', ['armor'] * count))
        if len(types) != count:
            raise ValueError('armor_types length must match triangle count')
        face_overrides = overrides.get(surface.get('id'), {})
        final_types = []
        for face, value in enumerate(types):
            edit = face_overrides.get(str(face), face_overrides.get(face, {}))
            edit = edit if isinstance(edit, dict) else {}
            explicit = _category(edit.get('armor_type', edit.get('category')))
            kind = _category(value) or 'armor'
            if explicit:
                kind = explicit
            elif kind == 'armor':
                kind = default['category']
            final_types.append(kind)
            if 'thickness' in edit and 'thickness' in surface:
                surface['thickness'][face] = deepcopy(edit['thickness'])
        surface['armor_types'] = final_types
        surface['face_behaviors'] = [hit_behavior(kind, surface.get('module_kind', ''))
                                    for kind in final_types]
    return result
