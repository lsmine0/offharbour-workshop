"""Finalize a TAP candidate against the currently installed package namespace.

Delivery contract enforced here:

* the export directory root holds exactly one installable ``<name>.wotmod``;
* every intermediate (staging tree, py2.7 source, res_mods sidecar, merged
  compatibility build, per-stage manifests) lives under ``work/``;
* every report intended for a human lives under ``debug/``;
* the promoted package is re-verified against the client's package rules
  (root ``meta.xml``, members under ``res/``, no ZIP64 local headers, no
  duplicate member names).
"""
from pathlib import Path
import hashlib
import json
import re
import struct
import zipfile
from .package_integration import build_compatible_package
from .watermark import scan_watermarked_packages,combined_package_identity

WORK_DIR = 'work'
DEBUG_DIR = 'debug'
INSTALL_HINT = 'Install only this one file: '
INTERMEDIATE_DIRS = ('data', 'py2_src', 'res_mods', 'compatibility')
REPORT_FILES = ('tap_manifest.json', 'load_diagnostics.json', 'candidate_manifest.json', 'vehicle_manifest.json')
META_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
META_VERSION = re.compile(r'^[0-9]+(?:\.[0-9]+){0,3}$')


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def zip64_local_headers(package):
    """Return members whose *local* header carries a ZIP64 extra field."""
    hits = []
    with zipfile.ZipFile(package) as archive, Path(package).open('rb') as raw:
        for info in archive.infolist():
            raw.seek(info.header_offset)
            header = raw.read(30)
            if len(header) != 30 or header[:4] != b'PK\x03\x04':
                continue
            name_length, extra_length = struct.unpack('<HH', header[26:30])
            raw.seek(info.header_offset + 30 + name_length)
            extra = raw.read(extra_length)
            cursor = 0
            while cursor + 4 <= len(extra):
                header_id, size = struct.unpack('<HH', extra[cursor:cursor + 4])
                if header_id == 0x0001:
                    hits.append(info.filename)
                    break
                cursor += 4 + size
    return hits


def verify_installable_package(package):
    """Check one .wotmod against the client's package rules; raise on failure."""
    path = Path(package)
    problems = []
    if not path.is_file():
        raise ValueError('Installable package missing: ' + str(path))
    details = {'path': str(path.resolve()), 'sha256': _sha256(path), 'members': 0, 'directories': 0,
               'size': path.stat().st_size}
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        directories = [name for name in names if name.endswith('/')]
        members = [name for name in names if not name.endswith('/')]
        details['members'] = len(members)
        details['directories'] = len(directories)
        if 'meta.xml' not in members:
            problems.append('Package root is missing meta.xml')
        for name in members:
            if name == 'meta.xml':
                continue
            if not name.startswith('res/'):
                problems.append('Member not under res/: ' + name)
            if '\\' in name or name.startswith('/') or '..' in name.split('/') or ':' in name:
                problems.append('Illegal member path: ' + name)
        folded = {}
        for name in names:
            folded.setdefault(name.casefold(), []).append(name)
        duplicates = [values for values in folded.values() if len(values) > 1]
        if duplicates:
            problems.append('Duplicate member: ' + ', '.join(values[0] for values in duplicates[:5]))
        empty = [info.filename for info in infos if info.file_size == 0 and not info.filename.endswith('/')]
        details['empty_members'] = empty
        if 'meta.xml' in members:
            try:
                import xml.etree.ElementTree as ET
                root = ET.fromstring(archive.read('meta.xml'))
            except Exception as error:
                problems.append('meta.xml cannot be parsed: ' + str(error))
                root = None
            if root is not None:
                meta_id = (root.findtext('id') or '').strip()
                meta_version = (root.findtext('version') or '').strip()
                details['meta_id'] = meta_id
                details['meta_version'] = meta_version
                if not META_ID.fullmatch(meta_id):
                    problems.append('meta.xml id is non-compliant: ' + repr(meta_id))
                if not META_VERSION.fullmatch(meta_version):
                    problems.append('meta.xml version is non-compliant: ' + repr(meta_version))
        vehicle_definitions = [name for name in members
                               if re.fullmatch(r'res/scripts/item_defs/vehicles/[^/]+/[^/]+\.xml', name)]
        details['vehicle_definitions'] = vehicle_definitions
        stray_test = sorted(name for name in vehicle_definitions
                            if 'test' in Path(name).stem.casefold() or 'probe' in Path(name).stem.casefold())
        details['test_vehicle_definitions'] = stray_test
    zip64 = zip64_local_headers(path)
    details['zip64_local_headers'] = zip64
    if zip64:
        problems.append('Local header has ZIP64 extension field: ' + ', '.join(zip64[:5]))
    if problems:
        raise ValueError('Installable package self-check failed: ' + '；'.join(problems))
    return details


