"""Scene graph and OBJ interchange. Column vectors, Y up, Rz @ Ry @ Rx."""
from dataclasses import dataclass,field,asdict
from pathlib import Path
import uuid,json,math,shlex,copy,tempfile,zipfile
import numpy as np
from .packages import extract_package

def uid():return uuid.uuid4().hex
@dataclass
class Material:
    name:str
    diffuse:tuple=(.65,.67,.59)
    diffuse_map:str=''
    properties:dict=field(default_factory=dict)
@dataclass
class Mesh:
    id:str
    name:str
    positions:np.ndarray
    normals:np.ndarray
    uvs:np.ndarray
    indices:np.ndarray
    material:str=''
@dataclass
class Node:
    name:str
    uuid:str=field(default_factory=uid)
    parent:str|None=None
    position:list=field(default_factory=lambda:[0.,0.,0.])
    rotation:list=field(default_factory=lambda:[0.,0.,0.])
    scale:list=field(default_factory=lambda:[1.,1.,1.])
    role:str='mesh'
    visible:bool=True
    settings:dict=field(default_factory=dict)
    mesh_id:str|None=None

def compose(n):
    x,y,z=np.radians(n.rotation);cx,sx=np.cos(x),np.sin(x);cy,sy=np.cos(y),np.sin(y);cz,sz=np.cos(z),np.sin(z)
    rx=np.array([[1,0,0],[0,cx,-sx],[0,sx,cx]]);ry=np.array([[cy,0,sy],[0,1,0],[-sy,0,cy]]);rz=np.array([[cz,-sz,0],[sz,cz,0],[0,0,1]])
    m=np.eye(4);m[:3,:3]=rz@ry@rx@np.diag(n.scale);m[:3,3]=n.position;return m

def decompose(m):
    m=np.asarray(m,dtype=float);scale=np.linalg.norm(m[:3,:3],axis=0)
    if np.any(scale<1e-10):raise ValueError('Zero scale does not support transform decomposition.')
    r=m[:3,:3]/scale
    if np.linalg.det(r)<0:scale[0]*=-1;r[:,0]*=-1
    if not np.allclose(r.T@r,np.eye(3),atol=1e-6):raise ValueError('This parent transform would produce shear; please unify parent scale first.')
    y=math.asin(float(np.clip(-r[2,0],-1,1)))
    if abs(math.cos(y))>1e-7:x=math.atan2(r[2,1],r[2,2]);z=math.atan2(r[1,0],r[0,0])
    else:x=math.atan2(-r[1,2],r[1,1]);z=0
    return m[:3,3].tolist(),np.degrees([x,y,z]).tolist(),scale.tolist()

def set_matrix(node,m):node.position,node.rotation,node.scale=decompose(m)

