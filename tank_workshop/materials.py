"""Explicit WoT adapters: ANM A=X/G=Y; GMM R=gloss/G=metallic/B=repaint.
Source Y inversion is explicit. DDS uses BC1/BC3 with full mip chains.
"""
from pathlib import Path
import json
import numpy as np
from PIL import Image
from .dds import write_dds,inspect_dds

SLOTS=('am','normal','gmm','ao','detail','id')

def inspect_texture(path):
    with Image.open(path) as im:
        rgba=np.asarray(im.convert('RGBA'));size=im.size;mode=im.mode
    report={'path':str(Path(path).resolve()),'size':list(size),'mode':mode,
            'channels':{k:{'min':int(rgba[:,:,i].min()),'max':int(rgba[:,:,i].max()),'mean':float(rgba[:,:,i].mean()),'std':float(rgba[:,:,i].std())} for i,k in enumerate('RGBA')}}
    if Path(path).suffix.lower()=='.dds':
        try:report['dds']=inspect_dds(path)
        except ValueError as error:report['dds']={'legacy_or_uncompressed':True,'note':str(error)}
    return report

def convert_normal_array(rgba,source='rgb',flip_y=False):
    a=np.asarray(rgba,dtype=np.uint8)
    if a.ndim!=3 or a.shape[2]!=4:raise ValueError('Input should be an RGBA image.')
    if source not in ('rgb','ga','anm'):raise ValueError('Normal layout supports RGB, legacy GA or 99A ANM.')
    if source=='anm':x=a[:,:,3];y=a[:,:,1]
    elif source=='ga':x=a[:,:,1];y=a[:,:,3]
    else:x=a[:,:,0];y=a[:,:,1]
    if flip_y:y=255-y
    out=np.zeros_like(a);out[:,:,0]=a[:,:,0] if source=='anm' else 255;out[:,:,1]=y;out[:,:,3]=x
    return out

def validate_material_sources(sources,*,normal_encoding='rgb',alpha_mask_source='auto',metallic=0.0,roughness=.55,ao_channel='R'):
    """Validate before writing and resolve the cutout channel from declared layout."""
    if normal_encoding not in ('rgb','ga','anm'):raise ValueError('Normal layout supports RGB, legacy GA or 99A ANM.')
    if alpha_mask_source not in ('auto','am_alpha','normal_r'):raise ValueError('alpha_mask_source should be auto, am_alpha or normal_r.')
    if not 0<=metallic<=1 or not 0<=roughness<=1:raise ValueError('Metallic and roughness range is 0 to 1.')
    if ao_channel not in ('R','G','B','A'):raise ValueError('AO source channel should be RGBA.')
    for key,p in sources.items():
        if key not in SLOTS:raise ValueError('Unknown material texture slot: '+key)
        if p and not Path(p).is_file():raise ValueError(f'{key}Texture does not exist: {p}')
    if alpha_mask_source=='normal_r' and not sources.get('normal'):raise ValueError('normal_r mask source requires a normal texture.')
    if alpha_mask_source=='auto':return 'normal_r' if normal_encoding=='anm' and sources.get('normal') else 'am_alpha'
    return alpha_mask_source


def convert_material(sources,output_dir,*,normal_encoding='rgb',flip_normal_y=False,metallic=0.0,roughness=.55,ao_channel='R',alpha_test=False,alpha_mask_source='auto',write_report=True):
    out=Path(output_dir)
    if out.exists():raise ValueError('Material output directory should be a new directory.')
    mask_source=validate_material_sources(sources,normal_encoding=normal_encoding,alpha_mask_source=alpha_mask_source,metallic=metallic,roughness=roughness,ao_channel=ao_channel)
    out.mkdir(parents=True)
    report={'encoding':'DDS_BC1_BC3','mipmaps':True,'source_normal_encoding':normal_encoding,'flip_normal_y':bool(flip_normal_y),
            'metallic':metallic,'roughness':roughness,'gloss_adapter':'1-roughness','alpha_test':bool(alpha_test),
            'alpha_mask_source':alpha_mask_source,'resolved_alpha_mask_source':mask_source,'alpha_clip_source':'disabled' if not alpha_test else 'none (no AM alpha source)',
            'channels':{'normal':'R=cutout mask,G=Y,B=0,A=X','gmm':'R=gloss,G=metallic,B=repaint,A=255','ao':'G=AO,R=decal exclusion,A=newWear (not AO)'},
            'files':{},'sources':{},'dds':{}}
    arrays={};source_alpha=None
    for key,path in sources.items():
        if not path:continue
        if key not in SLOTS:raise ValueError('Unknown material texture slot: '+key)
        report['sources'][key]=inspect_texture(path)
        with Image.open(path) as image:a=np.array(image.convert('RGBA'))
        if key=='normal':
            normal_mask=a[:,:,0].copy();a=convert_normal_array(a,normal_encoding,flip_normal_y)
            if alpha_test and mask_source=='normal_r':a[:,:,0]=normal_mask
        elif key=='ao':
            signal=a[:,:,'RGBA'.index(ao_channel)].copy();a[:]=[0,0,0,255];a[:,:,1]=signal
        elif key=='am':
            source_alpha=Image.fromarray(a[:,:,3])
            if not alpha_test:a[:,:,3]=255
        arrays[key]=a
    if 'gmm' not in arrays:
        a=np.zeros((4,4,4),dtype=np.uint8);a[:]=[round((1-roughness)*255),round(metallic*255),0,255];arrays['gmm']=a
    if alpha_test and mask_source=='normal_r':
        report['alpha_clip_source']='normal_r (source normal R preserved in ANM R)'
    elif alpha_test and source_alpha is not None:
        if 'normal' not in arrays:
            a=np.empty((source_alpha.height,source_alpha.width,4),dtype=np.uint8);a[:]=[255,128,0,128];arrays['normal']=a
        a=arrays['normal'];a[:,:,0]=np.asarray(source_alpha.resize((a.shape[1],a.shape[0]),Image.Resampling.BOX))
        report['alpha_clip_source']='am_alpha (AM alpha transferred to ANM R)'
    for key,a in arrays.items():
        compression='DXT5' if key in ('normal','ao') or (key=='am' and alpha_test) else 'DXT1'
        semantic='normal99a' if key=='normal' else 'color' if key=='am' else 'data'
        target=out/(key.upper()+'.dds');report['dds'][key]=write_dds(target,a,compression=compression,mipmaps=True,semantic=semantic)
        report['files'][key]=str(target.resolve())
    report['normal_encoding']='anm';report['ao_channel']='G'
    if write_report:(out/'material_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report
