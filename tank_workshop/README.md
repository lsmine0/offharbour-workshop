# WoT Tank Workshop (development build) — operating notes

**Ship Workshop update (2026-12-03)**: the home page now shows a Ship Workshop after Tanks/Aircraft, with
six steps for hull, sailing buoyancy, ship weapons, armor, internal modules and review/export; see
[Ship Workshop & Release](ship_workshop_and_release.md) for the operating and offline-archive details. Ship
design ZIPs and game-run mods are recorded separately.

**Read [acceptance_and_operating_procedure.md](acceptance_and_operating_procedure.md) first**: a complete
manual flow from launch to export, what has been verified, what is explicitly not done, and the feedback
requirements.

**Collision production update (2026-12-03)**: [Collision Full Replacement & Single-Package Flow](collision_full_replacement_and_single_package.md)
is wired into the SDK20200200 restricted three-branch write chain. Per-face intent, actual mounts, local
geometry hash, finished convex bodies, root-graph cleanup and same-vehicle single-package merge are all
verified together. ZBD86's current integrated package is reported "test passed" by the user; that evidence
is kept separate from the offline verification of a newly exported package.

## Launch

Double-click `启动坦克工坊.cmd` at the workspace root. Python 3.11, PySide6, PyOpenGL, numpy and Pillow are
installed on this machine. The program runs in its own desktop window.

For the reconstructed Python project (this repo), run `./setup.sh` once to build the venv, then `./run.sh`
(Linux), or `setup.bat` / `run.bat` (Windows).

## Interface language (2026-12-16)

On first launch a language picker pops up first: Simplified Chinese, English, Russian, French. The choice is
written to `%LOCALAPPDATA%\WoTWorkshop\settings.json`; later launches go straight into the chosen language.
When that location is not writable it falls back to `%APPDATA%\WoTWorkshop`, then the user directory
`.wotworkshop`, then the program directory `WoTWorkshop_settings`, then a system temp directory, so a failed
preference write never blocks startup. The "Language" button in the top-right of the workshop home lets you
re-pick; the change takes effect on the next launch.

The current localization covers the first-launch prompt, workshop home, workshop shell, workbench bar,
window titles and home-related confirmation dialogs. The older editor's internal panels are still Chinese;
further modules can be completed per the dictionary format in `tank_workshop/i18n.py`; `trs('中文原文')`
returns the matching translation in a non-Chinese UI.

When the first-launch dialog closes it temporarily turns off Qt's "quit on last window closed"; after
choosing a language the main window stays open as expected.

## Prerequisites (2026-12-16)

The release package ships two prerequisite mods: `tank_workshop/prerequisites/nosecrettanks.wotmod` and
`offline_limiter_remover.wotmod`; their built-in file hashes are verified at launch.

The client directory is chosen by the user on the vehicle page ("Select client directory"), or in the
directory dialog when preparing a vehicle for the first time; the program does not pre-fill or guess any
local path. The choice is remembered and used for the prerequisite check on the next launch. The client
version is auto-detected from the chosen directory's `version.xml`.

At startup the program checks `<client>/mods/<version>/`: missing prerequisites are copied in from the
package; ones already present, or present as a variant such as `nosecrettanks (1).wotmod`, are left as-is and
not reinstalled. With no client chosen the status bar shows "Prerequisite mods: no client chosen" and no
other path is scanned. Status is shown at the bottom-right of the main window status bar; the vehicle page
provides a manual "Check and auto-install prerequisite mods" entry, re-checked automatically when the client
directory or version changes.

## What is currently implemented and verified

- OBJ/MTL/ZIP import keeping objects, materials, UV, normals; supports negative indices and convex polygon
  triangulation. Concave polygons should be triangulated in an external tool first.
- Reading static WoT `.model`/`.visual_processed`/`.primitives_processed`, including PACKED XML decoding.
  Currently supports `BPVTxyznuvtb`; skin formats report explicitly as not yet supported.
- Browsing, filtering and unpacking selected resources from original PKG/wotmod packages. Unpacked resources
  keep the in-package directory structure.
- Component grouping, parenting, world-position-preserving rebinding, Empty, local transforms.
- Red-X/green-Y/blue-Z move axes, world/local axis switch, Ctrl snap 0.01 m.
- Empty pivot editing keeps child world positions; switch "Parts / Empty pivots only" in the view menu.
- Material AM, normal, GMM, AO maps; RGB/GA normal layout, Y flip, alpha clip and channel statistics.
- Normal/roughness/AO diagnostic views. BRDF and lighting are approximate and not yet WoT-calibrated.
- Explicit channel conversion output RGBA8 DDS, no mipmap; textures are packed into the project on save and
  restored on reopen.
- Static WoT resource candidates, ZIP_STORED wotmod packaging; copying and magic-checking of compiled
  Python 2.7 pyc fragments.

## Mark_V operation path

1. File → Import Mark_V case. The current sample imports as 103 objects, 247289 triangles, 8 materials.
2. In the scene tree multi-select parts → Assembly & Mounts → build a component group from the selection. The
   group pivot auto-centers and parts hold their place.
3. Assign the group a type such as turret/gun. Set the weapon pivot via Empty or component group; the scene
   tree supports parent/child viewing.
4. Drag the selected objects' red/green/blue axes to move; the right-side "Transform" enters precise
   position, rotation, scale.
5. Middle or right mouse drag to orbit, Shift+middle/right to pan, wheel to zoom, F to focus.
6. View menu switches hangar/battle lighting presets. These represent editor presets only and do not claim
   the in-game image is identical.
7. Material panel picks each texture, explicitly chooses RGB or GA layout, applies and previews. The convert
   button outputs WoT GA normals, AO G-channel and base GMM.
8. Save as a `.wotproj` project. The project is a container with JSON, arrays and textures.
9. Review & Export → export static model resource candidates. Pick a parent directory then enter an ASCII
   name; the tool creates a new directory with staging resources, a wotmod and candidate_manifest.json.
10. Re-importing a candidate resource's `.model` lets you check the exported static model and textures.

## Important status distinction

The current candidate resource package does **not** contain full vehicle registration and a standalone weapon
run mechanism; do not treat it as a finished installable vehicle. Original vehicles and existing finished
products are not modified.

- The weapon panel saves elevation, loading, control group and other build parameters; the corresponding
  game runtime modules are not yet wired.
- The tracks panel saves the UV/physical scheme parameters; dynamic track generation and WoT runtime
  adaptation are not yet wired.
