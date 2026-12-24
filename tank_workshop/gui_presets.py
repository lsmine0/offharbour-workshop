"""Versioned creation defaults, never vehicle-specific positions or scale values.

Existing explicit choices win. Applying the preset changes settings only; it
never imports geometry, moves a group, or substitutes the user's selected tank.
Export-side format, anchor and compatibility checks remain mandatory code gates.
"""
from copy import deepcopy

PRESET_ID = 'validated_native_tracks_v1'
PRESET_VERSION = 1
PRESET_LABEL = 'Verified native track and superstructure alignment preset v1'
POLICIES = {
    'physical_chassis': 'native_skin_positive_uniform_scale',
    'anchor': 'align_scene_preserve_wheels',
    'upper_body_offset_default': [0.0, 0.0, 0.0],
    'battle_coordinates': 'follow_garage_unless_explicit_override',
    'native_alpha': 'preserve_anm_r_and_source_alpha_reference',
    'source': 'native_packages_only',
    'delivery': 'mandatory_local_and_tap_compatibility_single_package',
    'geometry_normals': 'wot_biased_N_reversed_TB_preserved_v1',
}


def apply_gui_preset(scene):
    """Fill missing defaults; preserve old explicit choices and every node pose."""
    from .chassis_settings import default_physical_settings
    physical_added = default_physical_settings(scene)
    physical = scene.settings.get('physical_chassis')
    if isinstance(physical, dict):
        physical.setdefault('upper_body_offset', [0.0, 0.0, 0.0])
        physical.setdefault('anchor_policy', 'align_scene_preserve_wheels')
    scene.settings.setdefault('export_normal_sign', -1)
    scene.settings.setdefault('normal_conversion_rule', 'wot_N_only_v1')
    # These already encode the public override contract: a missing setting
    # follows garage. Do not delete a legacy or explicit separate override.
    materials_filled = 0
    for node in scene.nodes.values():
        st = node.settings
        if not (st.get('source_model') or st.get('source_part') or st.get('native_part_ref')):
            continue
        cfg = st.get('material_settings')
        if isinstance(cfg, dict):
            before = dict(cfg)
            cfg.setdefault('texture_origin', 'd3d_top_left')
            if cfg.get('normal_encoding') == 'anm':
                cfg.setdefault('alpha_clip_source', 'normal_r')
            if cfg != before:
                materials_filled += 1
    entry = scene.settings.setdefault('gui_presets', {}).setdefault(PRESET_ID, {
        'version': PRESET_VERSION, 'label': PRESET_LABEL, 'policies': deepcopy(POLICIES)})
    return {'preset': PRESET_ID, 'version': entry['version'], 'label': PRESET_LABEL,
            'physical_default_added': physical_added, 'material_defaults_added': materials_filled,
            'explicit_settings_preserved': True, 'geometry_and_pose_modified': False}


def preset_status(scene):
    active = PRESET_ID in (scene.settings.get('gui_presets') or {})
    prefix = 'Current preset: ' + PRESET_LABEL if active else 'Old project: apply verified preset to fill defaults'
    return prefix + '\nNo fixed height or scale is preset; align V to the current hull assembly origin and keep wheel system world positions. Existing manual settings are kept.'
