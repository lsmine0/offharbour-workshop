"""Read-only client sources and conservative same-nation host cloning.
Existing registry entries are preserved. No client deployment occurs here.
"""
from pathlib import Path,PurePosixPath
import zipfile,copy,re,json,hashlib,io
from contextlib import contextmanager
import xml.etree.ElementTree as ET
from .native import parse_xml
from .exporter import pack_wotmod

NATIONS=('ussr','germany','usa','china','france','uk','japan','czech','sweden','poland','italy')
CLASSES=('lightTank','mediumTank','heavyTank','AT-SPG','SPG')

class ClientSources:
    def __init__(self,root,version='2.3.1.2'):
        self.root=Path(root).resolve();self.version=version
        if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,4}',version):raise ValueError('Version format is wrong.')
        self.packages=self.root/'res'/'packages';self.scripts=self.packages/'scripts.pkg'
        if not self.scripts.is_file():raise ValueError('Client has no res/packages/scripts.pkg.')
        mods=self.root/'mods'/version;self.mods=sorted(mods.glob('*.wotmod'),reverse=True) if mods.is_dir() else []
        self.loose=self.root/'res_mods'/version
        self._archive_members={}
        self._archives={}
        self._xml_cache={}
        self._batch_depth=0
    @contextmanager
    def batch(self):
        """Hold package handles for a burst of reads, then release them.

        Reopening a large package re-reads its whole central directory; keeping
        it open across a scan made the part catalog ~15x faster. Handles are
        closed on exit so callers can still move or delete the packages.
        """
        self._batch_depth+=1
        try:yield self
        finally:
            self._batch_depth-=1
            if self._batch_depth==0:self._close_archives()
    def _close_archives(self):
        for signature,archive,members in self._archives.values():
            try:archive.close()
            except Exception:pass
        self._archives.clear()
        # Parsed-XML memoization only lives inside one batch: installing a mod or
        # dropping a loose file must be visible on the next read.
        self._xml_cache.clear()
    def _cached_archive(self,path):
        stamp=path.stat();signature=(stamp.st_mtime_ns,stamp.st_size)
        cached=self._archives.get(path)
        if cached is not None and cached[0]==signature:return cached[1],cached[2]
        if cached is not None:
            try:cached[1].close()
            except Exception:pass
        archive=zipfile.ZipFile(path);members=frozenset(archive.namelist())
        self._archives[path]=(signature,archive,members)
        self._archive_members[path]=(signature,members)
        return archive,members
    def archive_contains(self,path,member):
        stamp=path.stat();signature=(stamp.st_mtime_ns,stamp.st_size)
        cached=self._archive_members.get(path)
        if cached is None or cached[0]!=signature:
            if self._batch_depth:
                _archive,members=self._cached_archive(path)
            else:
                with zipfile.ZipFile(path) as archive:members=frozenset(archive.namelist())
            cached=(signature,members);self._archive_members[path]=cached
        return member in cached[1]
    def _read_member(self,path,member):
        if self._batch_depth:
            archive,members=self._cached_archive(path)
            if member not in members:raise FileNotFoundError(member)
            return archive.read(member)
        with zipfile.ZipFile(path) as archive:
            try:return archive.read(member)
            except KeyError:raise FileNotFoundError(member)
    def _rel(self,rel):
        p=PurePosixPath(rel.replace('\\','/'))
        if p.is_absolute() or '..' in p.parts or ':' in str(p):raise ValueError('Resource path should be within the client resource directory.')
        return str(p)
    def layers(self,rel):
        rel=self._rel(rel);result=[];loose=self.loose/rel
        if loose.is_file():result.append((loose.read_bytes(),'res_mods/'+self.version+'/'+rel))
        for pkg in self.mods:
            if not self.archive_contains(pkg,'res/'+rel):continue
            try:raw=self._read_member(pkg,'res/'+rel)
            except FileNotFoundError:continue
            result.append((raw,'mods/'+self.version+'/'+pkg.name))
        packages=[self.scripts] if rel.startswith('scripts/') else sorted(self.packages.glob('gui*.pkg')) if rel.startswith('gui/') else sorted(self.packages.glob('vehicles*.pkg')) if rel.startswith('vehicles/') else sorted(self.packages.glob('*.pkg'))
        candidates=sorted(self.packages.glob('*.pkg'))
        packages=packages+[p for p in candidates if p not in packages]
        for pkg in packages:
            if not self.archive_contains(pkg,rel):continue
            try:raw=self._read_member(pkg,rel)
            except FileNotFoundError:continue
            result.append((raw,'res/packages/'+pkg.name));break
        return result
    def read(self,rel):
        layers=self.layers(rel)
        if not layers:raise FileNotFoundError(rel)
        return layers[0]
    def xml(self,rel,merged=False):
        key=(rel,bool(merged))
        if self._batch_depth:
            cached=self._xml_cache.get(key)
            if cached is not None:return copy.deepcopy(cached)
        layers=self.layers(rel)
        if not layers:raise FileNotFoundError(rel)
        roots=[parse_xml(raw,item_defs=True) for raw,source in layers]
        if not merged:
            if self._batch_depth:self._xml_cache[key]=roots[0]
            return copy.deepcopy(roots[0])
        result=copy.deepcopy(roots[0])
        if rel.endswith('/list.xml') or rel.endswith('/shells.xml'):
            have={n.tag for n in result}
            for lower in roots[1:]:
                for n in lower:
                    if n.tag not in have:result.append(copy.deepcopy(n));have.add(n.tag)
        else:
            for section in ('ids','shared'):
                target=result.find(section)
                if target is None:target=ET.SubElement(result,section)
                have={n.tag for n in target}
                for lower in roots[1:]:
                    src=lower.find(section)
                    if src is None:continue
                    for n in src:
                        if n.tag not in have:target.append(copy.deepcopy(n));have.add(n.tag)
        if self._batch_depth:self._xml_cache[key]=result
        return copy.deepcopy(result)
    def catalog(self,nation):
        if nation not in NATIONS:raise ValueError('Unknown nation.')
        root=self.xml(f'scripts/item_defs/vehicles/{nation}/list.xml',True)
        return [{'name':n.tag,'display_name':n.findtext('userString',''),'level':n.findtext('level',''),'tags':n.findtext('tags','')} for n in root if n.find('id') is not None]

