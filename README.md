# Operandi LightWave Bridge

Exchange objects and scene changes between [Operandi](https://github.com/operandi3d/operandi) and LightWave 3D 2025. The LWO Link kit adds twelve panels in Operandi. Layout companions receive new props, update open props, create checkpoints, report changes and sample joint motion.

**Development preview.** The kit needs an Operandi build with LightWave file support and the [kit Python APIs](https://github.com/operandi3d/operandi/pull/1583), LWSC 8 scene export and object-space MDD export. The link, shot revisions and skeleton transfer live in the kit.

The direct-send preview also requires the generic read-only `operandi.tool.ready` query. Until that host query is available, live send commands refuse safely. The saved-revision tools remain available.

## Get started

For a packaged preview, choose **System → Install Kit…** and open the `.opkit`. Restart Operandi after updating a previous install. For a source install, run `operandi.kit.openFolder` to locate the Kits folder. Copy [kits/lwo_link](kits/lwo_link) there as a folder, keeping `kit.toml` directly inside `lwo_link`. Restart Operandi and turn on **LWO Link** under **System → Kits**.

### Start with a model in Operandi

On macOS with Layout 2025.0.5, try [Send to Layout](kits/lwo_link/README.md#send-one-new-prop-to-layout) for a new polygon prop, including uniform SubDs and Catmull-Clark meshes. Set up the companion once. Select the mesh in Operandi and click **Kits → LWO Link → Send to Layout**. An authenticated, unambiguous running destination can receive the new prop directly. After confirmation, **Update Layout** reuses the same item.

Static translation, rotation and positive scale are supported for a single ordinary prop. For assemblies, shear, custom pivots, mirrored or zero scale, skeletons or motion, use New Layout Scene.

1. Select your meshes and any cameras or lights you want. Choose **Kits → LWO Link → New Layout Scene…**. Pick a new `.lws` and choose **Linked base model**. [Check the other modes](kits/lwo_link/README.md#new-layout-scene) for a frozen shape, an editable skeleton or motion finished in Operandi. For a Mac batch render, use **Frame copies** to avoid the [MD Reader exit crash](kits/lwo_link/README.md#render-motion-finished-in-operandi).
2. Click **Check New Scene**. Review the layers, placement parents, conversion notes and output paths, then **Write New Scene**. Save the Operandi document. Open the new shot in Layout.
3. For an [open prop on Mac](#try-update-layout-on-an-open-shot), follow the steps below. For a saved revision, save the Layout shot and any changed objects. After Save As, use **Import or Reconnect… → Reconnect Selected Link** with the new shot. In Operandi select just the linked meshes. Use **Transfer Changes… → Check Changes** and [send the model edits](kits/lwo_link/README.md#update-models-in-a-saved-layout-shot). Open the resulting shot separately in Layout.

For several independent object files, use **Create Link…** once per object. Load and place them in Layout, save one shot and reconnect each link to that shot.

### Try Update Layout on an open shot

Live updates are an experimental preview for macOS with Layout 2025.0.5. Try it on disposable work copies. Use saved revisions on Windows.

1. **Once per installation** follow the [companion setup](kits/lwo_link/layout/README.md#enable-send-to-layout). Restart Layout after updating an older companion.
2. A prop sent directly has its connection already. For an older saved link, select the prop in Layout and run **Operandi Connect**, then select its linked mesh in Operandi and choose **Send to Layout**. Check the displayed shot and prop. Use **Check Connection** after reopening or switching scenes.
3. **After each edit** finish the tool and click **Update Layout**. Wait for confirmation before saving or editing again.

Use the [artist walkthrough](kits/lwo_link/README.md#update-one-prop-in-an-open-layout-shot) for supported edits, backups and recovery. Sending from **Review Shot Changes…** remains paused.

### Start with an existing Layout shot

1. In Layout 2025.0.5, use **Add Plug-ins** to register [OperandiCheckpoint.py](kits/lwo_link/layout/OperandiCheckpoint.py). Work on copies of a saved LWO3 object and its shot. Select one mesh and run **Operandi Checkpoint**.
2. Choose **Kits → LWO Link → Import or Reconnect** in Operandi. Select the new object and shot with the same checkpoint ID. Click **Import and Link**, then save the native scene.
3. For a later revision, select the linked mesh, choose the new pair and click **Use New Checkpoint**. In **Transfer Changes**, check the differences and choose which channels to receive or send.

A saved revision opens separately in Layout. Keep the previous files until you have verified the result. Operandi Undo leaves published files on disk. Live observation prompts you to review changes before applying them.

## Guides

- [Operandi panels and supported transfers](kits/lwo_link/README.md) covers geometry, UVs, weights, morphs, materials, scene copies, sampled rigs and conflict resolution.
- [Layout companion setup](kits/lwo_link/layout/README.md) explains how to connect an open prop, create checkpoints, observe a saved link and capture evaluated joints.

## Test the kit and companion scripts

From the repository root, run the following with Python 3. The tests use a simulated Layout SDK and temporary files.

```sh
python3 -B -m unittest discover -s tests
```

Set `OPERANDI_MCP` to the absolute path of a Python-enabled `operandi-mcp` with the kit hooks and LWSC 8 and MDD export to include the native tests. They check model revisions, parented placement, rest weights and posed geometry, cached deformation, pending edits, failure recovery, undo, redo and reopening native scenes. Python 3.11 or later also runs the panel manifest test.

## License

[GNU GPL version 3 or later](LICENSE)
