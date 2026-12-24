# Creating a New Vehicle & TAP Single-Package Export Flow

## Build it in the Workshop

1. Launch the app. The first screen offers only "Start building a new tank!" and "Modify an existing tank!".
   File → New (Ctrl+N) also enters this wizard.
2. Build a new vehicle: enter only the name, tier 1–11, nation and vehicle type; the internal resource
   name is generated automatically. Next step read-only selects a same-nation, same-tier, same-type base
   and checks the model, skeleton and independent registration; when there is no exact template it clearly
   reports the closest available base. The tier-11 game display and mechanics are validated separately
   against the target client.
3. Choose "Use OBJ model" or "Free assembly from an existing tank", then single/multi-turret; the 3D view
   only appears after the model is chosen. Cancelling the file selection returns to the wizard while
   keeping the entered values.
4. Existing-vehicle assembly: point the parts library at the client directory, list the vehicles, search
   and filter by nation. Tick turret, gun barrel, tracks/chassis, hull, add them to the assembly list and
   keep selecting from other vehicles; the list supports cross-vehicle de-duplication and removal. The 3D
   view only opens once finished. Parts are extracted on demand from the correct pkg into the workspace
   cache by model→visual→primitives→Texture reference chain; nothing is fully unpacked and the client is
   not modified.
5. The wizard pre-builds the chassis, hull, turret Y-pivot, gun X-pivot and muzzle marker; multi-turret
   builds two sets and allows adding more. After entering 3D, bind geometry, move pivots, tune part sizes
   and positions. Source original-vehicle parts keep only their own local geometry; cross-vehicle alignment
   and pivots are still edited by the user and are not claimed to be auto-adapted.
6. The current static four-component export requires geometry on both the chassis and the hull. A minimal
   three-object model can place the hull bottom's 2 triangles independently under the chassis and the rest
   under the hull, without adding or copying triangles.
7. Set materials and save the .wotproj; a vehicle without bound independent collision input still inherits
   the read-only template. Own collision binds local geometry and a complete physics recipe per
   [Collision Full Replacement & Single-Package Flow](collision_full_replacement_and_single_package.md),
   rebuilding all three branches. The current hangar only supports static 32-byte local meshes; 40-byte
   skinned / world-space parts report an explicit error and failure does not corrupt the project. OBJ uses
   the accepted N-only conversion by default; native parts keep the game's N to avoid a second flip.
8. Vehicle page → Export Vehicle (TAP: single vehicle → single wotmod), with a new name and new ID.
   Automatic load diagnostics run first; the multi-turret runtime still needs extra adaptation, and
   selecting multi-turret only means the assembly structure has been built.
9. Modify an existing tank: open a .wotproj directly, or import from the client parts library and then
   save as an independent editing copy; the original vehicle resources stay read-only. The editor's
   File → Add Parts from Existing Tank continues the assembly.

## TAP Output Conventions

- New registration appends `secret` on top of the necessary gain/equipment tags rather than hiding with
  `notInShop`, so the prerequisite shows it for purchase afterward.
- Two prerequisites: nosecrettanks.wotmod (reveal hidden vehicles) and
  offline_limiter_remover.wotmod (remove the offline-battle limiter). Prerequisites install independently
  and are not copied into each vehicle package; the export manifest records the detection path and SHA256.
- No special weapons, no multi-turret/multi-gun and no extra physics mechanics: mode=wotmod_only, a single
  vehicle wotmod only, no pyc/res_mods mechanic fragments generated. Model, DDS, mounts, icon and the new
  vehicle registration go in one package, ZIP_STORED.
- Ordinary UV track scrolling is a resource/material and does not generate a mechanic script for it.
- Special weapons/multi-turret need extra runtime adaptation; the generated mechanic-description module is
  not a game-runtime implementation and is not accepted as a finished product.
- A single-gun vehicle does not write multiGun and multiGunEffects, to avoid mis-triggering the multi-gun
  effect protocol.

## This Minimal Test Vehicle

Actual execution: GUI New → Import → set pivots → save → TAP export. Evidence is in
`artifacts/new_vehicle_gui_20261113_192430/acceptance.json`.

