"""Machine-readable provenance watermark for Tank Workshop vehicle exports."""
from pathlib import Path
import re
import base64
import json
import hashlib
import zipfile
import zlib
import xml.etree.ElementTree as ET

CYBER_WATERMARK = 'TW-CYBERMARK/1'
_VEHICLE_DEFINITION = re.compile(
    r'^res/scripts/item_defs/vehicles/[^/]+/[^/]+\.xml$', re.IGNORECASE)


def marked_description(description):
    text=str(description or '').strip()
    if CYBER_WATERMARK.casefold() in text.casefold():
        return text
    return (text+' | ' if text else '')+CYBER_WATERMARK


def stamp_meta(meta):
    node=meta.find('description')
    if node is None:
        node=ET.SubElement(meta,'description')
    node.text=marked_description(node.text)
    return meta


def package_marker_kind(package):
    """Return cyber marker or recognize pre-marker Workshop vehicle packages."""
    try:
        with zipfile.ZipFile(package) as archive:
            names=archive.namelist()
            root=ET.fromstring(archive.read('meta.xml'))
    except (OSError,KeyError,RuntimeError,zipfile.BadZipFile,zipfile.LargeZipFile,zlib.error,ET.ParseError):
        return None
    description=root.findtext('description') or ''
    if CYBER_WATERMARK.casefold() in description.casefold():
        return 'cyber_watermark'
    package_id=(root.findtext('id') or '').casefold()
    has_vehicle=any(_VEHICLE_DEFINITION.fullmatch(name) and
                    Path(name).name.casefold()!='list.xml' for name in names)
    if package_id.startswith('tank_workshop.') and has_vehicle:
        return 'legacy_workshop_tank'
    return None


def package_has_watermark(package):
    return package_marker_kind(package)=='cyber_watermark'


def package_is_mergeable_tank(package):
    return package_marker_kind(package) is not None


def package_components(package):
    """Read persisted names; older packages fall back to their visible filename."""
    try:
        with zipfile.ZipFile(package) as archive:
            description=ET.fromstring(archive.read('meta.xml')).findtext('description') or ''
        match=re.search(r'TW-COMPONENTS/1:([A-Za-z0-9_=-]+)',description)
        if match:
            names=json.loads(base64.urlsafe_b64decode(match.group(1)).decode('utf-8'))
            if isinstance(names,list) and names and all(isinstance(n,str) and n for n in names):
                return names
    except (OSError,KeyError,ValueError,RuntimeError,zipfile.BadZipFile,ET.ParseError):
        pass
    return re.sub(r'^0+_', '', Path(package).stem).split('+')


def combined_package_identity(packages, new_name):
    names=[];seen=set()
    for value in [name for package in packages for name in package_components(package)]+[new_name]:
        value=re.sub(r'[<>:"/\\\\|?*\x00-\x1f+]', '_',value).strip(' .')
        if value and value.casefold() not in seen:
            names.append(value);seen.add(value.casefold())
    stem='+'.join(names)
    if len(stem)>160:
        stem=stem[:140].rstrip(' .')+'_'+hashlib.sha256(stem.encode()).hexdigest()[:12]
    encoded=base64.urlsafe_b64encode(json.dumps(names,ensure_ascii=True).encode()).decode()
    return {'components':names,'filename':stem+'.wotmod','description_token':'TW-COMPONENTS/1:'+encoded}


def scan_watermarked_packages(sources):
    found=[]
    for raw in getattr(sources,'mods',()) or ():
        path=Path(raw).resolve()
        kind=package_marker_kind(path)
        if kind:
            found.append({'path':str(path),'watermark':CYBER_WATERMARK,'kind':kind})
    return found
