"""Prepare an independent vehicle's read-only structural base before opening 3D."""
from .vehicles import clone_host
from .vehicle_setup import validate_vehicle_settings


def prepare_vehicle_base(sources,values,preferred_host=None):
    errors=validate_vehicle_settings(values)
    if errors:raise ValueError('\n'.join(errors))
    nation=values['nation'];level=int(values['level']);kind=values['class']
    catalog=sources.catalog(nation)
    candidates=[v for v in catalog if 'secret' not in v['tags'].split() and (preferred_host is None or v['name']==preferred_host)]
    requested_name=values['name']
    used_names={item['name'] for item in catalog}
    from .id_inventory import scan_installed_ids
    inventory=scan_installed_ids(sources,[nation])
    if inventory.get('errors'):
        raise ValueError('Installed mod name scan not complete: '+'; '.join(str(error) for error in inventory['errors'][:5]))
    used_names.update(record['name'] for record in inventory.get('records',[])
                      if record.get('nation')==nation and record.get('kind')=='vehicle')
    vehicle_name=requested_name
    suffix=2
    while vehicle_name in used_names:
        marker='_TW'+str(suffix)
        vehicle_name=requested_name[:64-len(marker)]+marker
        suffix+=1
    def score(v):
        same=kind in v['tags'].split()
        try:distance=abs(int(v['level'])-level)
        except ValueError:distance=99
        return (not same,distance,v['name'])
    failures=[]
    for item in sorted(candidates,key=score):
        host=item['name'];prefix='scripts/item_defs/vehicles/'+nation+'/'
        try:
            definition=sources.xml(prefix+host+'.xml')
            chassis=definition.find('chassis');turrets=definition.find('turrets0')
            if chassis is None or not len(chassis) or turrets is None or not len(turrets):continue
            roles={'chassis':chassis[0],'hull':definition.find('hull'),'turret':turrets[0]}
            models={}
            for role,element in roles.items():
                if element is None:raise ValueError('Template is missing '+role)
                model=(element.findtext('models/undamaged') or '').strip()
                if not model:raise ValueError('Template is missing '+role+'Complete model reference')
                sources.read(model);models[role]=model
            # This is an in-memory dry run: allocate a fresh registration and verify
            # original component IDs and physics keys with the real export adapter.
            clone=clone_host(sources,nation,host,vehicle_name,display_name=values['display_name'],level=level,vehicle_class=kind,price=int(values['price']),health=int(values['health']))
            from .native import parse_xml
            hierarchy={}
            for role,model_ref in models.items():
                model=parse_xml(sources.read(model_ref)[0])
                visual_ref=(model.findtext('nodefullVisual') or model.findtext('nodelessVisual') or '').strip()
                if not visual_ref:raise ValueError(role+'Template is missing visual reference')
                if not visual_ref.endswith('.visual_processed'):visual_ref+='.visual_processed'
                visual=parse_xml(sources.read(visual_ref)[0])
                def names(e):
                    result=[]
                    for node in e.findall('node'):
                        name=node.findtext('identifier')
                        if name:result.append(name)
                        result.extend(names(node))
                    return result
                hierarchy[role]=names(visual)
                if not hierarchy[role]:raise ValueError(role+'Template is missing skeleton hierarchy')
            exact=str(item['level'])==str(level) and kind in item['tags'].split()
            return {'host':host,'name':vehicle_name,'requested_name':requested_name,'name_adjusted':vehicle_name!=requested_name,'nation':nation,'requested_level':level,'requested_class':kind,'template_level':str(item['level']),'template_tags':item['tags'],'exact_match':exact,'vehicle_id_preview':clone['vehicle_id'],'id_scan':clone.get('id_inventory',{}).get('counts',{}),'models':models,'hierarchy_nodes':{k:len(v) for k,v in hierarchy.items()},'status':'prepared','strategy':{'independent_registration':True,'inherit_chassis_hull_hierarchy':True,'remove_unbound_optional_tracks':True,'remove_collector_purchase_gate':True,'normal_conversion_rule':'wot_N_only_v1'},'note':('Internal name '+requested_name+' is taken, automatically changed to '+vehicle_name+'；'+('Prepared same-nation same-tier same-type base' if exact else 'Current client has no complete matching template; selected the closest available base of the same nation, the vehicle is still registered at the selected tier and type.')) if vehicle_name!=requested_name else ('Prepared same-nation same-tier same-type base' if exact else 'Current client has no complete matching template; selected the closest available base of the same nation, the vehicle is still registered at the selected tier and type.')}
        except (ValueError,FileNotFoundError,KeyError) as error:
            failures.append(host+': '+str(error))
    raise ValueError('This nation has no complete base template usable for an independent new vehicle.\n'+'\n'.join(failures[:5]))