def _ids(reg):
    section=reg.find('ids')
    if section is None:raise ValueError('Component registry is missing ids.')
    values={}
    for n in section:
        try:value=int((n.text or '').strip())
        except ValueError:raise ValueError('Component ID format is wrong: '+n.tag)
        if not 0<=value<=65534:raise ValueError('Component ID out of range: '+n.tag)
        if n.tag in values:raise ValueError('Component name is duplicate: '+n.tag)
        values[n.tag]=value
    if len(set(values.values()))!=len(values):raise ValueError('Baseline component table already has duplicate IDs; please resolve conflicts first.')
    return values

def _free(used,low=1,high=65534):
    for n in range(high,low-1,-1):
        if n not in used:used.add(n);return n
    raise ValueError('ID block is exhausted.')

def _set(root,key,value):
    node=root.find(key)
    if node is None:node=ET.SubElement(root,key)
    node.text=str(value)

def serialize_xml(root):
    # Expanded layout matches the vehicle XML accepted in the client A/B run.
    formatted=copy.deepcopy(root);ET.indent(formatted,space='\t')
    raw=ET.tostring(formatted,encoding='utf-8',xml_declaration=True)+b'\n'
    ET.fromstring(raw);return raw

def clone_host(sources,nation,host,name,*,display_name='',level=5,vehicle_class='heavyTank',price=1000,health=None,vehicle_health=None):
    if nation not in NATIONS or vehicle_class not in CLASSES:raise ValueError('Nation or vehicle type is invalid.')
    if not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}',name) or not re.fullmatch('[A-Za-z0-9_\-]+',host):raise ValueError('Vehicle internal name uses ASCII letters, numbers, underscore.')
    if not 1<=int(level)<=11 or int(price)<0:raise ValueError('Tier range 1 to 11, price non-negative.')
    prefix=f'scripts/item_defs/vehicles/{nation}/'
    listing=sources.xml(prefix+'list.xml',True);host_entry=listing.find(host)
    if host_entry is None:raise ValueError('Host is not registered in the vehicle manifest.')
    if listing.find(name) is not None:raise ValueError('New vehicle name already exists in the data source.')
    vehicle=sources.xml(prefix+host+'.xml');vehicle.tag=name
    registries={kind:sources.xml(prefix+'components/'+kind+'.xml',True) for kind in ('chassis','turrets','guns')}
    baseline={kind:_ids(reg) for kind,reg in registries.items()}
    from .id_inventory import scan_installed_ids
    inventory=scan_installed_ids(sources,[nation])
    if inventory['errors']:raise ValueError('Installed mod ID scan not complete: '+json.dumps(inventory['errors'][:5],ensure_ascii=False))
    blocking=[c for c in inventory['conflicts'] if c.get('severity')=='error']
    if blocking:raise ValueError('Installed mods have effective ID conflicts: '+json.dumps(blocking[:5],ensure_ascii=False))
    reserved=inventory['occupied'].get(nation,{})
    used={i for ids in baseline.values() for i in ids.values()}
    for kind in ('chassis','turrets','guns'):used.update(reserved.get(kind,[]))
    remap={};allocated={}
    for holder_name,kind in [('chassis','chassis'),('turrets0','turrets')]:
        holder=vehicle.find(holder_name)
        if holder is None or not len(holder):raise ValueError('Host is missing '+holder_name+'; please use a host with a turret.')
        for index,component in enumerate(holder):
            old=component.tag;new=('Chassis_' if kind=='chassis' else 'Turret_')+str(index+1)+'_'+name
            if new in baseline[kind]:raise ValueError('Component name already exists: '+new)
            remap[old]=new;number=_free(used);entry=ET.SubElement(registries[kind].find('ids'),new);entry.text=str(number);allocated[new]=number
    for element in vehicle.iter():
        if element.tag in remap:element.tag=remap[element.tag]
        if element.text and element.text.strip() in remap:element.text=remap[element.text.strip()]
    if vehicle_health is not None:
        from .vehicle_health import apply_vehicle_health
        apply_vehicle_health(vehicle, vehicle_health)
    elif health is not None:
        if int(health)<=0:raise ValueError('Hit points should be greater than 0.')
        hull=vehicle.find('hull')
        if hull is None:raise ValueError('Host is missing hull.')
        _set(hull,'maxHealth',int(health))
    used_vehicle=set()
    for entry in listing:
        text=entry.findtext('id')
        if text is None:continue
        number=int(text)
        if number in used_vehicle:raise ValueError('Vehicle manifest already has duplicate IDs.')
        used_vehicle.add(number)
    used_vehicle.update(reserved.get('vehicle',[]))
    reserved_names={r['name'] for r in inventory['records'] if r['nation']==nation and r['kind']=='vehicle'}
    if name in reserved_names:raise ValueError('New vehicle name is already taken in the vanilla or installed mod registration: '+name)
    entry=copy.deepcopy(host_entry);entry.tag=name
    vehicle_id=max(used_vehicle or {0})+1
    if vehicle_id>65534:vehicle_id=_free(used_vehicle)
    else:used_vehicle.add(vehicle_id)
    for key,value in [('id',vehicle_id),('userString',display_name or name),('shortUserString',display_name or name),('description',display_name or name),('price',int(price)),('level',int(level))]:_set(entry,key,value)
    price_node=entry.find('price')
    for currency in list(price_node):price_node.remove(currency)
    tag_template=host_entry
    if host_entry.findtext('level')!=str(int(level)) or vehicle_class not in host_entry.findtext('tags','').split():
        donors=[e for e in listing if e.findtext('level')==str(int(level)) and vehicle_class in e.findtext('tags','').split() and 'secret' not in e.findtext('tags','').split()]
        if donors:tag_template=donors[0]
    tags=[t for t in (tag_template.findtext('tags') or '').split() if t not in CLASSES and t!='collectorVehicle']
    if int(level) in (10,11):
        seasonal_modes={'bob','fallout','event_battles','battle_royale','clanWarsBattles'}
        if not seasonal_modes.intersection(tags) and 'earn_crystals' not in tags:
            tags.append('earn_crystals')
    for t in (vehicle_class,'secret'):
        if t not in tags:tags.append(t)
    _set(entry,'tags',' '.join(tags))
    for blocked in entry.findall('notInShop'):entry.remove(blocked)
    listing.append(entry)
    # Strictly preserve all original registry bindings. Never repair IDs by silently rewriting existing vehicles.
    for kind,reg in registries.items():
        now=_ids(reg)
        if any(now.get(k)!=v for k,v in baseline[kind].items()):raise ValueError('Baseline component ID was changed.')
    physics=vehicle.find('physics/detailed/chassis')
    if physics is not None:
        for component in vehicle.find('chassis'):
            if physics.find(component.tag) is None:raise ValueError('Physical chassis key not synchronized: '+component.tag)
    files={prefix+name+'.xml':serialize_xml(vehicle),prefix+'list.xml':serialize_xml(listing)}
    siege_source=prefix+host+'_siege_mode.xml'
    declares_siege='siegeMode' in (host_entry.findtext('tags') or '').split() or vehicle.find('siege_mode') is not None
    try:siege_vehicle=sources.xml(siege_source)
    except FileNotFoundError:
        if declares_siege:raise ValueError('Host declares siegeMode but is missing mode definition: '+siege_source)
    else:
        for element in siege_vehicle.iter():
            if element.tag in remap:element.tag=remap[element.tag]
            if element.text and element.text.strip() in remap:element.text=remap[element.text.strip()]
        files[prefix+name+'_siege_mode.xml']=serialize_xml(siege_vehicle)
    try:shells=sources.xml(prefix+'components/shells.xml',True)
    except FileNotFoundError:shells=None
    if shells is not None:
        missing=[]
        for gun in registries['guns'].findall('shared/*'):
            for shot in gun.findall('shots/*'):
                if shells.find(shot.tag) is None:missing.append(gun.tag+'/'+shot.tag)
        if missing:raise ValueError('Gun table referenced shell registration is missing: '+', '.join(missing[:10]))
        files[prefix+'components/shells.xml']=serialize_xml(shells)
    for kind,reg in registries.items():files[prefix+'components/'+kind+'.xml']=serialize_xml(reg)
    return {'files':files,'vehicle_id':vehicle_id,'component_ids':allocated,'host':host,'name':name,'nation':nation,'vehicle_xml':vehicle,'listing':listing,'registries':registries,'id_inventory':inventory}

