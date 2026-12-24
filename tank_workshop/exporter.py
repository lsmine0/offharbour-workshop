"""Static resource candidate export. No claim of complete vehicle registration."""
from pathlib import Path
import json,re,struct,zipfile,hashlib,shutil
import xml.etree.ElementTree as ET
import numpy as np

def node_export_normal_sign(node,scene,*,gun=False):
    if gun:
        sign=scene.settings.get('gun_export_normal_sign',-1)
        return sign if sign in (-1,1) else -1
    override=node.settings.get('static_export_normal_sign')
    if override in (-1,1):return override
    if node.settings.get('preserve_native_normals'):
        if (node.settings.get('native_preview_type')=='skinned_rest_mesh' and
            node.settings.get('source_role')=='gun' and
            node.settings.get('source_vehicle')=='GB48_FV215b_183'):
            return -1
        return 1
    return scene.settings.get('export_normal_sign',-1)


def pack_primitives_sections(sections):
    """Write section payloads on four-byte boundaries, excluding padding from sizes."""
    out = bytearray(struct.pack('<I', 0x42A14E65))
    table = bytearray()
    for name, data in sections.items():
        out.extend(data)
        out.extend(b'\0' * (-len(data) % 4))
        encoded = name.encode('utf-8')
        table.extend(struct.pack('<I16xI', len(data), len(encoded)))
        table.extend(encoded)
        table.extend(b'\0' * (-len(encoded) % 4))
    return bytes(out + table + struct.pack('<I', len(table)))


def build_static_primitives(positions,triangles,uvs,normals=None,*,reverse_winding=True,normal_sign=1):
    p=np.asarray(positions,dtype=np.float32);uv=np.asarray(uvs,dtype=np.float32);idx=np.asarray(triangles,dtype=np.int64)
    if p.ndim!=2 or p.shape[1]!=3 or uv.shape!=(len(p),2) or idx.ndim!=2 or idx.shape[1]!=3:raise ValueError('Vertex, UV or index shape error.')
    if not len(p) or not len(idx) or idx.min()<0 or idx.max()>=len(p):raise ValueError('Empty geometry or index out of bounds.')
    if not np.isfinite(p).all() or not np.isfinite(uv).all():raise ValueError('Geometry contains non-finite values.')
    n=np.zeros_like(p) if normals is None else np.asarray(normals,dtype=np.float32).copy()
    if n.shape!=p.shape:raise ValueError('Normal count does not match vertices.')
    if normals is None:
        fn=np.cross(p[idx[:,1]]-p[idx[:,0]],p[idx[:,2]]-p[idx[:,0]])
        for j in range(3):np.add.at(n,idx[:,j],fn)
    n/=np.maximum(np.linalg.norm(n,axis=1,keepdims=True),1e-12)
    e1=p[idx[:,1]]-p[idx[:,0]];e2=p[idx[:,2]]-p[idx[:,0]]
    d1=uv[idx[:,1]]-uv[idx[:,0]];d2=uv[idx[:,2]]-uv[idx[:,0]]
    det=d1[:,0]*d2[:,1]-d1[:,1]*d2[:,0];valid=np.abs(det)>1e-12
    inv=np.zeros_like(det);inv[valid]=1/det[valid]
    tangent=(e1*d2[:,1,None]-e2*d1[:,1,None])*inv[:,None]
    bitangent=(e2*d1[:,0,None]-e1*d2[:,0,None])*inv[:,None]
    t=np.zeros_like(p);b=np.zeros_like(p)
    for j in range(3):np.add.at(t,idx[:,j],tangent);np.add.at(b,idx[:,j],bitangent)
    t-=n*np.sum(n*t,axis=1,keepdims=True)
    bad=np.linalg.norm(t,axis=1)<1e-8
    axes=np.zeros_like(p);axes[:,0]=1;axes[np.abs(n[:,0])>.9]=[0,1,0]
    fallback=axes-n*np.sum(axes*n,axis=1,keepdims=True);t[bad]=fallback[bad]
    t/=np.maximum(np.linalg.norm(t,axis=1,keepdims=True),1e-12)
    cross=np.cross(n,t);sign=np.where(np.sum(cross*b,axis=1)<0,-1,1);b=cross*sign[:,None]
    dtype=np.dtype([('pos','<f4',3),('normal','i1',4),('uv','<f4',2),('tangent','i1',4),('binormal','i1',4)])
    records=np.zeros(len(p),dtype=dtype);records['pos']=p;records['uv']=uv
    if normal_sign not in (-1,1):raise ValueError('Export normal sign only supports 1 or -1.')
    for key,values in [('normal',n*normal_sign),('tangent',t),('binormal',b)]:
        signed=np.clip(np.rint(values*127),-127,127).astype(np.int16)
        records[key][:,:3]=(signed+127+(signed>0)).astype(np.uint8).view(np.int8)
    vertices=b'BPVTxyznuvtb'.ljust(64,b'\0')+b'\0'*4+b'set3/xyznuvtbpc'.ljust(64,b'\0')+struct.pack('<I',len(p))+records.tobytes()
    kind=b'list32' if len(p)>65535 else b'list';indices=idx[:,::-1] if reverse_winding else idx
    index_data=kind.ljust(64,b'\0')+struct.pack('<II',idx.size,1)+indices.astype('<u4' if len(p)>65535 else '<u2').tobytes()+struct.pack('<4I',0,len(idx),0,len(p))
    return pack_primitives_sections({'vertices': vertices, 'indices': index_data})