def _relative_inside(path, root):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve())
    except (ValueError, OSError):
        return None


SHARED_META_IDS = ('tank_workshop.candidate', 'tank_workshop.compatible')


def normalize_package_identity(package, name):
    """Give every delivered package its own meta id; replace the shared default.

    pack_wotmod defaults to one constant id, so two exports of different
    vehicles would both claim ``tank_workshop.candidate``. Only that shared
    default is rewritten; an explicit id is left alone.
    """
    import xml.etree.ElementTree as ET
    path = Path(package)
    with zipfile.ZipFile(path) as archive:
        if 'meta.xml' not in archive.namelist():
            return {'rewritten': False, 'id': None}
        root = ET.fromstring(archive.read('meta.xml'))
    element = root.find('id')
    current = (element.text or '').strip() if element is not None else ''
    if current not in SHARED_META_IDS:
        return {'rewritten': False, 'id': current}
    wanted = 'tank_workshop.' + str(name)
    if element is None:
        element = ET.SubElement(root, 'id')
    element.text = wanted
    temporary = path.with_name(path.name + '.identity_tmp')
    try:
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(temporary, 'x', zipfile.ZIP_STORED) as target:
            target.writestr('meta.xml', ET.tostring(root, encoding='utf-8', xml_declaration=True))
            for info in source.infolist():
                if info.filename == 'meta.xml':
                    continue
                if info.is_dir():
                    target.writestr(info.filename, b'')
                    continue
                entry = zipfile.ZipInfo(info.filename)
                entry.file_size = info.file_size
                entry.compress_type = zipfile.ZIP_STORED
                entry.external_attr = info.external_attr
                with source.open(info) as reader, target.open(
                        entry, 'w', force_zip64=info.file_size >= zipfile.ZIP64_LIMIT) as writer:
                    for chunk in iter(lambda: reader.read(1024 * 1024), b''):
                        writer.write(chunk)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {'rewritten': True, 'id': wanted, 'previous': current}


def _rebase(text, out, work):
    if not isinstance(text, str) or not text:
        return text
    relative = _relative_inside(text, out)
    if relative is None:
        return text
    if relative.parts and relative.parts[0] in INTERMEDIATE_DIRS:
        return str(work / relative)
    return str(out / relative)


