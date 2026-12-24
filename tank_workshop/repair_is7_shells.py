"""Add the missing merged shell registry to the reviewed native candidate."""
from pathlib import Path
import json,zipfile
from .vehicles import ClientSources,serialize_xml
from .exporter import pack_wotmod
from .package_integration import build_compatible_package
from .id_inventory import scan_installed_ids
from .id_inventory_dialog import scan_package_paths

def main():
    run=Path(__file__).resolve().parent.parent/'artifacts'/'IS7_180_gui_20261113_214556'
    old=json.loads((run/'conflict_fix'/'delivery_manifest.json').read_text(encoding='utf-8'))
    source=Path(old['standalone_candidate']['path']);output=run/'conflict_fix_shells';assert not output.exists();resources=output/'candidate'/'staging'/'res';resources.mkdir(parents=True)
    with zipfile.ZipFile(source) as archive:
        for item in archive.infolist():
            if item.is_dir() or not item.filename.startswith('res/'):continue
            relative=Path(item.filename.removeprefix('res/'));assert not relative.is_absolute() and '..' not in relative.parts
            dest=resources/relative;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(archive.read(item))
    s=ClientSources('H:/WOT_DEV');prefix='scripts/item_defs/vehicles/ussr/components/'
    shells=s.xml(prefix+'shells.xml',True);guns=s.xml(prefix+'guns.xml',True)
    missing=[gun.tag+'/'+shot.tag for gun in guns.findall('shared/*') for shot in gun.findall('shots/*') if shells.find(shot.tag) is None];assert not missing,missing
    (resources/(prefix+'shells.xml')).write_bytes(serialize_xml(shells))
    candidate=pack_wotmod(output/'candidate'/'staging',output/'candidate'/'IS7_180_shells_fixed.wotmod')
    merged=build_compatible_package(candidate['path'],s,output/'compatibility')
    proposed=ClientSources('H:/WOT_DEV');disabled={Path(p['path']).resolve() for p in merged['absorbed_packages']};proposed.mods=[p for p in proposed.mods if p.resolve() not in disabled]+[Path(merged['package'])]
    ids=scan_installed_ids(proposed);paths=scan_package_paths(proposed)
    assert not ids['errors'] and not [c for c in ids['conflicts'] if c.get('severity')=='error'],ids['conflicts']
    assert not paths['conflicts'] and not paths['errors']
    merged.update(shell_records=len(shells),missing_shots=missing,id_inventory_counts=ids['counts'],path_inventory=paths)
    (output/'repair_manifest.json').write_text(json.dumps(merged,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:merged[k] for k in ('package','sha256','shell_records','missing_shots','absorbed_packages','id_inventory_counts','path_inventory')},ensure_ascii=False))
if __name__=='__main__':main()
