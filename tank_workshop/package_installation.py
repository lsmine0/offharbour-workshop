"""Back up absorbed packages outside mods: load order alone leaves conflicts."""
from pathlib import Path
import hashlib
import json
import shutil
import uuid
import zipfile
from .delivery import installed_load_conflicts,_member_names


def _sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def retire_absorbed_packages(package,mods_dir,backup_root):
    package=Path(package).resolve();mods=Path(mods_dir).resolve()
    if package.parent!=mods:raise ValueError('Only execute source deactivation for finished products published to the target mods.')
    conflicts=installed_load_conflicts(package,mods)
    mine=_member_names(package);records=[]
    for item in conflicts:
        source=Path(item['package']).resolve()
        if source.parent!=mods or not _member_names(source)<=mine:
            raise ValueError('Overlapping packages are not yet fully contained by the finished product: '+str(source))
        records.append({'path':str(source),'sha256':_sha(source),'shared_paths':item['shared_paths']})
    if not records:return {'strategy':'no_conflicts','backups':[]}
    backup=Path(backup_root).resolve()/('absorbed_'+uuid.uuid4().hex)
    if backup==mods or mods in backup.parents:raise ValueError('Backup directory must be outside mods.')
    backup.mkdir(parents=True)
    package_hash=_sha(package);removed=[]
    try:
        for record in records:
            source=Path(record['path']);destination=backup/source.name
            shutil.copy2(source,destination)
            if _sha(destination)!=record['sha256']:raise ValueError('Backup verification failed: '+source.name)
            record['backup']=str(destination)
        (backup/'manifest.json').write_text(json.dumps({'package':str(package),'package_sha256':package_hash,'backups':records},ensure_ascii=False,indent=2),encoding='utf-8')
        if _sha(package)!=package_hash:raise ValueError('Integration package changed during installation.')
        for record in records:
            source=Path(record['path'])
            if source.resolve().parent!=mods or _sha(source)!=record['sha256']:raise ValueError('Old package has changed: '+str(source))
            source.unlink();removed.append(record)
        remaining=installed_load_conflicts(package,mods)
        if remaining:raise ValueError('Active directory still has overlapping packages: '+str(remaining))
    except Exception:
        for record in reversed(removed):
            source=Path(record['path'])
            if not source.exists():shutil.copy2(record['backup'],source)
        raise
    return {'strategy':'absorbed_packages_backed_up','backup_dir':str(backup),'backups':records,'remaining_conflicts':[]}
