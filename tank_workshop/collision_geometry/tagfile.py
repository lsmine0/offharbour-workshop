"""Bounded SDK20200200 TAG0 graph operations; no filesystem side effects."""
from __future__ import annotations
import hashlib
import struct
from ..havok import sections
from ..havok_mesh import TagMeshReader

BRANCHES = ('Collision Physics Data', 'Physics Physics Data', 'Trigger Physics Data')
ALLOWED = {'TAG0','SDKV','DATA','TYPE','TST1','TNA1','FST1','TBDY','TPAD','INDX','ITEM'}

class CollisionGeometryError(ValueError):
    def __init__(self, code, message, **details):
        self.code, self.details = code, details
        super().__init__(f'{code}: {message}')

def fail(code, message, **details):
    raise CollisionGeometryError(code, message, **details)

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def u32(raw, offset=0):
    return struct.unpack_from('<I', raw, offset)[0]

def serialize(row, raw, replacements):
    payload = (b''.join(serialize(c, raw, replacements) for c in row['children']) if 'children' in row else
               replacements.get(row['tag'], raw[row['start']+8:row['start']+row['size']]))
    flags = struct.unpack_from('>I', raw, row['start'])[0] & 0xc0000000
    return struct.pack('>I', flags | (len(payload)+8)) + row['tag'].encode('ascii') + payload

def closure(edges, seeds):
    live, pending = set(), list(seeds)
    while pending:
        i = pending.pop()
        if i not in live:
            live.add(i)
            pending.extend(edges[i] - live)
    return live