class Scene:
    def __init__(self):self.nodes={};self.meshes={};self.materials={};self.settings={};self._temporary=[]
    def add_empty(self,name,parent=None):
        if parent is not None and parent not in self.nodes:raise ValueError('Parent node does not exist.')
        n=Node(name=name,parent=parent,role='empty');self.nodes[n.uuid]=n;return n
    def world_matrix(self,node_id):
        chain=[];seen=set();p=node_id
        while p is not None:
            if p in seen:raise ValueError('Parent-child hierarchy has a cycle.')
            seen.add(p);n=self.nodes[p];chain.append(n);p=n.parent
        m=np.eye(4)
        for n in reversed(chain):m=m@compose(n)
        return m
    def reparent(self,node_id,parent_id,keep_world=True):
        n=self.nodes[node_id];p=parent_id
        while p is not None:
            if p==node_id:raise ValueError('An object cannot bind to itself or descendants.')
            p=self.nodes[p].parent
        values=None
        if keep_world:
            target=self.world_matrix(node_id)
            if parent_id:target=np.linalg.inv(self.world_matrix(parent_id))@target
            values=decompose(target)
        n.parent=parent_id
        if values:n.position,n.rotation,n.scale=values
    def group(self,node_ids,name='Group',center=True):
        selected=set(node_ids)
        roots=[]
        for k in node_ids:
            p=self.nodes[k].parent
            while p and p not in selected:p=self.nodes[p].parent
            if not p:roots.append(k)
        points=[]
        for k,node in self.nodes.items():
            p=k
            while p is not None and p not in selected:p=self.nodes[p].parent
            if p is None:continue
            matrix=self.world_matrix(k)
            if node.mesh_id:
                mesh=self.meshes[node.mesh_id]
                if len(mesh.positions):
                    lo=mesh.positions.min(0);hi=mesh.positions.max(0)
                    corners=np.array([[x,y,z,1] for x in (lo[0],hi[0]) for y in (lo[1],hi[1]) for z in (lo[2],hi[2])])
                    points.extend((corners@matrix.T)[:,:3])
            else:points.append(matrix[:3,3])
        n=self.add_empty(name)
        if points and center:
            bounds=np.array(points);n.position=((bounds.min(0)+bounds.max(0))/2).tolist()
        originals=copy.deepcopy(self.nodes)
        try:
            for k in roots:self.reparent(k,n.uuid,True)
        except Exception:self.nodes=originals;self.nodes.pop(n.uuid,None);raise
        return n
    def move_pivot(self,node_id,world_position):
        n=self.nodes[node_id]
        if n.mesh_id:raise ValueError('Pivot editing is for Empty; first place the mesh under an Empty.')
        child_world={k:self.world_matrix(k) for k,v in self.nodes.items() if v.parent==node_id}
        desired=self.world_matrix(node_id);desired[:3,3]=world_position
        local=np.linalg.inv(self.world_matrix(n.parent))@desired if n.parent else desired
        values=decompose(local);children={k:decompose(np.linalg.inv(desired)@m) for k,m in child_world.items()}
        n.position,n.rotation,n.scale=values
        for k,values in children.items():self.nodes[k].position,self.nodes[k].rotation,self.nodes[k].scale=values
    def import_zip(self,path,parent=None):
        temp=Path(tempfile.mkdtemp(prefix='wot_workshop_'));extract_package(path,temp)
        files=sorted({p.resolve() for p in temp.rglob('*') if p.is_file() and p.suffix.lower()=='.obj'})
        if not files:raise ValueError('Archive contains no OBJ.')
        result=[]
        for p in files:result.extend(self.import_obj(p,parent))
        self._temporary.append(str(temp));return result
    def import_obj(self,path,parent=None,*,use_groups=False):
        path=Path(path).resolve();positions=[];normals=[];uvs=[];parts={};object_name=path.stem;group_name='';material='';mtls=[]
        def index(value,count):
            i=int(value);j=i-1 if i>0 else count+i
            if i==0 or not 0<=j<count:raise ValueError(f'OBJ index out of bounds: {value}')
            return j
        with path.open(encoding='utf-8-sig',errors='replace') as f:
            for lineno,line in enumerate(f,1):
                line=line.strip()
                if not line or line.startswith('#'):continue
                words=line.split();key=words[0];rest=line[len(key):].strip()
                if key=='v':positions.append(tuple(map(float,words[1:4])))
                elif key=='vt':uvs.append(tuple(map(float,words[1:3])))
                elif key=='vn':normals.append(tuple(map(float,words[1:4])))
                elif key=='o':
                    object_name=rest or path.stem
                    group_name=''
                elif key=='g':
                    if use_groups:
                        group_name=rest if rest.casefold() != 'default' else ''
                    elif object_name==path.stem:
                        object_name=rest or path.stem
                elif key=='usemtl':material=rest
                elif key=='mtllib':mtls.append(rest)
                elif key=='f':
                    face=[]
                    for word in words[1:]:
                        p=word.split('/');face.append((index(p[0],len(positions)),index(p[1],len(uvs)) if len(p)>1 and p[1] else -1,index(p[2],len(normals)) if len(p)>2 and p[2] else -1))
                    if len(face)<3:raise ValueError(f'Line {lineno} face has fewer than 3 points')
                    # Fan triangulation covers the triangle/convex faces in the case; reject concave n-gons.
                    if len(face)>3:
                        pts=np.array([positions[t[0]] for t in face]);normal=np.cross(pts[1]-pts[0],pts[2]-pts[0]);axis=int(np.argmax(np.abs(normal)));p2=np.delete(pts,axis,1)
                        crosses=[]
                        for k in range(len(p2)):
                            a=p2[(k+1)%len(p2)]-p2[k];b=p2[(k+2)%len(p2)]-p2[(k+1)%len(p2)];crosses.append(a[0]*b[1]-a[1]*b[0])
                        if min(crosses)<-1e-9 and max(crosses)>1e-9:raise ValueError(f'Line {lineno} line contains a concave polygon; please triangulate in a modeling tool.')
                    bucket=parts.setdefault((group_name or object_name,material),[])
                    for k in range(1,len(face)-1):bucket.append((face[0],face[k],face[k+1]))
        material_map={};declared_mtls=[];fallback_mtls=[]
        for name in mtls:
            mtl=path.parent/name
            if mtl.exists():
                if mtl.is_file():declared_mtls.append(mtl)
                continue
            # Some exporters leave the pre-rename library name in the OBJ.
            # Never guess between sibling libraries or replace a valid link.
            fallback=path.with_suffix('.mtl')
            if not fallback.is_file():
                siblings=[p for p in path.parent.iterdir() if p.is_file() and p.suffix.casefold()=='.mtl']
                fallback=siblings[0] if len(siblings)==1 else None
            if fallback is not None:fallback_mtls.append(fallback)
        loaded_mtls=set()
        # Valid declarations win even when a fallback defines the same material.
        for mtl in fallback_mtls+declared_mtls:
            resolved=mtl.resolve()
            if resolved in loaded_mtls:continue
            loaded_mtls.add(resolved)
            current=None
            for line in mtl.read_text(encoding='utf-8-sig',errors='replace').splitlines():
                words=line.strip().split(maxsplit=1)
                if len(words)!=2:continue
                key,rest=words
                if key=='newmtl':
                    original=rest;unique=f'{path.stem}:{rest}:{uid()[:6]}';current=Material(unique);self.materials[unique]=current;material_map[original]=unique
                elif current:
                    if key=='Kd':current.diffuse=tuple(map(float,rest.split()[:3]))
                    elif key=='map_Kd':
                        candidate=(mtl.parent/rest.replace('\\','/')).resolve()
                        if candidate.is_relative_to(mtl.parent.resolve()) and candidate.is_file():current.diffuse_map=str(candidate)
                    else:current.properties[key]=rest
        new=[]
        for (name,mat),faces in parts.items():
            lookup={};p=[];n=[];t=[];idx=[];missing=[]
            for face in faces:
                tri=[]
                for corner in face:
                    if corner not in lookup:
                        lookup[corner]=len(p);vi,ti,ni=corner;p.append(positions[vi]);t.append(uvs[ti] if ti>=0 else (0,0));n.append(normals[ni] if ni>=0 else (0,0,0));missing.append(ni<0)
                    tri.append(lookup[corner])
                idx.append(tri)
            p=np.asarray(p,dtype=np.float32);n=np.asarray(n,dtype=np.float32);t=np.asarray(t,dtype=np.float32);idx=np.asarray(idx,dtype=np.uint32)
            if not np.isfinite(p).all():raise ValueError('OBJ contains non-finite vertices.')
            if any(missing):
                generated=np.zeros_like(n);cross=np.cross(p[idx[:,1]]-p[idx[:,0]],p[idx[:,2]]-p[idx[:,0]])
                for j in range(3):np.add.at(generated,idx[:,j],cross)
                mask=np.array(missing);n[mask]=generated[mask]
            length=np.linalg.norm(n,axis=1);n/=np.where(length>1e-12,length,1)[:,None]
            mesh=Mesh(uid(),name,p,n,t,idx,material_map.get(mat,''));self.meshes[mesh.id]=mesh
            node=Node(name=name+(f' [{mat}]' if mat else ''),parent=parent,mesh_id=mesh.id);self.nodes[node.uuid]=node;new.append(node)
        return new
    def save(self,path):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        arrays={};meshes=[]
        for k,m in self.meshes.items():
            meshes.append({'id':k,'name':m.name,'material':m.material})
            for a in ('positions','normals','uvs','indices'):arrays[k+'_'+a]=getattr(m,a)
        import io
        buf=io.BytesIO();np.savez_compressed(buf,**arrays)
        mats=[];textures={}
        for k,m in self.materials.items():
            d=asdict(m)
            if m.diffuse_map and Path(m.diffuse_map).is_file():
                dest='textures/'+k.replace(':','_')+Path(m.diffuse_map).suffix; textures[dest]=Path(m.diffuse_map);d['diffuse_map']=dest
            mats.append(d)
        nodes=copy.deepcopy([asdict(n) for n in self.nodes.values()])
        for n in nodes:
            p=n['settings'].get('preview_texture','')
            if p and Path(p).is_file():
                dest='textures/override_'+n['uuid']+Path(p).suffix;textures[dest]=Path(p);n['settings']['preview_texture']=dest
            for slot,p in list(n['settings'].get('material_maps',{}).items()):
                if p:
                    if not Path(p).is_file():raise ValueError('Project material resource missing: '+str(p))
                    dest='textures/'+n['uuid']+'_'+slot+Path(p).suffix;textures[dest]=Path(p);n['settings']['material_maps'][slot]=dest
        data={'format':1,'nodes':nodes,'meshes':meshes,'materials':mats,'settings':self.settings}
        temp=path.with_name(path.name+'.tmp')
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('project.json',json.dumps(data,ensure_ascii=False));z.writestr('geometry.npz',buf.getvalue())
            for name,src in textures.items():z.write(src,name)
        temp.replace(path)
    @classmethod
    def load(cls,path):
        scene=cls();temp=Path(tempfile.mkdtemp(prefix='wot_project_'));extract_package(path,temp)
        data=json.loads((temp/'project.json').read_text(encoding='utf-8'))
        if data.get('format')!=1:raise ValueError('Unsupported project version.')
        scene.settings=data.get('settings',{})
        with np.load(temp/'geometry.npz',allow_pickle=False) as arrays:
            for m in data['meshes']:
                k=m['id'];scene.meshes[k]=Mesh(**m,**{a:arrays[k+'_'+a].copy() for a in ('positions','normals','uvs','indices')})
        for d in data['materials']:
            p=d.get('diffuse_map','')
            if p and not Path(p).is_absolute():d['diffuse_map']=str(temp/p)
            m=Material(**d);scene.materials[m.name]=m
        for d in data['nodes']:
            p=d['settings'].get('preview_texture','')
            if p and not Path(p).is_absolute():d['settings']['preview_texture']=str(temp/p)
            for slot,p in list(d['settings'].get('material_maps',{}).items()):
                if p and not Path(p).is_absolute():
                    resolved=(temp/p).resolve()
                    if not resolved.is_relative_to(temp):raise ValueError('Project texture path escapes the project directory.')
                    d['settings']['material_maps'][slot]=str(resolved)
            n=Node(**d);scene.nodes[n.uuid]=n
        for k in scene.nodes:scene.world_matrix(k)
        scene._temporary.append(str(temp));return scene
    def export_obj(self,path):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);offset=1
        with path.open('w',encoding='utf-8') as f:
            f.write('# WoT Tank Workshop assembly; world coordinates, metres\n')
            for node in self.nodes.values():
                if not node.mesh_id:continue
                mesh=self.meshes[node.mesh_id];m=self.world_matrix(node.uuid)
                p=mesh.positions@m[:3,:3].T+m[:3,3];n=mesh.normals@np.linalg.inv(m[:3,:3]);n/=np.maximum(np.linalg.norm(n,axis=1,keepdims=True),1e-12)
                f.write('o '+node.name.replace('\n','_')+'\n')
                for a in p:f.write('v '+' '.join(f'{x:.9g}' for x in a)+'\n')
                for a in mesh.uvs:f.write('vt '+' '.join(f'{x:.9g}' for x in a)+'\n')
                for a in n:f.write('vn '+' '.join(f'{x:.9g}' for x in a)+'\n')
                triangles=mesh.indices[:,::-1] if np.linalg.det(m[:3,:3])<0 else mesh.indices
                for tri in triangles:f.write('f '+' '.join(f'{int(i)+offset}/{int(i)+offset}/{int(i)+offset}' for i in tri)+'\n')
                offset+=len(p)
