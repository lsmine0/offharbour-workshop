"""Transactional native collision preparation; no filesystem writes or installation."""
from copy import deepcopy
from pathlib import PurePosixPath
import hashlib
import re
import xml.etree.ElementTree as ET
import numpy as np
from .havok_mesh import _collision_instances, _part_identity, collision_reference, decode_havok_mesh
from .havok_transform import transform_havok
from .hit_categories import classify_hit_surface

ROLES = ('chassis', 'hull', 'turret', 'gun')
NATION_DIR = dict(ussr='russian', germany='german', usa='american', china='chinese',
                  france='french', uk='british', japan='japanese', czech='czech',
                  sweden='swedish', poland='polish', italy='italian')


class NativeArmorExportError(ValueError):
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


class NativeRegionConflict(ValueError):
    """One native armor key cannot carry several thickness/category values.

    A native `armor/KEY` is bound to exactly one Havok body, so it takes one
    thickness for its whole area. Conflicting face values are reported with the
    face counts per value; the GUI resolves them by forcing one value for the
    region and retrying the export.
    """

    def __init__(self, role, armor_key, counts):
        self.role = role
        self.armor_key = armor_key
        self.values = sorted(
            ({'thickness': thickness, 'category': category, 'faces': faces}
             for (thickness, category), faces in counts.items()),
            key=lambda row: (-row['faces'], row['thickness']))
        super().__init__('native region split required: conflicting thickness/category inside armor/'
                         + armor_key)

    def as_dicts(self):
        return [dict(row, role=self.role, armor_key=self.armor_key) for row in self.values]


def _replace(parent, tag, replacement):
    old = parent.findall(tag)
    at = list(parent).index(old[0]) if old else len(parent)
    for element in old:
        parent.remove(element)
    if replacement is not None:
        parent.insert(at, deepcopy(replacement))


def _merged(base, local):
    if base is None:
        return deepcopy(local)
    result = deepcopy(base)
    if local is not None:
        if (local.text or '').strip() and local.text.strip() != 'shared':
            result.text = local.text
        result.attrib.update(local.attrib)
        for child in local:
            _replace(result, child.tag, _merged(result.find(child.tag), child))
    return result


def _common_region(sources, key):
    common = sources.xml('scripts/item_defs/vehicles/common/vehicle.xml')
    # Native defaults are materials/KEY, whereas components use armor/KEY.
    return next((entry.find(key) for tag in ('materials', 'armor')
                 for entry in common.iter(tag) if entry.find(key) is not None), None)


def _native_kind(sources, body, role, region):
    from .hit_categories import _NATIVE_MODULES
    # Component-wide blue defaults belong to the editor. They do not prove a
    # native material/device binding exists in the source collision file.
    kind = ('special_module' if (role,body.get('shape_name')) in _NATIVE_MODULES else 'armor')
    if kind == 'special_module' or region.find('extra') is not None:
        return 'special_module'
    try:
        defaults = _common_region(sources, body['armor_key'])
    except (OSError, KeyError, ValueError):
        defaults = None
    if defaults is not None and (defaults.find('extra') is not None or
            (defaults.findtext('damageKind') or defaults.findtext('itemDamageKind') or '').strip() == 'device'):
        return 'special_module'
    return kind



