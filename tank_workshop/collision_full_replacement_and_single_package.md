# Full Collision Replacement & Same-Vehicle Single-Package Flow

The workshop entry is [collision_workflow.py](collision_workflow.py); the single-package patcher is
[collision_package.py](collision_package.py). This flow only produces new offline-review outputs; the
original project, original package and active client stay untouched. Installing to the client, deactivating
the old package and restoring the cache are separate follow-on deployment operations.

## Normal Build Steps

1. Open an existing vehicle project in the workshop, import and confirm the collision surfaces of the four
   components — hull, chassis, turret, gun; confirm thickness, primary/spaced armor and external-module
   classification and module identity face by face. All four components need real geometry.
2. Select the same vehicle's original wotmod. The exporter reads the actual vehicle XML's hullPosition,
   turretPosition and gunPosition and converts the project surfaces' world-space geometry into the matching
   component's local mesh. The actual XML mounts participate in the conversion; the host hull size or a
   guessed offset is not a substitute.
3. Prepare a complete physics recipe for this local mesh first. The current sample recipe is
   `artifacts/workshop_collision_flow_20261203/zbd86_geometry_recipe.json`; in the GUI "Collision" page
   click "Bind Complete Three-Branch Physics Input", then "Export Collision Patch (Merge into Existing
   Vehicle Package)"; the "Review & Export" page also offers "Export Collision Patch Single Package". The
   bind action and the export action are separate; exporting itself does not save or rewrite the project.
4. The recipe must contain all four components, each recording the local mesh's input_geometry_sha256, the
   finished source_havok, that file's sha256 and the shape_item. The schema is
   workshop.complete_collision_geometry.v1. After position/topology changes, rebuild the corresponding
   component's convex decomposition and recipe; thickness edits keep the same geometry and can reuse the
   solid input. On validation failure, rebuild the input first — do not hand-edit the hash to bypass the
   geometry binding.
5. The exporter builds four private Havok files, each fully containing the collision, physics and trigger
   three branches, and arranges a compact root structure (root compact). The vehicle XML's client collision
   references point at the private resources; face-by-face hit semantics, the armor table and the matching
   keys are output in sync. Existing explicit server references are kept; the client export result does not
   mean server physics are synced.
6. Merge one vehicle XML and the four private Havok files into the original package by explicit resource key.
   The original meta.xml keeps its original bytes; the original water scripts, render models, textures and
   other scripts are each kept; the module hashes every original plain file and verifies the finished output
   on read-back. The final deliverable is one ZIP_STORED wotmod.
7. Look at the adjacent collision.json review report and confirm the input hashes, changed_existing_files,
   added_files, original-member retention records, three-branch build records and installation.ready. Only
   after the patch package and report are generated does a separate deployment flow decide backup and
   installation.

## ZBD86 CLI Example

Run PowerShell at the repo root. The output files should be new files that do not yet exist and live outside
the client directory; the recipe path is prepared by this parent flow.

```powershell
py -3.11 -m tank_workshop.collision_workflow `
  --project "Model Production/ZBD86_ArmorLowPoly/Workshop Thickness Edit/ZBD86_armor_50mm.wotproj" `
  --base-package "H:/WOT_DEV/mods/2.3.1.2/Ch_ZBD86A.wotmod" `
  --output "artifacts/workshop_collision_flow_20261203/Ch_ZBD86A_workshop_collision.wotmod" `
  --client-root "H:/WOT_DEV" `
  --version "2.3.1.2" `
  --geometry-recipe "artifacts/workshop_collision_flow_20261203/zbd86_geometry_recipe.json"
```

When the original package has multiple vehicle definitions, additionally specify
`--vehicle-xml "scripts/item_defs/vehicles/china/Ch_ZBD86A.xml"`. The original vehicle definition and the
recipe must correspond to the current project's actual local mesh; this example documents the entry
parameters and does not treat the old sample recipe as a universal physics generator for any project.

## Entering Built Physics Inputs

First build the convex bodies and compound matching the current four-component local mesh, using the SDK
20200200 supported layout. The entry-point capture checks the actual three branches, root closure, component
geometry, identity bodies and cache, then copies the four inputs into the geometry_inputs directory adjacent
to the manifest; the manifest is created only after all checks pass.

```powershell
py -3.11 -m tank_workshop.collision_workflow `
  --project "PATH/VEHICLE.wotproj" `
  --base-package "PATH/VEHICLE.wotmod" `
  --client-root "H:/WOT_DEV" `
  --output "PATH/NEW_INPUT/geometry_recipe.json" `
  --capture-from "hull=PATH/Hull.havok" `
  --capture-from "chassis=PATH/Chassis.havok" `
  --capture-from "turret=PATH/Turret_01.havok" `
  --capture-from "gun=PATH/Gun_01.havok"
```

