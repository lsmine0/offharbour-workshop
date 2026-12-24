"""Read-only export gates; planned installation is never deployed here."""
import copy
from contextlib import ExitStack
import hashlib
import re
from pathlib import Path, PurePosixPath
import zipfile
from .id_inventory import scan_installed_ids
from .vehicles import ClientSources
from .package_integration import _merge_registry, _signature
from .native import parse_xml
from .watermark import scan_watermarked_packages,package_is_mergeable_tank

SCHEMA = 'tank_workshop.compatibility_check.v1'
RULE = 'Must back up and remove the old packages in disable_before_install first, then install the install integration package; simultaneous installation is forbidden.'
TAP_RULE = 'Export result must be TAP compatible: the integration package will merge TAP members, and the original TAP package must be removed before installation.'
TAP_MISSING = 'No TAP detected; export as an ordinary package.'
TAP_NAME_HINTS = ('tankaddonpack', 'tank_addon_pack', 'Tank Add-on Pack')
TAP_MIN_NATIONS = 3
TAP_MIN_MEMBERS = 20
TAP_BULK_MEMBERS = 500
_TAP_LIST = re.compile(r'^res/scripts/item_defs/vehicles/([^/]+)/list\.xml$', re.IGNORECASE)
_TAP_COMPONENT = re.compile(r'^res/scripts/item_defs/vehicles/([^/]+)/components/[^/]+\.xml$', re.IGNORECASE)
TAP_REGISTRY_MEMBER = re.compile(
    r'^res/scripts/item_defs/vehicles/[^/]+/(?:list\.xml|components/[^/]+\.xml)$', re.IGNORECASE)


def _identity(path):
    return str(Path(path).resolve()).casefold()


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def tap_library_candidates(sources, workspace_root=None):
    """Return preferred TAP 1.7 library archives when the active mods lack TAP."""
    client_root = getattr(sources, 'root', None)
    workspace = Path(workspace_root) if workspace_root is not None else Path(__file__).resolve().parent.parent
    wanted_name = 'TankAddonPack_TankAddonPack_1.7.wotmod'
    candidates = []
    if client_root is not None:
        backup_root = Path(client_root) / 'backups'
        if backup_root.is_dir():
            candidates.extend(sorted(backup_root.rglob(wanted_name), key=lambda p: str(p).casefold()))
    canonical = (workspace / 'Mod finished package' / 'Addon Tanks' /
                 'TAP 1.7 Tank Add-on Pack' / wanted_name)
    if canonical.is_file():
        candidates.append(canonical)
    result, seen = [], set()
    for path in candidates:
        identity = _identity(path)
        if identity not in seen and path.is_file():
            seen.add(identity); result.append(path.resolve())
    return result


def attach_tap_library(sources, workspace_root=None):
    """Add a library TAP to the read-only source list only when active TAP is absent."""
    sources.include_tap_library = True
    sources.tap_library_workspace_root = workspace_root
    active = find_tap_packages(sources)
    if active:
        return None
    for candidate in tap_library_candidates(sources, workspace_root):
        found = find_tap_packages(type('SourcesView', (), {'mods': [candidate]})())
        if found:
            path = Path(found[0]['path'])
            if not any(_identity(existing) == _identity(path) for existing in sources.mods):
                sources.mods.append(path)
            sources.tap_library_package = str(path)
            return str(path)
    sources.tap_library_package = None
    return None