class Tagfile:
    def __init__(self, raw):
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            fail('INPUT_BYTES', 'TAG0 input must be bytes-like')
        self.raw = bytes(raw)
        self.tree = sections(self.raw, 0, len(self.raw))
        seen = []
        def walk(rows):
            for row in rows:
                tag = row['tag']
                if tag not in ALLOWED:
                    fail('SECTION_ABI', 'Unknown or offset-bearing section', tag=tag)
                seen.append(tag)
                walk(row.get('children', ()))
        walk(self.tree)
        if len(self.tree) != 1 or self.tree[0]['tag'] != 'TAG0' or len(seen) != len(set(seen)):
            fail('SECTION_TREE', 'Expected one unambiguous TAG0 section tree')
        if not {'SDKV','DATA','TYPE','ITEM'}.issubset(seen):
            fail('SECTION_TREE', 'Required TAG0 sections missing')
        self.r = TagMeshReader(self.raw)
        if self.r.leaves['SDKV'] != b'20200200':
            fail('SDK_ABI', 'Only the observed SDK20200200 ABI is supported', sdk=self.r.sdk)
        self.items = list(struct.iter_unpack('<III', self.r.leaves['ITEM']))
        if not self.items or self.items[0] != (0,0,0):
            fail('ITEM_ZERO', 'ITEM zero must be null')
        self.tags, self._sizes, self._slots = seen, {}, {}

    def size(self, ti):
        if ti in self._sizes:
            return self._sizes[ti]
        original, visited = ti, set()
        while 'size' not in self.r.types[ti]:
            if ti in visited or not self.r.types[ti].get('parent'):
                fail('TYPE_SIZE', 'Live TYPE has no effective size', type_id=original)
            visited.add(ti)
            ti = self.r.types[ti]['parent']
        value = self.r.types[ti]['size']
        if value <= 0:
            fail('TYPE_SIZE', 'Live TYPE size must be positive', type_id=original)
        self._sizes[original] = value
        return value

    def slots(self, ti, ancestors=()):
        if ti in self._slots:
            return self._slots[ti]
        if ti in ancestors or len(ancestors) >= 64:
            fail('TYPE_CYCLE', 'Inline TYPE cycle/depth exceeds bound', type_id=ti)
        t = self.r.types[ti]
        fmt = t.get('format')
        kind = fmt & 15 if fmt is not None else None
        result = set()
        if kind in (3,6) or fmt == 8:
            if self.size(ti) != 4:
                fail('REFERENCE_ABI', 'References must be four-byte ITEM indices', type_id=ti)
            result.add(0)
        elif kind == 8:
            count, sub = fmt >> 8, t.get('subtype')
            if not sub or count <= 0 or count*self.size(sub) != self.size(ti):
                fail('INLINE_ARRAY_ABI', 'Inline array count/stride disagrees with TYPE', type_id=ti)
            for k in range(count):
                result.update(k*self.size(sub)+p for p in self.slots(sub, ancestors+(ti,)))
        else:
            if fmt is not None and kind not in (1,2,4,5,7):
                fail('TYPE_FORMAT', 'Unknown live TYPE format', type_id=ti, format=fmt)
            parent = t.get('parent',0)
            if parent:
                result.update(self.slots(parent, ancestors+(ti,)))
            if fmt is None and not parent and not t.get('fields'):
                fail('TYPE_OPAQUE', 'Live TYPE has no relocation interpretation', type_id=ti, name=t.get('name'))
            for field in t.get('fields', ()):
                result.update(field['offset']+p for p in self.slots(field['type'], ancestors+(ti,)))
        if any(p < 0 or p+4 > self.size(ti) for p in result):
            fail('TYPE_SLOTS', 'Reference slot exceeds its TYPE', type_id=ti)
        self._slots[ti] = tuple(sorted(result))
        return self._slots[ti]

    def field(self, item, name, expected):
        actual = self.r.field(self.r.items[item]['type_id'], name)
        if actual != expected:
            fail('FIELD_ABI', 'TYPE field offset differs', type=self.r.items[item]['type'], field=name,
                 actual=actual, expected=expected)
        return actual

    def type_field(self, type_name, name, expected):
        choices = [i for i,t in enumerate(self.r.types) if t.get('name') == type_name]
        if not choices:
            fail('TYPE_MISSING', 'Required TYPE absent', type=type_name)
        for ti in choices:
            if self.r.field(ti,name) != expected:
                fail('FIELD_ABI', 'TYPE field offset differs', type=type_name, field=name)
        return choices[0]

    def item(self, index, kind=None, stride=None, count=None):
        if not isinstance(index, int) or not 0 < index < len(self.items):
            fail('ITEM_REFERENCE', 'Expected a non-null ITEM reference', item=index)
        entry = self.r.items[index]
        kinds = (kind,) if isinstance(kind,str) else kind
        if kind and entry['type'] not in kinds:
            fail('ITEM_TYPE', 'Unexpected ITEM type', item=index, expected=kind, actual=entry['type'])
        effective = self.size(entry['type_id'])
        if stride is not None and effective != stride:
            fail('ITEM_STRIDE', 'ITEM stride differs from TYPE', item=index, expected=stride, actual=effective)
        if count is not None and entry['count'] != count:
            fail('ITEM_COUNT', 'Unexpected ITEM count', item=index, expected=count, actual=entry['count'])
        return self.r.item_bytes(index, effective)

    def text(self,index):
        raw = self.item(index,'char',1)
        if not raw.endswith(b'\0') or b'\0' in raw[:-1]:
            fail('STRING_ABI', 'Expected one terminated string', item=index)
        return raw[:-1].decode('utf-8')

    def reference(self,item,field,offset):
        return u32(self.item(item),self.field(item,field,offset))

    def pointers(self,index):
        return [x[0] for x in struct.iter_unpack('<I',self.item(index,'hkRefPtr',4))] if index else []

    def discover(self):
        roots = [i for i,it in enumerate(self.r.items) if i and it['type']=='hkRootLevelContainer' and it['count']]
        if len(roots) != 1:
            fail('ROOT_COUNT','Expected one nonempty root container',roots=roots)
        self.item(roots[0],'hkRootLevelContainer',count=1)
        vi = self.reference(roots[0],'namedVariants',0)
        vb = self.item(vi,'hkRootLevelContainer::NamedVariant',12)
        for name,off in (('name',0),('className',4),('variant',8)):
            self.field(vi,name,off)
        pending=[]
        for p in range(0,len(vb),12):
            if self.text(u32(vb,p+4)) not in ('hkResourceContainer','hkMemoryResourceContainer'):
                fail('ROOT_CLASS','Unsupported root resource class')
            pending.append(u32(vb,p+8))
        handles,visited=[],set()
        while pending:
            ci=pending.pop()
            if ci in visited:
                fail('ROOT_ALIAS','Resource containers shared or cyclic')
            visited.add(ci)
            self.item(ci,'hkMemoryResourceContainer',12,1)
            for hi in self.pointers(self.reference(ci,'resourceHandles',4)):
                self.item(hi,'hkMemoryResourceHandle',12,1)
                handles.append({'handle_item':hi,'name':self.text(self.reference(hi,'name',4)),
                                'variant_item':self.reference(hi,'variant',0)})
            pending.extend(self.pointers(self.reference(ci,'children',8)))
        named={}
        for h in handles:
            if h['name'] in named:
                fail('RESOURCE_DUPLICATE','Named resource occurs more than once',name=h['name'])
            named[h['name']]=h['variant_item']
        for name in (*BRANCHES,'HKBodyFlagsData'):
            if name not in named:
                fail('BRANCH_MISSING','Required named resource absent',branch=name)
        bodies={}
        for branch in BRANCHES:
            si=named[branch]
            self.item(si,'hknpPhysicsSystemData',56,1)
            bi=self.reference(si,'bodyCinfos',8)
            self.item(bi,'hknpPhysicsSystemData::ExtendedBodyCinfo',160)
            bodies[branch]=bi
        if len(set(bodies.values()))!=3 or len({named[b] for b in BRANCHES})!=3:
            fail('BRANCH_ALIAS','Each branch needs its own system and body array')
        fi=named['HKBodyFlagsData']
        self.item(fi,'HKBodyFlagsData',48,1)
        fr=self.reference(fi,'flags_',0)
        self.item(fr,'HKBodyFlagsData::Info',20)
        return {'root_item':roots[0],'handles':handles,'named':named,'body_arrays':bodies,
                'system_item':named[BRANCHES[0]],'body_item':bodies[BRANCHES[0]],'flags_item':fi,'flags_rows':fr}

    def graph(self):
        edges,positions,payloads={},{},{}
        for i,entry in enumerate(self.r.items):
            if not i:
                continue
            payload=self.item(i)
            stride=self.size(entry['type_id'])
            pp=tuple(k*stride+p for k in range(entry['count']) for p in self.slots(entry['type_id']))
            targets={u32(payload,p) for p in pp}
            if any(j>=len(self.items) for j in targets):
                fail('REFERENCE_RANGE','TYPE reference exceeds ITEM table',item=i)
            payloads[i],positions[i],edges[i]=payload,pp,targets-{0}
        roots=[i for i,it in enumerate(self.r.items) if i and it['type']=='hkRootLevelContainer' and it['count']]
        if not roots:
            fail('ROOT_COUNT','No root containers')
        return {'roots':roots,'live':closure(edges,roots),'edges':edges,'positions':positions,'payloads':payloads}

