"""Read-only Victory material audit and texture-only livery overlay.

Run from the workspace root with Python 3.11::
    py -3.11 -m tank_workshop.victory_livery
    py -3.11 -m tank_workshop.victory_livery --verify

Only this new module and the explicit artifact directory are owned here.
Source models, project ZIPs, the native builder, staging and the game are read-only.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
from PIL import Image, ImageDraw

from .dds import inspect_dds, write_dds

WORKSPACE = Path(__file__).resolve().parent.parent
PROJECT = WORKSPACE / 'Model production/HMS_Victory_broadside_mechanism_20261203/HMS Victory_broadside_by_deck.wotproj'
SOURCE = WORKSPACE / 'Model reference/Victory'
BUILD = WORKSPACE / 'artifacts/victory_native_20261203/build_006'
STAGE = BUILD / 'candidate/staging/res'
OUTPUT = WORKSPACE / 'artifacts/victory_finish_20261203/livery'
SHIP = 'vehicles/british/HMS_Victory/'


def sha_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def sha_file(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def emit(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError('Artifact already exists: ' + str(path))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def load_rgba(source):
    with Image.open(source) as image:
        return np.array(image.convert('RGBA'))


def stats(array):
    a = np.asarray(array)
    return {'size': [int(a.shape[1]), int(a.shape[0])],
            'mean': [round(float(v), 6) for v in a.mean((0, 1))],
            'min': [int(v) for v in a.min((0, 1))],
            'max': [int(v) for v in a.max((0, 1))],
            'std': [round(float(v), 6) for v in a.std((0, 1))]}


def srgb_decode(values):
    v = np.asarray(values, dtype=np.float64)
    return np.where(v <= .04045, v / 12.92, ((v + .055) / 1.055) ** 2.4)


def srgb_encode(values):
    v = np.maximum(np.asarray(values, dtype=np.float64), 0.)
    return np.where(v <= .0031308, v * 12.92, 1.055 * v ** (1 / 2.4) - .055)


def bake_rgb(rgba, kd, kd_space='source-rgb'):
    """Apply the MTL source-color convention without an artistic color change.

    source-rgb multiplies the normalized source RGB channels directly, matching
    the source Kd values and the exporter's Kd*255 untextured fallback.  The
    existing DDS writer separately filters color mipmaps in linear light.
    source-srgb and linear are explicit diagnostic comparison conventions.
    """
    result = np.array(rgba, copy=True)
    factor = np.asarray(kd, dtype=np.float64)
    if factor.shape != (3,) or np.any(factor < 0) or np.any(factor > 1):
        raise ValueError('Expected three normalized Kd channels')
    if kd_space == 'source-rgb':
        value = result[:, :, :3].astype(np.float64) * factor
    else:
        if kd_space == 'source-srgb':
            factor = srgb_decode(factor)
        elif kd_space != 'linear':
            raise ValueError(kd_space)
        value = srgb_encode(srgb_decode(result[:, :, :3] / 255.) * factor) * 255.
    result[:, :, :3] = np.clip(np.rint(value), 0, 255).astype(np.uint8)
    return result


def mtl_materials(path):
    result = {}
    current = None
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        words = line.strip().split(maxsplit=1)
        if len(words) != 2:
            continue
        key, value = words
        if key == 'newmtl':
            current = result.setdefault(value, {'line': number, 'id': value})
        elif current is not None:
            current[key] = [float(v) for v in value.split()] if key == 'Kd' else value
    return result


def obj_evidence(path):
    vertices = Counter()
    face_materials = Counter()
    current = ''
    declarations = []
    with path.open(encoding='utf-8-sig') as source:
        for line in source:
            if line.startswith('v '):
                vertices[len(line.split()) - 1] += 1
            elif line.startswith('usemtl '):
                current = line[7:].strip()
            elif line.startswith('f '):
                face_materials[current] += len(line.split()) - 3
            elif line.startswith('mtllib '):
                declarations.append(line.strip())
    return {'path': str(path), 'vertex_component_histogram': dict(vertices),
            'has_vertex_colors': any(k >= 6 for k in vertices),
            'material_triangle_counts': dict(face_materials), 'mtllib': declarations}


def fingerprint(paths):
    return {str(p.resolve()): {'bytes': p.stat().st_size, 'sha256': sha_file(p)}
            for p in sorted(set(paths)) if p.is_file()}


def source_protection():
    paths = list(SOURCE.rglob('*')) + [PROJECT, WORKSPACE / 'Model reference/Victory.zip',
        WORKSPACE / 'Model production/HMS_Victory_broadside_mechanism_20261203.zip',
        WORKSPACE / 'Model production/HMS_Victory_British_Tier10_HT_20261203_delivery.zip',
        WORKSPACE / 'Model production/HMS_Victory_British_Tier10_HT_20261203/design export/HMS Victory_ship_design.zip',
        WORKSPACE / 'tank_workshop/victory_native_build.py',
        WORKSPACE / 'tank_workshop/exporter.py', WORKSPACE / 'tank_workshop/materials.py']
    return fingerprint(paths)


def shader_evidence(client_root, out):
    package = Path(client_root) / 'res/packages/shaders.pkg'
    members = []
    with zipfile.ZipFile(package) as archive:
        for suffix in ('10', '11'):
            name = 'shaders/std_effects/PBS_tank.' + suffix + '.dx11.fxo'
            raw = archive.read(name)
            with zipfile.ZipFile(io.BytesIO(raw)) as nested:
                effect = nested.read('effect')
                strings = [v.decode('ascii') for v in re.findall(rb'[ -~]{4,}', effect)]
                reflection = out / 'evidence' / ('PBS_tank_' + suffix + '_reflection.txt')
                reflection.parent.mkdir(parents=True, exist_ok=True)
                reflection.write_text('\n'.join(strings), encoding='utf-8')
                relevant = [v for v in strings if any(k in v.lower() for k in
                    ('diffuse', 'albedo', 'amfactor', 'basecolor', 'tint', 'repaint', 'color id'))]
                members.append({'package': str(package), 'member': name,
                    'member_sha256': sha_bytes(raw), 'effect_sha256': sha_bytes(effect),
                    'effect_bytes': len(effect), 'nested_members': nested.namelist(),
                    'reflection_path': str(reflection), 'color_related_strings': relevant,
                    'has_AMfactor_string': any('amfactor' in v.lower() for v in strings)})
    return {'effects': members, 'interpretation':
        'Compiled PBS_tank reflection labels diffuseMap as Albedo Map. Runtime material XML supplies no per-source Kd color. Reflection alone is not a full shader disassembly.'}


def properties(element):
    return {(p.text or '').strip(): p for p in element.findall('property')}


def texture_ref(material, key='diffuseMap'):
    return properties(material)[key].findtext('Texture').strip()


def alpha_payload(raw):
    meta = inspect_dds(raw)
    if meta['compression'] != 'DXT5':
        return None
    return b''.join(raw[l['offset']:l['offset'] + l['size']][i:i+8]
                   for l in meta['levels'] for i in range(0, l['size'], 16))


def preserve_bc3_alpha(old_raw, target):
    meta = inspect_dds(old_raw)
    if meta['compression'] != 'DXT5':
        return
    result = bytearray(target.read_bytes())
    assert inspect_dds(result)['size'] == meta['size']
    for level in meta['levels']:
        for index in range(level['offset'], level['offset'] + level['size'], 16):
            result[index:index+8] = old_raw[index:index+8]
    target.write_bytes(result)
    assert alpha_payload(old_raw) == alpha_payload(result)


def contact_sheet(rows, stage, overlay, archive, out, kd_space):
    selected = [r for r in rows if r['changed']]
    width, row_height = 1000, 150
    image = Image.new('RGB', (width, row_height * len(selected)), (28, 30, 34))
    draw = ImageDraw.Draw(image)
    for i, row in enumerate(selected):
        y = i * row_height
        source = load_rgba(io.BytesIO(archive.read(row['source_member'])))
        expected = bake_rgb(source, row['kd'], kd_space)
        for x, label, pixels in ((8, 'BEFORE', load_rgba(stage / row['resource'])),
            (210, 'SOURCE Kd / LINEAR BAKE', expected),
            (412, 'OVERLAY DDS', load_rgba(overlay / row['resource']))):
            thumb = Image.fromarray(pixels[:, :, :3], 'RGB')
            thumb.thumbnail((190, 112))
            image.paste(thumb, (x, y+20))
            draw.text((x, y+3), label, fill=(235, 235, 235))
        draw.text((620, y+10), row['resource'].split('/')[-2], fill=(245, 220, 120))
        draw.text((620, y+30), 'Kd ' + str(row['kd']), fill=(235, 235, 235))
        draw.text((620, y+50), 'before ' + str(row['old']['mean'][:3]), fill=(220, 220, 220))
        draw.text((620, y+70), 'after  ' + str(row['new']['mean'][:3]), fill=(220, 220, 220))
        draw.text((620, y+90), 'nodes: ' + str(len(row['consumers'])), fill=(220, 220, 220))
    image.save(out / 'evidence/AM_before_expected_after.png')


def run(project=PROJECT, stage=STAGE, output=OUTPUT, client_root=None, kd_space='source-rgb'):
    client_root = Path(client_root or os.environ.get('WOT_CLIENT_ROOT', 'H:/WOT_DEV'))
    project, stage, output = Path(project).resolve(), Path(stage).resolve(), Path(output).resolve()
    owned_root = OUTPUT.resolve()
    if output != owned_root or not output.is_relative_to((WORKSPACE / 'artifacts').resolve()):
        raise ValueError('This audit writes only its dedicated livery artifact directory')
    if (output / 'report.json').exists() or (output / 'overlay').exists():
        raise FileExistsError('Livery result exists; use --verify instead')
    output.mkdir(parents=True, exist_ok=True)
    protected = source_protection()
    protected[str(project)] = {'bytes': project.stat().st_size, 'sha256': sha_file(project)}
    stage_before = fingerprint(stage.rglob('*'))
    materials_mtl = mtl_materials(SOURCE / 'Victory.mtl')
    obj = obj_evidence(SOURCE / 'Victory.obj')
    assert not obj['has_vertex_colors']
    manifest = json.loads((stage.parent.parent / 'candidate_manifest.json').read_text(encoding='utf-8'))
    hull_path = stage / (SHIP + 'normal/lod0/Hull.visual_processed')
    hull = ET.parse(hull_path).getroot()
    runtime_materials = list(hull.iter('material'))
    runtime_counts = Counter(texture_ref(m) for m in runtime_materials)
    runtime_props = Counter(k for m in runtime_materials for k in properties(m))
    assert len(runtime_materials) == 275
    color_keys = [k for k in runtime_props if any(t in k.lower() for t in ('amfactor', 'diffusecolor', 'tintcolor'))]
    assert not color_keys
    shader = shader_evidence(client_root, output)
    with zipfile.ZipFile(project) as archive:
        data = json.loads(archive.read('project.json'))
        mat_by_name = {m['name']: m for m in data['materials']}
        mesh_by_id = {m['id']: m for m in data['meshes']}
        node_by_id = {n['uuid']: n for n in data['nodes']}
        exports = {o['node']: o for o in manifest['objects']}
        usage = defaultdict(list)
        image_cache = {}
        source_audit = []
        def project_image(member):
            if member not in image_cache:
                raw = archive.read(member)
                image_cache[member] = (raw, load_rgba(io.BytesIO(raw)))
            return image_cache[member]
        for node in data['nodes']:
            mesh = mesh_by_id[node['mesh_id']]
            material = mat_by_name[mesh['material']]
            mid = material['name'].split(':')[1]
            original = materials_mtl[mid]
            kd = [float(v) for v in material['diffuse']]
            assert np.allclose(kd, original['Kd'], rtol=0, atol=1e-9)
            settings = node.get('settings', {})
            maps = settings.get('material_maps', {})
            # Match exporter.py material_input precedence exactly.
            source_member = settings.get('preview_texture') or material.get('diffuse_map') or maps.get('am', '')
            am = texture_ref(ET.fromstring(exports[node['uuid']]['material_xml']))
            assert am.startswith(SHIP + 'textures/') and (stage / am).is_file()
            assert runtime_counts[am] > 0
            record = {'node': node['uuid'], 'name': node['name'], 'material': material['name'],
                'mtl_id': mid, 'kd': kd, 'source_member': source_member,
                'material_diffuse_map': material.get('diffuse_map', ''), 'material_maps_am': maps.get('am', ''),
                'has_mask_source': bool(maps.get('mask')), 'has_normal_source': bool(maps.get('normal')),
                'triangles': exports[node['uuid']]['triangles']}
            if source_member:
                raw, rgb = project_image(source_member)
                record['source_sha256'] = sha_bytes(raw)
                if maps.get('am'):
                    am_raw, am_pixels = project_image(maps['am'])
                    record['maps_am_sha256'] = sha_bytes(am_raw)
                    record['material_maps_am_rgb_equals_selected'] = bool(np.array_equal(rgb[:, :, :3], am_pixels[:, :, :3]))
                    assert record['material_maps_am_rgb_equals_selected']
                mtl_map = original.get('map_Kd')
                if mtl_map:
                    authored = load_rgba(SOURCE / mtl_map)
                    record['source_mtl_texture'] = str(SOURCE / mtl_map)
                    record['source_rgb_matches_mtl_texture'] = bool(np.array_equal(rgb[:, :, :3], authored[:, :, :3]))
                    assert record['source_rgb_matches_mtl_texture']
            source_audit.append(record)
            usage[am].append(record)
        rows = []
        conflicts = []
        for am, consumers in usage.items():
            variants = {(tuple(c['kd']), c.get('source_sha256')) for c in consumers}
            if len(variants) != 1:
                conflicts.append({'resource': am, 'variants': [list(v[0]) for v in variants]})
            source_member = consumers[0]['source_member']
            kd = consumers[0]['kd']
            old = load_rgba(stage / am)
            row = {'resource': am, 'kd': kd, 'source_member': source_member,
                'changed': bool(source_member and kd != [1., 1., 1.]),
                'runtime_references': runtime_counts[am], 'consumers': consumers,
                'old': stats(old), 'old_sha256': sha_file(stage / am)}
            if source_member:
                raw, source = project_image(source_member)
                assert source.shape == old.shape
                row['source'] = stats(source)
                row['old_vs_unmultiplied_source_rgb_mae'] = round(float(np.abs(old[:, :, :3].astype(float) - source[:, :, :3]).mean()), 6)
                expected = bake_rgb(source, kd, kd_space)
                row['expected_baked'] = stats(expected)
            rows.append(row)
        assert not conflicts, 'Shared output DDS has incompatible Kd consumers: ' + repr(conflicts)
        audit = {'finding': 'Textured Material.diffuse/Kd is dropped by exporter; source grayscale wood survives uncolored.',
            'source_obj': obj, 'source_materials': len(materials_mtl), 'project_materials': len(mat_by_name),
            'project_meshes': len(mesh_by_id), 'project_nodes': len(node_by_id),
            'runtime_materials': len(runtime_materials), 'runtime_shader_counts': dict(Counter(m.findtext('fx') for m in runtime_materials)),
            'runtime_property_counts': dict(runtime_props), 'runtime_Kd_color_properties': color_keys,
            'export_texture_groups': len(manifest['materials']), 'source_texture_groups': len(rows),
            'shared_DDS_Kd_conflicts': conflicts,
            'exporter_evidence': {'file': str(WORKSPACE / 'tank_workshop/exporter.py'),
                'lines': [211, 221], 'cache_includes_Kd': True,
                'detail': 'convert_material consumes texture only. diffuse is only used for missing-AM fallback. Cache includes diffuse but no multiplication or XML Kd output follows.'},
            'shader': shader, 'materials': rows}
        emit(output / 'diagnosis.json', audit)
        print(json.dumps({'finding': audit['finding'], 'groups': len(rows), 'changed': sum(r['changed'] for r in rows), 'conflicts': len(conflicts)}, ensure_ascii=False), flush=True)
        overlay = output / 'overlay/res'
        records = []
        for row in rows:
            if not row['changed']:
                continue
            _, source = project_image(row['source_member'])
            old_raw = (stage / row['resource']).read_bytes()
            old_meta = inspect_dds(old_raw)
            old = load_rgba(io.BytesIO(old_raw))
            baked = bake_rgb(source, row['kd'], kd_space)
            baked[:, :, 3] = old[:, :, 3]
            if old_meta['compression'] == 'DXT1':
                assert np.all(old[:, :, 3] == 255)
            target = overlay / row['resource']
            assert target.resolve().is_relative_to(overlay.resolve())
            target.parent.mkdir(parents=True, exist_ok=True)
            new_meta = write_dds(target, baked, compression=old_meta['compression'], mipmaps=True, semantic='color')
            preserve_bc3_alpha(old_raw, target)
            decoded = load_rgba(target)
            assert np.array_equal(old[:, :, 3], decoded[:, :, 3])
            assert new_meta['size'] == old_meta['size'] and new_meta['mip_count'] == old_meta['mip_count']
            assert new_meta['complete_mip_chain']
            row['new'] = stats(decoded)
            row['new_sha256'] = sha_file(target)
            row['new_vs_expected_rgb_mae'] = round(float(np.abs(decoded[:, :, :3].astype(float) - baked[:, :, :3]).mean()), 6)
            row['mean_rgb_error_max'] = round(float(np.max(np.abs(decoded[:, :, :3].mean((0, 1)) - baked[:, :, :3].mean((0, 1))))), 6)
            assert row['new_vs_expected_rgb_mae'] < 7
            assert row['mean_rgb_error_max'] < 4
            row['alpha_top_level_equal'] = True
            row['BC3_alpha_bytes_all_mips_equal'] = alpha_payload(old_raw) == alpha_payload(target.read_bytes())
            row['dds'] = new_meta
            records.append({'path': 'res/' + row['resource'], 'sha256': row['new_sha256'],
                'bytes': target.stat().st_size, 'replaces_sha256': row['old_sha256'],
                'kd': row['kd'], 'runtime_references': row['runtime_references']})
            print(row['resource'].split('/')[-2] + ' Kd=' + str(row['kd']) + ' RGB ' + str(row['old']['mean'][:3]) + ' -> ' + str(row['new']['mean'][:3]), flush=True)
        contact_sheet(rows, stage, overlay, archive, output, kd_space)
        mask_nodes = [n for n in source_audit if n['has_mask_source']]
        manifest_out = {'schema': 1, 'kind': 'Victory_Kd_livery_texture_only_overlay',
            'overlay_root': str(output / 'overlay'), 'resource_root': str(overlay),
            'base_stage': str(stage), 'vehicle_tag': 'uk:HMS_Victory', 'vehicle_id': 6006,
            'files': records, 'file_count': len(records), 'bytes': sum(r['bytes'] for r in records),
            'modifies_meshes': False, 'modifies_material_XML': False, 'modifies_client': False,
            'normal_sign_preserved': data.get('settings', {}).get('export_normal_sign'),
            'base_project_sha256': sha_file(project), 'base_Hull_visual_sha256': sha_file(hull_path),
            'color_space': kd_space,
            'formula': 'round(sourceAM.rgb_bytes * sourceKd.rgb)' if kd_space == 'source-rgb' else 'sRGBEncode(sRGBDecode(sourceAM.rgb) * sRGBDecode(sourceKd.rgb))' if kd_space == 'source-srgb' else 'sRGBEncode(sRGBDecode(sourceAM.rgb) * sourceKd)',
            'alpha_rule': 'Original AM alpha retained; BC3 alpha block payload copied verbatim at every mip. ANM R cutout resources are not in the overlay.'}
        emit(output / 'manifest.json', manifest_out)
        sha_text = '\n'.join(r['sha256'] + '  ' + r['path'] for r in records) + '\n'
        (output / 'manifest.sha256').write_text(sha_text, encoding='ascii')
        protected_after = source_protection()
        protected_after[str(project)] = {'bytes': project.stat().st_size, 'sha256': sha_file(project)}
        assert protected_after == protected
        stage_after = fingerprint(stage.rglob('*'))
        assert stage_after == stage_before
        report = {'schema': 1, 'status': 'PASS', 'diagnosis': audit['finding'],
            'color_space': manifest_out['color_space'], 'formula': manifest_out['formula'],
            'color_convention_evidence': 'Original source RGB channels multiplied by original MTL/Material.diffuse channels, as requested by the parent. No artistic adjustment. White-AM identity matches the existing Kd*255 untextured fallback. Color mipmaps use the existing linear-light sRGB filter.',
            'overlay_manifest': str(output / 'manifest.json'), 'overlay_resource_root': str(overlay),
            'file_count': len(records), 'bytes': manifest_out['bytes'],
            'shared_DDS_Kd_conflicts': conflicts, 'source_material_audit': source_audit,
            'materials': rows, 'masked_source_node_count': len(mask_nodes),
            'masked_source_nodes': mask_nodes, 'unique_source_masks': sorted({node_by_id[n['node']]['settings']['material_maps']['mask'] for n in mask_nodes}),
            'all_source_mask_nodes_had_no_normal': not any(n['has_normal_source'] for n in mask_nodes),
            'export_normal_sign': data.get('settings', {}).get('export_normal_sign'),
            'source_and_delivered_archives_unchanged': True, 'protected_input_fingerprints': protected,
            'staging_unchanged': True, 'stage_file_count': len(stage_before),
            'stage_fingerprints': stage_before, 'shader_evidence': shader,
            'client_writes': 0, 'game_process_operations': 0,
            'visual_followup': ['Game-side black/dark hull bands against ochre/brown boards, black cannon bodies, red/blue fittings, gold stern decoration.', 'Check cutout ropes/netting remain present, daylight and hangar highlights, and chosen source-Kd color convention against the user\'s original model reference.'],
            'game_visual_verified': False,
            'test_summary': {'project_Kd_matches_source_MTL': True, 'project_AM_RGB_matches_MTL_texture': True,
                'material_maps_AM_matches_selected_diffuse': True, 'source_OBJ_vertex_colors_absent': True,
                'every_patched_texture_has_single_Kd': True, 'actual_Hull_visual_references_every_patch': True,
                'DDS_mip_dimensions_format_preserved': True, 'AM_alpha_preserved': True,
                'ANM_GMM_AO_not_in_overlay': True, 'protected_files_identical': True,
                'patched_count': len(records), 'patched_runtime_material_references': sum(r['runtime_references'] for r in records)}}
        emit(output / 'report.json', report)
    verify(output)
    return report


def verify(output=OUTPUT):
    output = Path(output)
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
    overlay = output / 'overlay'
    expected_paths = {r['path'] for r in manifest['files']}
    actual_paths = {p.relative_to(overlay).as_posix() for p in overlay.rglob('*') if p.is_file()}
    assert actual_paths == expected_paths
    assert expected_paths and all(p.startswith('res/' + SHIP + 'textures/Material_') and p.endswith('/AM.dds') for p in expected_paths)
    for entry in manifest['files']:
        path = overlay / entry['path']
        assert sha_file(path) == entry['sha256']
        assert inspect_dds(path)['complete_mip_chain']
        old_raw = (Path(manifest['base_stage']) / entry['path'][4:]).read_bytes()
        assert sha_bytes(old_raw) == entry['replaces_sha256']
        assert alpha_payload(old_raw) == alpha_payload(path.read_bytes())
        assert np.array_equal(load_rgba(io.BytesIO(old_raw))[:, :, 3], load_rgba(path)[:, :, 3])
    for path, expected in report['protected_input_fingerprints'].items():
        assert Path(path).stat().st_size == expected['bytes'] and sha_file(path) == expected['sha256']
    white = np.full((4, 4, 4), 255, dtype=np.uint8)
    for row in report['materials']:
        if report['color_space'] in ('source-rgb', 'source-srgb'):
            expected = np.rint(np.asarray(row['kd']) * 255).astype(np.uint8)
            actual = bake_rgb(white, row['kd'], report['color_space'])[:, :, :3]
            assert np.array_equal(actual, np.broadcast_to(expected, (4, 4, 3)))
    result = {'status': 'PASS', 'patch_files': len(expected_paths), 'only_AM_dds': True,
        'full_mip_chains': True, 'sha256_manifest_matches': True, 'source_archives_unchanged': True,
        'alpha_all_mips_preserved': True, 'Kd_white_identity_test': True,
        'runtime_material_references': report['test_summary']['patched_runtime_material_references']}
    verification = output / 'verification.json'
    if not verification.exists():
        emit(verification, result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--kd-space', choices=('source-rgb', 'source-srgb', 'linear'), default='source-rgb')
    args = parser.parse_args()
    if args.verify:
        verify()
    else:
        run(kd_space=args.kd_space)


if __name__ == '__main__':
    main()