def _source_component(sources, part, turret_label=None):
    prefix = 'scripts/item_defs/vehicles/%s/' % part['nation']
    root = sources.xml(prefix + part['vehicle'] + '.xml')
    role, label = part['role'], part.get('label', '')
    preferred = None
    if role == 'gun' and turret_label:
        preferred = root.find('turrets0/%s/guns/%s' % (turret_label, label))
    if role == 'hull':
        local = root.find('hull')
    elif role == 'chassis':
        local = root.find('chassis/' + label)
    elif role == 'turret':
        local = root.find('turrets0/' + label)
    else:
        candidates = [n for holder in root.iter('guns') for n in holder if n.tag == label]
        model = part.get('model')
        matching_model = [n for n in candidates if model and n.findtext('models/undamaged') == model]
        if preferred is not None and (not matching_model or preferred in matching_model):
            local = preferred
        else:
            candidates = matching_model or candidates
            if candidates and any(ET.tostring(n) != ET.tostring(candidates[0]) for n in candidates[1:]):
                raise ValueError('ambiguous source gun overrides: ' + label)
            local = candidates[0] if candidates else None
    base = None
    if role != 'hull' and (local is None or (local.text or '').strip() == 'shared'):
        registry = sources.xml(prefix + 'components/' +
                               dict(chassis='chassis', turret='turrets', gun='guns')[role] + '.xml', True)
        base = registry.find('shared/' + label)
        if base is None:
            raise ValueError('missing shared source component: ' + label)
    component = _merged(base, local)
    if component is None:
        raise ValueError('missing source component: ' + role + '/' + label)
    return component


def _targets(vehicle):
    chassis, turrets = vehicle.find('chassis'), vehicle.find('turrets0')
    turret = turrets[0] if turrets is not None and len(turrets) else None
    guns = turret.find('guns') if turret is not None else None
    if guns is None:
        guns = vehicle.find('guns')
    if any(holder is not None and len(holder) != 1 for holder in (chassis, turrets, guns)):
        raise ValueError('selected target component must be unique; trim/select chassis, turret and gun before native preparation')
    return dict(hull=vehicle.find('hull'),
                chassis=chassis[0] if chassis is not None and len(chassis) else None,
                turret=turret, gun=guns[0] if guns is not None and len(guns) else None)


def _owner(scene, uid):
    seen = set()
    while uid in scene.nodes:
        if uid in seen:
            raise ValueError('component ownership cycle')
        seen.add(uid)
        node = scene.nodes[uid]
        if node.role in ROLES:
            return node
        uid = node.parent
    return None


def _origin(scene, role, inst, plan):
    owners = {_owner(scene, uid).uuid for uid in inst['nodes'] if _owner(scene, uid) is not None}
    if len(owners) > 1:
        raise ValueError('one physical instance belongs to multiple component roots: ' + role)
    owner = scene.nodes[next(iter(owners))] if owners else None
    if owner is not None and owner.role != role:
        raise ValueError('source role/actual component owner mismatch: ' + role + '/' + owner.role)
    roots = (plan or {}).get('roots', {})
    root = roots.get(role)
    if role == 'turret':
        root = (plan or {}).get('main_turret') or next(iter(roots.get('turrets', [])), None)
    if role == 'gun':
        barrels = (plan or {}).get('barrels', [])
        root = barrels[0].get('gun') if barrels else root
    if root is not None and owner is not None and root != owner.uuid:
        raise ValueError('collision belongs to a non-selected component root: ' + role)
    root = root or (owner.uuid if owner is not None else None)
    origins = (plan or {}).get('origins', {})
    if root in origins:
        value = origins[root]
    elif role in origins:
        value = origins[role]
    elif root is not None:
        value = scene.world_matrix(root)[:3, 3]
    else:
        value = scene.settings.get('native_mounts', {}).get(role, [0, 0, 0])
    value = np.asarray(value, dtype=float)
    if value.shape != (3,) or not np.isfinite(value).all():
        raise ValueError('invalid component origin: ' + role)
    return value


def _havok_reference(model):
    # Explicit hitTester model is a logical prefix, not a required disk file.
    model = str(model).strip().replace('\\', '/')
    path = PurePosixPath(model)
    if not model or path.is_absolute() or '..' in path.parts or ':' in model:
        raise ValueError('invalid hitTester resource path: ' + model)
    if path.suffix.lower() not in ('.model', '.havok'):
        raise ValueError('unsupported hitTester resource suffix: ' + model)
    return str(path.with_suffix('.havok'))


def _write(raw, scale, translation):
    result, report = transform_havok(raw, scale, translation.tolist())
    if not report.get('exportable') or not report.get('collision_coverage_complete'):
        error = ValueError('writer did not prove complete collision coverage')
        error.report = report
        raise error
    return bytes(result), report