class Editor:
    def __init__(self,tagfile):
        self.tag=tagfile
        self.items=list(tagfile.items)
        self.data=bytearray(tagfile.r.data)
        self.added=[]

    def add(self,payload,prototype,count,label=''):
        entry=self.tag.r.items[prototype]
        if len(payload)!=self.tag.size(entry['type_id'])*count:
            fail('ALLOCATION_SIZE','Payload length disagrees with TYPE stride',label=label)
        self.data.extend(bytes((-len(self.data))%16))
        off=len(self.data)
        self.data.extend(payload)
        self.items.append((self.tag.items[prototype][0],off,count))
        index=len(self.items)-1
        self.added.append({'item':index,'type':entry['type'],'count':count,'label':label})
        return index

    def replace(self,index,payload,count):
        ti=self.items[index][0]&0xffffff
        if len(payload)!=self.tag.size(ti)*count:
            fail('ALLOCATION_SIZE','Replacement length disagrees with TYPE stride',item=index)
        self.data.extend(bytes((-len(self.data))%16))
        self.items[index]=(self.items[index][0],len(self.data),count)
        self.data.extend(payload)

    def finish(self):
        return serialize(self.tag.tree[0],self.tag.raw,{'DATA':bytes(self.data),
                         'ITEM':b''.join(struct.pack('<III',*row) for row in self.items)})

    def import_closure(self,source,root):
        # Names alone do not prove generic parameters or runtime TYPE identity.
        for section in ('TST1','TNA1','FST1','TBDY'):
            if source.r.leaves.get(section)!=self.tag.r.leaves.get(section):
                fail('IMPORT_TYPE_ABI','Prepared compound and structure template need identical TYPE tables',section=section)
        graph=source.graph()
        ids=sorted(closure(graph['edges'],[root]))
        mapping={0:0,**{old:len(self.items)+k for k,old in enumerate(ids)}}
        for old in ids:
            b=bytearray(graph['payloads'][old])
            for p in graph['positions'][old]:
                target=u32(b,p)
                if target not in mapping:
                    fail('IMPORT_CLOSURE','Imported closure omits reference')
                struct.pack_into('<I',b,p,mapping[target])
            self.data.extend(bytes((-len(self.data))%16))
            off=len(self.data)
            self.data.extend(b)
            self.items.append((source.items[old][0],off,source.items[old][2]))
            self.added.append({'item':mapping[old],'type':source.r.items[old]['type'],
                               'count':source.items[old][2],'label':'prepared_compound'})
        return mapping[root],mapping