def find_tap_packages(sources):
    'Identify TAP by package contents; the file name is only a weak hint.\n\n    Structural signal: several nations\' ``list.xml`` plus a member count that a\n    single-vehicle add-on cannot reach. Name signal: the shipped\n    ``TankAddonPack_TankAddonPack_*.wotmod`` naming, accepted when the package also\n    carries several national registries or bulk members. Unreadable packages\n    are skipped; an empty list means "no TAP detected".\n    '
    found, seen = [], set()
    for raw in getattr(sources, 'mods', ()) or ():
        path = Path(raw)
        if _identity(path) in seen:
            continue
        seen.add(_identity(path))
        try:
            with zipfile.ZipFile(path) as archive:
                names = [name.replace('\\', '/').lstrip('./') for name in archive.namelist()
                         if not name.endswith('/')]
        except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
            continue
        generated_workshop=package_is_mergeable_tank(path)
        nations = sorted({match.group(1).casefold()
                          for match in (_TAP_LIST.match(name) for name in names) if match})
        component_nations = sorted({match.group(1).casefold()
                                    for match in (_TAP_COMPONENT.match(name) for name in names) if match})
        member_count = len(names)
        hint = any(token in path.stem.casefold() for token in TAP_NAME_HINTS)
        structural = not generated_workshop and len(nations) >= TAP_MIN_NATIONS and member_count >= TAP_MIN_MEMBERS
        labelled = hint and (len(nations) >= 2 or member_count >= TAP_BULK_MEMBERS)
        if not (structural or labelled):
            continue
        try:
            sha256 = _file_sha256(path)
        except OSError:
            continue
        found.append({'path': str(path.resolve()), 'sha256': sha256, 'nations': nations,
                      'component_nations': component_nations, 'member_count': member_count,
                      'registry_members': sorted(name for name in names
                                                 if TAP_REGISTRY_MEMBER.match(name)),
                      'name_hint': hint,
                      'criteria': ('Multi-nation registry' if structural else '') +
                                  ('+name hint' if hint else '')})
    return found


def _tap_block(sources, check):
    """Record TAP presence without ever blocking on presence alone."""
    try:
        packages = find_tap_packages(sources)
    except Exception as exc:
        packages = []
        check['warnings'].append('TAP identification failed: ' + str(exc))
    detected = bool(packages)
    block = {'detected': detected, 'packages': packages, 'required': detected,
             'merged': 0, 'merged_members': [], 'verified_members': [],
             'install': None, 'disable_before_install': [],
             'rule': TAP_RULE if detected else TAP_MISSING}
    if detected:
        check['actions'].append(TAP_RULE)
        check['notices'] = list(check.get('notices') or []) + [
            TAP_RULE + '(TAP is a required compatibility target and does not block export just by existing.)']
    else:
        check['notices'] = list(check.get('notices') or []) + [TAP_MISSING]
    return block


def scan_client_inventory(sources):
    """Build a reusable read-only snapshot for GUI startup and export preflight."""
    _refresh(sources)
    check = _report(sources)
    inventory, paths = _scan(sources, check)
    packages = []
    for raw in getattr(sources, 'mods', ()) or ():
        path = Path(raw).resolve()
        stat = path.stat()
        packages.append({'path':str(path),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns})
    return {'client_root':check['client_root'],'version':check['version'],
            'packages':packages,'id_inventory':inventory,'path_inventory':paths,
            'tap':_tap_block(sources,check),'tap_library_package':getattr(sources,'tap_library_package',None),
            'watermarked_packages':scan_watermarked_packages(sources),
            'errors':check['errors'],
            'warnings':check['warnings']}


def _snapshot_matches(sources, snapshot):
    if not isinstance(snapshot, dict):
        return False
    if snapshot.get('client_root') != (str(sources.root) if getattr(sources,'root',None) is not None else None):
        return False
    if snapshot.get('version') != (str(sources.version) if getattr(sources,'version',None) else None):
        return False
    try:
        current=[]
        for raw in getattr(sources,'mods',()) or ():
            path=Path(raw).resolve();stat=path.stat()
            current.append({'path':str(path),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns})
        return current == snapshot.get('packages')
    except OSError:
        return False