def merge_static_primitives(pairs):
    """Merge per-material (vertices, indices) sections into WoT's one-pair layout.

    Stock visuals reference a single ``^vertices``/``indices`` pair and address
    each material through ``primitiveGroup`` indices, so the exported container
    must hold one vertex section plus one index section whose group table has
    one entry per material.
    """
    counts=[struct.unpack_from('<I',v,132)[0] for v,_ in pairs]
    total=sum(counts);wide=total>65535
    vertex_records=[];index_chunks=[];groups=[];vertex_base=0;index_base=0
    for (vertices,indices),count in zip(pairs,counts):
        vertex_records.append(vertices[136:])
        kind=indices[:64].split(b'\0',1)[0];index_count,group_count=struct.unpack_from('<II',indices,64)
        if kind not in (b'list',b'list32') or group_count!=1 or not index_count or index_count%3:
            raise ValueError('Invalid source material group')
        dtype='<u4' if kind==b'list32' else '<u2'
        index_data=np.frombuffer(indices,dtype=dtype,count=index_count,offset=72)
        if int(index_data.max())>=count:
            raise ValueError('Source material group references a missing vertex')
        rebased=index_data.astype(np.uint32)+vertex_base
        index_chunks.append(rebased.astype('<u4' if wide else '<u2').tobytes())
        groups.append(struct.pack('<4I',index_base,index_count//3,vertex_base,count))
        index_base+=index_count;vertex_base+=count
    kind=b'list32' if wide else b'list'
    merged_vertices=(b'BPVTxyznuvtb'.ljust(64,b'\0')+b'\0'*4+b'set3/xyznuvtbpc'.ljust(64,b'\0')
                     +struct.pack('<I',total)+b''.join(vertex_records))
    merged_indices=(kind.ljust(64,b'\0')+struct.pack('<II',index_base,len(groups))
                    +b''.join(index_chunks)+b''.join(groups))
    return merged_vertices,merged_indices,len(groups)


def make_model(visual_path,bounds):
    root=ET.Element('root');box=ET.SubElement(root,'visibilityBox')
    for key,v in zip(('min','max'),bounds):ET.SubElement(box,key).text=' '.join(f'{x:.9g}' for x in v)
    ET.SubElement(root,'tank').text='true';ET.SubElement(root,'nodefullVisual').text=visual_path
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)

def pack_wotmod(staging_dir,output_path,metadata=None,*,watermark=False):
    root=Path(staging_dir).resolve();res=root/'res' if (root/'res').is_dir() else root
    out=Path(output_path).resolve()
    if out.exists():raise ValueError('Output package already exists; please choose a new name.')
    files=sorted(p for p in res.rglob('*') if p.is_file())
    if not files:raise ValueError('Resource directory is empty.')
    if out.is_relative_to(res):raise ValueError('Output package should be outside the resource directory.')
    entries={};py2_magic=b'\x03\xf3\x0d\x0a'
    for p in files:
        if p.is_symlink() or not p.resolve().is_relative_to(res):raise ValueError('Resource directory contains links.')
        name='res/'+p.relative_to(res).as_posix();key=name.casefold()
        if key in entries:raise ValueError('Resource path is duplicate.')
        if p.suffix.lower()=='.pyc' and p.read_bytes()[:4]!=py2_magic:raise ValueError('Game pyc must be Python 2.7 bytecode: '+name)
        entries[key]=(name,p)
    meta=ET.Element('root');m=metadata or {}
    for key,default in [('id','tank_workshop.candidate'),('version','0.1'),('name','Tank Workshop Candidate'),('description','Static resource candidate; not a registered vehicle')]:
        text=str(m.get(key,default))
        if not text.isascii():raise ValueError('meta.xml fields use ASCII.')
        ET.SubElement(meta,key).text=text
    if watermark:
        from .watermark import stamp_meta
        stamp_meta(meta)
    out.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(out,'x',zipfile.ZIP_STORED) as z:
        z.writestr('meta.xml',ET.tostring(meta,encoding='utf-8',xml_declaration=True))
        dirs={'res/'}
        for name,p in entries.values():
            parts=name.split('/')[:-1]
            for i in range(1,len(parts)+1):dirs.add('/'.join(parts[:i])+'/')
        for d in sorted(dirs):z.writestr(d,b'')
        for name,p in entries.values():z.write(p,name)
    with zipfile.ZipFile(out) as z:
        if z.testzip():raise ValueError('Package read-back CRC error.')
    return {'path':str(out),'files':len(files),'sha256':hashlib.sha256(out.read_bytes()).hexdigest(),'registration_checked':False}

def export_sidecar(source_dir,output_dir,game_version='2.3.1.2'):
    source=Path(source_dir).resolve();output=Path(output_dir).resolve()
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,4}',game_version):raise ValueError('Game version directory format is wrong.')
    target=output/'res_mods'/game_version
    if target.exists():raise ValueError('Target fragment directory already exists.')
    files=sorted(p for p in source.rglob('*') if p.is_file())
    if not files:raise ValueError('Fragment input directory is empty.')
    if output.is_relative_to(source):raise ValueError('Output location should be outside the input directory.')
    records=[]
    for p in files:
        if p.is_symlink() or not p.resolve().is_relative_to(source):raise ValueError('Fragment directory contains links.')
        raw=p.read_bytes()
        if p.suffix.lower()=='.pyc' and raw[:4]!=b'\x03\xf3\x0d\x0a':raise ValueError('Companion pyc should be Python 2.7 bytecode: '+p.name)
        if p.suffix.lower()=='.py':raise ValueError('Fragment scripts should first be compiled with the target Python 2.7, not deployed directly as source.')
        records.append({'path':p.relative_to(source).as_posix(),'sha256':hashlib.sha256(raw).hexdigest()})
    for p in files:
        dest=target/p.relative_to(source);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,dest)
    return {'directory':str(target),'files':records,'compiled_by_workshop':False}

