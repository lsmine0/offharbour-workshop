"""Bounded WoT reader: static meshes and verified BPVT40 rest-pose previews."""
from pathlib import Path
import os,struct,io,importlib.util
import xml.etree.ElementTree as ET
import numpy as np
from .core import Mesh,Material,Node,uid
from .i18n import tr

_BW=None

def _bw_pack5_candidates():
    root=Path(__file__).resolve().parent.parent
    return [root.joinpath(*relative) for relative in (
        ('core_tools', 'bw_pack5.py'),
        ('核心工具与脚本', '02_核心工具', 'bw_pack5.py'),
        ('Core Tools & Scripts', '02_Core Tools', 'bw_pack5.py'))]


def _find_bw_pack5():
    """Locate the bundled bw_pack5.py reader/writer, or None.

    Checks the WOT_WORKSHOP_BW_PACK5 override first, then both spellings of
    the tools directory (the checkout ships 核心工具与脚本/02_核心工具).
    The lookup is relative to this file, so it works from any checkout
    location on Windows, Linux or macOS."""
    override=os.environ.get('WOT_WORKSHOP_BW_PACK5')
    if override and Path(override).is_file():
        return Path(override)
    for candidate in _bw_pack5_candidates():
        if candidate.is_file():
            return candidate
    return None


def read_xml(path):
    return parse_xml(Path(path).read_bytes())

def packed_module():
    """Load the shared bw_pack5 reader/writer; used by packed XML and visuals."""
    global _BW
    if _BW is None:
        source=_find_bw_pack5()
        if source is None:
            raise ValueError(tr('PACKED_XML_DECODING_DEPENDS_ON_MISSING_BW_PACK5_PY')+' '
                             +'; '.join(str(p) for p in _bw_pack5_candidates()))
        spec=importlib.util.spec_from_file_location('_workshop_bw_pack5',source);_BW=importlib.util.module_from_spec(spec);spec.loader.exec_module(_BW)
    return _BW

def parse_xml(raw,item_defs=False):
    if raw[:4]==b'\x45\x4e\xa1\x62':
        reader=packed_module().Reader();root=reader.read(io.BytesIO(raw))
        if item_defs:
            for element in root.iter():
                kind=reader.type_map.get(id(element))
                if kind==4:element.text='true' if element.text=='1' else 'false'
                elif kind==5:
                    # bw_pack5 emits ^ plus the engine's textual BLOB representation.
                    # The verified item_defs migration removes ^; a second base64 decode corrupts tags such as true/radioman/shared.
                    element.text=(element.text or '')[1:]
            for parent in list(root.iter()):
                for child in list(parent):
                    if child.tag=='xmlns' or child.tag.startswith('xmlns:'):
                        value=(child.text or '').strip()
                        if not value:raise ValueError('Namespace declaration is missing a URI.')
                        if child.tag in root.attrib and root.attrib[child.tag]!=value:raise ValueError('Namespace declaration conflict.')
                        root.set(child.tag,value);parent.remove(child)
        return root
    return ET.fromstring(raw)