def scan_package_paths(sources):
    """GUI scanner's pure ZIP-name algorithm, without importing Qt."""

    members, errors, seen = {}, [], set()
    scanned = 0
    for raw in getattr(sources, 'mods', ()) or ():
        path = Path(raw)
        if _identity(path) in seen:
            continue
        seen.add(_identity(path))
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
            scanned += 1
            for name in names:
                name = name.replace('\\', '/').lstrip('./')
                if name.endswith('/') or not name.casefold().startswith('res/'):
                    continue
                entry = members.setdefault(name.casefold(), {'path': name, 'origins': []})
                if str(path) not in entry['origins']:
                    entry['origins'].append(str(path))
        except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
            errors.append({'origin': str(path), 'error': str(exc)})
    conflicts = [dict(type='package_path', severity='error', **value)
                 for _, value in sorted(members.items()) if len(value['origins']) > 1]
    return {'conflicts': conflicts, 'errors': errors,
            'counts': {'packages': scanned, 'members': len(members), 'conflicts': len(conflicts)}}


def _refresh(sources):
    if isinstance(sources, ClientSources):
        directory = Path(sources.root) / 'mods' / sources.version
        sources.mods = sorted((p for p in directory.iterdir()
                               if p.is_file() and p.suffix.casefold() == '.wotmod'),
                              reverse=True) if directory.is_dir() else []
        if getattr(sources, 'include_tap_library', False):
            attach_tap_library(sources, getattr(sources, 'tap_library_workspace_root', None))


def _scan(sources, check):
    inventory = {'records': [], 'conflicts': [], 'errors': [], 'counts': {}}
    paths = {'conflicts': [], 'errors': [], 'counts': {}}
    snapshot = getattr(sources, 'compatibility_inventory', None)
    if _snapshot_matches(sources, snapshot):
        inventory = copy.deepcopy(snapshot['id_inventory'])
        paths = copy.deepcopy(snapshot['path_inventory'])
    else:
        for kind, scanner in (('id', scan_installed_ids), ('resource', scan_package_paths)):
            try:
                result = scanner(sources)
                if kind == 'id':
                    inventory = result
                else:
                    paths = result
            except Exception as exc:
                check['errors'].append({'kind': kind + '_scan', 'message': str(exc)})
    check['errors'].extend(inventory['errors'])
    check['errors'].extend(paths['errors'])
    check['id_conflicts'] = inventory['conflicts']
    check['errors'].extend(c for c in inventory['conflicts'] if c.get('severity') == 'error')
    check['warnings'].extend(c for c in inventory['conflicts'] if c.get('severity') != 'error')
    check['package_count'] = paths['counts'].get('packages', 0)
    check['counts'] = {'packages': check['package_count'],
                       'id_records': inventory['counts'].get('records', 0),
                       'id_conflicts': len(inventory['conflicts']),
                       'resource_conflicts': len(paths['conflicts'])}
    return inventory, paths


def _report(sources):
    return {'schema': SCHEMA, 'status': 'blocked',
            'client_root': str(sources.root) if getattr(sources, 'root', None) is not None else None,
            'version': str(sources.version) if getattr(sources, 'version', None) else None,
            'package_count': 0, 'existing_resource_conflicts': {'count': 0, 'conflicts': []},
            'id_conflicts': [], 'errors': [], 'warnings': [], 'actions': [], 'notices': []}


