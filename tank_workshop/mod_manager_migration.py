"""Recover detachable-source recipes from hash-matched historical export reports."""
from pathlib import Path
import hashlib
import json


def _sha(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def recover_recipe(package, *, history_root=None, _seen=None):
    """Bounded, read-only source discovery; only persist a proven source recipe."""
    package=Path(package).resolve()
    seen=set(_seen or ())
    actual=_sha(package)
    if actual in seen:return None
    seen.add(actual)
    history=Path(history_root) if history_root else Path(__file__).resolve().parent.parent/'artifacts'/'export_cache'
    manifests=sorted(history.glob('*/build/debug/tap_manifest.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)[:100]
    for manifest in manifests:
        try:
            report=json.loads(manifest.read_text(encoding='utf-8'))
            integration=report.get('compatibility') or {}
            hashes={(report.get('wotmod') or {}).get('sha256'),integration.get('sha256')}
            if actual not in hashes:continue
            build=manifest.parent.parent
            candidate_info=integration.get('candidate') or report.get('standalone_candidate') or {}
            if not candidate_info:
                candidate_info={'path':str(package),'sha256':actual}
            def locate(info):
                raw=info.get('path');expected=info.get('sha256')
                if not raw or not expected:return None
                original=Path(raw)
                possibilities=[original,build/'work'/'data'/original.name,build/'data'/original.name,
                               build/'work'/'compatibility'/original.name,package.parent/original.name]
                for value in possibilities:
                    if value.is_file() and _sha(value)==expected:return value.resolve()
                return None
            candidate=locate(candidate_info)
            if candidate is None:continue
            absorbed=[];complete=True
            for info in integration.get('absorbed_packages') or []:
                source=locate(info)
                if source is None:
                    complete=False;break
                absorbed.append(source)
            if not complete:continue
            for source in absorbed:
                recover_recipe(source,history_root=history,_seen=seen)
            from .mod_manager import record_composition
            composition=integration.get('composition') or []
            new_name=report.get('new_component_name') or (composition[-1] if composition else candidate.stem)
            return record_composition(package,candidate,absorbed,new_name)
        except (OSError,ValueError,KeyError,TypeError):
            continue
    return None
