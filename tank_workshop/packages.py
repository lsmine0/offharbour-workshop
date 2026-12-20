"""Package inspection/extraction with traversal and decompression limits."""
from pathlib import Path, PurePosixPath
import zipfile

MAX_TOTAL=4*1024**3
MAX_MEMBER=1024**3

def inspect_package(path):
    with zipfile.ZipFile(path) as z:
        return [{'name':i.filename,'size':i.file_size,'compressed':i.compress_size,'directory':i.is_dir()} for i in z.infolist()]

def extract_package(path,output,names=None):
    output=Path(output).resolve()
    if output.exists() and any(output.iterdir()):raise ValueError('Output directory must be empty to avoid overwriting existing resources.')
    selected=set(names) if names is not None else None
    with zipfile.ZipFile(path) as z:
        infos=[i for i in z.infolist() if selected is None or i.filename in selected]
        if sum(i.file_size for i in infos)>MAX_TOTAL:raise ValueError('This unpack exceeds 4 GiB; please select resources in batches.')
        seen=set()
        for i in infos:
            name=i.filename.replace('\\','/');p=PurePosixPath(name)
            if p.is_absolute() or '..' in p.parts or any(':' in part for part in p.parts):raise ValueError('Unsafe package path: '+name)
            dest=(output/Path(*p.parts)).resolve()
            if not dest.is_relative_to(output):raise ValueError('Resource path escapes the output directory.')
            key=str(dest).casefold()
            if key in seen:raise ValueError('Duplicate path in package: '+name)
            seen.add(key)
            if i.file_size>MAX_MEMBER:raise ValueError('Single resource exceeds 1 GiB: '+name)
            if (i.external_attr>>16)&0o170000==0o120000:raise ValueError('Package contains a symbolic link, not accepted.')
        output.mkdir(parents=True,exist_ok=True)
        for i in infos:
            dest=output/Path(*PurePosixPath(i.filename.replace('\\','/')).parts)
            if i.is_dir():dest.mkdir(parents=True,exist_ok=True);continue
            dest.parent.mkdir(parents=True,exist_ok=True)
            with z.open(i) as src,dest.open('xb') as dst:
                count=0
                while True:
                    chunk=src.read(1024*1024)
                    if not chunk:break
                    count+=len(chunk)
                    if count>i.file_size or count>MAX_MEMBER:raise ValueError('Unpacked size exceeds declared.')
                    dst.write(chunk)
    return len(infos)