def preflight_export(sources, nation, name):
    """Refresh installed packages and fail before producing an export artifact."""
    check = _report(sources)
    check.update(nation=str(nation), name=str(name))
    try:
        _refresh(sources)
        check['actions'].append('Refresh the selected version top-level .wotmod list' if isinstance(sources, ClientSources)
                                else 'Use the sources.mods list (no client directory inference)')
    except Exception as exc:
        check['errors'].append({'kind': 'refresh', 'message': str(exc)})
    inventory, paths = _scan(sources, check)
    check['existing_resource_conflicts'] = {'count': len(paths['conflicts']), 'conflicts': paths['conflicts']}
    if paths['conflicts']:
        check['warnings'].append('Existing resource path conflicts pending candidate package compatibility integration; the final proposed install set must be rechecked.')
    if any(r['nation'] == nation and r['kind'] == 'vehicle' and r['name'] == name
           for r in inventory['records']):
        check['errors'].append({'kind': 'existing_vehicle', 'nation': nation, 'name': name,
                                'message': 'Proposed export nation already has a same-named vehicle: ' + str(name)})
    check['actions'].extend(['Scan all nations inventory IDs (including shadow occupancy)', 'Scan installed package resource paths'])
    check['tap'] = _tap_block(sources, check)
    if check['errors']:
        exc = ValueError('Pre-export compatibility check failed: ' + '；'.join(_error_text(e) for e in check['errors']))
        exc.report = check
        raise exc
    check['status'] = 'checked'
    return check


def _verify_loose_resources(report, sources, check, install):
    """Keep existing loose precedence only for independently verified old bytes."""
    directory = Path(sources.loose)
    if not directory.is_dir():
        return
    compatibility = report.get('compatibility') or {}
    preserved = {}
    for entry in compatibility.get('preserved_member_hashes') or ():
        if isinstance(entry, dict) and entry.get('path'):
            key = str(entry['path']).replace('\\', '/').lstrip('./').casefold()
            preserved.setdefault(key, []).append(entry)
    originals = {_identity(path): Path(path) for path in getattr(sources, 'mods', ()) or ()}
    standalone = report.get('standalone_candidate') or {}
    candidate_members = None
    inherited = 0
    registry_unions = 0
    with ExitStack() as stack:
        archive = stack.enter_context(zipfile.ZipFile(install))
        cache = {}

        def source_archive(path):
            identity = _identity(path)
            if identity not in cache:
                old = stack.enter_context(zipfile.ZipFile(path))
                names = {name.replace('\\', '/').lstrip('./').casefold(): name
                         for name in old.namelist() if not name.endswith('/')}
                cache[identity] = old, names
            return cache[identity]

        for member in archive.namelist():
            normalized = member.replace('\\', '/').lstrip('./')
            if normalized.endswith('/') or not normalized.casefold().startswith('res/'):
                continue
            rel = PurePosixPath(normalized[4:])
            if '..' in rel.parts or rel.is_absolute() or ':' in str(rel):
                check['errors'].append({'kind': 'member_path', 'path': member,
                                        'message': 'Candidate resource path escapes bounds'})
                continue
            path = directory / str(rel)
            if not path.exists():
                continue
            loose_sha = _file_sha256(path)
            final_sha = hashlib.sha256(archive.read(member)).hexdigest()
            record = {'path': str(path), 'member': member, 'loose_sha': loose_sha,
                      'final_sha': final_sha, 'source': None, 'status': 'loose_override'}
            check['loose_resources'].append(record)
            if loose_sha == final_sha:
                record['status'] = 'identical'
                continue
            # Without a separate candidate inventory every final member is new.
            # Open its inventory and old packages only for differing loose bytes.
            if standalone.get('path') and candidate_members is None:
                _, candidate_members = source_archive(standalone['path'])
            key = normalized.casefold()
            if candidate_members is not None and key not in candidate_members:
                for entry in preserved.get(key, ()):
                    source = entry.get('source')
                    if not source or _identity(source) not in originals:
                        continue
                    record['source'] = str(source)
                    if entry.get('sha256') != final_sha:
                        continue
                    try:
                        old, names = source_archive(originals[_identity(source)])
                        if key not in names:
                            continue
                        old_sha = hashlib.sha256(old.read(names[key])).hexdigest()
                    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                        continue
                    if old_sha == final_sha:
                        record['status'] = 'inherited_override'
                        inherited += 1
                        break
            if record['status'] == 'loose_override':
                is_registry = bool(TAP_REGISTRY_MEMBER.match(normalized)) or normalized.casefold().endswith('/common/gun_effects.xml')
                if is_registry:
                    try:
                        final_raw=archive.read(member)
                        union_raw=_merge_registry(member,[path.read_bytes(),final_raw])
                        if _signature(parse_xml(union_raw,item_defs=True)) == _signature(parse_xml(final_raw,item_defs=True)):
                            record['status']='registry_union'
                            record['source']='loose+final_registry'
                            registry_unions+=1
                    except (ValueError,KeyError,zipfile.BadZipFile):
                        pass
                if record['status'] == 'loose_override':
                    check['errors'].append({'kind': 'loose_override', **record,
                                            'message': 'loose resources override candidate package paths or unverified inherited resources'})
    if inherited:
        check['warnings'].append(
            'Detected ' + str(inherited) + ' different-byte loose overrides of inherited resources; original package, retained records and final member SHA256 verified, '
            'keep existing loose priority, effective content unchanged before and after merge; runtime state still to be measured.')
    if registry_unions:
        check['warnings'].append('Detected '+str(registry_unions)+' loose registry overrides; the final package retains all loose original records and the new records are verified as pure appends.')
    if any(directory.rglob('extension.xml')):
        check['warnings'].append('Extension description files detected; enabled extension ordinary resource paths are not fully covered-checked, inventory IDs are still checked by the all-nations scan.')


