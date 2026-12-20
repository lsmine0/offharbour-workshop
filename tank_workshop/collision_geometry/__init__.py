"""Reusable SDK20200200 TAG0 collision geometry backend.

Public memory-only API::

    result = build_component(template_bytes, role, positions, indices, face_intents,
        native_template=role_native_bytes,
        compound_input={'raw': prepared_bytes, 'shape_item': compound_item})
    # result: raw bytes, armor dict, primary_keys, JSON-serializable manifest
    report = validate_component(result['raw'], role=role,
        expected_positions=positions, expected_indices=indices,
        face_intents=face_intents, manifest=result['manifest'],
        native_template=role_native_bytes)

Prepared compound bytes must be an explicit compact three-branch geometry input
matching the same component-local collision surface, with identical TYPE tables
to the structure template. No archived artifact imports, game/project reads,
file discovery, sys.path modification, installation, or script execution occur.
New collision topology is generated from the arrays; the structure template is
not a substitute for any new shape. Physics/trigger clone only the explicitly
provided exact-solid graph and rebuild compound bounds/SIMD caches. Full convex
decomposition, TYPE-table union, constraints, nonidentity instances, arbitrary
SDK variants, server synchronization, and runtime certification are outside this
adapter's supported input ABI. Failures raise CollisionGeometryError with code.

Face intent dictionaries preserve provenance and millimetres. 'armor' outputs
vehicleDamageFactor=1; 'spaced'/'spaced_armor' output 0. 'special_module' requires
an actually present native_key and retains its native body/Info kind bytes;
module damage probability/HP semantics remain native/common XML inheritance.
"""
from .tagfile import CollisionGeometryError, compact_tagfile
from .codec import geometry_digest, mesh_from_obj
from .validation import validate_component
from .builder import build_component, build_components, build_component_from_obj

__all__ = ['CollisionGeometryError','build_component','build_components','build_component_from_obj',
           'validate_component','compact_tagfile','geometry_digest','mesh_from_obj']