def converge_delivery(report, output_dir, *, name=None, version=None):
    """Promote the single installable package and push intermediates into work/debug."""
    out = Path(output_dir).resolve()
    if not out.is_dir():
        raise ValueError('Delivery directory does not exist: ' + str(out))
    work = out / WORK_DIR
    debug = out / DEBUG_DIR
    final_source = Path(report['wotmod']['path']).resolve()
    if not final_source.is_file():
        raise ValueError('Final package missing: ' + str(final_source))
    target_name = (name or final_source.stem) + '.wotmod'
    allowed = set(INTERMEDIATE_DIRS) | {target_name, WORK_DIR, DEBUG_DIR} | set(REPORT_FILES)
    strays = sorted(item.name for item in out.iterdir() if item.name not in allowed)
    if strays:
        raise ValueError('Export directory root has extra entries: ' + ', '.join(strays))
    work.mkdir(exist_ok=True)
    debug.mkdir(exist_ok=True)
    relocated = []
    for item in INTERMEDIATE_DIRS:
        source = out / item
        if not source.exists():
            continue
        target = work / item
        if target.exists():
            raise ValueError('Delivery directory already has intermediate artifacts: ' + str(target))
        source.replace(target)
        relocated.append({'name': item, 'path': str(target)})
    relative = _relative_inside(final_source, out)
    if relative is not None:
        promoted = work / relative
        if not promoted.is_file():
            raise ValueError('Final package not found after migrating intermediates: ' + str(promoted))
        final_source = promoted
    final = out / target_name
    if final.exists() and final.resolve() != final_source.resolve():
        raise ValueError('Delivery directory already has a same-named deliverable: ' + str(final))
    if final_source.resolve() != final.resolve():
        final_source.replace(final)
    identity = normalize_package_identity(final, name or final.stem)
    details = verify_installable_package(final)
    standalone = report.get('standalone_candidate')
    if isinstance(standalone, dict) and standalone.get('path'):
        standalone['path'] = _rebase(standalone['path'], out, work)
    for item in report.get('pyc') or []:
        if isinstance(item, dict) and item.get('path'):
            item['path'] = _rebase(item['path'], out, work)
    if report.get('res_mods'):
        report['res_mods'] = _rebase(report['res_mods'], out, work)
    manifest = report.get('vehicle_manifest')
    if isinstance(manifest, str) and manifest.split('/', 1)[0] in INTERMEDIATE_DIRS:
        report['vehicle_manifest'] = WORK_DIR + '/' + manifest
    wotmod = dict(report['wotmod'])
    wotmod.update(path=str(final), sha256=details['sha256'])
    report['wotmod'] = wotmod
    compatibility = report.get('compatibility')
    disable = []
    if isinstance(compatibility, dict):
        if isinstance(compatibility.get('candidate'), dict) and compatibility['candidate'].get('path'):
            compatibility['candidate']['path'] = _rebase(compatibility['candidate']['path'], out, work)
        installation = compatibility.get('installation')
        if isinstance(installation, dict):
            disable = [str(item) for item in installation.get('disable', [])
                       if _relative_inside(item, out) is None]
            installation['disable'] = disable
            installation['install'] = str(final)
        if compatibility.get('required'):
            for key in ('package', 'path'):
                if isinstance(compatibility.get(key), str):
                    compatibility[key] = str(final)
            if identity.get('rewritten'):
                compatibility['sha256'] = details['sha256']
    conflicts = [{'package': item.get('package'), 'paths': item.get('paths', [])}
                 for item in report.get('package_path_conflicts') or []]
    steps = []
    if disable:
        steps.append('Back up and remove these old packages first: ' + '；'.join(disable))
    destination = '<client root>/mods/' + (version or '<version directory>')
    steps.append(INSTALL_HINT + str(final) + '  Copy to ' + destination)
    report['delivery'] = {
        'install': str(final),
        'install_hint': INSTALL_HINT + str(final),
        'install_into': destination,
        'install_steps': steps,
        'single_file': True,
        'deliverables': [final.name],
        'work_dir': str(work),
        'debug_dir': str(debug),
        'intermediates': relocated,
        'merged_with_installed': bool(disable),
        'disable_before_install': disable,
        'conflicting_packages': [item['package'] for item in conflicts],
        'conflict_rule': 'The client loads packages in package-name order; when member paths overlap, the later-loaded whole package is ignored.',
        'package': details,
        'meta_identity': identity,
    }
    report['layout'] = {'root': str(out), 'deliverables': [final.name],
                        'intermediate_dirs': [WORK_DIR, DEBUG_DIR]}
    remaining = sorted(item.name for item in out.iterdir()
                       if item.name not in {target_name, WORK_DIR, DEBUG_DIR})
    if remaining:
        raise ValueError('Delivery directory root still has intermediate artifacts: ' + ', '.join(remaining))
    if report.get('kind')=='tap_export':
        from .mod_manager import record_composition
        integration=report.get('compatibility') or {}
        candidate=(integration.get('candidate') or {}).get('path') or str(final)
        report['component_management']=record_composition(final,candidate,
            integration.get('absorbed_packages') or [],report.get('new_component_name') or name or final.stem)
    return report


def delivery_hint(report):
    return (report.get('delivery') or {}).get('install_hint', '')


