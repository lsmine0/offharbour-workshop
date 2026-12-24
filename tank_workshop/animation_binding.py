"""Keep native animation references closed when binding new static vehicle geometry."""
import copy
import xml.etree.ElementTree as ET
from pathlib import Path
from .i18n import tr

OPTIONAL_STATIC_CHASSIS=('tracks','groundNodes','trackNodes','splineDesc','physicalTracks','trackThickness','trackDebris','leveredSuspension')

def inherit_nodes(sources,model,output_visual,overrides):
    """Keep genuine template nodes; only replace the workshop attachment transforms."""
    source_model=sources.xml(model)
    ref=source_model.findtext('nodefullVisual')
    if not ref:raise ValueError(tr('TEMPLATE_MODEL_IS_MISSING_NODEFULLVISUAL')+model)
    ref=ref if ref.endswith('.visual_processed') else ref+'.visual_processed'
    reference=sources.xml(ref);root=reference.find('node')
    if root is None:raise ValueError(tr('TEMPLATE_VISUAL_IS_MISSING_NODE_TREE')+ref)
    visual=ET.parse(output_visual).getroot();old=visual.find('node')
    tree=copy.deepcopy(root)
    if tree.findtext('identifier')!='Scene Root':raise ValueError(tr('TEMPLATE_ROOT_NODE_IS_NOT_SCENE_ROOT')+ref)
    names={n.findtext('identifier'):n for n in tree.iter('node')}
    if old is not None:
        for child in old.findall('node'):
            if child.findtext('identifier') not in names:tree.append(copy.deepcopy(child))
    names={n.findtext('identifier'):n for n in tree.iter('node')}
    for name,position in overrides.items():
        node=names.get(name)
        if node is None:
            node=ET.SubElement(tree,'node');ET.SubElement(node,'identifier').text=name
        transform=node.find('transform')
        if transform is None:transform=ET.SubElement(node,'transform')
        # Attachment points use the canonical world basis; these templates attach to Scene Root.
        for key,values in [('row0',(1,0,0)),('row1',(0,1,0)),('row2',(0,0,1)),('row3',position)]:
            value=transform.find(key)
            if value is None:value=ET.SubElement(transform,key)
            value.text=' '.join('%.9g'%float(x) for x in values)
    if old is not None:visual.remove(old)
    visual.insert(0,tree)
    if visual.find('constraints') is None:ET.SubElement(visual,'constraints')
    ET.ElementTree(visual).write(output_visual,encoding='utf-8',xml_declaration=True)
    return sorted(n.findtext('identifier') for n in tree.iter('node'))

def bind_template_animation(sources,blocks,resource,models,origins,has_tracks):
    report={}
    for role,overrides in [('chassis',{'V':origins['hull']}),('hull',{'HP_turretJoint':origins['turret']-origins['hull']})]:
        block=blocks[role];model=block.findtext('models/undamaged')
        # Small unit fixtures deliberately contain only item_defs, with no native model resources.
        if not model:
            report[role]={'status':'template_model_not_declared'};continue
        try:sources.read(model)
        except FileNotFoundError:
            report[role]={'status':'template_model_unavailable','model':model};continue
        path=Path(resource)/models[role].replace('.model','.visual_processed')
        names=inherit_nodes(sources,model,path,overrides)
        report[role]={'status':'inherited_template_nodes','template_model':model,'nodes':names}
    removed=[]
    if not has_tracks:
        for key in OPTIONAL_STATIC_CHASSIS:
            for child in list(blocks['chassis'].findall(key)):blocks['chassis'].remove(child);removed.append(key)
    report['removed_unexported_static_track_config']=removed
    return report
