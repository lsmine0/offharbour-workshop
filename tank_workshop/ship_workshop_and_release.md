# Ship Workshop & This Release

## Launch & Entry

The home page shows, in order, "Tank Workshop", "Aircraft Workshop", "Ship Workshop". Select the Ship
Workshop, import an OBJ or ZIP and enter the ship name. On import failure or cancel the current project is
kept; an existing ship project can be resumed for editing directly.

Source launch: run `py -3.11 -m tank_workshop.app` at the workspace root; for the standalone release,
extract the full directory and run `WoT_Workshop_20261203.exe`. The standalone package and the source
workspace are kept separate; use "Open Existing Project" to pick an existing project.

## Six-Step Build

1. **Hull & Mounts**: keep model parts and materials, edit transforms and the ship part mounts. The hull,
   propulsion and steering parts are build data; weapon axes must be specified explicitly to avoid guessing
   the turret center at the grid zero.
2. **Sailing & Buoyancy**: edit draft, water surface speed, acceleration, damping, steering and probe water
   parameters. Validation reuses the existing water-surface config range; the current runtime module comes
   from WoT amphibious vehicles, and the adaptation of the parameter range to large-ship physics is recorded
   separately.
3. **Ship Weapons**: edit the onboard weapon hierarchy, axes and build parameters, keeping geometry world
   positions; configuration checks are separate from in-game multi-turret independent-control acceptance.
4. **Armor & Collision**: reuse the armor editor, optionally starting from a local collision OBJ; it does not
   auto-populate and read the tank client template. Complete Havok three-branch writing still requires the
   existing SDK, component semantics and a bound geometry recipe; the ship design package does not
   auto-generate unverified solid collision.
5. **Crew & Modules**: reuse the internal-modules editor and explicit follow mounts to configure crew,
   ammo, power and fuel build data. Positions and follow motion are project previews; they do not
   auto-generate in-game hit boxes.
6. **Review & Export**: read back and check the current ship project, save the .wotproj, or export the ship
   design ZIP. The design package contains the project, water config, check report and optional OBJ; the
   report clearly states `game_runtime_validated=false`. This ZIP is a build handover package and cannot be
   installed directly as a .wotmod.

Each editor's "Done/Apply" commits to the current in-memory project; the toolbar "Save" or Ctrl+S writes the
project file. Cancelling an edit keeps the original data. After saving, reopening still returns to the ship
six-step flow, avoiding inheriting a tank identity or hidden-vehicle fields.

## This Existing-Content Archive

`existing_vehicle` saves the ZBD86 offline single-vehicle package, an exact snapshot of the latest saved
project, a per-resource verification report and checksums.

- 72 files, 38 directories in the package; only the vehicle armor XML and the four-component collision are
  explicitly updated, 67 resources kept byte-for-byte; no new resource paths added.
- Existing water scripts, private components and the existing runtime keep their original bytes. This
  project has no durability or water-parameter overrides.
- The latest coordinates of the commander, gunner and loader and the turret follow binding are fully saved
  in the sidecar project. The game package only carries the fields currently wired; it does not treat editor
  position markers as internal entity collision.
- The new candidate only completes offline replay and resource read-back; it is not installed to the client.
  The previously user-reported game-test-pass is bound separately to the original online package.

In the delivered package, do not place the offline candidate and the current same-vehicle package side by
side in the game directory; merge same-path resources by the single-vehicle integration flow. The current
workspace project and client stay as-is before and after the archive.

## Standalone Package Verification

The release package provides a `--release-check REPORT.json` self-check entry, checking the GUI modules, the
third card, minimal hull import/save/reopen/design export, PACKED XML dependencies and the Python 2.7
compiler. This check is for the local run package acceptance and does not mean the ship has passed game
runtime acceptance. The concrete result is in the JSON report in the delivery directory.
