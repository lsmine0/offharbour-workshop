"""Track materials following the verified 99A/UML channel decisions.

Archived facts used here:
- WG rejects numbered track material identifiers; tracks must use track_mat_L_skinned / track_mat_R_skinned.
- Track ANM is R=mask, G=255-normal.G, B=0, A=normal.R for this shader family (99A UML green-channel decision).
- AO goes to green with R/B zero; a separate constant GMM (R gloss, G metallic) is bound explicitly.
- UV-scrolling tracks use shaders/std_effects/PBS_tank_uvtransform_skinned.fx with alphaTestEnable and alphaReference.
This module builds textures only; it decodes no shader and claims no runtime capture.
"""
from pathlib import Path
import json
import numpy as np
from PIL import Image

LEFT='track_mat_L_skinned'
RIGHT='track_mat_R_skinned'
FX='shaders/std_effects/PBS_tank_uvtransform_skinned.fx'
ALPHA_REFERENCE=64
CHANNELS={'anm_r':'mask','anm_g':'255-normal.G','anm_b':0,'anm_a':'normal.R','am_rgb':'color','am_a':255,'ao_r':0,'ao_g':'ao','ao_b':0,'ao_a':255}

def _gray(image,size,fill=255):
    if image is None:return np.full((size[1],size[0]),fill,dtype=np.uint8)
    return np.asarray(image.convert('L').resize(size,Image.Resampling.LANCZOS),dtype=np.uint8)

def _rgb(image,size,fill=(128,128,255)):
    if image is None:return np.full((size[1],size[0],3),fill,dtype=np.uint8)
    return np.asarray(image.convert('RGB').resize(size,Image.Resampling.LANCZOS),dtype=np.uint8)

def build_track_material(sources,output_dir,*,gloss=96,metallic=128):
    out=Path(output_dir)
    if out.exists() and any(out.iterdir()):raise ValueError('Track texture output directory should be an empty directory.')
    paths={k:Path(v) for k,v in sources.items() if v}
    for key,path in paths.items():
        if not path.is_file():raise ValueError('Track source texture does not exist (%s): %s'%(key,path))
    if 'color' not in paths:raise ValueError('Tracks require at least a color source texture.')
    for key in (gloss,metallic):
        if not 0<=int(key)<=255:raise ValueError('GMM constant should be 0 to 255.')
    with Image.open(paths['color']) as image:size=image.size
    if size[0]<1 or size[1]<1:raise ValueError('Track source image size is invalid.')
    images={key:Image.open(path) for key,path in paths.items()}
    try:
        color=_rgb(images['color'],size);mask=_gray(images.get('mask'),size,255);normal=_rgb(images.get('normal'),size);ao=_gray(images.get('ao'),size,255)
    finally:
        for image in images.values():image.close()
    height,width=color.shape[:2]
    am=np.dstack([color,np.full((height,width),255,np.uint8)])
    anm=np.dstack([mask,(255-normal[:,:,1]).astype(np.uint8),np.zeros((height,width),np.uint8),normal[:,:,0]])
    ao_rgba=np.dstack([np.zeros((height,width),np.uint8),ao,np.zeros((height,width),np.uint8),np.full((height,width),255,np.uint8)])
    gmm=np.zeros((height,width,4),np.uint8);gmm[:]=[int(gloss),int(metallic),0,255]
    out.mkdir(parents=True,exist_ok=True);files={}
    from .dds import write_dds
    dds={}
    for name,array in (('AM',am),('ANM',anm),('AO',ao_rgba),('GMM',gmm)):
        target=out/('track_'+name+'.dds');dds[name.lower()]=write_dds(target,array,compression='DXT5',semantic='normal99a' if name=='ANM' else 'color' if name=='AM' else 'data');files[name.lower()]=str(target)
    report={'schema':'tank_workshop.track_material.v1','files':files,'size':list(size),'channels':CHANNELS,'gmm_constant':{'R_gloss':int(gloss),'G_metallic':int(metallic),'B_repaint':0,'A':255},
            'alpha_reference':ALPHA_REFERENCE,'fx':FX,'mipmaps':True,'dds':dds,'runtime_capture':False,
            'notes':['Channels mapped per verified 99A/UML conclusions; GMM is a constant initial value, not representing final specular.','DXT5 with complete mipmap generated; WT source Y is explicitly flipped per the existing track convention, not an implicit shader operation.']}
    (out/'track_material_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report

def assign_material_names(scene):
    """Rename track materials to WG identifiers and record the side on each node."""
    assigned=[]
    for node in scene.nodes.values():
        role=node.role
        if role not in ('track_left','track_right'):continue
        name=LEFT if role=='track_left' else RIGHT
        node.settings['track_material']=name;assigned.append((node.name,name))
    if not assigned:raise ValueError('Scene has no track_left / track_right components.')
    return assigned
