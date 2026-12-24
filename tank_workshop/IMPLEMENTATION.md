# Tank Workshop Implementation Status

Goal: a standalone desktop GUI, a lean assembly workbench, no mesh modeling. The first comprehensive
acceptance sample is the user-specified Mark_V.zip.

## Fixed requirements

- Original PKG/wotmod resource browsing, unpacking; OBJ/MTL/ZIP import keeping parts.
- Parent/child, logical components, Empty, transforms, world-position-preserving rebinding, pivot editing.
- WoT X-right / Y-up / Z-forward coordinates; the import axis is chosen explicitly by the user, not guessed
  from the file extension.
- Battle and hangar preview, calibrating WoT materials, assembly, skinning and animation step by step; basic
  lighting does not pretend to be an equivalent render.
- Multi-weapon seats, turrets, guns and muzzle configuration; generating resources and scripts matching the
  actual run mechanism.
- Use the final accepted 99A version as the basis, avoiding inheriting historically retracted inferences.
- Tracks, wheels, skinning, material conversion; hit/physics/trigger shown separately.
- OBJ to Havok is a formal to-be-implemented feature; uses a real TAG0 writer and independent read-back, no
  fake files.
- No special-mechanic single wotmod; when scripts are needed, ship res_mods/<version> with pyc matching the
  game version.
- Project save, check, candidate and in-game acceptance status clearly separated.

## Current collision chain (2026-12-03)

`collision_workflow.py` links per-face project intent, actual XML mounts, local mesh hash, ready-made solid
inputs, the three-branch write and root-graph cleanup; `collision_package.py` does a precise update of the
same-vehicle original package, keeping the other original members, and audits cross-package and loose
conflicts. The GUI hooks into the "Collision" page and the final check page. Operation in
[collision_full_replacement_and_single_package.md](collision_full_replacement_and_single_package.md).

This run supports SDK20200200 with the verified layout and explicit prepared-convex input; automatic
decomposition of any new non-convex mesh and arbitrary SDK encoding are not covered by this claim. The live
pass of ZBD86's current integrated package comes from a user report; new export results are independently
accepted. The earlier-stage Havok TODO below is kept as historical status; this section is the current status.

## Current phase

A standalone PySide6/OpenGL application has been built and delivered for manual acceptance. core.py scene and
OBJ, exporter.py static candidate/TAP packaging, native.py static WoT read-back, materials.py and shaders.py
material channels and approximate preview, vehicles.py registration, assembly_export.py four components and
multiGun/tracks, weapons.py multi-gun checks and preview, tracks.py tracks by the 99A scheme, havok.py
read-only container check, tap.py dual-mode export, presets.py Mark_V quick assembly.

Delivered: 42 tests, real GUI smoke test (including mouse-move axis/undo/4 diagnostic modes/125% DPI), Mark_V
four-piece read-back 247289 triangles, TAP single package 57 files + py2.7 pyc self-check, track segments and
track_mat_L/R_skinned, Havok read-only check on 22 samples. Not done and noted in docs: game-load acceptance,
physical tracks, extra turret-position runtime adaptation, OBJ→Havok writing, viewport-vs-game BRDF match.
Manual flow in acceptance_and_operating_procedure.md.

## Acceptance order

1. Mark_V actual import, textures, object tree, selection and viewport screenshot.
2. Multi-select grouping, rebinding, Empty pivot editing, animation hierarchy test.
3. Project save then reopen, OBJ round-trip and resource candidate export read-back.
4. Native model and registration chain, TAP package structure and pyc matching.
5. WoT materials and dynamic tracks/weapons, Havok read/write and game comparison.

Original resources and existing finished products stay unchanged; all new code lives in tank_workshop, and the
run entry is `启动坦克工坊.cmd` (or `python -m tank_workshop.app`) at the workspace root.
