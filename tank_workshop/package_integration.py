"""Build additive compatibility archives without modifying a client."""
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
import copy
import hashlib
import re
import zipfile
import xml.etree.ElementTree as ET
from .native import parse_xml
from .watermark import package_is_mergeable_tank,marked_description

_CHUNK = 1024 * 1024
_REGISTRY = re.compile(r'^res/scripts/item_defs/vehicles/(?:[^/]+/(?:list\.xml|components/[^/]+\.xml)|common/gun_effects\.xml)$')


def _hash_stream(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(_CHUNK), b''):
        digest.update(chunk)
    return digest.hexdigest()


def _file_hash(path):
    with Path(path).open('rb') as stream:
        return _hash_stream(stream)


def _signature(node):
    return (node.tag, (node.text or '').strip(), tuple(sorted(node.attrib.items())), tuple(_signature(child) for child in node))


def _children(node, context):
    result = {}
    for child in node:
        if child.tag in result:
            raise ValueError('Duplicate XML record: ' + context + ':' + child.tag)
        result[child.tag] = child
    return result


def _check_ids(root, path):
    holder = root if path.endswith(('/list.xml', '/components/shells.xml')) else root.find('ids')
    if holder is None:
        return
    seen = {}
    for child in holder:
        value = child.findtext('id') if holder is root else child.text
        if value is None:
            continue
        try:
            number = int(value.strip())
        except (ValueError, AttributeError):
            raise ValueError('Invalid registry ID: ' + path + ':' + child.tag)
        if not 0 <= number <= 65535:
            raise ValueError('Registry ID outside uint16: ' + path + ':' + child.tag)
        if number in seen and seen[number] != child.tag:
            raise ValueError('ID collision: ' + path + ':' + str(number) + ' (' + seen[number] + ', ' + child.tag + ')')
        seen[number] = child.tag


def _replace_child(parent, old, new):
    index=list(parent).index(old)
    parent.remove(old)
    replacement=copy.deepcopy(new)
    parent.insert(index,replacement)
    return replacement


def _merge_registry(path, layers, *, replace_layer_indices=()):
    """Union old records; selected marked update layers may replace same-tag records."""
    roots = [parse_xml(raw, item_defs=True) for raw in layers]
    result = copy.deepcopy(roots[0])
    for root in roots:
        _children(root, path)
        _check_ids(root, path)
        if root.attrib != result.attrib:
            raise ValueError('Registry namespace/attribute conflict: ' + path)
    is_list = path.endswith(('/list.xml', '/components/shells.xml'))
    is_additive_effects = path.endswith('/common/gun_effects.xml')
    if not is_list and not is_additive_effects and not any(r.find('ids') is not None or r.find('shared') is not None for r in roots):
        raise ValueError('Unsupported overlapping component XML: ' + path)
    for layer_index,lower in enumerate(roots[1:],start=1):
        replace_allowed=layer_index in replace_layer_indices
        existing = _children(result, path)
        for child in lower:
            target = existing.get(child.tag)
            if target is None:
                result.append(copy.deepcopy(child)); existing[child.tag] = result[-1]
            elif not is_list and child.tag in ('ids', 'shared'):
                if target.attrib != child.attrib or (target.text or '').strip() != (child.text or '').strip():
                    raise ValueError('Registry section conflict: ' + path + ':' + child.tag)
                records = _children(target, path + '/' + child.tag)
                for entry in _children(child, path + '/' + child.tag).values():
                    old = records.get(entry.tag)
                    if old is None:
                        target.append(copy.deepcopy(entry)); records[entry.tag] = target[-1]
                    elif _signature(old) != _signature(entry):
                        if not replace_allowed:
                            raise ValueError('Original registry entry changed: ' + path + ':' + entry.tag)
                        records[entry.tag]=_replace_child(target,old,entry)
            elif _signature(target) != _signature(child):
                if not replace_allowed:
                    raise ValueError('Original registry entry changed: ' + path + ':' + child.tag)
                existing[child.tag]=_replace_child(result,target,child)
    _check_ids(result, path)
    return ET.tostring(result, encoding='utf-8', xml_declaration=True)


def _members(archive):
    result = {}
    for info in archive.infolist():
        name = info.filename; part = PurePosixPath(name)
        if '\\' in name or part.is_absolute() or '..' in part.parts or ':' in name:
            raise ValueError('Invalid archive resource path: ' + name)
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError('Archive symlink: ' + name)
        if info.is_dir() or name.casefold() == 'meta.xml':
            continue
        key = name.casefold()
        if key in result:
            raise ValueError('Duplicate ZIP path: ' + name)
        result[key] = info
    return result


