"""Reversible Workshop package recipes backed by immutable local source snapshots."""
from pathlib import Path
import copy
import hashlib
import json
import os
import shutil
import uuid
import zipfile
import xml.etree.ElementTree as ET
from .watermark import package_is_mergeable_tank,package_components,combined_package_identity,marked_description
from .package_integration import _REGISTRY,_merge_registry,_signature,_check_ids
from .native import parse_xml

STORE=Path(__file__).resolve().parent.parent/'artifacts'/'mod_component_store'


def _sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def _save_recipe(package,recipe):
    digest=_sha(package);recipe=copy.deepcopy(recipe);recipe['package_sha256']=digest
    directory=STORE/'recipes';directory.mkdir(parents=True,exist_ok=True)
    target=directory/(digest+'.json');temporary=target.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(recipe,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temporary,target)
    return recipe


def _recipe(package):
    path=STORE/'recipes'/(_sha(package)+'.json')
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def _resources(package):
    with zipfile.ZipFile(package) as archive:
        if archive.testzip():raise ValueError('Package CRC verification failed: '+str(package))
        result={};seen=set()
        for info in archive.infolist():
            name=info.filename
            if info.is_dir() or name=='meta.xml':continue
            if not name.startswith('res/') or '..' in Path(name).parts or '\\' in name:raise ValueError('Resource path abnormal: '+name)
            if name.casefold() in seen:raise ValueError('Duplicate resource path: '+name)
            seen.add(name.casefold())
            result[name]=archive.read(info)
        return result


def _snapshot(resources):
    folder=STORE/'sources';folder.mkdir(parents=True,exist_ok=True)
    temporary=folder/(uuid.uuid4().hex+'.tmp')
    with zipfile.ZipFile(temporary,'x',zipfile.ZIP_STORED) as archive:
        for name,raw in sorted(resources.items()):archive.writestr(name,raw)
    digest=_sha(temporary);target=folder/(digest+'.zip')
    if target.exists():temporary.unlink()
    else:os.replace(temporary,target)
    return digest


def _load(digest):
    path=STORE/'sources'/(digest+'.zip')
    if not path.is_file() or _sha(path)!=digest:raise ValueError('Split source missing or hash changed: '+digest)
    return _resources(path)


def _union(target,resources):
    for name,raw in resources.items():
        if name in target and target[name]!=raw and _REGISTRY.fullmatch(name.casefold()):
            target[name]=_merge_registry(name,[target[name],raw],replace_layer_indices=(1,))
        else:target[name]=raw


def _delta(resources,baseline):
    result={}
    for name,raw in resources.items():
        old=baseline.get(name)
        if old==raw:continue
        if old is not None and _REGISTRY.fullmatch(name.casefold()):
            root=parse_xml(raw,item_defs=True);previous=parse_xml(old,item_defs=True)
            reduced=ET.Element(root.tag,root.attrib)
            for child in root:
                prior=previous.find(child.tag)
                if child.tag in ('ids','shared') and prior is not None:
                    section=ET.Element(child.tag,child.attrib)
                    for record in child:
                        before=prior.find(record.tag)
                        if before is None or _signature(before)!=_signature(record):section.append(copy.deepcopy(record))
                    if len(section):reduced.append(section)
                elif prior is None or _signature(prior)!=_signature(child):reduced.append(copy.deepcopy(child))
            if len(reduced):result[name]=ET.tostring(reduced,encoding='utf-8')
        else:result[name]=raw
    return result


def _equivalent(first,second):
    if set(first)!=set(second):return False
    for name,raw in first.items():
        if raw==second[name]:continue
        if not _REGISTRY.fullmatch(name.casefold()):return False
        if _signature(parse_xml(raw,item_defs=True))!=_signature(parse_xml(second[name],item_defs=True)):return False
    return True


def _replay(recipe,keep=None):
    result={}
    for source in recipe['base']:_union(result,_load(source))
    for component in recipe['components']:
        if keep is None or component['name'] in keep:_union(result,_load(component['source']))
    return result


def record_composition(final_package,candidate,absorbed_paths,new_name):
    base=[];components=[];ancestors=[];baseline={}
    for item in absorbed_paths:
        path=Path(item['path'] if isinstance(item,dict) else item).resolve()
        actual=_sha(path)
        if isinstance(item,dict) and item.get('sha256') and actual!=item['sha256']:raise ValueError('Source package hash changed: '+str(path))
        ancestors.append({'path':str(path),'sha256':actual})
        resources=_resources(path);_union(baseline,resources)
        recipe=_recipe(path)
        if recipe and recipe.get('manageable'):
            base.extend(recipe['base']);components.extend(recipe['components']);ancestors.extend(recipe.get('ancestors',[]))
        elif package_is_mergeable_tank(path):
            # Historical combination without provenance remains an atomic unit.
            components.append({'name':'+'.join(package_components(path)),'source':_snapshot(resources)})
        else:base.append(_snapshot(resources))
    candidate_resources=_resources(candidate)
    components=[component for component in components if component['name'].casefold()!=str(new_name).casefold()]
    components.append({'name':str(new_name),'source':_snapshot(_delta(candidate_resources,baseline))})
    unique=[];seen=set()
    for component in reversed(components):
        if component['name'].casefold() not in seen:unique.append(component);seen.add(component['name'].casefold())
    recipe={'schema':'tw.removable.v1','base':list(dict.fromkeys(base)),'components':list(reversed(unique)),
            'ancestors':ancestors,'manageable':True}
    final_resources=_resources(final_package)
    replay=_replay(recipe)
    # Environmental differences must be attributed before removal is offered.
    if not _equivalent(replay,final_resources):
        recipe['manageable']=False;recipe['reason']='Finished product contains loose or merged differences with unverified source attribution; keep the original package and complete split sources.'
    saved=_save_recipe(final_package,recipe)
    return {'manageable':saved['manageable'],'components':[c['name'] for c in components],
            'reason':saved.get('reason',''),'package_sha256':saved['package_sha256']}


