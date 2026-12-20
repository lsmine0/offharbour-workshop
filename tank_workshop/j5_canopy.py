"""Use the proven Z-10ME native PBS glass material for transparent J-5 canopy."""
from copy import deepcopy
from pathlib import Path
import xml.etree.ElementTree as ET
from .assembly_export import component_plan

GLASS='content/Environment/hd_env_SU_094_Windows/hd_env_SU_094_Windows_glass_'

def canopy_groups(scene):
    result=[]
    for index,uid in enumerate(component_plan(scene)['objects']['hull']):
        mesh=scene.meshes[scene.nodes[uid].mesh_id]
        material=scene.materials.get(mesh.material)
        if material and float(material.properties.get('d',1.))<1.:
            result.append(index)
    return result

def glass_material(index):
    material=ET.Element('material')
    for key,value in [('identifier','j5_canopy_glass_'+str(index)),('collisionFlags','0'),('materialKind','0'),('fx','shaders/std_effects/PBS_glass.fx')]:
        ET.SubElement(material,key).text=value
    for key,kind,value in [('alphaReference','Int','0'),('alphaTestEnable','Bool','false'),
                           ('normalMap','Texture',GLASS+'ANM.dds'),('dirtAlbedoMap','Texture',GLASS+'AM.dds'),('glassMap','Texture',GLASS+'GMM.dds')]:
        prop=ET.SubElement(material,'property');prop.text=key;ET.SubElement(prop,kind).text=value
    return material

def patch_visual(raw,groups):
    root=ET.fromstring(raw);changed=[]
    for group in root.findall('.//primitiveGroup'):
        index=int(group.text.strip())
        if index in groups:
            old=group.find('material');group.remove(old);group.append(glass_material(index));changed.append(index)
    if sorted(changed)!=sorted(groups):raise ValueError('Canopy material groups missing or duplicated')
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)

def patch_staging(scene,stage,name):
    groups=canopy_groups(scene)
    if not groups:raise ValueError('Expected transparent source canopy material')
    path=Path(stage)/'vehicles/chinese'/name/'normal/lod0/Hull.visual_processed'
    path.write_bytes(patch_visual(path.read_bytes(),groups))
    return {'groups':groups,'shader':'shaders/std_effects/PBS_glass.fx','reference':'Z-10ME canopy revision 06'}
