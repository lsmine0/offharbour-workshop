# Start Here: Manual Acceptance Procedure

This file is the single-entry instructions. The software is a standalone desktop program and does not
depend on Blender.

## 0. Launch

Double-click `启动坦克工坊.cmd` at the workspace root (`py -3.11 -m tank_workshop.app`).
The title bar shows `WoT 坦克工坊 · 未命名工程` (WoT Tank Workshop · Untitled Project); an asterisk `*`
appears when there are unsaved changes. Closing the window asks to save.

## 1. Import

1. File → Import Mark_V case. Result: 103 objects / 247289 triangles / 8 materials.
2. Or File → Import OBJ / ZIP / static WoT model, choosing `.obj`, `.zip`, `.model`.
   An import failure rolls back and leaves no half geometry.

## 2. Assembly

1. File → Mark_V Quick Assembly (naming rules). Produces 2 turret stations, 62 chassis parts, 25 hull
   parts, 8 machine-gun parts.
2. Check parent/child in the scene tree; the right-side "Transform" lets you enter exact positions, or drag
   the red/green/blue axes directly (Ctrl snaps 0.01 m).
3. **Parent binding (Blender habit)**: click child A first, hold Shift and click parent B (B becomes the
   active object), then right-click → Parent → pick B in the scene tree or viewport to hang A under B while
   keeping world position; the shortcut `Ctrl+P` likewise uses the last-picked as the parent. The context
   menu also has "Clear Parent (keep world position)". Hanging onto its own child is rejected.
3. On the "Weapons" page check each station's elevation, pitch, loading, control mode, and drag the
   preview yaw/pitch to see whether the gun follows.
4. "Check Full-Vehicle Weapon Assembly" should report no errors.

### G / R Shortcuts

After selecting an object in the viewport or scene tree, press `G` once to move or `R` once to rotate;
release the key and move the mouse to preview; press `X`, `Y`, `Z` again to lock the corresponding world
axis. With no axis constraint, G moves in the view plane and R rotates about the line of sight; multi-select
uses the average center of the selected objects' origins, and already-selected parent/child transform only
once.

- `G → X → 1 → Enter`: move 1 meter along the world X axis.
- `R → Y → 90 → Enter`: rotate 90° about the world Y axis (Y-up in WoT).
- Left-click or Enter confirms; right-click or Esc cancels and restores; Ctrl+Z undoes one confirmed step.
- Negative numbers, decimals and Backspace are supported; while the value box is being edited, G/R stay as
  normal text input.
- This is currently world-axis constraint only; double-clicking an axis key to switch to local axis, fine
  dragging and angle snapping are not yet added.

### Empty Pivot

Pivot operations are in [empty_pivot_and_wot_mapping_acceptance.md](empty_pivot_and_wot_mapping_acceptance.md),
including Shift+A add, Shift multi-select, set pivot, export checks and the actual verification records.

## 3. Materials

1. The "Materials" page assigns AM/normal/GMM/AO to the selected object, choosing RGB or WoT GA layout.
2. The diagnostic view switches to normal/roughness/AO to check direction and channels.
3. The "Tracks" page: apply a track material name → convert the track texture per the 99A rule (color /
   normal / mask / AO four source images).

## 4. Export

1. The "Vehicle" page fills in the internal name, nation, host (a same-nation stock vehicle) and loads the
   directory to confirm the host exists.
2. "Export Scene-Bound Vehicle Candidate": outputs four model parts, materials, `multiGun`, `tracks`,
   registry, icon, single wotmod.
3. "TAP Export": single turret goes single package; multi-turret/multi-gun/dynamic tracks go wotmod +
   `res_mods/<version>/scripts/client/gui/mods/mod_<vehiclename>_workshop.pyc` (Python 2.7 real compiled and
   read-back self-checked).
4. Export goes to a **new directory**, does not overwrite the game; it will not write `H:\WOT_DEV`.

## 4A. Collision Building & Same-Vehicle Patching (2026-12-03)

Follow [collision_full_replacement_and_single_package.md](collision_full_replacement_and_single_package.md):
four-component face-by-face intent → actual XML mount localization → complete physics input hash binding →
collision/physics/trigger replaced together → root compact → independent read-back → merge into the original
vehicle as one wotmod. The GUI "Collision" page offers the bind and single-package patch entry; the "Review
& Export" page offers the quick entry.