def export_clone(sources,nation,host,name,output_dir,**options):
    output=Path(output_dir)
    if output.exists():raise ValueError('Vehicle output directory should be a new directory.')
    result=clone_host(sources,nation,host,name,**options)
    resource=output/'staging'/'res'
    for rel,raw in result['files'].items():
        dest=resource/rel;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
    icons=emit_icons(sources,nation,host,name,resource)
    package=pack_wotmod(output/'staging',output/(name+'.wotmod'),watermark=True)
    report={'kind':'host_clone','vehicle_definition_generated':True,'game_tested':False,'art':'inherited_host','nation':nation,'name':name,'host':host,'vehicle_id':result['vehicle_id'],'component_ids':result['component_ids'],'files':list(result['files']),'icons':icons,'package':package,'notes':['Model and physics follow the host, external model from the workbench not yet bound.','Not installed to the client; existing packages may conflict with the output registry paths, should be merged in the integration stage.']}
    (output/'vehicle_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');return report

def emit_icons(sources,nation,host,name,output):
    from PIL import Image
    dirs={'':(160,120),'contour':(160,120),'small':(80,80),'420x307':(420,307),'x380x304':(380,304),'x380x304_t':(380,304),'x190x152':(190,152),'x120x96':(120,96)}
    found={}
    for folder in dirs:
        filename=f'{nation}-{host}.png' if folder in ('','contour','small') else host.lower()+'.png'
        rel='gui/maps/icons/vehicle/'+(folder+'/' if folder else '')+filename
        try:found[folder]=sources.read(rel)[0]
        except FileNotFoundError:pass
    if not found:return []
    fallback=found.get('420x307') or found.get('') or next(iter(found.values()));written=[]
    for folder,size in dirs.items():
        filename=f'{nation}-{name}.png' if folder in ('','contour','small') else name.lower()+'.png'
        rel='gui/maps/icons/vehicle/'+(folder+'/' if folder else '')+filename;dest=Path(output)/rel;dest.parent.mkdir(parents=True,exist_ok=True)
        if folder in found:dest.write_bytes(found[folder])
        else:
            with Image.open(io.BytesIO(fallback)) as image:image.convert('RGBA').resize(size,Image.Resampling.LANCZOS).save(dest)
        written.append(rel)
    return written