def build_compatible_package(candidate_wotmod, sources, output_dir, *, identity=None, include_packages=()):
    """Build overlap closure and return a manifest; never install any files.

    Large members are streamed and hash-verified. Only overlapping registry XML
    is materialized. Differences in existing records or opaque payloads fail.
    ``identity`` overrides the meta.xml id/name/description of the merged package.
    """
    candidate = Path(candidate_wotmod).resolve(); output = Path(output_dir).resolve()
    label = dict(identity or {})
    candidate_watermarked=package_is_mergeable_tank(candidate)
    requested_watermarks={Path(p).resolve() for p in include_packages}
    meta = {'id': label.get('id', 'tank_workshop.compatible'), 'version': label.get('version', '1.0'),
            'name': label.get('name', 'Tank Workshop Compatible'),
            'description': label.get('description', 'Additive merged resources; install alone')}
    for key, value in meta.items():
        if not str(value).isascii():
            raise ValueError('meta.xml field must be ASCII: ' + key)
    package = output / 'IS7_180_compatible.wotmod'
    if package.exists():
        raise ValueError('Compatibility output already exists: ' + str(package))
    client_root = getattr(sources, 'root', None)
    if client_root is not None and output.is_relative_to(Path(client_root).resolve()):
        raise ValueError('Compatibility output must be outside the client directory.')
    paths = []
    for item in sources.mods:
        path = Path(item).resolve()
        if path != candidate and path not in paths:
            paths.append(path)
    marked_paths={path for path in paths if package_is_mergeable_tank(path)}
    if requested_watermarks-marked_paths:
        raise ValueError('Workshop package inventory changed before integration: '+', '.join(str(p) for p in sorted(requested_watermarks-marked_paths)))
    watermarked_sources=[path for path in paths if path in requested_watermarks]
    if candidate_watermarked or watermarked_sources:
        meta['description']=marked_description(meta['description'])
    with ExitStack() as stack:
        archives = {p: stack.enter_context(zipfile.ZipFile(p)) for p in [candidate, *paths]}
        members = {p: _members(z) for p, z in archives.items()}
        resource_keys = {p: {k for k in entries if k.startswith('res/')} for p, entries in members.items()}
        absorbed=[p for p in paths if p in requested_watermarks]
        occupied=set(resource_keys[candidate])
        for path in absorbed:occupied.update(resource_keys[path])
        while True:
            found = [p for p in paths if p not in absorbed and resource_keys[p] & occupied]
            if not found:
                break
            for path in found:
                absorbed.append(path); occupied.update(resource_keys[path])
        ordered = [p for p in paths if p in absorbed] + [candidate]
        owners = {}
        for path in ordered:
            for key, info in members[path].items():
                owners.setdefault(key, []).append((path, info))
        hashes = {}; merged = {}; replacements = {}; conflicts = []; overwritten = []; loose_overrides = []; watermark_overrides=[]
        loose_root = Path(getattr(sources, 'loose', '')) if getattr(sources, 'loose', None) else None
        marked_source_set=set(watermarked_sources)
        for key, entries in owners.items():
            name = entries[0][1].filename
            loose_raw = None
            if loose_root is not None and key.startswith('res/'):
                relative = PurePosixPath(name).relative_to('res')
                loose_path = loose_root.joinpath(*relative.parts)
                if loose_path.is_file():
                    resolved = loose_path.resolve()
                    if not resolved.is_relative_to(loose_root.resolve()):
                        raise ValueError('Loose resource escapes client resource root: ' + str(loose_path))
                    loose_raw = loose_path.read_bytes()
            archive_raw = [archives[p].read(info) for p, info in entries]
            loose_hash = hashlib.sha256(loose_raw).hexdigest() if loose_raw is not None else None
            loose_differs = loose_hash is not None and any(loose_hash != hashlib.sha256(raw).hexdigest() for raw in archive_raw)
            candidate_index=next((index for index,(path,_info) in enumerate(entries) if path==candidate),None)
            marked_update=(candidate_watermarked and candidate_index is not None and
                           all(path==candidate or path in marked_source_set for path,_info in entries))
            replace_layers=(candidate_index,) if marked_update else ()
            if len(entries) > 1 or loose_differs:
                conflicts.append(name)
                if _REGISTRY.fullmatch(key):
                    layers = archive_raw + ([loose_raw] if loose_differs else [])
                    merged[key] = _merge_registry(name,layers,replace_layer_indices=replace_layers)
                    overwritten.append(name)
                    if marked_update and any(raw!=archive_raw[candidate_index] for index,raw in enumerate(archive_raw) if index!=candidate_index):
                        watermark_overrides.append({'path':name,'source':str(candidate),'source_sha256':hashlib.sha256(archive_raw[candidate_index]).hexdigest(),'action':'prefer_marked_candidate_records'})
                    if loose_differs:
                        loose_overrides.append({'path':name,'source':str(loose_path),'source_sha256':hashlib.sha256(loose_raw).hexdigest(),'action':'registry_union'})
                    continue
            for (path, info), raw in zip(entries, archive_raw):
                hashes[(path, key)] = hashlib.sha256(raw).hexdigest()
            if len({hashes[(p, key)] for p, _ in entries}) > 1:
                if not marked_update:
                    raise ValueError('Non-registry resource collision: ' + name)
                chosen=archive_raw[candidate_index]
                replacements[key]=chosen
                watermark_overrides.append({'path':name,'source':str(candidate),'source_sha256':hashlib.sha256(chosen).hexdigest(),'action':'prefer_marked_candidate_resource'})
            if loose_differs:
                program_suffixes={'.py','.pyc','.pyo','.pyd','.dll','.exe','.js','.bat','.cmd','.ps1','.vbs','.jar','.msi','.com','.scr','.sh'}
                if Path(name).suffix.casefold() in program_suffixes:
                    loose_overrides.append({'path':name,'source':str(loose_path),'source_sha256':loose_hash,'action':'retain_package_program_for_provenance_review'})
                    continue
                replacements[key] = loose_raw
                loose_overrides.append({'path':name,'source':str(loose_path),'source_sha256':loose_hash,'action':'preserve_runtime_loose_precedence'})
        source_shas = {p: _file_hash(p) for p in ordered}
        output.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            with zipfile.ZipFile(package, 'x', zipfile.ZIP_STORED, allowZip64=True) as target:
                created = True
                target.writestr('meta.xml', ('<?xml version="1.0" encoding="utf-8"?><root>'
                                             '<id>%s</id><version>%s</version><name>%s</name>'
                                             '<description>%s</description></root>'
                                             % (meta['id'], meta['version'], meta['name'],
                                                meta['description'])).encode('utf-8'))
                dirs = {'res/'}
                for entries in owners.values():
                    parts = entries[0][1].filename.split('/')[:-1]
                    dirs.update('/'.join(parts[:n]) + '/' for n in range(1, len(parts) + 1))
                for directory in sorted(dirs):
                    target.writestr(directory, b'')
                for key, entries in sorted(owners.items()):
                    path, info = entries[0]
                    if key in merged:
                        raw = merged[key]
                        target.writestr(info.filename, raw)
                    elif key in replacements:
                        raw = replacements[key]
                        target.writestr(info.filename, raw)
                    else:
                        # Known sizes let small resources retain ordinary local
                        # headers, which the client's ZIP reader expects. Keep
                        # ZIP64 available for genuinely large streamed members.
                        output_info = zipfile.ZipInfo(info.filename)
                        output_info.file_size = info.file_size
                        output_info.compress_type = zipfile.ZIP_STORED
                        with archives[path].open(info) as source, target.open(
                                output_info, 'w', force_zip64=info.file_size >= zipfile.ZIP64_LIMIT) as dest:
                            for chunk in iter(lambda: source.read(_CHUNK), b''):
                                dest.write(chunk)
            preserved = []
            with zipfile.ZipFile(package) as verified:
                final = _members(verified)
                if set(final) != set(owners):
                    raise ValueError('Output member inventory mismatch.')
                for key, entries in owners.items():
                    with verified.open(final[key]) as stream:
                        actual = _hash_stream(stream)
                    if key in merged:
                        if actual != hashlib.sha256(merged[key]).hexdigest():
                            raise ValueError('Output registry verification failed: ' + final[key].filename)
                    elif key in replacements:
                        expected = hashlib.sha256(replacements[key]).hexdigest()
                        if actual != expected:
                            raise ValueError('Output loose resource verification failed: ' + final[key].filename)
                    else:
                        for path, info in entries:
                            if actual != hashes[(path, key)]:
                                raise ValueError('Original payload changed: ' + info.filename)
                            if path != candidate:
                                preserved.append({'source': str(path), 'path': info.filename, 'sha256': actual})
            for path in ordered:
                if _file_hash(path) != source_shas[path]:
                    raise ValueError('Source archive changed during integration: ' + str(path))
            for item in loose_overrides:
                if _file_hash(item['source']) != item['source_sha256']:
                    raise ValueError('Loose resource changed during integration: ' + item['source'])
        except Exception:
            if created and package.is_file():
                package.unlink()
            raise
    return {
        'package': str(package), 'path': str(package), 'sha256': _file_hash(package),
        'absorbed_packages': [{'path': str(p), 'sha256': source_shas[p]} for p in ordered if p != candidate],
        'watermarked_packages': [{'path':str(p),'sha256':source_shas[p]} for p in watermarked_sources],
        'absorption_reasons': [{'path':str(p),'reason':'cyber_watermark' if p in requested_watermarks else 'resource_overlap_closure'} for p in ordered if p != candidate],
        'candidate': {'path': str(candidate), 'sha256': source_shas[candidate]},
        'preserved_members': len(preserved), 'preserved_member_hashes': preserved,
        'overwritten_paths': sorted(overwritten), 'conflict_paths': sorted(conflicts),
        'loose_overrides': loose_overrides,
        'watermark_overrides':watermark_overrides,
        'original_entries_stable': True, 'deployment_performed': False,
        'installation': {'disable': [str(p) for p in ordered if p != candidate] + ([str(candidate)] if candidate in [Path(p).resolve() for p in sources.mods] else []), 'install': str(package)},
    }