- Display name: Axis UV Test; internal name: Workshop_AxisProbe_20261113_192430.
- British / Tier V / Medium; vehicle ID 402, not overlapping existing British vehicle IDs.
- The OBJ has only three objects — body, turret, gun — 36 triangles total; the original material files and
  textures were not supplied with the attachment. This run generated the mesh and X/Y/Z text check images;
  it does not claim to restore the original source textures.
- Chassis 2, hull 10, turret 12, gun 12 triangles; export read-back totals 36, missing textures 0; source
  world coordinates are identical before and after setting pivots.
- Collision, mass, tracks and physics in the hangar/battle currently inherit the British read-only template
  and are not accepted as the model's own collision.
- Existing vehicle-registration entries and the component-table's old nodes are unchanged tree-by-tree; the
  99A definition is not altered.

Deployment only adds H:/WOT_DEV/mods/2.3.1.2/zzz_Workshop_AxisProbe_20261113_192430.wotmod. The original
logs and data.wgpdc were backed up under before_deploy in this evidence folder; clear the cache then cold
start the client. A package-load-only record does not mean the vehicle's visual acceptance is complete.

## Visual Check

In the client, search the shop/comparison-vehicle for Axis UV Test (British Tier V medium), buy it and
select it into the garage. Check that the turret sits above the hull, the gun points forward, the top
texture is not mirrored, and the mesh squares and X/Y/Z text orientation are consistent; enter battle and
observe whether the turret rotates horizontally and the gun elevates about the new pivot, with no
explosive scatter, drift or white/purple models.

The current game provides no dedicated interface to auto-execute the buy-and-select; actual logs and
screenshots must correspond to this vehicle and cannot be substituted by a successful load of the default
99A. Until this vehicle is selected, game_tested stays false.

## First In-Game Issue & Repair Re-test

First user feedback: British Tier MT showed only Medium I and clicked crashed. The new vehicle did inherit
the template's shortUserString; it is now changed to an independent Axis UV Test; the earlier Tier I
template also lacked Tier V equipment tags, so it now uses the same-tier, same-class GB50_Sherman_III
read-only template, keeping ID 402 and all old registration. Also fixed geometrySize to count only the
vertex/index payload, excluding the container header. All three fixes pass 66 regressions, but there is no
evidence yet establishing a causal link between any single field and the native crash.

Latest repair evidence: artifacts/new_vehicle_gui_20261113_192430/repair_20261113_193332/repair_validation.json.
The pre-repair package, cache and logs are saved under that folder's before_deploy. Only the same
independent test package was replaced; deployment.json was updated with the current package hash, and the
original rollback command still works. The game reloaded the package at 19:34:29 and rebuilt vehicles_cache
at 19:34:58; awaiting the user to click Axis UV Test to re-test, so game_tested is not marked true.

At 19:35:27 after restart a clear shop-compatibility error appeared: ID=4 engine is not in the Sherman
template list. Swapping the module template of an already-inventory new vehicle breaks the account-saved
part references; so it was corrected to keep the first GB01 template's engine/radio/chassis/turret/gun module
set, borrowing only the equipment tags from the same-tier GB50 registration. The repairer asserts each item's
original module-name set matches and never touches the account. The final candidate repair_20261113_193736,
package SHA256 9b1d609169b469aaa9759c38c5daee224c73717e04273285746cf50167edd174, was redeployed and cold
started. Still awaiting this vehicle's preview/coordinate textures and battle acceptance.

## Rollback

Exit the game first. Run in the workspace:

```powershell
if (Get-Process -Name WorldOfTanks -ErrorAction SilentlyContinue) { throw 'Exit the game first' }
py -3.11 -m tank_workshop.deploy_new_probe artifacts/new_vehicle_gui_20261113_192430/acceptance.json --rollback
```

Rollback verifies the package hash and removes only this independent test package; if the cache has already
been rebuilt it is backed up and cleared again so the next rebuild re-creates it. All audit evidence is
kept and the original vehicle files are not changed. After buying the test vehicle, sell it in-game before
removing the registration to avoid missing account-inventory references.