def list_managed_packages(mods_dir):
    result=[]
    for path in sorted(Path(mods_dir).glob('*.wotmod')):
        if not package_is_mergeable_tank(path):continue
        recipe=_recipe(path)
        if recipe is None:
            from .mod_manager_migration import recover_recipe
            recover_recipe(path);recipe=_recipe(path)
        result.append({'path':str(path.resolve()),'components':[c['name'] for c in recipe['components']] if recipe else package_components(path),
                       'manageable':bool(recipe and recipe.get('manageable')),
                       'reason':(recipe or {}).get('reason','Split sources missing; re-export and save sources to manage.')})
    return result


def prepare_removal(package,keep,work_dir):
    package=Path(package).resolve();recipe=_recipe(package)
    if not recipe or not recipe.get('manageable'):raise ValueError('Verified split sources missing.')
    names=[c['name'] for c in recipe['components']]
    if not keep or len(set(keep))!=len(keep) or not set(keep)<=set(names):raise ValueError('Keep vehicle package selection is invalid.')
    resources=_replay(recipe,set(keep))
    for name,raw in resources.items():
        if _REGISTRY.fullmatch(name.casefold()):_check_ids(parse_xml(raw,item_defs=True),name)
    identity=combined_package_identity([], '+'.join(keep))
    # Keep '+' separators rather than sanitizing the already distinct component names.
    filename='+'.join(keep)+'.wotmod'
    if any(char in filename for char in '/\\:') or len(filename)>200:filename=identity['filename']
    work=Path(work_dir).resolve();work.mkdir(parents=True,exist_ok=True);output=work/filename
    if output.exists():raise ValueError('Preview finished product already exists.')
    encoded=__import__('base64').urlsafe_b64encode(json.dumps(list(keep),ensure_ascii=True).encode()).decode()
    meta=ET.Element('root')
    for key,value in [('id','tank_workshop.managed_'+uuid.uuid4().hex[:12]),('version','1.0'),('name','Managed Tank Combination'),
                      ('description',marked_description('TW-COMPONENTS/1:'+encoded))]:ET.SubElement(meta,key).text=value
    with zipfile.ZipFile(output,'x',zipfile.ZIP_STORED) as archive:
        archive.writestr('meta.xml',ET.tostring(meta,encoding='utf-8',xml_declaration=True))
        for name,raw in sorted(resources.items()):archive.writestr(name,raw)
    _resources(output)
    reduced=copy.deepcopy(recipe);reduced['components']=[c for c in recipe['components'] if c['name'] in keep]
    reduced['ancestors']=recipe.get('ancestors',[])+[{'path':str(package),'sha256':_sha(package)}]
    _save_recipe(output,reduced)
    ancestors={item['sha256'] for item in reduced['ancestors']}
    affected=[];blocked=[];inventory={}
    occupied=set(resources)|set(_resources(package))
    for path in package.parent.glob('*.wotmod'):
        inventory[str(path.resolve())]=_sha(path)
        if path.resolve()==package:continue
        if inventory[str(path.resolve())] in ancestors:affected.append(str(path.resolve()))
        elif {name.casefold() for name in _resources(path)}&{name.casefold() for name in occupied}:blocked.append(path.name)
    if blocked:raise ValueError('Unverified overlapping packages exist: '+'；'.join(blocked))
    return {'package':str(package),'source_sha256':_sha(package),'output':str(output),'output_sha256':_sha(output),
            'kept':list(keep),'removed':[n for n in names if n not in keep],
            'affected_packages':affected,'inventory':inventory,'affected_hashes':{p:_sha(p) for p in affected},
            'warnings':['Common dependencies and TAP baseline are kept; please close the client before applying.']}


def apply_removal(plan,mods_dir):
    mods=Path(mods_dir).resolve();source=Path(plan['package']).resolve();preview=Path(plan['output']).resolve()
    if source.parent!=mods or _sha(source)!=plan['source_sha256'] or _sha(preview)!=plan['output_sha256']:
        raise ValueError('Source package or finished product changed after preview; please preview again.')
    current={str(path.resolve()):_sha(path) for path in mods.glob('*.wotmod')}
    if current!=plan.get('inventory'):raise ValueError('Mod directory has changed; please preview again.')
    paths=[source]+[Path(p).resolve() for p in plan.get('affected_packages',[])]
    for path in paths[1:]:
        if path.parent!=mods or _sha(path)!=plan['affected_hashes'][str(path)]:raise ValueError('Old source package has changed; please preview again.')
    target=mods/preview.name
    if target.exists() and target not in paths:raise ValueError('Target combination package already exists: '+target.name)
    backup=STORE/'backups'/uuid.uuid4().hex;backup.mkdir(parents=True)
    moved=[];staging=mods/('.tw-'+uuid.uuid4().hex+'.tmp');installed=False
    try:
        shutil.copyfile(preview,staging)
        if _sha(staging)!=plan['output_sha256']:raise ValueError('Write verification failed.')
        for path in paths:
            destination=backup/path.name;shutil.move(str(path),str(destination));moved.append((path,destination))
        os.replace(staging,target);installed=True
        return {'package':str(target),'backup':str(backup),'removed':plan['removed']}
    except Exception:
        if installed and target.exists():target.unlink()
        for original,saved in reversed(moved):shutil.move(str(saved),str(original))
        raise
    finally:
        if staging.exists():staging.unlink()