def _category_change(sources, element, key, before, after, explicit=False, warnings=None):
    warnings = warnings if warnings is not None else []
    if after == 'special_module' and before != 'special_module':
        # Real device bindings need native extra/damageKind data. The exported
        # effect of "no vehicle HP damage" is exactly vehicleDamageFactor=0.
        warnings.append('%s: external module has no native device binding, exported as no-damage spaced armor.' % key)
        after = 'spaced'
    if before == after and (not explicit or after == 'special_module'):
        return after
    if after not in ('armor', 'spaced') or before == 'special_module' or element.find('extra') is not None:
        raise ValueError('native module binding is required; preserve native kind or split/rebind region: ' + key)
    if any((element.findtext(tag) or '').strip() for tag in ('damageKind', 'itemDamageKind')):
        raise ValueError('damageKind semantics require an explicit native binding: ' + key)
    defaults = _common_region(sources, key)
    if defaults is None or defaults.findtext('vehicleDamageFactor') is None:
        raise ValueError('common armor damage semantics are unverified: ' + key)
    if any(defaults.find(tag) is not None for tag in ('extra', 'damageKind', 'itemDamageKind')):
        raise ValueError('common region has module damage semantics: ' + key)
    factor = element.find('vehicleDamageFactor')
    if factor is None:
        factor = ET.SubElement(element, 'vehicleDamageFactor')
    factor.text = '1' if after == 'armor' else '0'
    return after


