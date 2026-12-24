# Operandi LightWave Bridge

Exchange objects and scene changes between [Operandi](https://github.com/operandi3d/operandi) and LightWave 3D 2025.

**Start here:** the [LightWave Bridge](kits/lightwave_bridge/README.md) kit sends meshes to Layout and keeps them up to date as you model.

The older LWO Link kit adds ten panels in Operandi. Three companion scripts in Layout create checkpoints, report changes and sample joint motion.

**Development preview.** The kit requires an Operandi build with the matching `operandi.lwoLink` commands. Installing the kit alone cannot add format support to an older build. The Rust readers, writers, scene evaluation, MDD playback and host commands belong in Operandi.

## Get started

1. In Operandi, run `operandi.kit.openFolder` to locate the Kits folder. Copy [kits/lwo_link](kits/lwo_link) there as a folder, keeping `kit.toml` directly inside `lwo_link`. Restart Operandi and turn on **LWO Link** under **System → Kits**.
2. In Layout 2025.0.5, use **Add Plug-ins** to register [OperandiCheckpoint.py](kits/lwo_link/layout/OperandiCheckpoint.py). Work on copies of a saved LWO3 object and its shot. Select one mesh and run **Operandi Checkpoint**.
3. Choose **Kits → LWO Link → Import or Reconnect** in Operandi. Select the new object and shot with the same checkpoint ID. Click **Import and Link**, then save the native scene.
4. For a later revision, select the linked mesh, choose the new pair and click **Use New Checkpoint**. In **Transfer Changes**, check the differences and choose which channels to receive or send.

Each send writes a new revision. Open it separately in Layout and keep the previous files until you have verified the result. Operandi Undo leaves the files on disk. Live observation prompts you to review changes before applying them.

## Guides

- [Operandi panels and supported transfers](kits/lwo_link/README.md) covers geometry, UVs, weights, morphs, materials, scene copies, sampled rigs and conflict resolution.
- [Layout companion setup](kits/lwo_link/layout/README.md) explains how to create checkpoints, observe a saved link and capture evaluated joints.

## Test the companion scripts

From the repository root, run the following with Python 3. The tests use a simulated Layout SDK and temporary files.

```sh
python -B -m unittest discover -s tests
```

## License

[GNU GPL version 3 or later](LICENSE)
