# Empty Pivot & WoT Mapping Acceptance

## Operation

1. With the mouse over the viewport or the scene tree, press `Shift+A` and choose "Empty Pivot" → X axis /
   Y axis / Z axis / All axes XYZ; the new pivot is placed at the world origin.
2. The pivot shows as the corresponding axis ring and center. Select it and use `G`, `G X/Y/Z` or the
   position in the properties to place it at the trunnion / turret center.
3. First select the model, then hold Shift and click the empty; the viewport can click the empty's axis ring
   or center, and the scene tree also supports Shift-appending one by one (no longer range multi-select).
4. A normal selection outline is deep orange; the last-selected active object is bright gold; the properties
   panel follows the active object.
5. Click the toolbar/properties "Set Pivot", or right-click "Set Pivot (Active Empty)", and choose "Gun
   Pitch (X)" or "Turret Yaw (Y)". The Z axis can serve as a custom build axis, but has no game motion
   mapping yet.
6. All axes XYZ means the empty shows three build axes; it does not mean one weapon joint in-game can move
   on three axes automatically. When binding, still explicitly choose the turret or gun use.
7. Resetting the pivot on an existing weapon component migrates that component's full subtree (including the
   muzzle and underslung gun), keeping the weapon configuration; the world positions of the model and marker
   do not change. The interface log records the replaced component and the migrated count.
8. Ctrl+Z undoes one bind step. For multiple existing weapon components operate on each separately; mixing
   components in one selection errors out and rolls the whole thing back.

## Currently Verifiable Export Mapping

| Editor content | Output |
| --- | --- |
| Turret Empty world position | Hull's HP_turretJoint and XML turretPositions |
| Gun Empty world position | Turret's HP_gunJoint and XML gunPosition |
| Barrel geometry | Vertices recomputed relative to the new trunnion; the Gun visual's renderSet actually binds the Gun node |
| Muzzle | Gun/HP_gunFire, relative to the new gun pivot |
| Hull position | Chassis/V and hullPosition |
| Main turret / main gun | Chosen by weapon.control=main, not object creation order |
| Axis/use metadata | Saved with the wotproj and enters the bound_vehicle_manifest's pivot_mapping |

Reference archive: `技术归档与研究/WT移植研究_20261030/27_关键_炮管俯仰轴根因_transform写法_20261031.md` section 3, and the
99A turret-center research final PIVOT user-acceptance baseline. Plain-text nodes still use the row0..row3
writing.

The current four-component output only promises a control Empty with standard world axes, unit scale and no
rotation-base matrix. Mesh sub-objects may be rotated/scaled and baked into the geometry. A rotation/scale
control Empty or an already-bound custom axis is caught by the export checks, to avoid a silent split between
the build viewport and the game motion axes. A TAP scene-bind failure now fails explicitly instead of
silently swapping to a host-model export.

## This Run's Actual Test

- 52 unit tests pass, including four Empty creation types and project persistence, replacing turret/gun axes,
  keeping all descendants' world matrices, X-axis pitch about the new trunnion, illegal axis/cycle rollback,
  main ordering, Gun/V/HP node and texture real existence.
- A real Qt/OpenGL smoke test passes: Shift+A menu, G placement, viewport Shift-select Empty, deep/light
  active colors, set pivot and undo, tree Shift not selecting the middle range.
- Mark_V original ZIP → quick assembly → reset main turret Y and main gun X pivots → four-component export →
  read-back per-vertex comparison: 103 meshes, 247289 triangles, max coordinate error about 1.40070915e-8 m,
  0 missing textures.
- This run also fixed the quick-assembly original mesh's keep_world=False double translation, and the
  geometry=False export mode losing material bindings.
- Highlight fix: the outline is output in an independent draw pass and OpenGL state is isolated; clicking
  empty viewport space clears the selection. Real frame-pixel tests verify 1 selected, 2 multi-selected, 0
  pixel change on unselected objects, and after clearing the selection it matches the original frame exactly;
  both bright-gold and deep-orange outlines are verified from pixels. You can run
  `py -3.11 -m tank_workshop.selection_audit`, result in artifacts/selection_audit/result.json. The Mark_V
  smoke test also verifies the actually-drawn outline set exactly matches the selection set.
- A real audit can be re-run: `py -3.11 -m tank_workshop.pivot_audit`. It only reads the source ZIP and client,
  outputs a new artifacts/pivot_audit_<time> directory and does not install to the game.

## Still Awaiting Game Implementation & Acceptance

The checks above are offline structure, geometry and GUI verification, not yet accepted in-game. game_tested
is still false.

- Extra turrets/barrels are still not wired to runtime driving; the runtime_adapter in the description pyc is
  still none.
- Elevation, traverse, loading, recoil and shot groups and other build parameters are not fully written into
  the game mechanics; the candidate still inherits the host's related behavior. The manifest marks
  control_parameters_exported=false.
- A visual muzzle is not the physical ballistic reference point; shotOffset, tracer start and collision still
  need separate checking.
- Collision and physics inherit the host; moving the visual turret/gun axis did not generate a corresponding
  new Havok.
- Custom Z-axis/arbitrary-direction pivots, multi-turret motion, track skinning and final game loading still
  need later implementation and in-game verification.

So this run delivers a pivot workflow that can build and can verify the export mapping; the full-vehicle game
behavior is not yet at the state where all mappings are complete.
