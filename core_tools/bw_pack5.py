# -*- coding: utf-8 -*-
"""BigWorld visual 打包器 - 最终版.
布局: section = header(childCount+ownDesc+childNodes) + data(own + children data流).
  child 是 section 时, child 完整(header+data)嵌在父 data 流.
  desc.end = 相对该 section data 起点的累计偏移 (own 起点=0)."""
import sys, io, struct, base64, re
import xml.etree.ElementTree as ET
import io as _io
# 仅在直接运行时包装 stdout; import 时不动 (避免 closed file 错误)
if __name__ == '__main__':
    sys.stdout = _io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

PACKED_MAGIC = 0x62a14e45
T_SECTION,T_STRING,T_INT,T_FLOAT,T_BOOL,T_BLOB = 0,1,2,3,4,5

def pf(v): return b''.join(struct.pack('<f',float(x)) for x in v)
def pi(n):
    n=int(n);a=abs(n)
    if a>0x7FFFFFFF: return struct.pack('<q',n)
    if a>0x7FFF: return struct.pack('<i',n)
    if a>0x7F: return struct.pack('<h',n)
    if a!=0: return struct.pack('<b',n)
    return b''
def pb(text):
    if text=='': return (T_STRING,b'')
    if '.' in text and 'f' not in text.lower():
        if re.match(r'^[\s0-9.+\-e]+$',text):
            try: return (T_FLOAT,pf([float(x) for x in text.split() if x]))
            except: pass
    if re.match(r'^[+-]?\d+$',text.strip()): return (T_INT,pi(int(text.strip())))
    if text.strip()=='true': return (T_BOOL,b'\x01')
    if text.strip()=='false': return (T_BOOL,b'')
    if text.startswith('^'):
        try: return (T_BLOB,base64.b64decode(text[1:]))
        except: pass
    return (T_STRING,text.encode('utf-8'))

_strs=[]
def col(e):
    for c in e:
        _strs.append(c.tag); col(c)

def build_section(e, tm, _datacounter=0):
    """返回 (header_bytes, data_bytes).
    BigWorld: 每个 section 的 offset 是"该 section 数据流内的独立累计", 从 0 起算."""
    own_text = (e.text or '')
    if own_text:
        own_t, own = pb(own_text)
    else:
        own_t, own = T_STRING, b''
    cur = len(own)
    built_children = []  # (nameIdx, ctype, header_or_None, data, start, end)
    for c in e:
        if c.tag == '<xmlcomment>': continue
        if len(c) > 0:
            ch, cd = build_section(c, tm, 0)
            ce = cur + len(ch) + len(cd)
            built_children.append((_strs.index(c.tag), 0, ch, cd, cur, ce))
            cur = ce
        else:
            t = tm.get(id(c), T_STRING)
            b = sd(c.text or '', t)
            ce = cur + len(b)
            built_children.append((_strs.index(c.tag), t, None, b, cur, ce))
            cur = ce
    header_bytes = bytearray()
    header_bytes += struct.pack('<H', len(built_children))
    header_bytes += struct.pack('<I', (own_t<<28) | (len(own) & 0x0FFFFFFF))
    for ni, ct, ch, cd, cs, ce in built_children:
        header_bytes += struct.pack('<H', ni)
        header_bytes += struct.pack('<I', (ct<<28) | (ce & 0x0FFFFFFF))
    data_bytes = bytearray()
    data_bytes += own
    for ni, ct, ch, cd, cs, ce in built_children:
        if ch is not None:
            data_bytes += ch + cd
        else:
            data_bytes += cd
    return bytes(header_bytes), bytes(data_bytes)

def child_type(c, tm):
    return tm.get(id(c), T_STRING)

def sd(text,t):
    if t==T_INT: return pi(int(text.strip()))
    if t==T_FLOAT: return pf([float(x) for x in text.split() if x])
    if t==T_BOOL: return b'\x01' if text.strip()=='1' else b''
    if t==T_BLOB: return base64.b64decode(text.strip()[1:]) if text.startswith('^') else base64.b64decode(text.strip())
    return (text or '').encode('utf-8')