def export_scene_candidate(scene,output_dir,name='Mark_V_Candidate',*,pack=True,resource_nation='british',geometry=True):
    if resource_nation not in ('russian','german','american','chinese','french','british','japanese','czech','swedish','polish','italian'):raise ValueError('Model resource nation directory is invalid.')
    if not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}',name):raise ValueError('Resource name uses ASCII letters, numbers and underscore.')
    out=Path(output_dir)
    if out.exists():raise ValueError('Candidate output directory should be a new directory.')
    from .materials import convert_material,validate_material_sources
    def material_input(node):
        mesh=scene.meshes[node.mesh_id];material=scene.materials.get(mesh.material)
        texture=node.settings.get('preview_texture') or getattr(material,'diffuse_map','')
        sources=dict(node.settings.get('material_maps',{}))
        if texture:sources['am']=texture
        cfg=node.settings.get('material_settings',{})
        mask_source=cfg.get('alpha_mask_source',cfg.get('alpha_clip_source','auto'))
        resolved=validate_material_sources(sources,normal_encoding=cfg.get('normal_encoding','rgb'),alpha_mask_source=mask_source,metallic=cfg.get('metallic',0),roughness=cfg.get('roughness',.55),ao_channel=cfg.get('ao_channel','R'))
        if 'alpha_cutoff' in node.settings or 'alpha_cutoff' in cfg:
            cutoff=float(node.settings['alpha_cutoff'] if 'alpha_cutoff' in node.settings else cfg['alpha_cutoff'])
            if not np.isfinite(cutoff) or not 0<=cutoff<=1:raise ValueError('alpha_cutoff range should be 0 to 1.')
            alpha_reference=round(cutoff*255)
        else:
            value=float(cfg.get('alpha_reference',26))
            if not np.isfinite(value) or not 0<=value<=255:raise ValueError('alpha_reference range should be 0 to 255.')
            alpha_reference=round(value)
        return sources,cfg,material,mask_source,resolved,alpha_reference
    # Validate every selected material before any geometry, texture or directory write.
    material_inputs={node.uuid:material_input(node) for node in scene.nodes.values() if node.mesh_id and node.role not in ('collision','physics','trigger')}
    stage=out/'staging';resource=stage/'res';base='vehicles/'+resource_nation+'/'+name
    manifest={'kind':'static_resource_candidate','vehicle_registered':False,'runtime_mechanisms_exported':False,'objects':[],'warnings':['No vehicle registration data; does not represent a purchasable or battle-able add-on vehicle.','Output with explicit ANM A/G, GMM specular/metallic and AO green channel; detail map is an optional input.','Textures are DXT1/5 DDS, including complete mipmap.','This candidate bakes assembly pose, does not include multi-turret runtime control.']}
    material_cache={}
    for node in scene.nodes.values():
        if not node.mesh_id or node.role in ('collision','physics','trigger'):continue
        mesh=scene.meshes[node.mesh_id];matrix=scene.world_matrix(node.uuid)
        p=mesh.positions@matrix[:3,:3].T+matrix[:3,3];n=mesh.normals@np.linalg.inv(matrix[:3,:3]);n/=np.maximum(np.linalg.norm(n,axis=1,keepdims=True),1e-12)
        indices=mesh.indices[:,::-1] if np.linalg.det(matrix[:3,:3])<0 else mesh.indices
        stem='Part_'+node.uuid[:12];rel=base+'/normal/lod0/'+stem;dest=resource/rel;dest.parent.mkdir(parents=True,exist_ok=True)
        bounds=(p.min(0),p.max(0))
        if geometry:
            data=build_static_primitives(p,indices,mesh.uvs,n,normal_sign=node_export_normal_sign(node,scene));dest.with_suffix('.primitives_processed').write_bytes(data)
            dest.with_suffix('.model').write_bytes(make_model(rel,bounds))
        visual=ET.Element('root');rootnode=ET.SubElement(visual,'node');ET.SubElement(rootnode,'identifier').text='Scene Root';transform=ET.SubElement(rootnode,'transform')
        for k,v in enumerate(('1 0 0','0 1 0','0 0 1','0 0 0')):ET.SubElement(transform,'row'+str(k)).text=v
        rs=ET.SubElement(visual,'renderSet');ET.SubElement(rs,'node').text='Scene Root';ET.SubElement(rs,'treatAsWorldSpaceObject').text='false'
        geom_el=ET.SubElement(rs,'geometry');ET.SubElement(geom_el,'vertices').text='vertices';ET.SubElement(geom_el,'primitive').text='indices'
        group=ET.SubElement(geom_el,'primitiveGroup');group.text='0';mat=ET.SubElement(group,'material')
        for k,v in [('identifier','tank_hull_01'),('fx','shaders/std_effects/PBS_tank.fx'),('collisionFlags','0'),('materialKind','0')]:ET.SubElement(mat,k).text=v
        from PIL import Image
        from .dds import write_dds
        sources,cfg,material,mask_source,resolved_mask_source,alpha_reference=material_inputs[node.uuid]
        diffuse=getattr(material,'diffuse',(.65,.67,.59))
        cache_key=json.dumps([sources,cfg,list(diffuse),resolved_mask_source],sort_keys=True)
        if cache_key not in material_cache:
            texture_base=base+'/textures/Material_'+str(len(material_cache)+1)
            texture_dir=resource/texture_base
            report=convert_material(sources,texture_dir,normal_encoding=cfg.get('normal_encoding','rgb'),flip_normal_y=cfg.get('flip_normal_y',False),metallic=cfg.get('metallic',0),roughness=cfg.get('roughness',.55),ao_channel=cfg.get('ao_channel','R'),alpha_test=cfg.get('alpha_test',False),alpha_mask_source=mask_source,write_report=False)
            defaults={'am':tuple(int(np.clip(v,0,1)*255) for v in diffuse)+(255,),'normal':(255,128,0,128),'ao':(0,255,0,255)}
            for slot,color in defaults.items():
                if slot not in report['files']:
                    target=texture_dir/(slot.upper()+'.dds')
                    report['dds'][slot]=write_dds(target,Image.new('RGBA',(4,4),color),compression='DXT1' if slot=='am' else 'DXT5',semantic='color' if slot=='am' else 'normal99a' if slot=='normal' else 'data')
                    report['files'][slot]=str(target.resolve())
            manifest.setdefault('materials',[]).append({'resource':texture_base,'conversion':report})
            material_cache[cache_key]={slot:texture_base+'/'+Path(path).name for slot,path in report['files'].items() if slot in ('am','normal','gmm','ao','detail')}
        for slot,property_name in [('am','diffuseMap'),('normal','normalMap'),('gmm','metallicGlossMap'),('ao','excludeMaskAndAOMap')]:
            prop=ET.SubElement(mat,'property');prop.text=property_name;ET.SubElement(prop,'Texture').text=material_cache[cache_key][slot]
        has_detail='detail' in material_cache[cache_key]
        if has_detail:
            prop=ET.SubElement(mat,'property');prop.text='metallicDetailMap';ET.SubElement(prop,'Texture').text=material_cache[cache_key]['detail']
        for key,value in [('g_detailPowerGloss',cfg.get('detail_gloss',.35) if has_detail else 0),('g_detailPowerAlbedo',cfg.get('detail_albedo',.11) if has_detail else 0),('g_detailPower',cfg.get('detail_power',5) if has_detail else 0),('g_metallicDetailInfluence',1 if has_detail else 0)]:
            prop=ET.SubElement(mat,'property');prop.text=key;ET.SubElement(prop,'Float').text=str(value)
        prop=ET.SubElement(mat,'property');prop.text='alphaReference';ET.SubElement(prop,'Int').text=str(alpha_reference)
        prop=ET.SubElement(mat,'property');prop.text='g_detailUVTiling';ET.SubElement(prop,'Vector4').text=' '.join(str(v) for v in cfg.get('detail_tiling',(7,7,0,0)))
        for key,value in [('g_useNormalPackDXT1','false'),('g_useDetailMetallic','true' if has_detail else 'false'),('alphaTestEnable','true' if cfg.get('alpha_test',False) else 'false'),('doubleSided','true')]:
            prop=ET.SubElement(mat,'property');prop.text=key;ET.SubElement(prop,'Bool').text=value
        if geometry:
            box=ET.SubElement(visual,'boundingBox')
            for k,v in zip(('min','max'),bounds):ET.SubElement(box,k).text=' '.join(f'{x:.9g}' for x in v)
            index_stride=4 if len(p)>65535 else 2;ET.SubElement(visual,'geometrySize').text=str(len(p)*32+indices.size*index_stride)
            dest.with_suffix('.visual_processed').write_bytes(ET.tostring(visual,encoding='utf-8',xml_declaration=True))
        record={'node':node.uuid,'name':node.name,'resource':rel,'vertices':len(p),'triangles':len(indices),'material_xml':ET.tostring(mat,encoding='unicode')}
        if node.settings.get('native_preview_type'):
            record['preview_source']={'type':node.settings['native_preview_type'],'model':node.settings.get('source_model'),'skin_format':node.settings.get('native_skin_format'),'pose':node.settings.get('native_skin_pose')}
            if node.settings['native_preview_type']=='skinned_rest_mesh':
                record['export_losses']=['skin_indices','skin_weights','runtime_skinning']
                warning='Native skinning preview is exported in static pose, without retaining bone indices, weights and runtime skinning; this material repair does not add physical tracks.'
                if warning not in manifest['warnings']:manifest['warnings'].append(warning)
        manifest['objects'].append(record)
    if not manifest['objects']:raise ValueError('No exportable visual mesh.')
    result=pack_wotmod(stage,out/(name+'.wotmod')) if pack else None
    manifest['package']=result;(out/'candidate_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    return manifest