def prepare_compatible_delivery(report,sources,output_dir,*,name=None,display_name=None):
    report['new_component_name']=display_name or name or Path(report['wotmod']['path']).stem
    candidate=Path(report['wotmod']['path']).resolve()
    with zipfile.ZipFile(candidate) as archive:
        paths={n.casefold() for n in archive.namelist() if n.startswith('res/') and not n.endswith('/')}
    overlaps=[];loose_overlaps=[]
    loose_root=getattr(sources,'loose',None)
    for package in sources.mods:
        package=Path(package).resolve()
        if package==candidate:continue
        with zipfile.ZipFile(package) as archive:
            shared=paths.intersection(n.casefold() for n in archive.namelist() if n.startswith('res/') and not n.endswith('/'))
        if shared:overlaps.append({'package':str(package),'paths':sorted(shared)})
    if loose_root is not None:
        with zipfile.ZipFile(candidate) as archive:
            for member in archive.namelist():
                if member.endswith('/') or not member.casefold().startswith('res/'):continue
                relative=Path(member[4:].replace('/', '/'))
                loose=Path(loose_root)/relative
                if loose.is_file() and hashlib.sha256(loose.read_bytes()).hexdigest()!=hashlib.sha256(archive.read(member)).hexdigest():
                    loose_overlaps.append({'path':member,'source':str(loose)})
    report['package_path_conflicts']=overlaps
    report['loose_path_conflicts']=loose_overlaps
    watermarked=[item for item in scan_watermarked_packages(sources)
                 if Path(item['path']).resolve()!=candidate]
    report['watermarked_packages']=watermarked
    if overlaps or loose_overlaps or watermarked:
        identity={'id':'tank_workshop.'+(name or 'compatible'),'name':name or 'Tank Workshop Compatible',
                  'description':'Merged with installed packages; install this one alone'}
        composition=None
        if watermarked:
            composition=combined_package_identity([item['path'] for item in watermarked],display_name or name or candidate.stem)
            identity['description']+=' | '+composition['description_token']
        integrated=build_compatible_package(candidate,sources,Path(output_dir)/'compatibility',
                                            identity=identity,
                                            include_packages=[item['path'] for item in watermarked])
        integrated['required']=True
        if composition:
            integrated['composition']=composition['components']
            integrated['combined_filename']=composition['filename']
        (Path(output_dir)/'compatibility'/'integration_manifest.json').write_text(json.dumps(integrated,ensure_ascii=False,indent=2),encoding='utf-8')
        report['standalone_candidate']=dict(report['wotmod'])
        report['wotmod']={'path':integrated['package'],'sha256':integrated['sha256'],'registration_checked':True,'compatibility_integrated':True}
        report['compatibility']=integrated
        report['warnings']=report.get('warnings',[])+['Before installing a compatibility integration package, back up and remove the old packages listed in installation.disable; do not install simultaneously with the integrated package. Original resources keep per-member hashes, old registrations unchanged item by item.']
    else:
        report['compatibility']={'required':False,'installation':{'disable':[],'install':str(candidate)}}
    return report


PROGRAM_SUFFIXES = frozenset({'.exe', '.dll', '.pyd', '.py', '.pyc', '.pyo',
    '.bat', '.cmd', '.ps1', '.vbs', '.js', '.jar', '.msi', '.com', '.scr', '.sh'})


def verify_no_added_programs(package, *, compatibility=None):
    """No new program payloads. Prove any inherited TAP modules byte-for-byte."""
    compatibility = compatibility or {}
    allowed_sources = {str(Path(item['path']).resolve()): item.get('sha256') for item in
                       compatibility.get('absorbed_packages', []) if item.get('path')}
    source_hashes = {}
    inherited = {str(item['path']).casefold(): item for item in
                 compatibility.get('preserved_member_hashes', []) if item.get('path')}
    details = verify_installable_package(package)
    retained, rejected = [], []
    module_suffixes = {'.pyc', '.js'}
    with zipfile.ZipFile(package) as archive:
        for entry in archive.infolist():
            suffix = Path(entry.filename).suffix.casefold()
            if entry.is_dir() or suffix not in PROGRAM_SUFFIXES:
                continue
            proof = inherited.get(entry.filename.casefold())
            if suffix not in module_suffixes or not proof or not proof.get('source'):
                rejected.append(entry.filename); continue
            source = str(Path(proof['source']).resolve())
            if source not in allowed_sources:
                rejected.append(entry.filename); continue
            raw = archive.read(entry)
            if suffix == '.pyc' and raw[:4] != b'\x03\xf3\x0d\x0a':
                rejected.append(entry.filename); continue
            if source not in source_hashes:
                source_hashes[source] = _sha256(source)
            if source_hashes[source] != allowed_sources[source]:
                rejected.append(entry.filename); continue
            actual = hashlib.sha256(raw).hexdigest()
            if actual != proof.get('sha256'):
                rejected.append(entry.filename); continue
            with zipfile.ZipFile(source) as original:
                original_hash = hashlib.sha256(original.read(proof['path'])).hexdigest()
            if original_hash != actual:
                rejected.append(entry.filename); continue
            retained.append(dict(path=entry.filename, source=source, sha256=actual))
    if rejected:
        raise ValueError('Export detected new program members, not delivered: ' + '；'.join(rejected[:10]))
    details.update(data_only=not retained, added_program_members=[], inherited_program_members=retained)
    return details


