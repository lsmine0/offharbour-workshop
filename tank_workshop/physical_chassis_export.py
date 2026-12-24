"""Scene-bound native physical chassis export; no GUI/client/deployment writes."""
from __future__ import annotations
from copy import deepcopy
import hashlib
from pathlib import Path, PurePosixPath
import re
import xml.etree.ElementTree as ET
import numpy as np
from .chassis_fragment import merge_chassis_fragment
from .scaled_chassis import ResourceSources, build_scaled_chassis, LosslessXML, MERGE_FIELDS

NATION_DIR = {'ussr':'russian', 'germany':'german', 'usa':'american', 'china':'chinese',
              'france':'french', 'uk':'british', 'japan':'japanese', 'czech':'czech',
              'sweden':'swedish', 'poland':'polish', 'italy':'italian'}

class PhysicalChassisError(ValueError):
    """Visible actionable failure, never a silent fallback to static."""
    def __init__(self, reason):
        self.report = {'enabled':True, 'physical':False, 'runtime_validated':False,
                       'status':'blocked', 'block_reasons':[reason],
                       'required_action':'Re-export after adjusting chassis instance/source part/transform parameters, or explicitly disable physical_chassis.enabled.'}
        super().__init__(reason + '；' + self.report['required_action'])

def _fail(reason):
    raise PhysicalChassisError(reason)

def _vector(value, label):
    try:
        out = np.asarray(value, dtype=float)
    except (TypeError, ValueError):
        _fail(label + 'Requires three finite coordinates')
    if out.shape != (3,) or not np.isfinite(out).all():
        _fail(label + 'Requires three finite coordinates')
    return out

def _identity(part):
    return tuple(part.get(k) for k in ('nation', 'vehicle', 'role', 'label', 'model'))