def read_sections(raw):
    if len(raw)<8 or struct.unpack_from('<I',raw)[0]!=0x42A14E65:raise ValueError('Unsupported primitives container.')
    size=struct.unpack_from('<I',raw,len(raw)-4)[0];start=len(raw)-4-size
    if start<4:raise ValueError('Primitives segment table out of bounds.')
    cursor=start;entries=[];seen=set()
    while cursor<len(raw)-4:
        if cursor+24>len(raw)-4:raise ValueError('Primitives segment table truncated.')
        count=struct.unpack_from('<I',raw,cursor)[0];name_len=struct.unpack_from('<I',raw,cursor+20)[0];cursor+=24
        if name_len>4096 or cursor+name_len>len(raw)-4:raise ValueError('Segment name out of bounds.')
        name=raw[cursor:cursor+name_len].decode('utf-8');cursor+=(name_len+3)//4*4
        if name in seen:raise ValueError('Duplicate segment or geometry segment out of bounds.')
        seen.add(name);entries.append((name,count))
    if cursor!=len(raw)-4:raise ValueError('Segment table length or geometry length inconsistent.')
    aligned=4+sum((count+3)//4*4 for _,count in entries)
    contiguous=4+sum(count for _,count in entries)
    if start not in (aligned,contiguous):raise ValueError('Segment table length or geometry length inconsistent.')
    use_alignment=start==aligned;offset=4;sections={}
    for name,count in entries:
        if offset+count>start:raise ValueError('Duplicate segment or geometry segment out of bounds.')
        sections[name]=raw[offset:offset+count];end=offset+count
        offset=(end+3)//4*4 if use_alignment else end
        if use_alignment and any(raw[end:offset]):raise ValueError('Primitives alignment padding contains non-zero data.')
    return sections

def decode_static(vertices,indices):
    if len(vertices)<136:raise ValueError('Vertex segment truncated.')
    kind=vertices[:64].split(b'\0')[0]
    if kind!=b'BPVTxyznuvtb':raise ValueError('Current static reader does not support vertex type: '+kind.decode('ascii',errors='replace'))
    count=struct.unpack_from('<I',vertices,132)[0]
    declaration=vertices[68:132].split(b'\0')[0]
    if declaration!=b'set3/xyznuvtbpc':raise ValueError('Unsupported processed vertex declaration: '+declaration.decode('ascii',errors='replace'))
    if len(vertices)!=136+count*32:raise ValueError('Static vertex count does not match segment length.')
    dtype=np.dtype([('position','<f4',3),('normal','i1',4),('uv','<f4',2),('tangent','i1',4),('binormal','i1',4)])
    v=np.frombuffer(vertices,dtype=dtype,count=count,offset=136)
    ikind=indices[:64].split(b'\0')[0]
    if ikind not in (b'list',b'list32') or len(indices)<72:raise ValueError('Index type not supported.')
    icount,groups=struct.unpack_from('<II',indices,64);stride=2 if ikind==b'list' else 4
    if icount%3 or len(indices)!=72+icount*stride+groups*16:raise ValueError('Index segment length is wrong.')
    tri=np.frombuffer(indices,dtype='<u2' if stride==2 else '<u4',count=icount,offset=72).astype(np.uint32).reshape(-1,3)
    if tri.size and tri.max()>=count:raise ValueError('Index exceeds vertex range.')
    group_info=[struct.unpack_from('<4I',indices,72+icount*stride+i*16) for i in range(groups)]
    for first,triangles,first_vertex,vertex_count in group_info:
        if first+triangles*3>icount or first_vertex+vertex_count>count:raise ValueError('Material group range out of bounds.')
    packed=v['normal'][:,:3].view(np.uint8).astype(np.float32)
    normals=(packed-127-(packed>127))/127.
    return v['position'].copy(),normals,v['uv'].copy(),tri[:,::-1].copy(),group_info

def decode_skinned_rest(vertices,indices,palette):
    """Decode processed BPVT40 into its visual palette's rest pose."""
    if len(vertices)<136:raise ValueError('Skinned vertex segment truncated.')
    kind=vertices[:64].split(b'\0')[0];declaration=vertices[68:132].split(b'\0')[0]
    if kind!=b'BPVTxyznuviiiwwtb' or declaration!=b'set3/xyznuviiiwwtbpc':
        raise ValueError('Unsupported skinned vertex declaration: '+repr((kind,declaration)))
    count=struct.unpack_from('<I',vertices,132)[0]
    if not count or len(vertices)!=136+count*40:raise ValueError('Skinned vertex count does not match segment length.')
    records=np.frombuffer(vertices,dtype=np.uint8,offset=136).reshape(count,40)
    # shaders.pkg: MULT3_REVERSE_PADDED_IIIP and REVERSE_PADDED_PWWP.
    raw_bones=records[:,[26,25,24]].astype(np.int32)
    weight_bytes=records[:,[30,29]].astype(np.int32)
    third=255-weight_bytes.sum(axis=1)
    if np.any(third<0):raise ValueError('Skinned vertex weights sum exceeds 255.')
    weights=np.column_stack((weight_bytes,third)).astype(np.float64)/255.
    active=weights>0
    matrices=np.asarray(palette,dtype=np.float64)
    if matrices.ndim!=3 or matrices.shape[1:]!=(4,4) or not len(matrices) or not np.isfinite(matrices).all():raise ValueError('Skinned bone palette matrix invalid.')
    bones=raw_bones//3
    if np.any(raw_bones[active]%3) or np.any(bones[active]>=len(matrices)):raise ValueError('Skinned bone index exceeds palette or is not a multiple of 3.')
    bones=np.where(active,bones,0)
    compact=np.concatenate((records[:,:24],records[:,32:40]),axis=1).tobytes()
    static=b'BPVTxyznuvtb'.ljust(64,b'\0')+vertices[64:68]+b'set3/xyznuvtbpc'.ljust(64,b'\0')+vertices[132:136]+compact
    positions,normals,uvs,triangles,groups=decode_static(static,indices)
    if not np.isfinite(positions).all() or not np.isfinite(uvs).all():raise ValueError('Skinned geometry contains non-finite coordinates.')
    used=np.unique(bones[active]);det=np.linalg.det(matrices[used,:3,:3])
    if np.any(np.abs(det)<1e-10):raise ValueError('Skinned bone matrix is not invertible.')
    if not (np.all(det>0) or np.all(det<0)):raise ValueError('Skinned bones mix opposite handedness; preview not yet supported.')
    transformed=np.zeros_like(positions,dtype=np.float64);directions=np.zeros_like(normals,dtype=np.float64)
    for column in range(3):
        for bone in np.unique(bones[:,column][active[:,column]]):
            mask=(bones[:,column]==bone)&active[:,column];matrix=matrices[bone];w=weights[mask,column,None]
            transformed[mask]+=(positions[mask]@matrix[:3,:3].T+matrix[:3,3])*w
            directions[mask]+=(normals[mask]@np.linalg.inv(matrix[:3,:3]))*w
    directions/=np.maximum(np.linalg.norm(directions,axis=1,keepdims=True),1e-12)
    if np.all(det<0):triangles=triangles[:,::-1].copy()
    return transformed,directions,uvs,triangles,groups


def resolve_resource(reference,near,resource_root=None,suffix=''):
    ref=reference.replace('\\','/')
    if Path(ref).is_absolute() or '..' in Path(ref).parts or ':' in ref:raise ValueError('Model resource reference must be a package-relative path.')
    if suffix and not ref.endswith(suffix):ref+=suffix
    candidates=[]
    if resource_root:candidates.append(Path(resource_root)/ref)
    near=Path(near)
    for parent in [near.parent,*near.parents]:candidates.extend([parent/ref,parent/'res'/ref])
    candidates.append(near.parent/Path(ref).name)
    for path in candidates:
        if path.is_file():return path.resolve()
    raise FileNotFoundError('Missing associated resource: '+ref)

def _read_alpha_reference(element):
    value=float(element.findtext('Int') or element.findtext('Float') or (element.text or '').strip())
    if not np.isfinite(value) or not 0<=value<=255:raise ValueError('alphaReference range should be 0 to 255.')
    return round(value)


def import_static_model(scene,path,resource_root=None):
    path=Path(path).resolve();model=read_xml(path)
    ref=model.findtext('nodefullVisual') or model.findtext('nodelessVisual')
    if not ref:raise ValueError('model has no visual reference.')
    visual_path=resolve_resource(ref,path,resource_root,'.visual_processed');visual=read_xml(visual_path)
    primitives=visual_path.with_suffix('.primitives_processed')
    sections=read_sections(primitives.read_bytes())
    # Read authoritative node matrices and keep rest-pose offsets. Never count renderSet node refs as hierarchy nodes.
    nodes={}
    def walk(element,parent_matrix):
        transform=element.find('transform');local=np.eye(4)
        if transform is not None:
            rows=[]
            if transform.find('row0') is None:
                values=[float(x) for x in (transform.text or '').split()]
                if len(values)!=12:raise ValueError('PACKED visual matrix should contain 12 floats.')
                rows=[values[i:i+3] for i in range(0,12,3)]
            else:
                for i in range(4):
                    text=transform.findtext('row'+str(i))
                    if not text:raise ValueError('visual node matrix is missing row'+str(i))
                    values=[float(x) for x in text.split()]
                    if len(values)!=3:raise ValueError('visual matrix row should be 3 numbers.')
                    rows.append(values)
            local[:3,:3]=np.array(rows[:3]).T;local[:3,3]=rows[3]
            if not np.isfinite(local).all():raise ValueError('visual node matrix contains non-finite numbers.')
        world=parent_matrix@local;name=element.findtext('identifier')
        if name:
            if name in nodes:raise ValueError('Duplicate visual node: '+name)
            nodes[name]=world
        for child in element.findall('node'):walk(child,world)
    for element in visual.findall('node'):walk(element,np.eye(4))
    pending=[];materials=[];missing=[]
    for render in visual.findall('renderSet'):
        worldspace=(render.findtext('treatAsWorldSpaceObject') or '').strip().lower() in ('true','1')
        references=[(n.text or '').strip() for n in render.findall('node')]
        if not references or any(ref not in nodes for ref in references):raise ValueError('renderSet references a missing bone node.')
        if not worldspace and len(references)!=1:raise ValueError('Static renderSet must correspond to a defined node.')
        matrix=nodes[references[0]]
        for geometry in render.findall('geometry'):
            vertex_name=(geometry.findtext('vertices') or '').strip().removeprefix('^');index_name=(geometry.findtext('primitive') or '').strip().removeprefix('^')
            if vertex_name not in sections or index_name not in sections:raise ValueError('visual references a non-existent geometry segment.')
            skinned=sections[vertex_name][:64].split(b'\0')[0]==b'BPVTxyznuviiiwwtb'
            if worldspace and skinned:
                positions,normals,uvs,triangles,groups=decode_skinned_rest(sections[vertex_name],sections[index_name],[nodes[ref] for ref in references])
            else:
                if worldspace:raise ValueError('This renderSet uses world-space skinning; only static local meshes are supported.')
                positions,normals,uvs,triangles,groups=decode_static(sections[vertex_name],sections[index_name])
                positions=positions@matrix[:3,:3].T+matrix[:3,3];normals=normals@np.linalg.inv(matrix[:3,:3]);normals/=np.maximum(np.linalg.norm(normals,axis=1,keepdims=True),1e-12)
                if np.linalg.det(matrix[:3,:3])<0:triangles=triangles[:,::-1]
            for pg in geometry.findall('primitiveGroup'):
                number=int((pg.text or '0').strip());mat=pg.find('material')
                if not 0<=number<len(groups):raise ValueError('visual material group index out of bounds.')
                first,length,_,_=groups[number];subset=triangles[first//3:first//3+length]
                if first%3:raise ValueError('Material group start is not a triangle boundary.')
                material_name='WoT:'+uid();material=Material(material_name);maps={};config={'normal_encoding':'anm','ao_channel':'G','gmm_encoding':'wot','texture_origin':'d3d_top_left'}
                slots={'diffuseMap':'am','normalMap':'normal','metallicGlossMap':'gmm','excludeMaskAndAOMap':'ao','metallicDetailMap':'detail'}
                if mat is not None:
                    direct_reference=mat.find('alphaReference')
                    if direct_reference is not None:config['alpha_reference']=_read_alpha_reference(direct_reference)
                    for prop in mat.findall('property'):
                        key=(prop.text or '').strip().removeprefix('^');texture=prop.findtext('Texture')
                        if key in slots and texture:
                            try:maps[slots[key]]=str(resolve_resource(texture,visual_path,resource_root))
                            except FileNotFoundError:missing.append(texture)
                        if key=='g_useNormalPackDXT1':
                            flag=(prop.findtext('Bool') or '').strip() in ('true','1');config['normal_encoding']='rgb' if flag else 'anm';config['source_normal_pack_dxt1']=flag
                        if key=='g_detailUVTiling':config['detail_tiling']=[float(v) for v in (prop.findtext('Vector4') or '7 7 0 0').split()]
                        if key=='g_detailPowerGloss':config['detail_gloss']=float(prop.findtext('Float') or .35)
                        if key=='g_detailPowerAlbedo':config['detail_albedo']=float(prop.findtext('Float') or .11)
                        if key=='g_detailPower':config['detail_power']=float(prop.findtext('Float') or 5)
                        if key=='alphaTestEnable':config['alpha_test']=(prop.findtext('Bool') or '').strip() in ('true','1')
                        if key=='alphaReference':config['alpha_reference']=_read_alpha_reference(prop)
                    fx=mat.findtext('fx') or ''
                    # A track material may use the uvtransform (skinned) effect while its geometry is
                    # still the static BPVTxyznuvtb stream we already validated above; record, do not reject.
                    skinned_fx='skinned' in fx.lower()
                    if skinned_fx:config['skinned_fx']=True
                    if fx:config['fx']=fx
                if config['normal_encoding']=='anm':config['alpha_clip_source']='normal_r'
                material.diffuse_map=maps.get('am','');materials.append(material)
                mesh=Mesh(uid(),path.stem,positions.copy(),normals.copy(),uvs.copy(),subset.copy(),material_name)
                node=Node(path.stem+f' [{number}]',mesh_id=mesh.id,settings={'material_maps':maps,'material_settings':config,'source_model':str(path),'native_material_index':len(pending),'missing_textures':missing.copy()})
                if skinned and worldspace:node.settings.update(native_preview_type='skinned_rest_mesh',native_skin_palette=references.copy(),native_skin_format='set3/xyznuviiiwwtbpc',native_skin_pose='visual_hierarchy_rest')
                pending.append((node,mesh))
    if not pending:raise ValueError('visual has no importable static mesh.')
    for m in materials:scene.materials[m.name]=m
    for n,m in pending:scene.nodes[n.uuid]=n;scene.meshes[m.id]=m
    return [n for n,m in pending]


def reload_native_material_maps(scene,node_ids,resource_root=None):
    """Explicitly repair absent GMM bindings, never replace edited geometry/maps.

    Call after loading an old project. Source models must still be available.
    Legacy multi-material nodes use original map names/content and require
    one matching GMM binding; ambiguous/unavailable sources are reported.
    No scene changes are made until all selected source reads have completed.
    """
    from .core import Scene
    loaded={};updates=[];report={'updated':0,'added_gmm':0,'skipped':[]}
    for node_id in node_ids:
        node=scene.nodes[node_id];source=node.settings.get('source_model')
        if not source:continue
        if source not in loaded:
            temporary=Scene()
            try:
                candidates=import_static_model(temporary,source,resource_root)
                loaded[source]=(candidates,None)
            except (OSError,ValueError) as error:
                loaded[source]=([],str(error))
        candidates,error=loaded[source]
        if error:
            report['skipped'].append({'uuid':node_id,'reason':error});continue
        index=node.settings.get('native_material_index')
        if isinstance(index,int) and 0<=index<len(candidates):
            matches=[candidates[index]]
        elif len(candidates)==1:
            matches=candidates
        else:
            # Project archives rename textures to UUID_slot; compare original
            # bytes as well as basenames. Shared detail maps are not evidence.
            import hashlib
            def signature(path):
                try:return hashlib.sha256(Path(path).read_bytes()).digest()
                except OSError:return None
            evidence={slot:(Path(p).name,signature(p)) for slot,p in
                      node.settings.get('material_maps',{}).items() if p and slot!='detail'}
            matches=[]
            for candidate in candidates:
                for slot,path in candidate.settings['material_maps'].items():
                    if slot not in evidence:continue
                    name,digest=evidence[slot]
                    if name==Path(path).name or (digest is not None and digest==signature(path)):
                        matches.append(candidate);break
            # Left/right tracks may share identical source maps; only their
            # common GMM is needed, so agreeing bindings are unambiguous.
            if len(matches)>1 and len({c.settings['material_maps'].get('gmm') for c in matches})==1:
                matches=matches[:1]
        if len(matches)!=1:
            report['skipped'].append({'uuid':node_id,'reason':'Native material source is ambiguous; please re-import this part to verify the material'});continue
        candidate=matches[0]
        maps=dict(node.settings.get('material_maps',{}))
        cfg=dict(node.settings.get('material_settings',{}))
        added='gmm' not in maps and bool(candidate.settings['material_maps'].get('gmm'))
        if added:maps['gmm']=candidate.settings['material_maps']['gmm']
        cfg.setdefault('texture_origin','d3d_top_left')
        settings=dict(node.settings,material_maps=maps,material_settings=cfg)
        if settings!=node.settings:
            updates.append((node,settings));report['added_gmm']+=int(added)
    for node,settings in updates:node.settings=settings
    report['updated']=len(updates)
    return report