The 99A underground-rectangle evidence points at the host physics/trigger kept in the same file; replacing
only collision or changing only bbox is not treated as complete. Backups go outside the mods folder and
same-named vehicle XMLs are not packaged and installed side by side. Existing explicit server references are
kept; the client Havok is not copied to fake the server.

On 2026-12-03 the user reported "test passed" for the current ZBD86 integrated package. The record source is
user_report, not extended into per-scene per-item measurement conclusions; later new outputs still need their
own in-game evidence. The 2026-11-13 entries below are kept as historical records; the current collision
capability is defined by this section and the full flow.

## 4B. Crew & Internal Module Following (2026-12-03)

1. At the top of the Tank Workshop click "Internal Modules". A project with empty pivots shows by node UUID;
   flat OBJ parts merge multiple mesh parts into "chassis / turret / gun · component mounts" options by role,
   without requiring empty pivots to be built first.
2. Flat components use this vehicle's installed XML mounts, or the native_mounts explicitly saved in the
   project; the base physics template only provides the native durability and crew names, not this vehicle's
   rotation center. When previewing turret yaw, the gun and turret crew follow; when adjusting only gun
   pitch, the turret crew hold position.
3. The follow switch keeps the current world position and converts to the new part's local XYZ, so the
   coordinate values may change. Click "Done" to commit the dialog, then "Save" at the top to write to disk;
   "Skip" commits none of this round's changes.
4. ZBD86 has bound the commander, gunner and loader to component:turret; the driver and three internal
   modules keep hull; backup and before/after coordinate records are in
   [binding_report.json](../artifacts/zbd86_crew_binding_review/binding_report.json). Per-item world-center
   change is under 1e-10 m and the geometry-archive members keep their original bytes.
5. Following and seat positions are currently for the workshop project and preview; the in-game internal hit
   body layout is not generated by this entry. This operation did not rewrite the active wotmod. The real
   project's 90° yaw, 30° gun pitch, zeroing and cancel checks are in
   [dialog_acceptance.json](../artifacts/zbd86_crew_binding_review/dialog_acceptance.json).

6. [Regression](../artifacts/zbd86_crew_binding_review/regression_results.json): 17 pass — 9 new component
   coordinate-system and real-dialog bind tests, plus 8 for the original internal modules and weapon preview.
   The desktop window has reloaded the project; the accessible bridge only verifies visible windows and
   control labels; the specific selection values and motion relationships are asserted by the offline real
   project.

## 5. Completed Offline Verification (2026-11-13)

- 42 unit tests pass; real Qt/OpenGL smoke test passes (125% DPI).
- Mark_V end-to-end: quick assembly → scene-bind export → four-part model read-back totaling 247289 triangles.
- TAP: 57-file single package, pyc 3232 bytes, import self-check `turrets=2, guns=2`.
- Tracks: `track_mat_L/R_skinned` + `PBS_tank_uvtransform_skinned.fx` + `<tracks>` section.
- Havok: read-only container check passes on 22 real samples (`sdk_version=20200200`).

## 6. Clearly Not Done (Do Not Treat as Done)

| Item | Status |
| --- | --- |
| In-game load, hangar/battle real acceptance | ZBD86 current integrated package user-reported pass; other vehicle types and each new output recorded separately |
| Physics track `trackDebris`, link skinning driving | Not done; `mode=physical` refuses export |
| Runtime rotation of extra gun positions (mechanic adaptation) | Description data exported, `RUNTIME_ADAPTER='none'` |
| OBJ → Havok writing, collision geometry decoding | SDK 20200200 three-branch complete build wired; non-convex solids depend on a ready-made recipe, invalid once geometry changes |
| Edit viewport matching game BRDF | Approximate; no pixel-level comparison done |
| Mesh modeling / topology editing | Not done |

## 7. When Reporting Feedback, Please Include

1. The verbatim error dialog text or the "Operation Log & Verification" panel content.
2. The `candidate_manifest.json` / `bound_vehicle_manifest.json` / `tap_manifest.json` in the export directory.
3. If you got into the game: the tail of `python.log` and the symptom (crash, purple screen, tracks not
   rolling, lighting wrong).