def pack_full(root, tm):
    global _strs
    _strs=[];col(root);_strs=sorted(set(_strs))
    if '<xmlcomment>' in _strs: _strs.remove('<xmlcomment>')
    h,d = build_section(root, tm, 0)
    out=bytearray()
    out+=struct.pack('<I',PACKED_MAGIC)+b'\x00'
    for s in _strs: out+=s.encode('utf-8')+b'\x00'
    out+=b'\x00'
    out+=h+d
    return bytes(out)

# Reader (复用, 用 id type_map)
class Reader:
    def __init__(self): self.dict=[]; self.type_map={}
    def read(self, stream):
        self.bs=stream; self.bs.seek(0)
        h=struct.unpack('<I',self.bs.read(4))[0]
        if h!=PACKED_MAGIC:
            self.bs.seek(0); return ET.fromstring(self.bs.read())
        self.dict=self.rdict(); r=ET.Element('root'); self.relem(r); return r
    def rdict(self):
        self.bs.seek(5); d=[]
        while True:
            e=self.rz()
            if not e: break
            d.append(e)
        return d
    def rz(self):
        s=b''
        while True:
            c=self.bs.read(1)
            if not c or c==b'\x00': break
            s+=c
        return s.decode('utf-8','replace')
    def relem(self,base):
        cc=struct.unpack('<H',self.bs.read(2))[0]
        desc=self.rd(); chs=[self.rdn() for _ in range(cc)]
        off=self.rdd(base,0,desc,True)
        for ch in chs:
            n=ET.SubElement(base,self.dict[ch['ni']])
            off=self.rdd(n,off,ch['desc'],False)
    def rd(self):
        d=self.bs.read(4)
        if not d: raise Exception('bad')
        et=struct.unpack('<L',d)[0]
        return {'end':et&0x0fffffff,'type':(et>>28)}
    def rdn(self):
        ni=struct.unpack('<H',self.bs.read(2))[0]
        return {'ni':ni,'desc':self.rd()}
    def rdd(self,e,off,desc,own):
        ln=desc['end']-off; t=desc['type']
        if t==0: self.relem(e)
        else:
            d=self.bs.read(ln)
            if t==1: e.text=d.decode('utf-8','replace')
            elif t==2: e.text=self.ri(d)
            elif t==3: e.text=self.rf(d)
            elif t==4: e.text='1' if (d and d[0]==1) else '0'
            elif t==5: e.text='^'+base64.b64encode(d).decode()
            self.type_map[id(e)]=t
        return desc['end']
    def ri(self,d):
        if len(d)==1: return str(struct.unpack('<b',d)[0])
        if len(d)==2: return str(struct.unpack('<h',d)[0])
        if len(d)==4: return str(struct.unpack('<i',d)[0])
        if len(d)==8: return str(struct.unpack('<q',d)[0])
        return '0'
    def rf(self,d):
        n=len(d)//4
        return ' '.join('%f'%struct.unpack('<f',d[i*4:(i+1)*4])[0] for i in range(n))

if __name__=='__main__':
    vp=r"D:\Games\World_of_Tanks 2.3.1\res_mods\2.3.1.2\vehicles\german\G182_Mausekonig\normal\lod0\Chassis.visual_processed"
    orig=open(vp,'rb').read()
    rd=Reader(); vis=rd.read(open(vp,'rb')); tm=rd.type_map
    pk=pack_full(vis,tm)
    print('orig=%d pack=%d same=%s'%(len(orig),len(pk),len(orig)==len(pk)))
    n=min(len(orig),len(pk)); d=-1
    for i in range(n):
        if orig[i]!=pk[i]: d=i;break
    print('first diff:',d)
    if d>=0:
        print('orig:',orig[max(0,d-8):d+8].hex())
        print('pack:',pk[max(0,d-8):d+8].hex())
    # 重解包
    try:
        rd2=Reader(); v2=rd2.read(_io.BytesIO(pk))
        print('repack 顶层:',[c.tag for c in v2][:6]); print('renderSet:',len(v2.findall('renderSet')))
        print('orig renderSet vert:',vis.findall('renderSet')[0].find('geometry/vertices').text)
    except Exception as ex:
        print('repack re-read 失败:', ex)
