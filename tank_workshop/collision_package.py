"""Offline exact-key repair of one original vehicle package."""
from pathlib import Path
import hashlib
import re
import stat
import zipfile
from .delivery import verify_installable_package
from .package_integration import _file_hash, _hash_stream


class CollisionPackageError(ValueError):
    """Blocked build with structured audit attached as report."""
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def _safe(name, directory=False):
    if not isinstance(name, str) or not name or any(c in name for c in ('\\', ':', '\x00')):
        raise ValueError('Invalid resource path: ' + repr(name))
    value = name[:-1] if directory and name.endswith('/') else name
    if any(p in ('', '.', '..') for p in value.split('/')):
        raise ValueError('Invalid resource path: ' + repr(name))
    return name


def _resource(name):
    _safe(name)
    if name == 'meta.xml':
        raise ValueError('meta.xml is immutable')
    return name if name.startswith('res/') else 'res/' + name


def _members(archive):
    result, seen = {}, set()
    for info in archive.infolist():
        name = _safe(info.filename, info.is_dir())
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError('Archive symlink: ' + name)
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ValueError('Archive special member: ' + name)
        key = name.rstrip('/').casefold()
        if key in seen:
            raise ValueError('Duplicate ZIP path (casefold): ' + name)
        seen.add(key)
        if not info.is_dir():
            if name != 'meta.xml' and not name.startswith('res/'):
                raise ValueError('Archive member outside res/: ' + name)
            result[name] = info
    files = {n.casefold() for n in result}
    for name in seen:
        parts = name.split('/')
        if any('/'.join(parts[:i]) in files for i in range(1, len(parts))):
            raise ValueError('File/directory ZIP path collision: ' + name)
    return result