def verify_delivery_compatibility(report, sources):
    """Check proposed packages only; retain original packages and sources."""
    check = _report(sources)
    try:
        _refresh(sources)
    except Exception as exc:
        check['errors'].append({'kind':'refresh','message':str(exc)})
    installation = (report.get('compatibility') or {}).get('installation') or {}
    delivery = report.get('delivery') or {}
    disable = installation.get('disable') or delivery.get('disable_before_install') or []
    disable = list(dict.fromkeys(str(p) for p in disable))
    install = str((report.get('wotmod') or {}).get('path') or '')
    check.update(install=install, disable_before_install=disable, rule=RULE)
    check['actions'] = ['Build only the proposed install manifest, do not write to the client', 'After excluding the packages to disable, add the final delivery package',
                        'Scan all nations inventory IDs and resource paths', RULE]
    proposed = copy.copy(sources)
    excluded = {_identity(p) for p in disable}
    proposed.mods = [Path(p) for p in getattr(sources, 'mods', ()) or () if _identity(p) not in excluded]
    if install:
        proposed.mods = [p for p in proposed.mods if _identity(p) != _identity(install)] + [Path(install)]
    else:
        check['errors'].append({'kind': 'install', 'message': 'Final delivery package path missing'})
    mod_root = None
    if getattr(sources, 'root', None) is not None and getattr(sources, 'version', None):
        mod_root = Path(sources.root) / 'mods' / sources.version
    elif proposed.mods:
        mod_root = sorted(proposed.mods)[0].parent
    try:
        if mod_root is not None and mod_root.is_dir():
            for path in mod_root.rglob('*.wotmod'):
                if path.parent == mod_root:
                    continue
                if _identity(path) in excluded:
                    check['errors'].append({'kind': 'nested_exclusion', 'path': str(path),
                        'message': 'The inventory scanner will recursively re-include this nested old package; authoritative explicit exclusion is not yet supported, so it must be removed from the version directory first and then rechecked.'})
                elif _identity(path) not in {_identity(p) for p in proposed.mods}:
                    proposed.mods.append(path)
    except OSError as exc:
        check['errors'].append({'kind': 'directory', 'message': str(exc)})
    _, paths = _scan(proposed, check)
    check['resource_conflicts'] = paths['conflicts']
    check['errors'].extend(paths['conflicts'])
    check['existing_resource_conflicts'] = {'count': len(paths['conflicts']), 'conflicts': paths['conflicts']}
    loose = getattr(sources, 'loose', None)
    check['loose_resources'] = []
    if loose is not None and install:
        try:
            _verify_loose_resources(report, sources, check, install)
        except Exception as exc:
            check['errors'].append({'kind': 'loose_scan', 'message': str(exc)})
    check['counts']['errors'] = len(check['errors'])
    check['tap'] = _tap_block(sources, check)
    preflight_tap = (report.get('compatibility_preflight') or {}).get('tap') or {}
    if not check['tap']['detected'] and preflight_tap.get('detected'):
        check['tap'] = {'detected': True, 'packages': list(preflight_tap.get('packages') or []),
                        'required': True, 'rule': TAP_RULE}
    if check['tap']['detected']:
        _verify_tap_delivery(report, check, install, disable)
    check['counts']['errors'] = len(check['errors'])
    check['status'] = 'blocked' if check['errors'] else 'ready'
    return check


