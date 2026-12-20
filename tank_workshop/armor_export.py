"""Keep project-only collision edits from disappearing during vehicle export."""

def armor_change_count(scene):
    overrides=scene.settings.get('armor_design',{}).get('overrides',{})
    return sum(len(faces) for faces in overrides.values() if isinstance(faces,dict))


def ensure_armor_exportable(scene):
    changes=armor_change_count(scene)
    imported=any(surface.get('provenance')=='collision_obj' for surface in scene.settings.get('armor_surfaces',[]))
    native_enabled=scene.settings.get('armor_native_enabled') is True
    native_only=bool(scene.settings.get('armor_surfaces')) and all(s.get('provenance')=='havok' for s in scene.settings['armor_surfaces'])
    if imported and scene.settings.get('collision_geometry_recipe'):
        # The complete writer verifies the recipe's exact component-local
        # geometry digest and all three branches before committing any files.
        return
    if native_enabled and native_only and not imported:
        # The native exporter subsequently verifies complete region edits, source
        # instances and both collision paths; it must fail rather than fall back.
        from .armor_editor import normalize_surfaces
        normalize_surfaces(scene.settings['armor_surfaces'])
        return
    if changes or imported:
        raise ValueError('Collision OBJ or armor edits without bound native collision are only saved in the project (per-face edits %d); bind native collision parts or complete three-branch physics inputs before export.'%changes)