def resolve_physical_chassis(scene):
    """Preflight before the scene exporter creates resources or an output directory."""
    cfg = scene.settings.get('physical_chassis')
    if cfg is None:
        return None
    if not isinstance(cfg, dict) or not isinstance(cfg.get('enabled'), bool):
        _fail('physical_chassis.enabled requires an explicit boolean value')
    if not cfg['enabled']:
        return {'enabled':False, 'physical':False, 'runtime_validated':False, 'status':'explicit_static'}
    candidates = []
    for node in scene.nodes.values():
        st = node.settings
        part = st.get('source_part') or st.get('native_part_ref')
        role = (part.get('role') if isinstance(part, dict) else None) or st.get('source_role') or st.get('assembly_role')
        if role == 'chassis':
            candidates.append((node, part))
    instances = [i for i in scene.settings.get('assembly_instances', []) if i.get('role') == 'chassis']
    ignored = []
    if candidates:
        groups = {}
        for node, part in candidates:
            iid = node.settings.get('instance_id')
            if iid:
                key = ('instance', str(iid))
            else:
                # import_part() ("Add parts", not the wizard) never sets
                # instance_id, so every material sub-mesh node would get its
                # own group.  Sub-meshes of one chassis share a source part
                # and a world matrix; independent chassis placed separately
                # differ in one of those, so group by both instead.
                try:
                    m = np.asarray(scene.world_matrix(node.uuid), dtype=float)
                    wkey = tuple(m.ravel().tolist()) if m.shape == (4, 4) and np.isfinite(m).all() else None
                except Exception:
                    wkey = None
                key = ('part', _identity(part) if isinstance(part, dict) else None, wkey)
            groups.setdefault(key, []).append((node, part))
        # Multiple groups usually mean a leftover chassis (e.g. from loading
        # an existing project) alongside the one the user actually built.
        # Prefer the group matching physical_chassis.source_part, else the
        # most complete one (a real chassis import has several material
        # sub-mesh nodes; a stale leftover has just one).  Only a genuine
        # tie is ambiguous.
        ignored = []
        if len(groups) > 1:
            wanted = cfg.get('source_part')
            matches = [k for k, v in groups.items() if wanted and any(isinstance(p, dict) and _identity(p) == _identity(wanted) for _, p in v)]
            if len(matches) == 1:
                chosen = matches[0]
            else:
                best = max(len(v) for v in groups.values())
                leaders = [k for k, v in groups.items() if len(v) == best]
                if len(leaders) != 1:
                    detail = '; '.join('%s: %d node(s)' % (k, len(v)) for k, v in groups.items())
                    _fail('Physical path requires a unique native chassis instance; found %d group(s) (%s). Multiple independent chassis instances are not yet supported.' % (len(groups), detail))
                chosen = leaders[0]
            ignored = sorted(str(k) for k in groups if k != chosen)
        else:
            chosen = next(iter(groups))
        nodes = groups[chosen]
        # Report a plain string instance_id (the group key is a tuple now).
        iid = nodes[0][0].settings.get('instance_id') or None
        matrices = [np.asarray(scene.world_matrix(n.uuid), dtype=float) for n, _ in nodes]
        if any(m.shape != (4, 4) or not np.isfinite(m).all() for m in matrices):
            _fail('Chassis world_matrix requires a finite 4x4 matrix')
        matrix = matrices[0]
        if any(not np.allclose(m, matrix, atol=1e-7, rtol=1e-7) for m in matrices[1:]):
            _fail('Material sub-mesh transforms of the same chassis instance are inconsistent')
        parts = [p for _, p in nodes if isinstance(p, dict)]
        part = deepcopy(parts[0] if parts else cfg.get('source_part'))
        if parts and any(_identity(p) != _identity(part) for p in parts):
            _fail('Native source_part of the same chassis instance is inconsistent')
        for node, _ in nodes:
            model = node.settings.get('source_resource_model')
            if model and (not isinstance(part, dict) or model != part.get('model')):
                _fail('Chassis source_resource_model and source_part are inconsistent')
        transform_source = {'kind':'scene.world_matrix', 'nodes':[n.uuid for n, _ in nodes], 'instance_id':iid}
    else:
        if len(instances) != 1:
            _fail('Physical path requires a unique native chassis source node or assembly_instances record')
        inst = instances[0]
        part = deepcopy(inst.get('part') or cfg.get('source_part'))
        rotation = _vector(inst.get('rotation_deg', [0, 0, 0]), 'Chassis rotation_deg')
        if not np.allclose(rotation, 0, atol=1e-7, rtol=0):
            _fail('Physical chassis currently only supports no-rotation transforms')
        scale = _vector(inst.get('scale', [1, 1, 1]), 'Chassis scale')
        matrix = np.eye(4)
        matrix[:3, :3] = np.diag(scale)
        matrix[:3, 3] = _vector(inst.get('world_position', inst.get('position', [0, 0, 0])), 'Chassis translation')
        transform_source = {'kind':'assembly_instances.scale', 'instance_id':inst.get('instance_id')}
    if not isinstance(part, dict) or part.get('role') != 'chassis' or any(not part.get(k) for k in ('nation', 'vehicle', 'label', 'model')):
        _fail('Requires an actual native chassis source_part with nation/vehicle/role/label/model')
    selected = cfg.get('source_part')
    if selected and (not isinstance(selected, dict) or _identity(selected) != _identity(part)):
        _fail('physical_chassis.source_part is inconsistent with the actual scene chassis source')
    if part['nation'] not in NATION_DIR or any(not re.fullmatch(r'[A-Za-z0-9_-]+', str(part[k])) for k in ('vehicle', 'label')):
        _fail('Native chassis nation, vehicle or label is invalid')
    linear = matrix[:3, :3]
    s = float(linear[0, 0])
    if not np.allclose(matrix[3], [0, 0, 0, 1], atol=1e-7, rtol=0) or s <= 0 or not np.allclose(linear, np.eye(3)*s, atol=1e-7, rtol=1e-7):
        _fail('Physical chassis currently only supports positive uniform scale and translation; please remove rotation, non-uniform, mirror or shear')
    if 'scale' in cfg:
        try:
            requested = np.asarray(cfg['scale'], dtype=float)
        except (TypeError, ValueError):
            _fail('physical_chassis.scale needs to match the actual instance')
        if requested.shape not in ((), (3,)) or not np.isfinite(requested).all() or not np.allclose(requested, s, atol=1e-7, rtol=1e-7):
            _fail('physical_chassis.scale is inconsistent with the actual instance world scale')
    offset = _vector(cfg.get('upper_body_offset', [0, 0, 0]), 'upper_body_offset')
    return {'enabled':True, 'source_part':part, 'scale':s, 'translation':matrix[:3, 3].tolist(),
            'world_matrix':matrix.tolist(), 'scale_source':transform_source, 'upper_body_offset':offset.tolist(),
            **({'ignored_chassis': ignored} if ignored else {})}