def new_export_build_dir():
    """Keep reports and staging in the application's cache, not user output."""
    import tempfile
    cache = Path(__file__).resolve().parent.parent / 'artifacts' / 'export_cache'
    cache.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix='export_', dir=cache)) / 'build'


def publish_wotmod_only(report, output_file, *, require_tap=False, overwrite=False):
    """Publish exactly one checked data package, preserving existing user files."""
    import shutil
    destination = Path(output_file).resolve()
    if destination.suffix.casefold() != '.wotmod':
        raise ValueError('Export file extension must be .wotmod')
    if destination.exists() and not overwrite:
        raise ValueError('Export file already exists, original file unchanged, please choose another name: ' + str(destination))
    if destination.exists() and overwrite:
        destination.unlink()
    check = report.get('compatibility_check') or {}
    if check.get('status') != 'ready' or not (report.get('delivery') or {}).get('compatibility_checked'):
        raise ValueError('TAP/resource compatibility check not yet passed, no file delivered.')
    tap = check.get('tap') or {}
    if require_tap and not tap.get('detected'):
        raise ValueError('Current client has no TAP detected; please select a client with TAP installed, then verify the export.')
    standalone = report.get('standalone_candidate') or {}
    if standalone.get('path'):
        verify_no_added_programs(standalone['path'])
    source = Path(report['wotmod']['path']).resolve()
    proof = verify_no_added_programs(source, compatibility=report.get('compatibility'))
    if not destination.parent.is_dir():
        raise ValueError('Please select an existing export parent directory: ' + str(destination.parent))
    created = False
    try:
        with source.open('rb') as reader, destination.open('xb') as writer:
            created = True
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        if _sha256(destination) != proof['sha256']:
            raise ValueError('Delivery file hash verification failed')
    except Exception:
        # Only remove the exact file created by this call, never existing data.
        if created and destination.resolve() == destination and destination.is_file():
            destination.unlink()
        raise
    previous = str(source)
    install = str(destination)
    report['wotmod'] = dict(report['wotmod'], path=install, sha256=proof['sha256'])
    delivery = report['delivery']
    delivery.update(install=install, install_hint=INSTALL_HINT + install,
        single_file=True, data_only=proof['data_only'], deliverables=[destination.name],
        program_files=[], added_program_members=[],
        inherited_program_members=proof['inherited_program_members'],
        package=dict(proof, path=install), cache_package=previous)
    delivery['install_steps'] = [step.replace(previous, install) for step in delivery.get('install_steps', [])]
    check['install'] = install
    tap['install'] = install
    compatibility = report.get('compatibility') or {}
    if isinstance(compatibility.get('installation'), dict):
        compatibility['installation']['install'] = install
    for key in ('package', 'path'):
        if compatibility.get(key) == previous:
            compatibility[key] = install
    report['layout'] = dict(root=str(destination.parent), deliverables=[destination.name],
        intermediate_dirs=[], cache_dir=delivery['work_dir'])
    return report


def installed_load_conflicts(package, mods_dir):
    """Packages already in mods/ that make the client ignore ``package``.

    The client loads one package per res/ member path; the later package is
    dropped whole. Report every installed package sharing any res/ path so the
    installer can be told exactly what to move out.
    """
    target = Path(package)
    with zipfile.ZipFile(target) as archive:
        mine = {name.casefold() for name in archive.namelist()
                if not name.endswith('/') and name.casefold().startswith('res/')}
    found = []
    for candidate in sorted(Path(mods_dir).glob('*.wotmod')):
        if candidate.resolve() == target.resolve():
            continue
        try:
            with zipfile.ZipFile(candidate) as archive:
                theirs = {name.casefold() for name in archive.namelist()
                          if not name.endswith('/') and name.casefold().startswith('res/')}
        except (OSError, zipfile.BadZipFile):
            continue
        shared = mine & theirs
        if shared:
            found.append({'package': str(candidate), 'shared_paths': len(shared),
                          'sample': sorted(shared)[:3]})
    return found