Sharing the same resource path for the four components in one owner directory aborts the build, to avoid a
later-written part silently overwriting an earlier one. The input's local-geometry summary and the actual
Havok geometry are both re-checked; hand-editing the recipe summary is not the same as redoing the solid.

## This Workshop Replay

[workflow_acceptance.json](../artifacts/workshop_collision_flow_20261203/final_replay/workflow_acceptance.json)
records a real ZBD86 project replay: 356 hit faces, 80 physics convex bodies (45/2/31/2), 94 external-module
faces (84 explicit identity, 10 uniquely derived from the native gun's zero-hull-damage device). The original
50/80/200mm, ordinary-armor factor1 and native module semantics were verified face by face; the 10 derived
faces keep their original null source and are not written back to the project.

[gui_smoke.json](../artifacts/workshop_collision_flow_20261203/gui_smoke.json) records real Qt object control,
bind-dirty state and cancel-with-no-side-effects; this is an offscreen routing check and is not viewport-render
or in-game evidence. The active integrated package, original project and water scripts are all protected by
hash; the replayed new package is saved only in the workspace and is not installed.

## Capability Boundaries of the Recipe

Complete convex/non-convex geometry building still depends on a ready-made solid-input recipe. Input
re-checking covers closing the positive source shell, source vertices/edge-midpoints/face-centers covered by
the convex bodies, and convex-body surfaces and interior probes landing inside the source-shell union; it can
catch negative cases where identity is transformed and the cache is self-consistent but the shape is still the
host. The report states `sampled_coverage=true` and `source_solid_equivalence_exact=false`; bidirectional
sampling is not an exact boolean-union proof. The current workshop can read, validate and wire already-bound
physics solids into the three-branch build chain; automatic convex decomposition of arbitrary new meshes and
arbitrary Havok SDK writer support are not implicitly promised by this entry. The project geometry hash and
the source_havok hash are two independent checks; only matching inputs enter the build.

## Single-Package & Conflict Conventions

The patcher only does explicit-key replacement/new-file; it neither absorbs other mods nor generates extra
overlapping sidecars. The root meta.xml keeps its original bytes; every old file except the explicit updater
is kept. Member path traversal, symlinks, casefold name clashes, file/directory conflicts and ZIP64 output
will fail the build.

In sources.mods, every package other than the original base participates in resource-path auditing; directory
entries are ignored. If another package has the same XML or the same resource path, even byte-for-byte
identical content is a real load conflict: the review package still generates but installation.ready=False,
and the report lists the package, shared_paths and the specific paths. Do not treat filename sorting or a
prefix change as a fix; a side-by-side sidecar with duplicate XML triggers a package-load conflict.

Any file in sources.loose that overrides a resource to be delivered fails explicitly and leaves a record in
CollisionPackageError.report.loose_overrides; a same-byte loose file also counts as an override. This module
neither copies loose content into the package nor touches the client.

review_manifest and rollback_recipe only describe input/finished-output hashes, backup sources and restore
verification steps. Before deployment, back up the original package independently outside the client and
confirm the backup hash; before restore, check the active finished-output hash, then restore the original
package from the verified backup. This export does not actually copy backups, deactivate a mod or install
files.

## Evidence & Regression Records

2026-12-03, final against regression [regression_results.json](../artifacts/workshop_collision_flow_20261203/regression_results.json):
200 passed, 0 failed, 0 error, 0 skipped. Covers three-branch geometry, host-entity residue negative cases,
armor semantics, same-vehicle single package, native vehicle, TAP and delivery regressions. The Qt routing
smoke test and the real ZBD86 offline replay are listed separately, not mixed with in-game results.

2026-12-03 the user reported "test passed", recorded per [user_report](../artifacts/workshop_collision_flow_20261203/user_acceptance.json).
That statement does not break down on its own into collision, buoyancy, contact or every sub-item each passing.
captured_runtime is another independent piece of evidence requiring an in-game capture and explicit record;
offline file/topology/hash checks are likewise listed separately from in-game evidence. Each new export
records its own status; do not stamp an old package's test result straight onto a new output.

The underground-rectangle problem recorded in the 99A research report corresponds to the host physics/trigger
branch kept in the same file, so the full replacement lists it as a must-check; bbox is another consumer's
input and changing bbox alone does not complete the three-branch geometry replacement. Checking the XML
references, the three branches and the actual solid binding corresponds to this fix better than only watching
whether the bounding box changes.

## Module Tests

```powershell
py -3.11 -m unittest discover -s tests -p test_workshop_collision_package.py -v
```

Tests cover the precise update manifest, keeping the original meta/water scripts/models/other scripts, input
hash mismatch, same-byte cross-package XML conflict, multi-directory entries, casefold name clash, ZIP64 local
header clearing, loose-override failure, output/client protection and failure cleanup.