def _shift(element, delta, changes, label):
    before = element.text or ''
    values = np.asarray([float(v) for v in before.split()])
    delta = np.asarray(delta)
    if not np.isfinite(values).all() or values.shape != delta.shape:
        _fail('Unconfirmed chassis coordinate layout: ' + label)
    element.text = ' '.join(format(v, '.12g') for v in values + delta)
    changes.append({'field':label, 'before':before, 'after':element.text, 'action':'translation'})

def _translate_generated(fragment, payloads, translation):
    """Translate chassis roots, track paths and absolute XML positions.

    Bone-local vertices/segment resources stay unchanged, preserving all skin bytes.
    Native track 2D positions are (longitudinal Z, vertical Y); plane offset is X.
    """
    t = np.asarray(translation, dtype=float)
    changes = []
    if not np.any(t):
        return changes
    chassis_models = {e.text.strip() for e in fragment.findall('models//undamaged') + fragment.findall('models//destroyed') + fragment.findall('models//exploded') if e.text}
    chassis_stems = {PurePosixPath(ref).stem for ref in chassis_models}
    for ref, raw in list(payloads.items()):
        if not ref.endswith(('.model', '.visual_processed', '.track')):
            continue
        is_chassis = PurePosixPath(ref).stem in chassis_stems
        if not is_chassis and not ref.endswith('.track'):
            continue
        doc = LosslessXML(raw)
        if ref.endswith('.visual_processed'):
            for root in doc.root.findall('node'):
                transform = root.find('transform')
                if transform is None:
                    _fail('Chassis visual root node is missing transform')
                row = transform.find('row3')
                if row is not None:
                    _shift(row, t, changes, ref + '/root/row3')
                else:
                    delta = np.zeros(12);delta[9:12] = t
                    _shift(transform, delta, changes, ref + '/root/transform')
        elif ref.endswith('.track'):
            def walk(element):
                local = element.tag.split('}')[-1]
                if local == 'node':
                    matrix = next((c for c in element if c.tag.split('}')[-1] == 'matrix'), None)
                    if matrix is None:
                        _fail('Track root node needs an explicit matrix layout')
                    delta = np.zeros(16);delta[[3, 7, 11]] = t
                    _shift(matrix, delta, changes, ref + '/root/matrix')
                    return
                for child in element:
                    walk(child)
            walk(doc.root)
        for box in ('boundingBox', 'visibilityBox'):
            for field in doc.root.findall(box + '/min') + doc.root.findall(box + '/max'):
                _shift(field, t, changes, ref + '/' + box + '/' + field.tag)
        edited = doc.serialize()
        LosslessXML(edited)
        payloads[ref] = edited
    for e in fragment.findall('wheels/wheel/wheelPos'):
        _shift(e, t, changes, 'chassis/wheels/wheel/wheelPos')
    for e in fragment.findall('.//point'):
        _shift(e, t, changes, 'chassis/point')
    for e in fragment.findall('.//physicalTracks/*/segmentsPlaneOffset'):
        _shift(e, [t[0]], changes, 'physicalTracks/segmentsPlaneOffset')
    for e in fragment.findall('.//physicalTracks/*/collisionHull//xStart'):
        _shift(e, [t[2]], changes, 'physicalTracks/collisionHull/xStart')
    for e in fragment.findall('.//physicalTracks/*/collisionHull//ySamples'):
        _shift(e, [t[1]]*len((e.text or '').split()), changes, 'physicalTracks/collisionHull/ySamples')
    for e in fragment.findall('.//physicalTracks/*/snapWheels/*/basePos'):
        _shift(e, t[[2, 1]], changes, 'physicalTracks/snapWheels/basePos')
    return changes

