"""Retarget a staged native chassis attachment without moving its rendered body.

``target_anchor`` is mandatory: a chassis-relative XYZ translation supplied by
assembly planning (hull origin - chassis translation + upper-body override).
Only staged Chassis.visual_processed files are edited. All files are prepared
and packed-readback checked before the first write; this is preparation
atomicity, not a multi-file filesystem transaction.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct

import numpy as np

from .scaled_chassis import LosslessXML

_TOLERANCE = 1e-5


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _text(doc, element):
    """Decode the engine's textual BLOB convention, as native.parse_xml does.

    LosslessXML already base64-encodes a kind-5 payload into ``^text`` (the
    bw_pack5 Reader convention). It is not UTF-8 raw bytes. Strip that marker
    for identifier/reference comparison only; retain the original typed leaf.
    """
    if element is None:
        raise ValueError('Missing node identifier/reference')
    value = doc.values[id(element)]
    if value.kind not in (1, 5) or len(element):
        raise ValueError('Expected string/BLOB identifier/reference')
    text = (element.text or '').strip()
    if value.kind == 5:
        text = text.removeprefix('^')
    if not text:
        raise ValueError('Empty node identifier/reference')
    return text


def _matrix(doc, node):
    transforms = node.findall('transform')
    if len(transforms) != 1:
        raise ValueError('Each hierarchy node requires exactly one FLOAT12 transform')
    element = transforms[0]
    value = doc.values[id(element)]
    if value.kind != 3 or len(value.payload) != 48 or len(element):
        raise ValueError('Hierarchy transforms must retain native FLOAT12 payloads')
    values = np.array(struct.unpack('<12f', value.payload), dtype=np.float64)
    matrix = np.eye(4)
    matrix[:3, :3] = values[:9].reshape(3, 3).T
    matrix[:3, 3] = values[9:]
    if not np.isfinite(matrix).all():
        raise ValueError('Non-finite hierarchy matrix')
    return matrix


def _hierarchy(doc):
    nodes = []
    names = set()

    def walk(node, parent, path):
        identifiers = node.findall('identifier')
        if len(identifiers) != 1:
            raise ValueError('Each hierarchy node requires exactly one identifier')
        name = _text(doc, identifiers[0])
        if name in names:
            raise ValueError('Duplicate hierarchy identifier: ' + name)
        names.add(name)
        local = _matrix(doc, node)
        world = (parent['world'] if parent else np.eye(4)) @ local
        if not np.isfinite(world).all():
            raise ValueError('Non-finite hierarchy world matrix')
        record = dict(name=name, element=node, parent=parent, local=local,
                      world=world, path=path)
        nodes.append(record)
        for index, child in enumerate(node.findall('node')):
            walk(child, record, path + '/node[' + str(index) + ']')

    for index, node in enumerate(doc.root.findall('node')):
        walk(node, None, '/root/node[' + str(index) + ']')
    if not nodes:
        raise ValueError('Visual has no packed node hierarchy')
    return nodes


def _snapshot(doc):
    """Include section-own payloads as well as leaves, types and descriptors."""
    result = {}

    def walk(element, path):
        value = doc.values[id(element)]
        result[path] = (element.tag, tuple(element.attrib.items()), value.kind,
                        value.name_index, value.section, value.payload)
        counts = {}
        for child in element:
            index = counts.get(child.tag, 0)
            counts[child.tag] = index + 1
            walk(child, path + '/' + child.tag + '[' + str(index) + ']')

    walk(doc.root, '/root')
    return result


def _set_matrix_translation(doc, record, computed):
    # Only translations change mathematically. Retain the original linear
    # FLOAT32 values exactly, including signed zero, rather than introducing
    # inverse/multiplication roundoff into the nine linear components.
    element = record['element'].find('transform')
    original = struct.unpack('<12f', doc.values[id(element)].payload)
    numbers = [*original[:9], *computed[:3, 3]]
    if not np.isfinite(numbers).all():
        raise ValueError('Non-finite retargeted matrix')
    try:
        struct.pack('<12f', *numbers)
    except (OverflowError, struct.error) as error:
        raise ValueError('Retargeted matrix exceeds FLOAT32 range') from error
    element.text = ' '.join(format(number, '.17g') for number in numbers)


def _prepare(raw, target, resource):
    doc = LosslessXML(raw)
    if not doc.packed:
        raise ValueError(resource + ': native packed visual required')
    before_payloads = _snapshot(doc)
    nodes = _hierarchy(doc)
    anchors = [node for node in nodes if node['name'] == 'V']
    if len(anchors) != 1:
        raise ValueError(resource + ': exactly one hierarchy V is required')
    anchor = anchors[0]
    for render in doc.root.iter('renderSet'):
        for reference in render.findall('node'):
            if _text(doc, reference) == 'V':
                raise ValueError(resource + ': renderSet bone palette directly references V')
    children = [node for node in nodes if node['parent'] is anchor]
    desired = anchor['world'].copy()
    desired[:3, 3] = target
    parent_world = anchor['parent']['world'] if anchor['parent'] else np.eye(4)
    try:
        local = np.linalg.inv(parent_world) @ desired
        inverse = np.linalg.inv(desired)
    except np.linalg.LinAlgError as error:
        raise ValueError(resource + ': singular anchor or parent matrix') from error
    _set_matrix_translation(doc, anchor, local)
    for child in children:
        _set_matrix_translation(doc, child, inverse @ child['world'])
    encoded = doc.serialize()
    readback = LosslessXML(encoded)
    after_payloads = _snapshot(readback)
    allowed = {node['path'] + '/transform[0]' for node in [anchor, *children]}
    if before_payloads.keys() != after_payloads.keys() or doc.prefix != readback.prefix:
        raise ValueError(resource + ': packed structure/dictionary changed')
    differences = []
    for path, old in before_payloads.items():
        new = after_payloads[path]
        if old[:5] != new[:5]:
            raise ValueError(resource + ': typed metadata changed at ' + path)
        if old[5] != new[5]:
            if path not in allowed or new[2] != 3 or len(new[5]) != 48:
                raise ValueError(resource + ': unexpected typed payload change at ' + path)
            if old[5][:36] != new[5][:36]:
                raise ValueError(resource + ': local linear FLOAT32 bytes changed')
            differences.append(path)
    after_nodes = _hierarchy(readback)
    if [node['name'] for node in nodes] != [node['name'] for node in after_nodes]:
        raise ValueError(resource + ': hierarchy changed on readback')
    max_drift = 0.0
    after_anchor = None
    for old, new in zip(nodes, after_nodes):
        if old['name'] == 'V':
            after_anchor = new['world']
        else:
            max_drift = max(max_drift, float(np.max(np.abs(old['world'] - new['world']))))
    target_error = float(np.max(np.abs(after_anchor[:3, 3] - target)))
    linear_error = float(np.max(np.abs(after_anchor[:3, :3] - desired[:3, :3])))
    if max_drift >= _TOLERANCE or target_error >= _TOLERANCE or linear_error >= _TOLERANCE:
        raise ValueError(resource + ': FLOAT12 readback exceeds world preservation tolerance')
    report = dict(resource=resource, original_sha256=_sha(raw), after_sha256=_sha(encoded),
                  before_anchor=anchor['world'][:3, 3].tolist(),
                  after_anchor=after_anchor[:3, 3].tolist(),
                  delta=(after_anchor[:3, 3] - anchor['world'][:3, 3]).tolist(),
                  requested_delta=(target - anchor['world'][:3, 3]).tolist(),
                  child_compensation_count=len(children),
                  compensated_children=[child['name'] for child in children],
                  non_v_world_max_drift=max_drift, target_max_error=target_error,
                  v_world_linear_max_drift=linear_error,
                  typed_payload_diff_paths=differences,
                  native_float12_preserved=True, readback_verified=True)
    return encoded, report


def align_chassis_anchor(resource_root, target_anchor, *, visual_paths=None):
    """Align staged V anchors, counter-transforming every direct V child.

    ``resource_root`` is the builder's stage/res directory, never the shared
    source tree. ``visual_paths`` optionally selects relative paths (or absolute
    paths contained in that root). Defaults to this root's **/Chassis.visual_processed.
    A missing/invalid V, invalid FLOAT12, direct V render palette reference,
    path escape, or failed readback raises ValueError before any write.
    Returns JSON-serializable before/after hashes and per-visual measurements.
    No anchor is inferred. Preparation is atomic; OS write failures during the
    subsequent commit are propagated, not advertised as transaction rollback.
    """
    if isinstance(target_anchor, (str, bytes)):
        raise ValueError('target_anchor must be three explicit finite numbers')
    try:
        values = list(target_anchor)
        if len(values) != 3 or any(isinstance(value, (bool, str, bytes)) for value in values):
            raise ValueError('target_anchor must be three explicit finite numbers')
        target = np.asarray(values, dtype=np.float64)
    except (TypeError, OverflowError) as error:
        raise ValueError('target_anchor must be three explicit finite numbers') from error
    if target.shape != (3,) or not np.isfinite(target).all():
        raise ValueError('target_anchor must be three explicit finite numbers')
    root = Path(resource_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('resource_root must be a staged resource directory')
    selected = root.rglob('Chassis.visual_processed') if visual_paths is None else visual_paths
    paths = []
    for supplied in selected:
        path = Path(supplied)
        path = (path if path.is_absolute() else root / path).resolve(strict=True)
        if not path.is_relative_to(root) or path.name != 'Chassis.visual_processed' or not path.is_file():
            raise ValueError('Only staged Chassis.visual_processed paths inside resource_root are accepted')
        paths.append(path)
    paths = sorted(set(paths))
    if not paths:
        raise ValueError('No staged Chassis.visual_processed selected')
    # Hash every staged resource, both to identify the input and prove that
    # DDS/track/primitives/other visuals remain untouched by this operation.
    inventory = {}
    for path in sorted(root.rglob('*')):
        if path.is_file():
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise ValueError('Staged resource link escapes resource_root: ' + str(path))
            inventory[path.relative_to(root).as_posix()] = _sha(path.read_bytes())
    prepared = []
    for path in paths:
        resource = path.relative_to(root).as_posix()
        raw = path.read_bytes()
        if _sha(raw) != inventory[resource]:
            raise ValueError('Staged resource changed during preparation: ' + resource)
        encoded, report = _prepare(raw, target, resource)
        prepared.append((path, encoded, report))
    # Check all inputs once more before starting the commit, not interspersed
    # with writes: a validation failure always leaves the entire stage intact.
    for resource, digest in inventory.items():
        if _sha((root / resource).read_bytes()) != digest:
            raise ValueError('Staged resource changed before commit: ' + resource)
    for path, encoded, _ in prepared:
        path.write_bytes(encoded)
    after_list = []
    expected = {report['resource']: report['after_sha256'] for _, _, report in prepared}
    for resource, original_hash in inventory.items():
        actual_hash = _sha((root / resource).read_bytes())
        if actual_hash != expected.get(resource, original_hash):
            raise IOError('Post-write resource hash mismatch: ' + resource)
        after_list.append(dict(resource=resource, sha256=actual_hash,
                               unchanged=actual_hash == original_hash))
    reports = [report for _, _, report in prepared]
    return dict(schema='wot.chassis_anchor.v1', status='aligned',
                resource_root=str(root), target_anchor=target.tolist(),
                visual_count=len(reports), visuals=reports,
                child_compensation_count=sum(report['child_compensation_count'] for report in reports),
                non_v_world_max_drift=max(report['non_v_world_max_drift'] for report in reports),
                inputs=[dict(resource=resource, sha256=digest) for resource, digest in inventory.items()],
                after_list=after_list, preparation_atomic=True,
                non_visual_resources_unchanged=True)
