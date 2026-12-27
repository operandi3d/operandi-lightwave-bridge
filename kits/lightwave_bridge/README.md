# LightWave Bridge

Model in Operandi and render in LightWave Layout 2025. Select meshes and
click **Send to Layout**. Each mesh shows up in Layout as its own item,
with its materials. Keep modeling: about a second after each edit, undo
or redo, Layout reloads the changed meshes into the same items, which
keep their motion and settings. Adding or deleting geometry is fine.

Needs an Operandi build with `operandi.export_file(items=...)` and
`operandi.history()` (Operandi PR 1583). The progress window and writing
only the edited meshes use `operandi.progress` and `operandi.on`
(Operandi builds from 2026-12-24); without them the bridge works as
before.

## Set up (once)

1. **Operandi:** run `operandi.kit.install path:{this folder}`, then turn
   on **LightWave Bridge** under **System > Kits**.
2. **Layout:** open **Utilities > Command Input** and run
   `AddPlugins {this folder}/layout/OperandiBridge.py`.
   Keep `operandi_pulse.py` next to it.

## Each Layout session

In Layout, open **Utilities > Command Input** and run
`Generic_OperandiBridge`. The status line says "Operandi Bridge is on".

## Use

- **Kits > LightWave Bridge > Send to Layout** sends the selected meshes.
  Sending a mesh again updates it in place; it is never added twice.
- **Update Layout as I Model** (in the LightWave Bridge panel, on by
  default) keeps Layout up to date. Turn it off and use **Update Layout**
  to update by hand. **Reload All in Layout** reloads every sent mesh.
- If Layout hasn't taken a request after five seconds, and isn't busy
  loading an earlier one, the panel says so: turn the bridge on in Layout
  as above.

## Big models

- While meshes are written, Operandi shows a progress window naming the
  mesh being written ("Writing Body (2 of 5)"). Writing one mesh is a
  single export that can't say how far along it is, so the bar moves one
  mesh at a time, and **Cancel** stops before the next mesh. What was
  already written still goes to Layout.
- While Layout loads, the panel says what it is loading, its size and how
  long it has been at it. Layout can't report how far along a load is,
  so there is no bar for that part, and it can't be cancelled from
  Operandi. When it's done, the panel says how long it took.
- Only meshes edited since they were last written are exported again
  (with Operandi's change events; older builds export and compare every
  sent mesh). Moving a parent counts for the meshes under it, and a
  material change counts for every sent mesh.
- Meshes are written without forcing each file onto the disk first
  (`export_file(sync=False)`), which took most of the time of a big send.
  Each file still replaces the old one whole. A power cut right after a
  send may lose a file; the next send or update writes it again. New
  meshes get their link tags in one undo step. Operandi builds without
  these features still work, more slowly.
- **Update Layout as I Model** waits while Layout is still loading, then
  sends the latest edits in one go. With very big meshes, each update
  still freezes Operandi while it writes, so you may prefer to turn it
  off and click **Update Layout** when you want Layout to catch up.

Objects are saved as LWO3 in the project's `exports/LightWave/<scene>`
folder, or in `Documents/Operandi LightWave/<scene>` outside a project.
Layout loads them from there, so save the Layout scene as usual.

## How it works

Operandi writes a small request file into `~/.operandi/lightwave-bridge/inbox`;
the Layout plug-in checks that folder a few times a second, loads or
reloads the objects (`LoadObject`, or `ReplaceWithObject` on each item
that uses the file) and answers in `outbox`. Set
`OPERANDI_LIGHTWAVE_BRIDGE` in both apps to use another folder.

Only Operandi → Layout for now. Changes made in Layout are not sent back.
Tested on Layout 2025.0.5 for Mac.