def apply_physical_chassis(scene, vehicle_xml, models, sources, name, resource_root, plan):
    """Build in work/native_physics; validate entire private set, then merge/copy."""
    request = resolve_physical_chassis(scene)
    if request is None:
        return {'enabled':False, 'physical':False, 'runtime_validated':False, 'status':'legacy_unchanged'}
    if not request['enabled']:
        return request
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name):
        _fail('Physical chassis private resource name is invalid')
    resource = Path(resource_root).resolve()
    export_root = resource.parent.parent
    work = export_root / 'work' / 'native_physics'
    if not work.resolve().is_relative_to(export_root):
        _fail('Physical chassis temp directory escapes this export root directory: ' + str(work))
    if work.exists():
        _fail('Physical chassis temp directory already exists; please choose a new export directory, existing files remain unchanged: ' + str(work))
    chassis = vehicle_xml.find('chassis')
    if chassis is None or len(chassis) != 1:
        _fail('Physical export requires one main chassis XML definition')
    part = request['source_part']
    current_parts = PurePosixPath(str(models.get('chassis', ''))).parts
    if len(current_parts) < 3 or current_parts[0] != 'vehicles' or current_parts[1] not in NATION_DIR.values():
        _fail('Target chassis model needs an explicit vehicles/<nationdir>/ path')
    prefix = 'vehicles/' + current_parts[1] + '/' + name + '/physical_chassis'
    packages = getattr(sources, 'packages', None)
    if isinstance(packages, (str, Path)):
        packages = sorted(Path(packages).glob('*.pkg'))
    elif packages is not None:
        packages = list(packages)
    if not packages:
        _fail('Native packages are required; cache is only for metadata')
    native_sources = ResourceSources(packages=packages, native_only=True)
    built = build_scaled_chassis(native_sources, part['nation'], part['vehicle'], part['label'], request['scale'], prefix, work, allowed_output_root=export_root)
    if built.get('status') != 'offline_candidate_built' or built.get('block_reasons') or not built.get('closure_verified'):
        _fail('Native physical chassis generation failed: ' + '; '.join(built.get('block_reasons') or ['Resource closure did not pass']))
    fragment = ET.fromstring(built['scaled_chassis_xml_bytes'])
    if any(child.tag not in MERGE_FIELDS for child in fragment):
        _fail('Chassis generation fragment exceeds MERGE_FIELDS')
    if (fragment.findtext('models/undamaged') or '').strip() != prefix + '/' + part['model']:
        _fail('Native chassis label model is inconsistent with the actual source_part')
    paths = built.get('private_paths', [])
    if not paths or len(paths) != len(set(p.casefold() for p in paths)):
        _fail('Chassis private resource manifest is empty or duplicate')
    payloads = {}
    for rel in paths:
        p = PurePosixPath(rel)
        if p.is_absolute() or '..' in p.parts or ':' in rel or str(p) != rel or not rel.startswith(prefix + '/'):
            _fail('Chassis private resource path out of bounds: ' + rel)
        src = work / 'res' / rel
        dest = resource / rel
        if src.is_symlink() or not src.resolve().is_relative_to(work / 'res') or not src.is_file() or dest.exists() or not dest.resolve().is_relative_to(resource):
            _fail('Chassis private resource missing, linked or target conflict: ' + rel)
        payloads[rel] = src.read_bytes()
    actual = {p.relative_to(work / 'res').as_posix() for p in (work / 'res').rglob('*') if p.is_file()}
    if actual != set(paths):
        _fail('Chassis generation directory inconsistent with private manifest')
    for entry in built.get('resources', []):
        if entry['private_resource'] not in payloads or hashlib.sha256(payloads[entry['private_resource']]).hexdigest() != entry['sha256']:
            _fail('Chassis generation resource hash inconsistent')
    plan_origins = plan.get('origins', {})
    chassis_id = plan.get('roots', {}).get('chassis')
    chassis_origin = _vector(plan_origins.get(chassis_id, [0, 0, 0]), 'plan chassis origin')
    resource_translation = np.asarray(request['translation']) - chassis_origin
    request['resource_translation'] = resource_translation.tolist()
    request['resource_space'] = 'source_world_translation_minus_plan_chassis_origin'
    mutations = _translate_generated(fragment, payloads, resource_translation)
    for e in fragment.iter():
        text = (e.text or '').strip()
        if text.startswith(prefix + '/') and text not in payloads:
            logical_havok = str(PurePosixPath(text).with_suffix('.havok'))
            if e.tag not in ('collisionModelClient', 'collisionModelServer') or logical_havok not in payloads:
                _fail('Chassis fragment reference not in private closure: ' + text)
    from .chassis_anchor import align_chassis_anchor
    try:
        target_anchor = _vector([float(v) for v in chassis[0].findtext('hullPosition', '').split()], 'chassis hullPosition')
        # Translation is prepared in memory first; anchor alignment operates on
        # the isolated builder stage and never on shared native/client inputs.
        for rel, raw in payloads.items():
            (work / 'res' / rel).write_bytes(raw)
        anchor_report = align_chassis_anchor(work / 'res', target_anchor.tolist())
        payloads = {rel:(work / 'res' / rel).read_bytes() for rel in paths}
    except (ValueError, OSError) as error:
        _fail('Chassis V anchor alignment failed: ' + str(error))
    merged = merge_chassis_fragment(vehicle_xml, fragment)
    primary = chassis[0]
    new_primary = merged.find('chassis')[0]
    for field in MERGE_FIELDS:
        if fragment.find(field) is not None or built.get('chassis_kind') == 'wheeled':
            for old in list(primary.findall(field)):
                primary.remove(old)
            for new in new_primary.findall(field):
                primary.append(deepcopy(new))
    for rel, raw in payloads.items():
        dest = resource / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as stream:
            stream.write(raw)
    for tracks in list(vehicle_xml.findall('tracks')):
        vehicle_xml.remove(tracks)
    models['chassis'] = primary.findtext('models/undamaged').strip()
    return dict(request, physical=True, runtime_validated=False, status='physical_candidate_built',
                native_only=True, chassis_kind=built.get('chassis_kind', 'tracked'),
                wheel_collisions=built.get('wheel_collisions', []), skin_weights='all_source_weights_preserved',
                native_source_refs={'vehicle_xml':f"scripts/item_defs/vehicles/{part['nation']}/{part['vehicle']}.xml", 'model':part['model'], 'label':part['label'], 'inputs':built.get('inputs', [])},
                mutations=built.get('field_changes', []) + mutations,
                anchors={'hullPosition':primary.findtext('hullPosition'), 'alignment':anchor_report, 'target_anchor':target_anchor.tolist(), 'upper_body_offset':request['upper_body_offset'], 'upper_body_offset_applied':False,
                         'plan_origins':{k:np.asarray(v).tolist() for k, v in plan.get('origins', {}).items()}},
                private_paths=paths, resource_prefix=prefix, work_dir=str(work),
                resources=[{'path':rel, 'sha256':hashlib.sha256(raw).hexdigest()} for rel, raw in payloads.items()],
                preservation_checks=built.get('preservation_checks', {}), pending=built.get('pending', []), merge_fields=list(MERGE_FIELDS))
