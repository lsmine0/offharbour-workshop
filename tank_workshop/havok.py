"""Read-only Havok TAG0 container inspection.

Container layout follows the archived tag0_item_resize_study: one TAG0 root holding
SDKV / DATA / TYPE / INDX(ITEM). This module reads the section tree and the ITEM index only.
It decodes no collision geometry, writes no bytes and produces no Havok file.
"""
from pathlib import Path
import struct,json,hashlib
import numpy as np

MAX_BYTES=64*1024*1024

def sections(raw,begin,end,depth=0):
    if depth>8:raise ValueError('Havok segment nested too deep.')
    found=[]
    while begin<end:
        if begin+8>end:raise ValueError('Havok segment header truncated.')
        header=struct.unpack_from('>I',raw,begin)[0];size=header&0x3fffffff
        if size<8 or begin+size>end:raise ValueError('Havok segment length is illegal.')
        tag=raw[begin+4:begin+8].decode('ascii','replace')
        row={'tag':tag,'flags':header>>30,'start':begin,'size':size}
        if not (header&0x40000000):row['children']=sections(raw,begin+8,begin+size,depth+1)
        found.append(row);begin+=size
    return found

def _leaf_bytes(raw,row):return raw[row['start']+8:row['start']+row['size']]

def inspect(path):
    path=Path(path)
    if not path.is_file():raise ValueError('Havok file does not exist: '+str(path))
    raw=path.read_bytes()
    if not raw:raise ValueError('Havok file is empty.')
    if len(raw)>MAX_BYTES:raise ValueError('Havok file exceeds %d byte limit.'%MAX_BYTES)
    rows=sections(raw,0,len(raw))
    if len(rows)!=1 or rows[0]['tag']!='TAG0':raise ValueError('Top level should be a single TAG0 segment.')
    top={child['tag']:child for child in rows[0].get('children',[])}
    missing=[tag for tag in ('SDKV','DATA','TYPE','INDX') if tag not in top]
    if missing:raise ValueError('Missing Havok segment: '+', '.join(missing))
    sdk=_leaf_bytes(raw,top['SDKV']).rstrip(b'\0').decode('ascii','replace')
    index=top['INDX'].get('children',[])
    items=[]
    for node in index:
        if node['tag']!='ITEM':continue
        payload=_leaf_bytes(raw,node)
        if len(payload)%12:raise ValueError('ITEM entry length is not 12 bytes.')
        for flag,offset,count in struct.iter_unpack('<III',payload):
            items.append({'type_id':flag&0xffffff,'flags':flag>>24,'offset':offset,'count':count})
    data_size=top['DATA']['size']-8
    typed={}
    for entry in items:
        if entry['count']:typed[entry['type_id']]=typed.get(entry['type_id'],0)+1
    return {'schema':'tank_workshop.havok_container.v1','file':str(path),'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
            'sdk_version':sdk,'tag0_sections':[row['tag'] for row in rows[0].get('children',[])],
            'data_bytes':data_size,'item_entries':len(items),'nonzero_entries':sum(1 for i in items if i['count']),
            'type_histogram':{str(k):v for k,v in sorted(typed.items())},'items':items,
            'geometry_decoded':False,'writer_available':False,'game_loaded':False,
            'note':'Read-only container check: type numbers come from the file own ITEM table; this module does not interpret collision geometry, nor generate Havok.'}

def summary(path):
    report=inspect(path)
    report.pop('items',None)
    return report
