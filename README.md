# WoT Tank Workshop — Python reconstruction

This is a clean, editable, runnable-from-a-venv reconstruction of the
`WoT_Workshop_20261216_r3.exe` desktop application (a scene editor / mod
workshop for World of Tanks assembly projects: tanks, tracks, turrets, guns,
ships, helicopters, fixed-wing, water, audio, collision, packaging, …).

The executable is a **PyInstaller "onedir" bundle**. Ripping it apart shows the
application was shipped with its own Python source intact, so the
"recreation" is a faithful 1:1 re-assembly of that source into a normal Python
project with a proper virtual environment, pinned requirements and launchers.

---

## How the exe was taken apart

`WoT_Workshop_20261216_r3.exe` → PyInstaller onedir → sibling folder
`_internal/` containing:

* `python311.dll`, `base_library.zip` — Python 3.11 runtime
* `.pyd` / `.dll` — packaged third-party wheels (PySide6, PyOpenGL, numpy,
  Pillow, imageio-ffmpeg)
* `tank_workshop/` — **the application source, as plain `.py` files** (179 modules)
* `tools/`, `核心工具与脚本/` — bundled external tooling (audio conversion,
  Python-2.7 game-script packaging)
* `artifacts/` — runtime-generated caches / outputs (regenerated on demand)

Every recovered `.py` compiles under Python 3.10–3.14 (`py_compile` on all
modules → exit 0), so the source is complete and used verbatim.

---

## Layout

```
WoT_Workshop_python/
├── tank_workshop/          # application package (source, verbatim)
│   ├── app.py              # ← entry point: main()  (GUI shell, workspace)
│   ├── viewport.py         # PyOpenGL 3D view
│   ├── prerequisites/      # bundled prerequisite .wotmod files
│   └── collision_geometry/ # native collision codec/builders
├── tools/                  # tools/audio — vgmstream + wwiser for audio banks
├── 核心工具与脚本/            # 02_核心工具/python27_embed + bw_pack5.py (game pyc packaging)
├── artifacts/              # created empty; caches/outputs written here at runtime
├── requirements.txt        # exact pinned versions (1:1 with the bundle)
├── pyproject.toml          # package metadata + `wot-workshop` entry point
├── setup.sh / setup.bat / setup.ps1   # create venv + install deps
└── run.sh  / run.bat  / run.ps1       # launch the app
```

The app computes its workspace root as the parent of `tank_workshop/`
(`Path(__file__).resolve().parent.parent`), and stores `artifacts/`, `tools/`
and `核心工具与脚本/` relative to it — exactly the layout above.

---

## Run it

### Linux
```bash
./setup.sh        # creates .venv with the newest Python 3.10–3.14 found and installs requirements
./run.sh          # launches the desktop window
# or: python -m tank_workshop --help
```

### Windows
```bat
setup.bat
run.bat
```

### PowerShell (Windows/macOS)
```powershell
./setup.ps1
./run.ps1
```

Headless / no-display machines: `run.sh` auto-sets `QT_QPA_PLATFORM=offscreen`.
On Linux the Qt/GL system libraries (mesa, libxcb, libEGL) must be installed.

---

## Dependencies (pinned to the bundle)

| Package         | Version | Purpose                          |
|-----------------|---------|----------------------------------|
| PySide6         | 6.12.0  | Qt desktop GUI                   |
| shiboken6       | 6.12.0  | pulled in by PySide6             |
| PyOpenGL        | 3.1.10  | 3D viewport                      |
| numpy           | 1.26.2  | math / binary IO                 |
| Pillow          | 9.5.0   | image processing                 |
| imageio-ffmpeg  | 0.6.0   | bundled ffmpeg (audio conversion)|

All other imports are Python 3.10+ standard-library modules. Versions
verified against `_internal/*.dist-info` METADATA. **Python 3.10, 3.11, 3.12,
3.13 and 3.14 are all supported** (Windows, Linux and macOS): PySide6 6.12
supports `>=3.10,<3.16`; numpy/Pillow are installed as ranges so pip picks
the newest compatible release per interpreter. The bundled Python-2.7
embeddable used for game-script packaging is located relative to the
checkout (override with `WOT_WORKSHOP_PY27`), and the WoT client root is
taken from `--client` / `WOT_CLIENT_ROOT`.

---

## Entry point & CLI

`tank_workshop/app.py::main()` is the entry point (also exposed as the
`wot-workshop` console script and via `python -m tank_workshop`).

Supported launch flags (passed straight through `app.main()`):
`--project <path>`, `--sample`, `--tank-section <name>`, `--ship-section`,
`--helicopter-section`, `--fixed-wing-gear-test`, `--fixed-wing-roll-test`,
`--sail-preview`, `--smoke`.

---

## What is 1:1, and what differs

* **1:1** — every application module, the GUI, the exporters, the collision and
  packaging pipelines, the bundled prerequisite `.wotmod` files and the external
  tooling (`tools/`, `核心工具与脚本/`).
* **Differs only in packaging** — the original ran from a frozen PyInstaller
  runtime; this runs from a normal venv. `artifacts/` starts empty and is
  regenerated exactly as before. The original bundle's Windows-only absolute
  source paths (e.g. the `--sample` `G:\…` demo zip) are unchanged in code but
  only used when that flag is passed.