def compact_tagfile(raw):
    """Return ``(bytes, manifest)`` retaining exactly the typed root closure."""
    tag=Tagfile(raw)
    graph=tag.graph()
    kept=[0]+sorted(graph['live'])
    mapping={old:new for new,old in enumerate(kept)}
    data,items=bytearray(),[(0,0,0)]
    for old in kept[1:]:
        b=bytearray(graph['payloads'][old])
        data.extend(bytes((-len(data))%16))
        off=len(data)
        for p in graph['positions'][old]:
            struct.pack_into('<I',b,p,mapping[u32(b,p)])
        data.extend(b)
        items.append((tag.items[old][0],off,tag.items[old][2]))
    result=serialize(tag.tree[0],tag.raw,{'DATA':bytes(data),'ITEM':b''.join(struct.pack('<III',*x) for x in items)})
    after=Tagfile(result)
    ag=after.graph()
    if ag['live']!=set(range(1,len(items))) or ag['roots']!=[mapping[i] for i in graph['roots']]:
        fail('COMPACTION_CLOSURE','Compaction did not produce exact root closure')
    for old in graph['live']:
        new=mapping[old]
        if ag['edges'][new]!={mapping[i] for i in graph['edges'][old]}:
            fail('COMPACTION_GRAPH','Compaction changed typed references')
        a,b=bytearray(graph['payloads'][old]),bytearray(ag['payloads'][new])
        for p in graph['positions'][old]:
            a[p:p+4]=b[p:p+4]=bytes(4)
        if a!=b:
            fail('COMPACTION_PAYLOAD','Compaction changed non-reference semantic bytes')
    for name,payload in tag.r.leaves.items():
        if name not in ('DATA','ITEM') and after.r.leaves[name]!=payload:
            fail('COMPACTION_SECTIONS','Compaction changed preserved sections',section=name)
    return result,{'old_item_count':len(tag.items),'new_item_count':len(items),
                   'removed_item_count':len(tag.items)-len(items),'old_data_bytes':len(tag.r.data),'new_data_bytes':len(data),
                   'old_to_new':{str(k):v for k,v in mapping.items()},'all_items_root_reachable':True,
                   'typed_graph_isomorphic':True,'data_policy':'retained ITEM payloads and zero 16-byte padding only'}
