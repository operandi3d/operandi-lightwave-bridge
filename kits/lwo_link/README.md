# LWO Link

Choose **System → Install Kit…** and open the `.opkit`. Restart Operandi after updating, then enable **LWO Link** under **System → Kits**. On Mac, start in **Kits → LWO Link → Send to Layout**. You can [set up Layout](layout/README.md#enable-send-to-layout) and open [New Layout Scene](#new-layout-scene) from there. For an existing link, [send a saved revision](#update-models-in-a-saved-layout-shot) or try the [open-shot preview](#update-one-prop-in-an-open-layout-shot). Test on copies and keep earlier versions.

This kit adds twelve palettes to **Kits > LWO Link**. It needs an Operandi build with kit Python's `file_meshes`, `file_materials`, `material_get`/`material_set`, `history`, `export_file(items=...)`, `scene_snapshot`, animation queries, LWSC 8 export and object-space MDD export. Operandi's general `operandi.lwFile` command does the material, scene and rig exports. The link buttons (create, import, reconnect, checkpoint, check, send, receive, owners and detach) run this kit's own Python, `lwo_link.link`. The palettes use the host's API 2 file pickers and command buttons. Transfers run only when you click a button.

Sending shot channels from **Review Shot Changes…** back to Layout is paused. Checking a shot, setting owners and receiving from Layout work. Geometry, UVs, weights, morphs and materials transfer now, and **Sync Checkpoint…** and **Import Sampled Rig…** work. A pairing lasts until Stop Sync or until Operandi quits; after a restart, start a fresh observation in Layout.

Materials: receiving updates the settings of the matching Shader Tree layers and keeps their place; a material whose layers no longer line up is refused. Sending copies each surface's node network and smoothing angle into the new revision. A send is refused when Operandi could only approximate the network, when the edit has no LWO3 form (renaming a layer, for example), or when the surface would need a picture the Layout file doesn't have.

- **New Layout Scene…** writes a [new shot with placed models](#new-layout-scene).
- **Create Link…** writes selected meshes into a new LWO3 file. Choose a new filename. Load it into a shot and save that shot if you want to link the scene too.
- **Import or Reconnect…** opens an existing object and an optional matching shot. **Import and Link** adds layers. **Reconnect Selected Link** associates a selected link with a matching copy or attaches the shot. To start from Layout 2025, see [Operandi Checkpoint](layout/README.md#create-a-checkpoint).
- **Send to Layout** adds one new prop to a verified Layout destination. For a linked mesh it shows the connection. The **Window** list distinguishes possible destinations. **Update Layout** and **Revert Layout Update** act on the linked item.
- **Transfer Changes…** can [send several linked objects together](#update-models-in-a-saved-layout-shot) or [update one open prop](#update-one-prop-in-an-open-layout-shot). **Check Changes** reports differences for a saved revision. Enter one or more channel names separated by commas, such as `geometry,uv`. The other names are `weights`, `morphs` and `materials`. Open a saved revision separately in Layout. Receive reads one linked object from disk, so save changes there first.
- **Sync Checkpoint…** pairs the selected link with one [Layout observation](layout/README.md#observe-one-checkpoint). Pair the saved originals first. Check for a newly shared copy, choose a source for each channel and apply the reviewed changes in one undo step.
- **Channel Owners…** shows the selected link's revisions and lets you [assign editing responsibility](#assign-channel-owners) for individual channels.
- **Review Shot Changes…** compares [one original shot item](#review-shot-changes) with a saved Layout revision and lets you choose which edits to keep.
- **Export Source MaterialX…** reads the archived LWO3 material by tag. Choose a new `.mtlx` beside the original object so relative picture references still resolve. Review conversion notes. Unsupported inputs can use stored defaults.
- **Bake Material Channel…** reads the current edited material on one selected mesh. Enter its material tag and UV map. Choose a channel, dimensions, optional island padding and a new PNG file. Supply the image folder if the material reads pictures. **Normal Map** (`channel:normalMap`) writes linear tangent RGB with layer strength. Separate bump height stays out of the map.

Use a complete UV layout without overlap. With **UDIM** at 0 the layout must fit the unit tile. For a multi-tile layout enter a tile number from 1001 to 1999, for example `udim:1012`. Each run writes a single tile at the chosen path. Source images still need individual file paths.

Both material actions leave the link and the scene untouched. The source action never runs plug-ins and never copies pictures. The bake reads only supported Shader Tree inputs. A fallback preview bakes its current values. Neither action replaces files.

**Bake Current Material** runs on a snapshot and shows a progress window. **Cancel** or **Esc** stops it before publication. Typed and scripted `operandi.lwFile action:bake` calls wait for the result unless you specify `background:true`.

For further checkpoints from the current object and shot, choose both new files and press **Use New Checkpoint**. The link checks the pair and retains the channel differences for review. Other links to this shot follow the checked copy, keeping their own pending changes. Use **Receive Changes** to apply the selected object's edits.

Use the modeling pose for links. If a pose or Mesh Stack changes the exported points or faces, the kit stops the transfer so a visible deformation cannot replace your base mesh or hide a pending edit.

Save the native scene to keep the link. Each transfer covers the linked object, including its other layers. Review both copies before using **Resolve Conflicts**. Its buttons explicitly replace changes on the receiving side for the listed channels. That choice applies to one transfer. Changes to topology or incompatible dependencies can still block a transfer. **Detach Selected Link** leaves files on disk.

## Send one new prop to Layout

**Mac Layout 2025.0.5 development preview.** [Enable the companion once](layout/README.md#enable-send-to-layout) and restart when replacing an older plug-in. Select one committed, unparented polygon mesh with zero custom pivot and no rig, morph, deformation, shear or image-dependent surface. Static translation, rotation and positive scale are supported when the exported placement can be verified. A translation-only send uses the initial Layout position and pivot. A rotated or scaled prop uses the verified local model and its nine static Layout transform channels, with zero pivot. Later Update Layout changes the model geometry and UVs while preserving the Layout item's placement and animation. Use New Layout Scene for parented, sheared, mirrored, zero-scale or custom-pivot props, animated source objects, or materials with external images.

This workflow requires a host build with the generic `operandi.tool.ready` query so that a live modeling tool or selection cannot be inadvertently committed by a send.

1. Click **Kits → LWO Link → Send to Layout**. The kit checks local destinations. If Layout is closed, it starts the supported installed application with a new private camera and light scene. If one enabled companion is running, the new prop is added to that scene. With several destinations, choose the intended **Window** and click **Send to Layout** in the panel. A running but unreachable Layout stops the send.
2. Wait for confirmation. The panel identifies the destination, the verified Layout item and its scene copy. The private model and recovery files stay in your home directory under `.operandi-open-layout-v1/direct-v1`. Keep those files even after saving both documents.
3. Animate in Layout, then continue modeling in Operandi. Finish each modeling tool and click **Update Layout**. The existing item receives the new geometry and retains its Layout motion and surface settings. An unchanged send checks the live mesh without publishing another model. Operandi Undo and Redo affect the link without sending automatically.
4. After a deliberate save or restart, choose **Check Connection** in Operandi. The chosen open scene must contain the same item and verified private model. A matching model name alone is insufficient. Then continue using **Update Layout**.

The preview supports one directly linked prop in an Operandi document. A verified untouched default Layout scene selects the first new prop and allows Layout to frame it with the default camera; later modeling updates retain that camera position. Save and reopen an edited empty untitled scene before sending to preserve the existing camera. In a populated scene, select an existing item if Layout has no current selection. A failed or unconfirmed addition retains its evidence. Use **Check Pending Send** to verify the result and finish the link once, or **Cancel Pending Send** before Layout starts. If the original Layout scene changed or Layout restarted, open the verified shot, click **Check Destinations**, review the intended window and click **Check Pending Send**. This reads the existing prop without adding it again; an unexpired or unverified original request stays pending. If the companion reports uncertain recovery, inspect the private recovery copy separately before any further work. Keep the previously saved scene and object files.

If a failed first send changed Layout and you discarded that scene without saving, quit the original Layout process and start a fresh untitled empty scene with the matching companion. Click **Check Destinations**, review or select the fresh Layout window, then click **I Discarded the Failed Layout Scene**. Layout verifies the scene is still untitled and has no object items. After confirmation you can send again. The original recovery files remain available. Use this action only after discarding the failed scene.

## New Layout Scene

Select the polygon meshes to send, plus any cameras and lights to bring along. Parent items come too. Choose **New Shot** in an existing folder, then choose **Send As**. Use a new filename. The kit writes an LWSC 8 scene and a same-name LWO3 object beside it. The scene places each model layer in its local hierarchy. Keep the files together and use the saved paths.

| Send As | When to use it | What goes to Layout |
| --- | --- | --- |
| **Linked base model** | Keep modeling in Operandi | One linked object with one layer per polygon mesh, including mesh parents. Return to the modeling pose and disable any stack rows that change the shape first. |
| **Frozen shape** | Send the visible result at this frame | A snapshot of the evaluated meshes with item motion. The stack, existing links and subsequent shape changes stay in Operandi. |
| **Editable skeleton** | Pose and animate a skinned model in Layout | A linked rest mesh, named weight maps and editable forward-kinematic bones. Select just one skinned mesh in its rest pose. |
| **Baked motion** | Finish animation in Operandi | Scene motion and one object-space MDD per polygon layer, with a JSON list of files and settings. Existing links stay unchanged. |
| **Frame copies** | Render whole frames without loading MD Reader | A separate numbered LWS and LWO3 pair per frame. Each model has the evaluated point positions for that frame. |

1. Press **Check New Scene**. Read the model names, item and layer IDs, frame range, cameras, lights, cache size and warnings. Scroll down to return to the controls. **Cancel Scene Check** clears the review. A check creates no published files.
2. Click **Write New Scene**. A change to the mode, selection, contents or paths can require another check. Existing outputs stop the write. Undo and Redo affect the native links together and leave files on disk.
3. Save your Operandi document. In Layout, load the new scene and check placement, surfaces and camera framing. Set the renderer, environment and passes in Layout. For later edits to a linked model, select only the linked meshes in Operandi and [update the saved shot](#update-models-in-a-saved-layout-shot).

Instances and instancers can lose their relationship or expand into many copies. Send the source meshes or convert the copies to individual meshes first. Watch for conversion warnings about omitted faces, shader inputs, perspective projection and light falloff. Also check lens shifts, subdivision edges, image paths and any animated materials. Keep a copy of the native document with the full setup.

### Pose and key an editable skeleton

Use a connected skeleton of at least two joints with distinct weight maps, linear skinning and at least one positive influence per point. Use stationary mesh and skeleton parents with unit setup scales and zero pivots. The stored binding is used even if the Skin row is hidden. Bones with empty maps remain inactive. Reassign them in Layout or write a new skeleton if you paint those weights later. Joint animation, IK and constraint controls stay in Operandi.

In Layout, select a bone, rotate it on a later frame and make a key. Save the shot, reopen it and verify the pose. If you used Save As, reconnect to that shot before sending a point edit. Send **geometry** alone to retain the saved weights, poses and other channels. Verify the bend in the new copy. Keep point order and topology fixed on a rig.

### Render motion finished in Operandi

Select the intended camera and lights. If you select no camera, the bake includes all cameras. The same rule applies to lights. Stop playback and resolve pending key edits across the document first. Mesh parents get caches too. Point count, ordered faces and polygon types must stay fixed throughout. A cache is limited to 256 MiB per mesh. Shorten the frame range for larger objects.

**For a Mac batch render, choose Frame copies.** Pick a new filename such as `Take.lws` in a fresh folder. Review the number of pairs and total size. With a frame range of 3 to 7 the kit writes `Take-0003.lws` through `Take-0007.lws` with matching numbered objects. Load each scene at its numbered frame. Layout may extend the preview range by one frame. The render range is a single frame. Render only that frame, as the shot still carries the original motion keys. This route needs no plug-in. It holds deformation fixed within each frame. Maps and material settings come from the first frame. Verify normals and shading. There is no subframe deformation blur. Limit each batch to 1,000 frames and 256 MiB of output. Use shorter ranges for larger models.

**For a single scene with separate caches, choose Baked motion.** Use Frame copies on Mac. In a generated test with MD Reader, Mac ScreamerNet 2025.0.5 crashed after writing all three matching frames. Layout also crashed when quitting that test session. Windows ScreamerNet 2025.0.5 rendered the same three frames and exited cleanly. Keep the original package and save any reader setup in a separate shot.

The shot carries item motion. To apply the changing shape, use the companion JSON to match each MDD to its Layout item and layer. In **Object Properties → Primitive → Geometry**, add **MD Reader** and choose the matching file. Set **Apply Cache To** to **Object Space**, **Match-By** to **Point Order**, **Vertex Cache Units** to **1 Meter**, **Up Vector** to **Y-up**, **Frame Offset** to **0**, **Replay Speed** to **100%** and **End Behavior** to **Stop**. Check the first, middle and last frame before rendering. The initial reader setting can be World Space, which places a parented object incorrectly.

## Update one prop in an open Layout shot

**Mac preview for Layout 2025.0.5.** Work in a disposable local folder and keep the originals. Use saved revisions on Windows. The connection works on one computer under one login. There is no automatic sending.

1. **First use**. Follow the [companion setup](layout/README.md#enable-send-to-layout). For a new ordinary prop, the [direct workflow](#send-one-new-prop-to-layout) links it automatically. For a previously saved link use a saved LWSC 8 scene and its linked LWO3 in the same local folder. Stop **Sync Checkpoint** for the shot. After Save As, reconnect an older saved link to the matching saved files.
2. **Connect a previously saved prop**. In Layout select it and run **Operandi Connect**. Select the corresponding linked mesh in Operandi and choose **Send to Layout**. A single matching window appears automatically. Verify the shot path, object and item. If the panel was already open, click **Check Connection**. With multiple matches, choose the **Window** code shown by **Operandi Connect** and click **Check Connection**.
3. Move points, edit values in existing UV maps, or make a compatible face edit such as a bevel. Finish the active tool. Leave exactly one item selected in Layout. Click **Update Layout** in Operandi. The command targets the prop you connected, even if you selected another item in Layout afterward. Wait for confirmation before saving or editing either document. An early save keeps the preceding link. Repeat **Update Layout** after each edit.
4. Inspect the shape, UV seams, surfaces and the prop's motion in the open shot. Check any Layout edits you had in progress. Save the documents when ready. Keep the reported verified shot copy and the matching object. Run **Operandi Connect** and **Check Connection** again if you reopen or switch shots or the connection is lost.

The target must be an unrigged mesh in a single LWO3 layer with one use in the shot. Ordinary faces, uniform SubDs and uniform Catmull-Clark polygons are supported, including switching the entire mesh between these types. Mixed polygon types and custom Layout adaptive subdivision levels require a saved revision. Keep the layer, its pivot, the names of the UV maps and the same set of assigned surfaces. You can reassign faces among those surfaces. Layout supplies the surface settings. Save your Layout work before switching to a [saved revision](#update-models-in-a-saved-layout-shot). Use that workflow where supported if the check blocks a rig, morph, cache, unsupported subdivision settings, mesh data or plug-in, instancing, dynamics, or a conflicting edit.

Each successful update makes two pairs beside your shot. The verified shot and object use a new `-op-` suffix. The recovery pair adds `-before`. The Layout window keeps its name, and the item ID stays the same. The item label may follow the new object filename. Keep these files. The current shot, earlier saves and Undo history may refer to them. Texture images and unrelated items remain external. Save edits to other objects separately.

If you add more animation after updating, save the Layout scene before leaving. On reopening, check the connection again. If your saved scene now differs from the verified copy, use **Import or Reconnect… → Reconnect Selected Link** with the current shot and matching object, then check the connection. A new window or a change of connection requires a fresh check. With several links in one shot, use a build that can update their tags together and keep component selections. Older builds will offer a saved revision instead.

If a connection check finds no active match, make sure Layout is idle. On a busy Mac, bring the intended Layout window into view and try **Check Connection** again.

If a result is **unconfirmed**, click **Check Last Update**. Leave both apps idle and keep one item selected in Layout. Operandi checks the live mesh against the verified copy before moving the link. A repeat send with no local changes also checks the open prop. If you reconnected to the updated prop, click **Check Connection**, review the window code and both paths, then click **Check Last Update** again. Keep only the intended window connected during recovery. A new connection with an older saved scene requires a matching live shot snapshot.

**Cancel Pending Update** stops an unclaimed request. If the update may have started, check the result first. If verification or recovery fails, stop and inspect the reported `-before.lws` and its matching `-before.lwo` separately. Keep all copies beside the source files. If the companion stopped without a result and you have verified that the unchanged original is open, reconnect to that prop in Layout. After the original request expires, **Cancel Pending Update** can clear it only when the previous writer has stopped and the original passes a fresh check. This never reverses a model replacement. If the files differ, make a fresh link on a separate work copy. Never delete a pending request by hand.

**Revert Layout Update** sends the preceding shape and UVs back to the connected item while keeping the current Layout surfaces. It applies to the last verified update in this Operandi session and requires you to undo any newer, unsent model edits in Operandi first. Your model edits stay in Operandi and **Update Layout** can send them again. Operandi Undo changes the native link and has no effect on the open Layout prop. Use Redo to restore the verified link before sending more edits.

## Update models in a saved Layout shot

Suppose a character and a hat have separate links. Attach both to the same saved shot with **Reconnect Selected Link**. When you send a new character, the hat link in that Operandi document follows the new shot. Sending the hat later keeps the revised character. You can also send both together.

1. **Save the shot and any edited objects in Layout.** Changes still in memory in Layout cannot reach the copy. Stop Sync if any link in the shot is paired. After Save As, select one linked object and use **Reconnect Selected Link** with the new shot. The other links in that document follow it if their object paths, item IDs and layer numbers still match. A missing or changed reference stops the switch for everyone.
2. Select an original linked mesh from each object to send. Each link covers all its layers. Open **Transfer Changes…** and click **Check Changes**. Read the source shot path, object paths, Layout item IDs and layer numbers, and the pending changes. Objects marked **Keep** will follow the new shot with their edits still pending.
3. Choose the action below. A group send or model update needs a fresh check. If you change the selection, models or saved files, check again. **Cancel Model Check** discards the review.
4. Open the reported new `.lws` separately in Layout. Compare a rest frame and an animated frame. Check the surface assignments, UV seams, lights, camera and any rigged items before continuing in that copy.
5. Save the Operandi document. One Undo restores the previous links together and Redo advances them again. Both versions of the shot and the objects stay on disk. Keep the earlier files, as unchanged models can still use them.

| What changed in Operandi | Which button to use |
| --- | --- |
| Moved points with the same faces | **Send to New Revision** with `geometry`. Enter a comma-separated list to also send other compatible channels. Resolve conflicts one object at a time. |
| Assigned existing faces to different surfaces | **Send Surface Assignments**. Only the face assignments change. Point moves and shader edits remain pending. |
| Added or removed geometry on a simple prop, split faces or changed polygon type | **Send Model Changes**. Check the point and face counts. This sends geometry on all selected links, including assignments and the UVs needed by rebuilt layers. |

**Check Changes** names maps that differ, including a UV, weight or morph map present in only one file. It also flags color, custom normal and part records that differ. These records stay with the Layout model. Re-encoding a color or normal map can cause a warning even if its appearance is unchanged. Edge creases stay in Operandi, so check the silhouette in Layout.

When the exporter would replace a procedural texture with a flat value or drop a shader input, the kit blocks sending materials and reports the reason. You can still send geometry alone and keep both versions of the shader for review.

The last two buttons ignore the Channels field. Both use the existing Layout surface names and keep the Layout shaders, textures and clip table. Keep at least one face assigned to every previously used surface and use the same set of names. Geometry ownership also covers face assignments.

Changing point counts or faces requires the saved shot, the same layers and pivots, and matching UV map names. Use a plain mesh in its modeling pose. A rebuilt layer with weights, morphs, custom normals, colors, part tags or other data tied to the original mesh can block the send. The kit checks uses of the layer for bones, morph targets, caches and unsupported mesh plug-ins. A conflict or failed check stops the whole send. Keep the existing link and resolve the reported issue before trying again.

Each edited object gets a new `-op-` copy. The new shot keeps the original records, changing the paths of every matching top-level load of those objects. The currently open Layout scene stays as it was. A point edit on an existing rig still needs a pose check because the same weights and morph offsets may look different on the new shape.

## Save Scene Copy…

Open the original Layout 2025 shot through **File > Open**. Select the original items whose local position, rotation, scale or pivot position you edited. In **Save Scene Copy…**, choose that unchanged shot, choose a new `.lws` filename in the same folder and click **Save Selected Transforms**. Open the new copy separately in Layout.

This action keeps the original object references and leaves material, rig and plug-in data in the shot. It does not send mesh edits or change your links. Original item IDs survive native save and reopen. A duplicate, a remapped import, a changed source or a pending unkeyed animation edit can prevent the copy. Apply or discard pending edits first. Move a supported tangent curve as a whole to keep its handles. Linear or stepped spans can also be retimed individually. The command refuses unsupported curve changes and existing output files. If no selected transforms changed it writes nothing.

For a supported LWSC 8 skeleton, select original joints to transfer forward kinematic motion and setup positions or directions. Select the original mesh to transfer its object morph strength or amount keys, or to edit a supported single-map Morph Mixer channel. Use **Save Selected Rig Edits** in the same panel or run `operandi.lwFile action:rigCopy shot:{original.lws} file:{edited.lws}`. The copy keeps ordinary object transforms and the referenced objects intact. Keep original mesh data, weight bindings and deformer order unchanged. IK-driven joints stay under Layout control. Check interpolation, the setup pose and evaluated points in the new shot before adopting it.

## Review Shot Changes…

1. Open a Layout 2025 LWSC 8 scene with **File > Open…**. Keep the original, its objects and all later copies. Save the native document to retain channel history. You can reopen it before continuing.
2. In Layout, save shot edits to a separate copy beside the original, keeping object references intact. In Operandi, leave Setup, apply or discard pending edits and select one original item. In **Review Shot Changes…**, choose the latest **Saved Shot** and click **Check Shot Changes**. Sending from this panel is paused. For modeling revisions use **Transfer Changes…**.
3. Read the owner, revision and change for each group. Leave **From Operandi** empty and enter the groups to receive in **From Layout**. Separate names with commas. Choose each group once. Leave a group out to defer it.
4. Click **Apply Selected**. If both sides edited a group, or a non-owner edited it, put its name under the version to keep and click **Resolve Conflicts and Apply** instead. A choice applies once. Each check clears earlier choices. Repeat the check after a failed attempt.
5. Save your native document. A receive updates the selected original in Operandi. Undo restores the previous native channels, owners and revisions together. All shot files stay on disk.

| Group | Controls |
| --- | --- |
| `transforms` | Static local position, rotation, scale and supported pivot position on ordinary items |
| `rig` | FK setup position and direction, static FK pose and object morph setup strength |
| `animation` | Existing keyed transform and FK curves, object morph amount keys and supported Morph Mixer keys |

To set ownership, check the shot, then enter the group names in **Channels to Assign**. Choose **Set Operandi as Owner**, **Set Layout as Owner** or **Allow Either App**. The change is undoable and leaves pending edits for another check. With an older native document that lacks these baselines, first check the unchanged original and assign an owner.

Keep hierarchy, controllers, plug-in data, object files, frame rate and track assignments intact. Use **Save Scene Copy…** for supported new tracks, then reopen the result. For a keyed position keep its pivot fixed. Driven joint controls stay in Layout. Rig transfers require the original mesh, maps and deformers. Some source changes, including unsupported tangents or unrelated opaque records, require opening a fresh shot. This review is separate from the five object channels and from **Sync Checkpoint…**.

Typed commands use the same checks. Run `lwo_link.link action:shotCheck shot:{C:/Shots/Take.lws}` before `lwo_link.link action:shotApply shot:{C:/Shots/Take.lws} receive:animation`. Use `shotResolve` for a reviewed conflict. Ownership actions are `shotOwnOperandi`, `shotOwnLayout` and `shotShare`, with the same `shot` and a `channels` list.

## Import Sampled Rig…

An opened LWSC 8 shot can reconstruct a straight two-link heading IK chain with a full-time position goal or a root bone targeting a null with heading and pitch. The solver is approximate. Keep the goal on the positive X side in the heading plane and ahead of the chain in file space. Move or key the original goal or target, then select it and use **Save Selected Transforms** to create a new shot copy. Joint edits on these chains remain blocked. You can bake the native solve with `operandi.rig.bake` on a selected joint.

For unsupported motion, use [Operandi Sample Rig](layout/README.md#sample-a-skeleton) to capture the solved joints for one mesh. In **Import Sampled Rig…**, choose the new shot in **Shot Copy**, its adjacent JSON in **Skeleton Samples**, and click **Import Sampled Rig**. The command `lwo_link.link action:sampledRig shot:{C:/Shots/Rig.lws} file:{C:/Shots/Rig.json}` does the same. This adds the shot as a new assembly in one undo step, keeping your selection. Paths in this example stand for the generated pair. A nearby JSON file has no effect on ordinary scene opening.

The import checks the shot and referenced object digests, frame range, rate, bone identities, hierarchy and rest data before creating keys. Changes during staging cancel the import. Each recorded bone receives local position, heading, pitch, bank and scale at each whole frame. Between frames, keys interpolate linearly through the nearest equivalent angles. Rotations over half a turn per frame, subframes, unsupported deformers and animated mesh space can differ. Preserve the original shot and its object files. A sampled assembly cannot overwrite the original controls.

## Assign channel owners

Select an original linked mesh and open **Channel Owners…**. Click **Show Channel Owners** to see the selected link and all five channel revisions. A shared channel allows either app to propose a change. Simultaneous changes still require review.

1. List just the channels to assign, for example `geometry,uv`. Click **Set Operandi as Owner**. To leave surfaces under Layout's control, enter `materials` and click **Set Layout as Owner**. Use **Allow Either App** to share the listed channels again. If this link is paired, click **Stop Sync** first.
2. Save the native scene. Each change to the owner or accepted contents advances that channel's revision. Unchanged channels keep their revisions. A new checkpoint by itself leaves all channel revisions unchanged. On an older link, each channel starts at the existing link revision. Showing owners leaves the old link untouched.
3. If the other app edits an owned channel, review the conflict even when only one side changed. Choose the version to keep with the explicit conflict buttons in **Transfer Changes…** or **Sync Checkpoint…**. This resolves that edit once and preserves the owner.

Owner changes affect all layers of the selected link and are undoable. They never change the object or shot. Older Operandi builds may reject a link saved with channel metadata. Keep an earlier native copy if you need to return to those builds.

## Review a shared checkpoint

1. Work in a trusted local folder. Import or reconnect both original files, then select the original linked mesh. Receive any pending edits from the saved object before pairing.
2. Follow [Observe one checkpoint](layout/README.md#observe-one-checkpoint). In **Sync Checkpoint…**, choose the new `.lwobs` file beside the saved shot and click **Pair Selected Link**. Each new pairing clears the previous channel choices. Only one observation can be paired at a time.
3. Keep **Sync Checkpoint…** open on the paired tab with the linked mesh selected. After you share the checkpoint from Layout, a notice appears here. While waiting, the visible panel checks only the small observation records, at most once per second. Click **Check for Updates** to validate the original files and both copies and see which channels changed on each side. You can click it without waiting for the notice. Repeat this check after any edits.
4. Name only the channels you want to transfer. For example, put `uv` in **From Operandi** and `materials` in **From Layout**. Leave the unused side empty. Click **Apply Selected**. For a conflict, put that channel only under the version to keep, then use **Resolve Conflicts and Apply**. The choice applies once. Unselected changes remain pending in **Transfer Changes…**.
5. Save the native scene under a new name. Receiving links to the fresh checkpoint. Other links to the same shot follow the revision. Sending any channel creates a further object and shot with matching `-op-` names. Open the reported shot separately in Layout to inspect the result. Keep the original and all companion files together.

**Undo Paired Transfer** restores the exact previous native scene and link while that transfer is still the latest unchanged history step. Ordinary Undo and Redo remain available. No undo removes published copies or changes the open Layout scene. **Stop Sync** releases the observation and its special undo receipt.

For the next edit, click **Stop Sync** and open the newly linked shot separately in Layout. Keep the current linked mesh in Operandi. Start another observation on the new pair and choose its new `.lwobs` file. To try a different resolution after undoing, return to the restored link and open its matching shot. After a crash or restart, reopen a known native save and pair a fresh observation. Never reuse an old acknowledgement.