def _apply_overrides(scene, sources, instances, components, raws, audit, warnings=None, collision_sources=None):
    warnings = warnings if warnings is not None else []
    overrides = {sid: faces for sid, faces in scene.settings.get('armor_design', {}).get('overrides', {}).items() if faces}
    if not overrides:
        return
    surfaces = {s.get('id'): s for s in scene.settings.get('armor_surfaces', [])}
    groups, decoded, category_edits = {}, {}, {}
    for sid, faces in overrides.items():
        surface = surfaces.get(sid)
        if surface is None or surface.get('provenance') != 'havok':
            raise ValueError('armor edit has no native collision surface: ' + str(sid))
        role = surface.get('role') or (surface.get('source_part') or {}).get('role')
        inst = instances.get(role)
        if inst is None or _part_identity(surface.get('source_part') or {}) != _part_identity(inst['part']) or surface.get('instance_id') != inst['instance_id']:
            raise ValueError('armor edit source/instance no longer matches assembly: ' + str(sid))
        if role not in decoded:
            source = (collision_sources or {}).get(role, {})
            result = decode_havok_mesh(raws[role], source.get('client_source', ''))
            rows = source.get('client_writer', {}).get('collision_bodies')
            def identity(row):
                return row.get('body_item'), row.get('body_ordinal')

            expected = {identity(row) for row in rows} if rows else None
            errors = [error for error in result.get('errors', [])
                      if expected is None or None in identity(error) or identity(error) in expected]
            meshes = [mesh for mesh in result['meshes']
                      if expected is None or identity(mesh) in expected]
            missing = expected - {identity(mesh) for mesh in meshes} if expected else set()
            if errors or missing:
                detail = '; '.join('%s: %s' % (e.get('shape_name', '?'), e.get('error', '?')) for e in errors)
                if not detail:
                    detail = 'missing collision bodies: ' + repr(sorted(missing))
                raise ValueError('source collision decode incomplete for armor edits: %s (%s): %s' %
                                 (role, source.get('client_source', 'unknown resource'), detail))
            decoded[role] = meshes
        body = next((m for m in decoded[role] if m['body_item'] == surface.get('body_item') and m['body_ordinal'] == surface.get('body_ordinal')), None)
        if body is None or not np.array_equal(body['indices'], surface.get('indices')) or not np.array_equal(body['positions'], surface.get('positions')):
            raise ValueError('armor edit collision topology is stale: ' + str(sid))
        key = body.get('armor_key')
        region = components[role].find('armor/' + key) if key else None
        if region is None:
            raise ValueError('native armor region missing from source XML: ' + str(key))
        try:
            old = float(region.text)
        except (TypeError, ValueError) as exc:
            raise ValueError('native region has unknown thickness: ' + key) from exc
        native_kind = _native_kind(sources, body, role, region)
        for index, edit in faces.items():
            face = int(index)
            if str(face) != str(index) or not 0 <= face < len(body['indices']) or not isinstance(edit, dict):
                raise ValueError('invalid native face override: ' + str(index))
            if set(edit) - {'thickness', 'armor_type', 'category'}:
                raise ValueError('unsupported native face override fields')
            thickness = float(edit.get('thickness', old))
            category = edit.get('armor_type', edit.get('category', native_kind))
            if 'armor_type' in edit or 'category' in edit:
                category_edits.setdefault((role, key), set()).add((body['body_item'], body['body_ordinal'], face))
            if not np.isfinite(thickness) or thickness < 0 or category not in ('armor', 'spaced', 'special_module'):
                raise ValueError('invalid native armor thickness/category')
            group = groups.setdefault((role, key), {})
            identity = (body['body_item'], body['body_ordinal'], face)
            if identity in group and group[identity] != (thickness, category):
                raise ValueError('conflicting native region edits: ' + key)
            group[identity] = (thickness, category)
    for (role, key), edits in groups.items():
        region = components[role].find('armor/' + key)
        old, values, kinds, counts = float(region.text), set(), set(), {}
        for body in decoded[role]:
            if body.get('armor_key') == key:
                kind = _native_kind(sources, body, role, region)
                kinds.add(kind)
                for face in range(len(body['indices'])):
                    pair = edits.get((body['body_item'], body['body_ordinal'], face), (old, kind))
                    values.add(pair)
                    counts[pair] = counts.get(pair, 0) + 1
        scope, expanded = 'entire_native_region', None
        if len(values) != 1:
            # A native armor/KEY is one thickness for its whole area. Exporting a
            # plate-level value therefore expands that value to the whole area.
            edited = {(t, c) for edit in edits.values() for t, c in [edit]}
            if len(edited) != 1:
                forced = (scene.settings.get('armor_native_region_uniform') or {}).get(role + '/' + key)
                if forced is None:
                    raise NativeRegionConflict(role, key, counts)
                thickness = float(forced)
                categories = {category for _, category in values}
                category = (categories.pop() if len(categories) == 1
                            else max(counts, key=lambda pair: counts[pair])[1])
                edited = {(thickness, category)}
                scope = 'region_forced_uniform'
                warnings.append(
                    '%s/%s region has %d kinds of thickness, exported with unified value %s mm (native one armor piece can only have one thickness).'
                    % (role, key, len(values), format(thickness, '.12g')))
                expanded = {'armor_key': key, 'role': role, 'before': old, 'after': thickness,
                            'triangles': sum(counts.values()),
                            'replaced_values': [{'thickness': t, 'category': c, 'faces': n}
                                                for (t, c), n in counts.items()]}
            thickness, category = edited.pop()
            if scene.settings.get('armor_native_strict_regions') is True and scope != 'region_forced_uniform':
                raise ValueError('native region split required: all triangles sharing armor/%s must have one thickness/category' % key)
            if scope != 'region_forced_uniform':
                scope = 'region_expanded_from_plate_edit'
                expanded = {'armor_key': key, 'role': role, 'before': old, 'after': thickness,
                            'triangles': sum(len(b['indices']) for b in decoded[role] if b.get('armor_key') == key)}
                warnings.append(
                    '%s/%s whole block exported at %s mm (native one armor piece can only have one thickness); affects %d triangle faces.'
                    % (role, key, format(thickness, '.12g'), expanded['triangles']))
        else:
            thickness, category = values.pop()
        if len(kinds) != 1:
            raise ValueError('native region has mixed module bindings: ' + key)
        total = sum(len(b['indices']) for b in decoded[role] if b.get('armor_key') == key)
        if (role, key) in category_edits and len(category_edits[role, key]) != total:
            if category != kinds.__iter__().__next__() and scene.settings.get('armor_native_strict_regions') is True:
                raise ValueError('native region split required: category override must cover every triangle of armor/' + key)
            partial_category = category
        requested = category
        category = _category_change(sources, region, key, kinds.pop(), category, (role, key) in category_edits, warnings) or category
        if category != requested or locals().get('partial_category'):
            warnings.append('%s/%s whole block exported as "%s" (native one armor piece can only have one class).' % (role, key, category))
            partial_category = None
        if thickness != old:
            region.text = format(thickness, '.12g')
        audit.append(dict(role=role, armor_key=key, thickness=thickness, category=category, scope=scope,
                          **({'expanded': expanded} if expanded else {})))


