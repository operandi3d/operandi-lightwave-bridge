# LightWave Bridge

Model in Operandi and render in LightWave Layout 2025. Select meshes and
click **Send to Layout**. Each mesh shows up in Layout as its own item,
with its materials. Keep modeling: about a second after each edit, undo
or redo, Layout reloads the changed meshes into the same items, which
keep their motion and settings. Adding or deleting geometry is fine.

Needs an Operandi build with `operandi.export_file(items=...)` and
`operandi.history()` (Operandi PR 1583).

## Set up (once)

1. **Operandi:** run `operandi.kit.install path:{this folder}`, then turn
   on **LightWave Bridge** under **System > Kits**.
2. **Layout:** open **Utilities > Command Input** and run
   `AddPlugins {this folder}/layout/OperandiBridge.py`.
   Keep `operandi_pulse.py` next to it.

## Each Layout session

In Layout, open **Utilities > Command Input** and run `Generic_OperandiBridge`
(or choose **Operandi Bridge** from **Utilities > Additional**). The
status line says "Operandi Bridge is on".

## Use

- **Kits > LightWave Bridge > Send to Layout** sends the selected meshes.
  Sending a mesh again updates it in place; it is never added twice.
- **Update Layout as I Model** (in the LightWave Bridge panel, on by
  default) keeps Layout up to date. Turn it off and use **Update Layout**
  to update by hand. **Reload All in Layout** reloads every sent mesh.
- If Layout doesn't answer within five seconds, the panel says so: turn
  the bridge on in Layout as above.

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
