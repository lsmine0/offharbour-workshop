"""Backed-up synchronization of authored gun events hidden by loose registries."""
from pathlib import Path
import copy
import os
import shutil
import uuid
import zipfile
from .native import parse_xml
from .vehicles import serialize_xml
from .package_integration import _signature

REGISTRY='scripts/item_defs/vehicles/common/gun_effects.xml'


def synchronize_loose_gun_effects(package,client_root,version,backup_root):
    loose=Path(client_root).resolve()/'res_mods'/version/REGISTRY
    if not loose.is_file():return {'updated':False,'reason':'no_loose_shadow'}
    before=loose.read_bytes();root=parse_xml(before,item_defs=True)
    with zipfile.ZipFile(package) as archive:
        member='res/'+REGISTRY
        if member not in archive.namelist():return {'updated':False,'reason':'no_authored_effects'}
        authored=parse_xml(archive.read(member),item_defs=True)
        private=[node for node in authored if node.tag.startswith('shot_TW_')]
        if not private:return {'updated':False,'reason':'no_authored_effects'}
    added=[]
    for node in private:
        existing=root.find(node.tag)
        if existing is not None:
            if _signature(existing)!=_signature(node):raise ValueError('Private muzzle effect same-name conflict: '+node.tag)
        else:root.append(copy.deepcopy(node));added.append(node.tag)
    if not added:return {'updated':False,'reason':'already_present','path':str(loose)}
    folder=Path(backup_root).resolve()/('gun_effects_'+uuid.uuid4().hex);folder.mkdir(parents=True)
    backup=folder/'gun_effects.xml';backup.write_bytes(before)
    if backup.read_bytes()!=before:raise ValueError('Gun sound registry backup verification failed.')
    temporary=loose.with_name(loose.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_bytes(serialize_xml(root))
        actual=parse_xml(temporary.read_bytes(),item_defs=True)
        if any(actual.find(key) is None for key in added):raise ValueError('Muzzle effect registry verification failed.')
        if loose.read_bytes()!=before:raise ValueError('Muzzle effect registry changed during the operation.')
        os.replace(temporary,loose)
    finally:
        if temporary.exists():temporary.unlink()
    return {'updated':True,'path':str(loose),'backup':str(backup),'added':added,
            'reason':'loose_registry_shadows_packaged_private_events'}