def _tap_overlaps_install(packages, install):
    """True when the deliverable and any TAP package share a res/ member path."""
    try:
        with zipfile.ZipFile(install) as archive:
            mine = {name.casefold() for name in archive.namelist()
                    if not name.endswith('/') and name.casefold().startswith('res/')}
    except (OSError, zipfile.BadZipFile):
        return True
    for package in packages:
        source = str(package.get('path') or '')
        if not Path(source).is_file():
            continue
        try:
            with zipfile.ZipFile(source) as original:
                theirs = {name.casefold() for name in original.namelist()
                          if not name.endswith('/') and name.casefold().startswith('res/')}
        except (OSError, zipfile.BadZipFile):
            continue
        if mine & theirs:
            return True
    return False


def _verify_tap_delivery(report, check, install, disable):
    """TAP deliverable gate: merged, listed for removal, registry members intact."""
    tap = check['tap']
    tap.update({'merged': 0, 'verified_members': [], 'merged_members': [],
                'install': install, 'disable_before_install': list(disable)})
    compatibility = report.get('compatibility') or {}
    packages = [item for item in tap.get('packages') or [] if item.get('path')]
    paths = [str(item['path']) for item in packages]
    disabled = {_identity(path) for path in disable}
    if compatibility.get('required'):
        tap['merged'] = len([path for path in paths if _identity(path) in disabled])
    if not install or not Path(install).is_file():
        check['errors'].append({'kind': 'tap_package', 'message':
            'TAP detected but final integration package is missing or unreadable: ' + (install or '(no path recorded)')})
        return
    if not compatibility.get('required'):
        # TAP only ships some nations. A car from a nation TAP does not cover
        # shares no registry path with it, so both packages coexist untouched;
        # only a real overlap that stayed unmerged is a defect.
        if _tap_overlaps_install(packages, install):
            check['errors'].append({'kind': 'tap_not_merged', 'packages': paths, 'message':
                'TAP detected and the candidate overlaps TAP resources, but the candidate is not integrated with TAP and may be covered by TAP or vice versa: '
                + '；'.join(paths)})
        else:
            tap['overlap'] = False
            check.setdefault('notices', []).append(
                'TAP detected but the candidate nation is not in TAP coverage (TAP contains '
                + '、'.join(sorted({n for item in packages for n in item.get('nations') or []}))
                + ' ); the two paths do not overlap and can coexist without integration.')
            return
    missing = [path for path in paths if _identity(path) not in disabled]
    if missing:
        check['errors'].append({'kind': 'tap_disable', 'packages': missing, 'message':
            'TAP detected but the pre-install removal list is missing these TAP packages: ' + '；'.join(missing)})
    preserved = {}
    for entry in compatibility.get('preserved_member_hashes') or ():
        if isinstance(entry, dict) and entry.get('path'):
            preserved[str(entry['path']).casefold()] = entry
    overwritten = {str(path).casefold() for path in compatibility.get('overwritten_paths') or ()}
    with zipfile.ZipFile(install) as merged_archive:
        final_members = {name.casefold(): name for name in merged_archive.namelist()
                         if not name.endswith('/')}
        for package in packages:
            source = str(package['path'])
            if not Path(source).is_file():
                check['errors'].append({'kind': 'tap_source', 'path': source, 'message':
                    'TAP detected but the original package is unreadable: ' + source})
                continue
            counts = {'merged': 0, 'verified': 0}
            with zipfile.ZipFile(source) as original:
                for member in package.get('registry_members') or ():
                    key = member.casefold()
                    if key not in final_members:
                        check['errors'].append({'kind': 'tap_member_missing', 'path': member,
                            'source': source, 'message':
                            'TAP detected but the integration package is missing this TAP registry member: ' + member})
                        continue
                    try:
                        expected = hashlib.sha256(original.read(member)).hexdigest()
                    except (KeyError, OSError):
                        continue
                    actual = hashlib.sha256(merged_archive.read(final_members[key])).hexdigest()
                    if key in overwritten:
                        counts['merged'] += 1
                        tap['merged_members'].append(member)
                        continue
                    entry = preserved.get(key)
                    recorded = str((entry or {}).get('sha256') or '')
                    if entry is None:
                        check['errors'].append({'kind': 'tap_member_unpreserved', 'path': member,
                            'source': source, 'message':
                            'TAP detected but the integration package does not declare the preserved hash of this TAP registry member: ' + member})
                    elif recorded != expected or actual != expected:
                        check['errors'].append({'kind': 'tap_member_changed', 'path': member,
                            'source': source, 'expected': expected, 'actual': actual,
                            'recorded': recorded, 'message':
                            'TAP detected but the registry member in the integration package differs from the original TAP: ' + member
                            + '(original TAP=' + expected[:12] + ' integration package=' + actual[:12]
                            + ' record=' + (recorded[:12] or 'missing') + '）'})
                    else:
                        counts['verified'] += 1
                        tap['verified_members'].append(member)
            package.update({'merged': _identity(source) in disabled,
                            'merged_members': counts['merged'],
                            'verified_members': counts['verified']})