def supersede_contained_packages(package, mods_dir, *, reserved_dirs=()):
    """Plan replacement of contained packages without renaming or deployment.

    Resource path overlap remains a conflict regardless of filename order.
    ``reserved_dirs`` is retained for call compatibility; no paths are mutated.
    """
    target = Path(package).resolve()
    conflicts = installed_load_conflicts(target, mods_dir)
    if not conflicts:
        return {'strategy': 'no_conflict', 'renamed': None, 'contained': [], 'unresolved': []}
    mine = {name for name in _member_names(target) if name.startswith('res/') and not name.endswith('/')}
    contained, unresolved = [], []
    for item in conflicts:
        theirs = {name for name in _member_names(item['package'])
                  if name.startswith('res/') and not name.endswith('/')}
        (contained if theirs <= mine else unresolved).append(item)
    if unresolved:
        return {'strategy': 'blocked', 'renamed': None, 'contained': contained,
                'unresolved': unresolved}
    return {'strategy': 'replace_contained_packages', 'renamed': None,
            'contained': contained, 'unresolved': [], 'package': str(target)}


def update_delivery_package_path(report, new_path):
    """Propagate an explicitly selected delivery path through report fields."""
    new_path=str(Path(new_path).resolve())
    old_path=str((report.get('wotmod') or {}).get('path') or '')
    if not old_path or old_path==new_path:
        return report
    report['wotmod']['path']=new_path
    delivery=report.get('delivery') or {}
    delivery['install']=new_path
    delivery['install_hint']=INSTALL_HINT+new_path
    delivery['install_steps']=[step.replace(old_path,new_path) for step in delivery.get('install_steps',[])]
    package=delivery.get('package')
    if isinstance(package,dict):package['path']=new_path
    compatibility=report.get('compatibility') or {}
    for key in ('package','path'):
        if compatibility.get(key)==old_path:compatibility[key]=new_path
    installation=compatibility.get('installation')
    if isinstance(installation,dict) and installation.get('install')==old_path:
        installation['install']=new_path
    check=report.get('compatibility_check') or {}
    if check.get('install')==old_path:check['install']=new_path
    tap=check.get('tap') or {}
    if tap.get('install')==old_path:tap['install']=new_path
    layout=report.get('layout')
    if isinstance(layout,dict):layout['deliverables']=[Path(new_path).name]
    return report


def apply_superset_load_order(report, load):
    """Record a replacement plan; contained old packages must leave mods first.

    The historical function name remains for callers. It performs no rename,
    installation, backup, removal or filename-based load-order workaround.
    """
    if load.get('strategy') != 'replace_contained_packages':
        return report
    delivery = report.setdefault('delivery', {})
    compatibility = report.setdefault('compatibility', {})
    installation = compatibility.setdefault('installation', {})
    check = report.setdefault('compatibility_check', {})
    tap = check.setdefault('tap', {})
    previous = []
    for rows in (delivery.get('disable_before_install', []), installation.get('disable', []),
                 check.get('disable_before_install', []), tap.get('disable_before_install', []),
                 [item['package'] for item in load.get('contained', [])]):
        for path in rows or []:
            if path not in previous:
                previous.append(path)
    delivery['superseded_packages'] = list(previous)
    delivery['disable_before_install'] = list(previous)
    installation['disable'] = list(previous)
    check['disable_before_install'] = list(previous)
    tap['disable_before_install'] = list(previous)
    delivery['load_order_strategy'] = check['load_order_strategy'] = 'replace_contained_packages'
    delivery['install_steps'] = [
        'Before install, back up these old packages outside the client and remove from mods: ' + '；'.join(previous),
        delivery.get('install_hint', INSTALL_HINT + str(load.get('package', ''))) +
        ' Copy to the client mods directory; confirm old packages are removed, do not rely on filename sort to overwrite same-named resources.',
    ]
    warning = 'The deliverable fully contains these conflicting old packages; before install, back up and remove from mods, do not install side by side or rely on filename sort to overwrite.'
    warnings = check.setdefault('warnings', [])
    warnings[:] = [item for item in warnings
                   if 'Old packages can stay in mods' not in item and 'Prerequisite filename guarantee' not in item]
    if warning not in warnings:
        warnings.append(warning)
    return report


def _member_names(package):
    with zipfile.ZipFile(package) as archive:
        return {name.casefold() for name in archive.namelist()}
