"""Client-derived shot-event catalogue and genuine Wwise-to-MP3 previews."""
from pathlib import Path
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import threading
import zipfile

ROOT=Path(__file__).resolve().parent.parent
CACHE=ROOT/'artifacts'/'gun_sound_catalog'
TOOLS=ROOT/'tools'/'audio'
_LOCK=threading.RLock()


def scan_gun_sounds(sources):
    from .gun_performance import _gun_effect_registry
    registry=_gun_effect_registry(sources)
    rows=[]
    for effect in registry:
        sound=effect.find('.//shotSound')
        if sound is None:continue
        pc=(sound.findtext('wwsoundPC') or '').strip();npc=(sound.findtext('wwsoundNPC') or '').strip()
        if not pc or not npc:continue
        rows.append({'key':effect.tag,'pc':pc,'npc':npc,'label':effect.tag+' · '+pc+' / '+npc})
    return rows


def _fnv(value):
    result=2166136261
    for byte in value.lower().encode():result=((result*16777619)&0xffffffff)^byte
    return result


def _run(args,log):
    with Path(log).open('a',encoding='utf-8') as output:
        result=subprocess.run([str(a) for a in args],stdout=output,stderr=output,timeout=180,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise ValueError('Audio conversion not complete, log: '+str(log))


def _archives(sources):
    root=Path(sources.root)
    # Respect installed banks before stock archives.
    return list(getattr(sources,'mods',[]) or [])+sorted((root/'res'/'packages').glob('audio*.pkg'))


def _media_from_bank(data,directory):
    chunks={};pos=0
    while pos+8<=len(data):
        tag=data[pos:pos+4];size=struct.unpack_from('<I',data,pos+4)[0]
        if pos+8+size>len(data):raise ValueError('Wwise bank block out of bounds.')
        chunks[tag]=data[pos+8:pos+8+size];pos+=8+size
    table=chunks.get(b'DIDX',b'');payload=chunks.get(b'DATA',b'')
    if len(table)%12:raise ValueError('Wwise media index length abnormal.')
    for pos in range(0,len(table),12):
        ident,offset,size=struct.unpack_from('<III',table,pos)
        if offset+size>len(payload):raise ValueError('Wwise media range abnormal.')
        (directory/(str(ident)+'.wem')).write_bytes(payload[offset:offset+size])


def _media_from_pck(data,directory):
    if data[:4]!=b'AKPK':raise ValueError('PCK signature abnormal.')
    language,banksize,streamsize,external=struct.unpack_from('<IIII',data,12)
    pos=28+language+banksize
    if pos+4>len(data):raise ValueError('PCK table out of bounds.')
    count=struct.unpack_from('<I',data,pos)[0];pos+=4
    if count>1000000 or pos+count*20>len(data):raise ValueError('PCK count out of bounds.')
    for index in range(count):
        ident,alignment,size,offset,lang=struct.unpack_from('<IIIII',data,pos+20*index)
        start=offset*alignment
        if start+size>len(data):raise ValueError('PCK media range abnormal.')
        raw=data[start:start+size]
        if raw[:4] not in (b'RIFF',b'RIFX'):raise ValueError('PCK media format abnormal.')
        (directory/(str(ident)+'.wem')).write_bytes(raw)


def _vgmstream_cli():
    """Locate vgmstream-cli: bundled .exe on Windows, bundled extensionless
    binary on Linux/macOS, or a vgmstream-cli on PATH. None if unavailable
    (the .exe is never returned off Windows, where it cannot execute)."""
    bundled = ('vgmstream-cli.exe' if sys.platform == 'win32' else 'vgmstream-cli')
    candidate = TOOLS / 'vgmstream' / bundled
    if candidate.is_file():
        return candidate
    found = shutil.which('vgmstream-cli')
    return Path(found) if found else None


def _prepare(sources,rows):
    archives=[]
    names={'Init.bnk','wpn.bnk','wpn.pck','fast_guns.bnk','fast_guns.pck'}
    for raw_path in _archives(sources):
        path=Path(raw_path)
        with zipfile.ZipFile(path) as source:
            if any(n.removeprefix('res/').startswith('audioww/') and n.removeprefix('res/').count('/')==1 and Path(n).name in names for n in source.namelist()):archives.append(path)
    signature=json.dumps({'archives':[(str(p.resolve()),p.stat().st_size,p.stat().st_mtime_ns) for p in archives],
                          'events':sorted({r[k] for r in rows for k in ('pc','npc')}),'schema':2},sort_keys=True)
    folder=CACHE/hashlib.sha256(signature.encode()).hexdigest()[:20]
    ready=folder/'ready.json'
    if ready.is_file():return folder
    wwiser=TOOLS/'wwiser.pyz';vgm=_vgmstream_cli()
    if not wwiser.is_file() or vgm is None:raise ValueError('Missing audio tool: tools/audio/wwiser.pyz or a vgmstream-cli binary (bundled or on PATH)')
    banks=folder/'banks';wem=folder/'wem';txtp=folder/'txtp'
    for path in (banks,wem,txtp):path.mkdir(parents=True,exist_ok=True)
    names={'Init.bnk','wpn.bnk','wpn.pck','fast_guns.bnk','fast_guns.pck'}
    found={}
    for archive in archives:
        with zipfile.ZipFile(archive) as source:
            for member in source.namelist():
                normalized=member.removeprefix('res/')
                if normalized.startswith('audioww/') and normalized.count('/')==1 and Path(normalized).name in names:
                    found.setdefault(Path(normalized).name,source.read(member))
    if 'wpn.bnk' not in found:raise ValueError('Client has no audioww/wpn.bnk.')
    for name,data in found.items():
        if name.endswith('.pck'):_media_from_pck(data,wem);continue
        _media_from_bank(data,wem)
        version=struct.unpack_from('<I',data,8)[0]
        if version==0xD2F5B201:
            # Current client header mask; v150 is independently checked by full parser below.
            data=data[:8]+struct.pack('<IIII',150,_fnv(Path(name).stem),0,16)+data[24:]
        elif version>10000:raise ValueError('Encountered a new bank header format, parser needs updating: '+name)
        (banks/name).write_bytes(data)
    events=sorted({row[key] for row in rows for key in ('pc','npc')})
    (folder/'wwnames.txt').write_text('\n'.join(events),encoding='utf-8')
    log=folder/'prepare.log'
    _run([sys.executable,wwiser,*sorted(banks.glob('*.bnk')),'-d','none','-g','-gd','-go',txtp,'-gw','../wem',
          '-nl',folder/'wwnames.txt','-gxnl'],log)
    text=log.read_text(encoding='utf-8',errors='replace')
    if 'ERRORS!' in text or 'SKIPS!' in text or 'encrypted bank version' in text:raise ValueError('Bank structure check failed: '+str(log))
    if not list(txtp.glob('*.txtp')):raise ValueError('No gun sound event playback graph generated: '+str(log))
    ready.write_text(json.dumps({'events':events,'source_fingerprint':signature},ensure_ascii=False),encoding='utf-8')
    return folder


def _convert(folder,event,graph,index=0):
    import imageio_ffmpeg
    output=folder/'mp3';output.mkdir(exist_ok=True)
    stem=event if index==0 else event+'__variant_'+str(index)
    target=output/(stem+'.mp3')
    if target.is_file() and target.stat().st_size>512:return target
    wav=output/(stem+'.wav');temporary=output/(stem+'.tmp.mp3');log=folder/'conversion.log'
    try:
        vgm=_vgmstream_cli()
        if vgm is None:raise ValueError('Missing audio tool: vgmstream-cli binary (bundled or on PATH)')
        _run([vgm,'-i','-l','1','-f','0','-o',wav,graph],log)
        _run([imageio_ffmpeg.get_ffmpeg_exe(),'-y','-i',wav,'-t','12','-ac','2','-codec:a','libmp3lame','-q:a','2',temporary],log)
        if temporary.stat().st_size<512:raise ValueError('Preview audio is empty.')
        temporary.replace(target)
    finally:
        if wav.exists():wav.unlink()
        if temporary.exists():temporary.unlink()
    return target


def _graphs(folder,event):
    return sorted((p for p in (folder/'txtp').glob('*.txtp') if p.stem.casefold()==event.casefold() or p.stem.casefold().startswith(event.casefold()+' ')),
                  key=lambda p:('{d}' in p.name,'=-' not in p.name,p.name))


def preview_sound(sources,key):
    with _LOCK:
        rows=scan_gun_sounds(sources);key=key.removeprefix('effect:')
        row=next((row for row in rows if row['key']==key),None)
        if row is None:raise ValueError('Gun sound effect does not exist: '+key)
        folder=_prepare(sources,rows);graphs=_graphs(folder,row['pc'])
        if not graphs:raise ValueError('Event has no decodable playback graph: '+row['pc'])
        return _convert(folder,row['pc'],graphs[0])


def export_all_previews(sources):
    with _LOCK:
        rows=scan_gun_sounds(sources);folder=_prepare(sources,rows);files=[];errors=[]
        events={row[k].casefold():row[k] for row in rows for k in ('pc','npc')}
        for event in sorted(events.values()):
            graphs=_graphs(folder,event)
            if not graphs:errors.append({'event':event,'error':'Event has no playback graph'});continue
            for index,graph in enumerate(graphs):
                try:files.append({'event':event,'graph':str(graph),'mp3':str(_convert(folder,event,graph,index))})
                except (ValueError,OSError,subprocess.SubprocessError) as error:errors.append({'event':event,'error':str(error)})
        report={'entries':rows,'effect_count':len(rows),'event_count':len(events),'event_spelling_count':len({row[k] for row in rows for k in ('pc','npc')}),
                'files':files,'errors':errors,'output_dir':str(folder/'mp3'),
                'note':'MP3 is an offline preview of the selected state and random variants, up to 12 seconds; the game still references the original Wwise events.'}
        (folder/'catalog.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        return report