def build_collision_package(base_package, resource_updates, output_path, *, sources=None,
                            expected_base_sha256=None, expected_member_sha256=None,
                            vehicle_xml_resource=None):
    """Return JSON-serializable review/rollback manifests; never deploy.

    Updates use exact-case res/... or relative res keys and bytes values.
    Expected hashes address original members; meta.xml is accepted there.
    sources follows ClientSources' root/mods/loose protocol. Mod overlaps yield
    installation.ready=False even for identical payloads. Loose overrides raise
    CollisionPackageError with .report before output creation.
    vehicle_xml_resource must name an original explicitly updated vehicle XML.
    """
    base, output = Path(base_package).resolve(), Path(output_path).resolve()
    if output == base or output.exists():
        raise ValueError('Output already exists or would overwrite baseline: ' + str(output))
    root = getattr(sources, 'root', None)
    roots = [Path(root).resolve()] if root is not None else []
    # The optional sources object is unnecessary when the baseline itself
    # identifies a standard client mods/<version>/ archive location.
    if base.parent.parent.name.casefold() == 'mods':
        roots.append(base.parent.parent.parent)
    if any(output.is_relative_to(client) for client in roots):
        raise ValueError('Output must be outside the client directory')
    mods = list(dict.fromkeys(Path(p).resolve() for p in getattr(sources, 'mods', ())))
    if output in mods:
        raise ValueError('Output would overwrite a source package')
    base_sha = _file_hash(base)
    if expected_base_sha256 is not None and base_sha != str(expected_base_sha256).lower():
        raise ValueError('Base SHA256 mismatch')
    updates, folded = {}, set()
    for name, data in resource_updates.items():
        name = _resource(name)
        if name.casefold() in folded:
            raise ValueError('Duplicate update path (casefold): ' + name)
        if not isinstance(data, bytes):
            raise TypeError('Resource update must be bytes: ' + name)
        folded.add(name.casefold())
        updates[name] = data
    expected = {}
    for name, sha in (expected_member_sha256 or {}).items():
        name = name if name == 'meta.xml' else _resource(name)
        if name in expected:
            raise ValueError('Duplicate expected member: ' + name)
        expected[name] = str(sha).lower()
    report = dict(status='BUILT_PENDING_REVIEW', path=str(output), package=str(output),
                  baseline=str(base), baseline_sha256=base_sha,
                  candidate=dict(path=str(base), sha256=base_sha), absorbed_packages=[],
                  conflicts=[], conflict_paths=[], loose_overrides=[], deployment_performed=False)
    with zipfile.ZipFile(base) as original:
        members = _members(original)
        if 'meta.xml' not in members:
            raise ValueError('Base package missing meta.xml')
        folded_original = {n.casefold() for n in members}
        for name in updates:
            if name.casefold() in folded_original and name not in members:
                raise ValueError('Update casefold alias of original: ' + name)
        if vehicle_xml_resource is not None:
            vehicle = _resource(vehicle_xml_resource)
            if not re.fullmatch(r'res/scripts/item_defs/vehicles/[^/]+/[^/]+\.xml', vehicle):
                raise ValueError('Invalid vehicle XML resource')
            if vehicle not in members or vehicle not in updates:
                raise ValueError('Vehicle XML must be an original explicit update')
            report['vehicle_xml_resource'] = vehicle
        before = {}
        for name, info in members.items():
            with original.open(info) as stream:
                before[name] = _hash_stream(stream)
        for name, sha in expected.items():
            if before.get(name) != sha:
                raise ValueError('Original member SHA256 mismatch: ' + name)
        final_names = set(members) | set(updates)
        resource_keys = {n.casefold(): n for n in final_names if n.startswith('res/')}
        files = {n.casefold() for n in final_names}
        dirs = {i.filename.rstrip('/').casefold() for i in original.infolist() if i.is_dir()}
        for name in final_names:
            parts = name.split('/')
            dirs.update('/'.join(parts[:i]).casefold() for i in range(1, len(parts)))
        if files & dirs:
            raise ValueError('File/directory ZIP path collision in updates')
        source_hashes = {}
        for path in mods:
            if path == base:
                continue
            source_hashes[path] = _file_hash(path)
            with zipfile.ZipFile(path) as archive:
                other = _members(archive)
                shared = sorted(resource_keys.keys() & {n.casefold() for n in other if n.startswith('res/')})
            if shared:
                report['conflicts'].append(dict(package=str(path), sha256=source_hashes[path],
                    shared_paths=len(shared), paths=shared, sample=shared[:3], reason='resource_path_collision'))
        report['conflict_paths'] = sorted({p for row in report['conflicts'] for p in row['paths']})
        loose = getattr(sources, 'loose', None)
        if loose and Path(loose).exists():
            loose = Path(loose)
            for path in loose.rglob('*'):
                if not path.is_file() and not path.is_symlink():
                    continue
                key = ('res/' + path.relative_to(loose).as_posix()).casefold()
                affected = [key] if key in resource_keys else []
                if path.is_symlink() and path.is_dir():
                    affected.extend(k for k in resource_keys if k.startswith(key + '/'))
                for resource_key in affected:
                    override = path
                    if resource_key != key:
                        override = path.joinpath(*resource_keys[resource_key].split('/')[len(key.split('/')):])
                    sha = _file_hash(override) if override.is_file() and override.resolve().is_relative_to(loose.resolve()) else None
                    report['loose_overrides'].append(dict(path=resource_keys[resource_key], source=str(override),
                        sha256=sha, action='blocked_loose_override'))
        if report['loose_overrides']:
            report['status'] = 'BLOCKED_LOOSE_OVERRIDES'
            raise CollisionPackageError('Loose overrides block single-package repair', report)
        output.parent.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            with zipfile.ZipFile(output, 'x', zipfile.ZIP_STORED, allowZip64=False) as target:
                created = True
                target.comment = original.comment
                for info in original.infolist():
                    entry = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    entry.external_attr = info.external_attr
                    entry.compress_type = zipfile.ZIP_STORED
                    entry.file_size = len(updates[info.filename]) if info.filename in updates else info.file_size
                    if info.is_dir():
                        target.writestr(entry, b'')
                    elif info.filename in updates:
                        target.writestr(entry, updates[info.filename])
                    else:
                        with original.open(info) as reader, target.open(entry, 'w', force_zip64=False) as writer:
                            for chunk in iter(lambda: reader.read(1024 * 1024), b''):
                                writer.write(chunk)
                for name in sorted(set(updates) - set(members)):
                    target.writestr(name, updates[name])
            preserved, verified = [], []
            with zipfile.ZipFile(output) as built:
                actual_members = _members(built)
                if set(actual_members) != final_names:
                    raise ValueError('Output member inventory mismatch')
                for name, info in actual_members.items():
                    with built.open(info) as stream:
                        actual = _hash_stream(stream)
                    wanted = hashlib.sha256(updates[name]).hexdigest() if name in updates else before[name]
                    if actual != wanted:
                        raise ValueError('Output member readback SHA256 mismatch: ' + name)
                    row = dict(source=str(base), path=name, sha256=actual)
                    verified.append(row)
                    if name not in updates:
                        preserved.append(row)
            details = verify_installable_package(output)
            if _file_hash(base) != base_sha:
                raise ValueError('Baseline changed during build')
            for path, sha in source_hashes.items():
                if _file_hash(path) != sha:
                    raise ValueError('Audited mod changed during build: ' + str(path))
        except Exception:
            if created and output.is_file():
                output.unlink()
            raise
    report.update(sha256=details['sha256'], wotmod=details, verification=details,
        original_regular_files=len(members), merged_regular_files=len(final_names),
        changed_existing_files=sorted(n for n in updates if n in before and before[n] != hashlib.sha256(updates[n]).hexdigest()),
        overwritten_paths=sorted(set(updates) & set(members)), added_files=sorted(set(updates) - set(members)),
        preserved_members=len(preserved), preserved_member_hashes=preserved,
        original_member_hashes=[dict(path=n, sha256=sha) for n, sha in sorted(before.items())],
        verified_member_hashes=verified, original_entries_stable=True, retained_original_meta=True)
    ready = not report['conflicts']
    report['installation'] = dict(ready=ready, install=str(output), disable=[str(base)],
                                blocked_by=report['conflicts'], deployment_performed=False)
    if not ready:
        report['status'] = 'BUILT_BLOCKED_PACKAGE_CONFLICTS'
    report['review_manifest'] = dict(baseline=str(base), baseline_sha256=base_sha,
        package=str(output), package_sha256=details['sha256'],
        backup_required_before_deployment=True, conflicts=report['conflicts'])
    report['rollback_recipe'] = dict(performed=False, backup_source=str(base),
        backup_sha256=base_sha, backup_destination='BACKUP_ROOT/' + base.name,
        steps=['Before deployment copy baseline outside client and verify baseline_sha256',
               'Before rollback verify installed package_sha256',
               'Restore verified backup to deployment target; verify baseline_sha256'],
        package_sha256=details['sha256'])
    return report