def _error_text(error):
    if error.get('type') == 'id_collision':
        return ('Effective ID conflicts: ' + str(error.get('nation')) + '/' + str(error.get('kind'))
                + ' ID=' + str(error.get('id')) + ' ' + '、'.join(error.get('names', [])))
    if error.get('type') == 'package_path':
        return 'Resource path conflicts: ' + error['path'] + '; source: ' + '；'.join(error.get('origins', []))
    return str(error.get('message') or error.get('error') or error.get('path') or error.get('type') or error)


def summary_text(check):
    lines = ['Client: ' + str(check.get('client_root') or 'Unset (explicit sources)'),
             'Version: ' + str(check.get('version') or 'Unset'),
             'Scanned package count: ' + str(check.get('package_count', 0)),
             'Existing conflict count: ' + str((check.get('existing_resource_conflicts') or {}).get('count', 0)),
             'ID conflict count: ' + str(len(check.get('id_conflicts') or [])),
             'Status: ' + str(check.get('status', 'blocked'))]
    lines.extend('Block reasons: ' + _error_text(e) for e in check.get('errors', []))
    lines.extend('Actions: ' + str(action) for action in check.get('actions', []))
    tap = check.get('tap') or {}
    if tap:
        if tap.get('detected'):
            lines.append('TAP: identified ' + str(len(tap.get('packages') or [])) + ' TAP packages; merged '
                         + str(int(tap.get('merged') or 0)) + ' ; verified registry members '
                         + str(len(tap.get('verified_members') or [])) + ' '
                         + TAP_RULE)
        else:
            lines.append('TAP：' + TAP_MISSING)
    if 'install' in check:
        lines.append('Final install package: ' + check['install'])
        lines.append('Remove old packages before install: ' + ('；'.join(check.get('disable_before_install', [])) or 'None'))
    return '\n'.join(lines)