def prepare_native_armor(scene, sources, nation, name, vehicle, plan=None):
    """Prepare bytes and deep-copied XML; failure raises with a blocked report.

    No opt-in is a strict no-op: no XML copy, discovery, reads or writer calls.
    The caller commits vehicle_xml and private_files only after success.
    """
    if (scene.settings.get('collision_geometry_recipe') and
            any(s.get('provenance') == 'collision_obj' for s in scene.settings.get('armor_surfaces', []))):
        from .collision_workflow import prepare_complete_collision
        return prepare_complete_collision(scene, sources, nation, name, vehicle)
    enabled = scene.settings.get('armor_native_enabled') is True
    report = dict(enabled=enabled, exportable=True, private_files={}, vehicle_xml=vehicle,
                  sources=[], blocked_reasons=[], runtime_verified=False, full_resource_scaled=False,
                  game_tested=False, server_physics_synchronized=False, armor_changes=[])
    if not enabled:
        report['status'] = 'disabled'
        return report
    # armor_native_enabled means the caller asked for private native armor output
    # (rebind + face edits). The armor stage only sets it when face edits exist.
    overrides = {sid: faces for sid, faces in scene.settings.get('armor_design', {}).get('overrides', {}).items() if faces}
    report.update(exportable=False, vehicle_xml=None)
    candidate, staged = deepcopy(vehicle), {}
    try:
        if nation not in NATION_DIR or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name):
            raise ValueError('invalid private vehicle nation/name')
        if any(s.get('provenance') == 'collision_obj' for s in scene.settings.get('armor_surfaces', [])):
            raise ValueError('imported collision geometry requires a topology writer; native resources cannot represent collision_obj')
        collected, rejected = _collision_instances(scene)
        if rejected:
            report['sources'].extend(rejected)
            raise ValueError('source collision instance resolution failed: ' + '; '.join(r['error'] for r in rejected))
        grouped = {}
        for inst in collected:
            role = inst['part'].get('role')
            if role not in ROLES:
                raise ValueError('unsupported collision component role: ' + str(role))
            grouped.setdefault(role, []).append(inst)
        # A vehicle XML carries one hitTester per component, so copies of the same
        # role share one physical collision profile. Use the instance that owns the
        # armor edits; other copies are visual duplicates.
        edited_instances = {str(surface.get('instance_id')) for sid in overrides
                            for surface in scene.settings.get('armor_surfaces', [])
                            if surface.get('id') == sid}
        instances, collapsed = {}, {}
        for role, group in grouped.items():
            chosen = next((i for i in group if i['instance_id'] in edited_instances), group[0])
            instances[role] = chosen
            if len(group) > 1:
                collapsed[role] = dict(chosen=chosen['instance_id'],
                                       shared=[i['instance_id'] for i in group],
                                       note='Single vehicle XML has only one hitTester per part; other copies share that collision outline.')
        if collapsed:
            report['collapsed_instances'] = collapsed
        hidden = [n for n in scene.nodes.values() if n.role == 'turret' and n.settings.get('hidden_turret')]
        visible_turrets = [n for n in scene.nodes.values() if n.mesh_id and
                           (owner := _owner(scene, n.uuid)) is not None and owner.role == 'turret']
        hidden_only = bool(hidden) and not visible_turrets and 'turret' not in instances
        missing = set(ROLES) - set(instances) - ({'turret'} if hidden_only else set())
        if missing:
            raise ValueError('missing native collision source roles: ' + ', '.join(sorted(missing)))
        targets, components, raws = _targets(candidate), {}, {}
        for role, inst in instances.items():
            if targets[role] is None:
                raise ValueError('missing selected target component: ' + role)
            turret_label = (instances.get('turret') or {}).get('part', {}).get('label')
            component = _source_component(sources, inst['part'], turret_label)
            if component.find('armor') is None:
                raise ValueError('source component has no armor map: ' + role)
            components[role] = component
            matrix = np.asarray(inst['matrix'], dtype=float)
            scale = float(matrix[0, 0])
            if not np.allclose(matrix[3], [0, 0, 0, 1], rtol=0, atol=1e-7) or scale <= 0 or not np.allclose(matrix[:3, :3], np.eye(3)*scale, rtol=0, atol=1e-7):
                raise ValueError('unsupported TRS: positive uniform scale and translation only; rotation/shear/reflection requires collision writer: ' + role)
            translation = matrix[:3, 3] - _origin(scene, role, inst, plan)
            identity = abs(scale-1) <= 1e-10 and np.allclose(translation, 0, rtol=0, atol=1e-10)
            hit = component.find('hitTester')
            explicit = hit.findtext('collisionModelClient') if hit is not None else None
            reference = _havok_reference(explicit) if explicit and explicit.strip() else collision_reference(inst['part']['model'])
            audit = dict(role=role, source_part=deepcopy(inst['part']), instance_id=inst['instance_id'],
                         nodes=list(inst['nodes']), transform_source=inst['transform_source'],
                         instance_world_matrix=matrix.tolist(), scale=scale, translation=translation.tolist(),
                         client_source=reference, client_reference_method='explicit_hitTester' if explicit else 'visual_sibling',
                         runtime_verified=False, full_resource_scaled=False,
                         native_body_names_kinds_flags='preserved; HKBodyFlagsData/material IDs unchanged', server_not_transformed=True)
            report['sources'].append(audit)
            raw, origin = sources.read(reference)
            raws[role] = bytes(raw)
            audit.update(client_origin=str(origin), client_sha256=hashlib.sha256(raw).hexdigest())
            transformed, writer = _write(raw, scale, translation)
            audit['client_writer'] = writer
            prefix = 'vehicles/%s/%s/' % (NATION_DIR[nation], name)
            client_model = prefix + 'collision_client/' + role + '.model'
            staged[str(PurePosixPath(client_model).with_suffix('.havok'))] = transformed
            if hit is None:
                hit = ET.SubElement(component, 'hitTester')
            _replace(hit, 'collisionModelClient', ET.Element('collisionModelClient'))
            hit.find('collisionModelClient').text = client_model
            server = hit.findtext('collisionModelServer')
            if not server or not server.strip():
                raise ValueError('missing explicit source server collision reference: ' + role)
            if identity:
                audit['server_policy'] = 'explicit_source_reference_retained_identity'
            else:
                try:
                    server_ref = _havok_reference(server)
                    server_raw, server_origin = sources.read(server_ref)
                    server_bytes, server_writer = _write(server_raw, scale, translation)
                except (ValueError, OSError, KeyError) as exc:
                    audit['server_error'] = str(exc)
                    if hasattr(exc, 'report'):
                        audit['server_writer'] = exc.report
                    if scene.settings.get('armor_native_strict_server') is True:
                        raise ValueError('server_not_transformed: source server Havok required by strict mode: ' + role) from exc
                    # This client ships collision_client Havok only; server WGBsp
                    # physics keeps the source reference. Report it, do not pretend.
                    audit.update(server_policy='client_collision_transformed_server_source_retained',
                                 server_not_transformed=True)
                    report.setdefault('warnings', []).append(
                        'Server-side collision keeps source reference (not synchronized scale): this client has only collision_client Havok.' + role)
                else:
                    server_model = prefix + 'collision/' + role + '.model'
                    staged[str(PurePosixPath(server_model).with_suffix('.havok'))] = server_bytes
                    hit.find('collisionModelServer').text = server_model
                    audit.update(server_not_transformed=False, server_policy='private_complete_collision_transform',
                                 server_source=server_ref, server_origin=str(server_origin), server_writer=server_writer)
        report.setdefault('warnings', [])
        _apply_overrides(scene, sources, instances, components, raws, report['armor_changes'],
                         report['warnings'], {entry['role']: entry for entry in report['sources']})
        # A GUI role default is not a newly created native device binding. Never
        # publish an unchanged HP plate while showing it as a blue no-HP module.
        overridden = {(sid, int(face)) for sid, faces in
                      scene.settings.get('armor_design', {}).get('overrides', {}).items()
                      for face in faces}
        default_bodies={}
        unbound=[]
        for surface in scene.settings.get('armor_surfaces',[]):
            if surface.get('provenance')!='havok' or 'special_module' not in surface.get('armor_types',[]):continue
            if all((surface.get('id'), face) in overridden
                   for face, kind in enumerate(surface['armor_types']) if kind == 'special_module'):
                # Explicit per-face edits go through the region/category rewrite.
                continue
            role=surface.get('role') or (surface.get('source_part') or {}).get('role')
            inst=instances.get(role)
            if inst is None or surface.get('instance_id')!=inst['instance_id']:continue
            if role not in default_bodies:default_bodies[role]=decode_havok_mesh(raws[role])['meshes']
            body=next((m for m in default_bodies[role] if m['body_item']==surface.get('body_item') and m['body_ordinal']==surface.get('body_ordinal')),None)
            if body is None:
                unbound.append({'role':role,'surface':surface.get('id'),'armor_key':None,
                                'reason':'stale_collision_body'})
                continue
            key=body.get('armor_key');region=components[role].find('armor/'+key) if key else None
            if region is None or _native_kind(sources,body,role,region)!='special_module':
                # An unpainted GUI default is not a native device binding. Drop the
                # claim for the export instead of publishing a blue plate that the
                # game will damage as plain armor.
                unbound.append({'role':role,'surface':surface.get('id'),'armor_key':key,
                                'reason':'no_native_module_binding'})
        if unbound:
            report['unbound_default_modules']=unbound
            names='；'.join('%s/%s（%s）' % (row['role'],row['armor_key'] or '?',row['reason'])
                           for row in unbound[:6])
            report['warnings'].append(
                'The following faces are marked external modules on the armor page, but the source collision has no native module binding, treated as normal armor: '+names+(
                    ' etc. %d places' % len(unbound) if len(unbound)>6 else '')+
                'To truly make an external module, specify the module class face by face on the armor page, or use a collision with native module bodies.')
        for role, component in components.items():
            _replace(targets[role], 'armor', component.find('armor'))
            _replace(targets[role], 'hitTester', component.find('hitTester'))
        if hidden_only:
            if targets['turret'] is None:
                raise ValueError('hidden turret target component missing')
            _replace(targets['turret'], 'hitTester', None)
            report['hidden_turret'] = 'no visible body; host turret hitTester removed'
        report.update(exportable=True, status='prepared', private_files=staged, vehicle_xml=candidate)
        report['warnings'] = report.get('warnings', []) + [
            'Only rewrites the collision branch; native physics/trigger branches and body flags are kept.',
            'Runtime load and complete server-side physics acceptance still unverified.']
        return report
    except NativeRegionConflict as exc:
        # Keep the type so the caller can resolve it and retry the export.
        report.update(status='blocked', exportable=False, private_files={}, vehicle_xml=None,
                      blocked_reasons=[str(exc)], region_conflicts=[exc.as_dicts()])
        raise
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        report.update(status='blocked', exportable=False, private_files={}, vehicle_xml=None, blocked_reasons=[str(exc)])
        if hasattr(exc, 'report'):
            report['writer_error'] = exc.report
        raise NativeArmorExportError(str(exc), report) from exc
