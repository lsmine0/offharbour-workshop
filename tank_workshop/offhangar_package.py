"""Build the separate Python 2.7 Offhangar2 multi-barrel candidate package."""
import argparse
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .exporter import pack_wotmod
from .tap import find_py27


MOD_PATH = Path('scripts/client/gui/mods')
PACKAGE = 'tw_multibarrel'
ENTRY = 'mod_zzzzzzzzzzzz_tw_multibarrel'
MODULES = ('barrel_runtime', 'offhangar_salvo', 'offhangar_multibarrel')


def build(output, python27=None):
    if python27 is None:
        python27 = find_py27()
    if python27 is None:
        raise ValueError('Missing embedded Python 2.7 (set WOT_WORKSHOP_PY27 to override)')
    source = Path(__file__).parent
    with TemporaryDirectory(prefix='tw_multibarrel_') as folder:
        root = Path(folder)
        stage = root / 'stage'
        dest = stage / MOD_PATH
        (dest / PACKAGE).mkdir(parents=True)
        sources = [(source / (module + '.py'), dest / PACKAGE / (module + '.pyc'))
                   for module in MODULES]
        init = root / '__init__.py'
        init.write_bytes(b'')
        sources.append((init, dest / PACKAGE / '__init__.pyc'))
        entry = root / (ENTRY + '.py')
        entry.write_text('from gui.mods.tw_multibarrel.offhangar_multibarrel import init\n', encoding='ascii')
        sources.append((entry, dest / (ENTRY + '.pyc')))
        compile_all = ('import py_compile, sys; '
                       'assert sys.version_info[:2] == (2, 7); '
                       '[py_compile.compile(src, dst, path, True) '
                       'for src, dst, path in zip(sys.argv[1::3], sys.argv[2::3], sys.argv[3::3])]')
        args = [str(p) for src, dst in sources for p in
                (src, dst, dst.relative_to(stage).with_suffix('.py').as_posix())]
        subprocess.run([str(python27), '-B', '-c', compile_all, *args], check=True)
        return pack_wotmod(stage, output, {'id': 'tank_workshop.multibarrel_offline',
                         'name': 'Tank Workshop Multi-Barrel Runtime',
                         'description': 'Offhangar2 5.24 candidate adapter; local offline battle only'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    print(build(args.output)['path'])


if __name__ == '__main__':
    main()
