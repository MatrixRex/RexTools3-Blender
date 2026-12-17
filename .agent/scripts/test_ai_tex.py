"""AI Texturing checks. Run in the test Blender:

    python .agent/scripts/blender_test.py run .agent/scripts/test_ai_tex.py --timeout 600

Thundercloud is replaced by a fake that answers with a tinted copy of the render the job will send (built on the
main thread beforehand: the worker thread must not touch bpy). A real 3D Viewport area is used when the test
Blender has one, otherwise the region / rv3d are faked (reported as SKIP / FAKE lines).
"""

import contextlib
import importlib
import os
import tempfile
import time
from types import SimpleNamespace

import numpy as np
import bpy
from mathutils import Matrix, Vector

A = ADDON.__name__


def mod(name):
    return importlib.import_module(f"{A}.{name}")


lay = mod("core.ai_tex_layers")
nodes = mod("core.ai_tex_nodes")
cap = mod("core.ai_tex_capture")
job = mod("core.ai_tex_job")
vc = mod("core.view_capture")
raster = mod("core.mesh_raster")
edit_layer = mod("core.edit_layer")
prompts = mod("core.ai_tex_prompt")

SENT = {}
ANSWER = {"png": None}


def fake_edit_image(prompt, image_png, references=(), image_model="", quality=""):
    SENT.update(prompt=prompt, image=image_png, refs=list(references), image_model=image_model,
                quality=quality)
    return ANSWER["png"]


def check(cond, msg):
    assert cond, msg
    print("PASS", msg)


def build_scene():
    bpy.ops.mesh.primitive_uv_sphere_add(radius=1.0, segments=32, ring_count=16)
    obj = bpy.context.active_object
    obj.name = "AIT_Sphere"
    img = bpy.data.images.new("AIT_Base", 512, 512, alpha=False)
    yy, xx = np.mgrid[0:512, 0:512].astype(np.float32) / 511.0
    px = np.stack([xx, yy, 0.5 * np.ones_like(xx), np.ones_like(xx)], -1)
    img.pixels.foreach_set(px.ravel())
    img.update()
    mat = bpy.data.materials.new("AIT_Mat")
    mat.use_nodes = True
    nt = mat.node_tree
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.name = "AIT_BaseTex"
    tex.image = img
    bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.nodes.active = tex
    obj.data.materials.append(mat)
    for o in bpy.context.view_layer.objects:
        o.select_set(o == obj)
    bpy.context.view_layer.objects.active = obj
    return obj, mat, img, tex


def base_link_node(mat):
    bsdf = next(n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    links = bsdf.inputs["Base Color"].links
    return links[0].from_node if links else None


def arm(obj, uid, tint=(1.0, 0.3, 0.3)):
    """Fake answer for the layer: the render the job will send, tinted."""
    found = lay.find(uid)
    view = cap.view_for(found[1].camera)
    render, flat = cap.render_solid(obj, view, lay.layers_below(obj, uid))
    out = flat.copy()
    out[..., :3] = np.clip(out[..., :3] * np.array(tint, np.float32), 0, 1)
    ANSWER["png"] = vc.png_bytes(out)


def pump(timeout=120):
    end = time.time() + timeout
    while job.JOBS and time.time() < end:
        job._poll()
        time.sleep(0.05)
    check(not job.JOBS, "jobs finished")


def run_job(obj, uid, tint=(1.0, 0.3, 0.3)):
    arm(obj, uid, tint)
    job.start(bpy.context, obj, uid)
    check(uid in job.JOBS, "job registered")
    pump()


def fake_view(persp, w=800, h=600):
    far, near = 100.0, 0.01
    if persp:
        f = 4.0
        wm = Matrix(((f, 0, 0.1, 0), (0, f * w / h, -0.05, 0),
                     (0, 0, -(far + near) / (far - near), -2 * far * near / (far - near)), (0, 0, -1, 0)))
    else:
        a = 0.3
        wm = Matrix(((a, 0, 0, 0.1), (0, a * w / h, 0, -0.05),
                     (0, 0, -2 / (far - near), -(far + near) / (far - near)), (0, 0, 0, 1)))
    q = Vector((4, -6, 3)).to_track_quat('Z', 'Y')  # camera looks down -Z: +Z points back at the eye
    cam = q.to_matrix().to_4x4()
    cam.translation = Vector((4, -6, 3))
    rv3d = SimpleNamespace(window_matrix=wm, view_matrix=cam.inverted(), is_perspective=persp,
                           view_perspective='PERSP' if persp else 'ORTHO')
    return SimpleNamespace(width=w, height=h), rv3d, SimpleNamespace(clip_start=near, clip_end=far), wm


def test_camera_fit(obj):
    for persp in (True, False):
        region, rv3d, space, wm = fake_view(persp)
        cam = cap.make_camera(bpy.context.scene, f"AIT_FitCam_{persp}")
        cap.fit_square_to_view(cam, region, rv3d, space, bpy.context.scene)
        view = cap.view_for(cam)
        corners = np.array([obj.matrix_world @ Vector(c) for c in obj.bound_box], np.float64)
        xy, _ = raster.project(view, corners)
        w, h = region.width, region.height
        s = min(w, h)
        err = 0.0
        for p, got in zip(corners, xy):
            clip = np.array(wm) @ np.array(rv3d.view_matrix) @ np.append(p, 1.0)
            px = (clip[:2] / clip[3] * 0.5 + 0.5) * (w, h)
            want = (px - ((w - s) / 2, (h - s) / 2)) * (cap.SIZE / s)
            err = max(err, float(np.abs(want - got).max()))
        check(err < 1.0, f"camera fit {'persp' if persp else 'ortho'} max error {err:.4f} px")
        bpy.data.objects.remove(cam)


def real_viewport():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                region = next(r for r in area.regions if r.type == 'WINDOW')
                return dict(window=win, area=area, region=region)
    return None


def run():
    scene = bpy.context.scene
    obj, mat, base, base_tex = build_scene()
    job.tc.generate_edit = fake_edit_image
    s = scene.rex_ai_tex_settings
    s.mask_resolution = '1024'
    s.prompt = "mossy stone"

    # 1. registration
    check(hasattr(bpy.types.Object, "rex_ai_tex"), "Object.rex_ai_tex registered")
    check(hasattr(bpy.types.Scene, "rex_ai_tex_settings"), "Scene.rex_ai_tex_settings registered")
    for name in ("generate", "regenerate", "delete_layer", "move_layer", "reproject", "bake", "paint_mask",
                 "paint_done", "reset_mask", "view_layer", "view_restore"):
        check(hasattr(bpy.ops.rextools3, f"ai_tex_{name}"), f"operator ai_tex_{name}")
    panel = bpy.types.VIEW3D_PT_rextools3_ai_texturing
    check(panel.bl_category == "AI Texturing" and not getattr(panel, "bl_parent_id", ""),
          "panel is top level in its own tab")
    check(hasattr(bpy.types, "REXTOOLS3_UL_ai_tex_layers"), "UIList registered")

    # 2. camera fit
    test_camera_fit(obj)

    # 3. generate (real operator when a viewport exists, else a fitted fake camera)
    vp = real_viewport()
    if vp is not None:
        arm_cam = None
        ANSWER["png"] = vc.png_bytes(np.full((64, 64, 4), 0.4, np.float32))
        with bpy.context.temp_override(**vp):
            check(bpy.ops.rextools3.ai_tex_generate() == {'FINISHED'}, "generate operator ran in a real viewport")
        uid = obj.rex_ai_tex.layers[0].uid
        pump()
    else:
        print("FAKE no 3D viewport area: layer made from a fitted fake camera")
        region, rv3d, space, _ = fake_view(True)
        cam = cap.make_camera(scene, "AITex_Cam_AIT_Sphere_1")
        cap.fit_square_to_view(cam, region, rv3d, space, scene)
        uid = lay.add_layer(obj, cam, 1024)
        run_job(obj, uid)
    found = lay.find(uid)
    layer = found[1]
    check(layer.status == 'READY', f"layer READY ({layer.message})")
    check(len(layer.results) == 1 and layer.results[0].image is not None, "result image stored")
    check(layer.results[0].image.name == f"AITex_Res_{uid}_AIT_Base", "result image name")
    check(prompts.PROMPT in SENT["prompt"] and "mossy stone" in SENT["prompt"], "prompt composed")
    check(SENT["refs"] == [], "no reference sent")
    check(base_link_node(mat).name == f"AITex_Mix_{uid}", "Base Color fed by the AITex mix")
    check(vc.base_color_image(mat) == base, "base_color_image still the original")
    res_px = vc.image_to_array(layer.results[0].image)
    check(res_px[..., 3].sum() > 100, "result has projected texels")
    check(layer.view_image is not None and layer.view_image.size[0] == cap.SIZE, "aligned answer stored")
    check(abs(sum(layer.view_pm)) > 0, "view snapshot stored")
    v2 = cap.view_from_snapshot(layer)
    v1 = cap.view_for(layer.camera)
    check(np.abs(v1["pm"] - v2["pm"]).max() < 1e-4 * max(1.0, np.abs(v1["pm"]).max()), "snapshot matches camera")

    # 4. mask composite + opacity
    mask = layer.mask
    mp = vc.image_to_array(mask)
    check(mp[..., :3].min() > 0.99, "new mask is white")
    mp[:, :512, :3] = 0.0
    mask.pixels.foreach_set(mp.ravel())
    mask.update()
    out = nodes.composite(base, [layer])
    b = vc.image_to_array(base)
    diff = np.abs(out[..., :3] - b[..., :3]).max(axis=2)
    check(diff[:, :250].max() < 1e-5, "black mask half keeps the base")
    check(diff[:, 262:].max() > 0.05, "white mask half shows the projection")
    layer.opacity = 0.5
    op_node = mat.node_tree.nodes[f"AITex_Opacity_{uid}"]
    check(abs(op_node.inputs[1].default_value - 0.5) < 1e-6, "opacity update writes the node")
    layer.visible = False
    check(op_node.inputs[1].default_value == 0.0, "hidden layer opacity 0")
    check(np.abs(nodes.composite(base, [lay.find(uid)[1]])[..., :3] - b[..., :3]).max() < 1e-6, "hidden skipped")
    layer = lay.find(uid)[1]
    layer.visible = True
    layer.opacity = 1.0

    # 5. View Edit coexistence
    ve = np.zeros((512, 512, 3), np.float32)
    ve[...] = (0.0, 1.0, 0.0)
    edit_layer.write_layer(base, 0, 0, ve, np.full((512, 512), 0.5, np.float32))
    edit_layer.add_nodes(obj)
    check(base_link_node(mat).name == edit_layer.NODE_MIX, "View Edit mix sits above the AITex chain")
    check(vc.base_color_image(mat) == base, "base image found through both chains")
    edit_layer.discard(obj)
    check(base_link_node(mat).name == f"AITex_Mix_{uid}", "discarding View Edit leaves the AITex chain")

    # 6. regenerate keeps the mask
    mask_before = vc.image_to_array(lay.find(uid)[1].mask).copy()
    arm(obj, uid, (0.3, 1.0, 0.3))
    check(bpy.ops.rextools3.ai_tex_regenerate(index=0) == {'FINISHED'}, "regenerate operator")
    check(uid in job.JOBS, "regenerate started a job")
    pump()
    again = lay.find(uid)[1]
    check(again.status == 'READY', "regenerated READY")
    check(np.array_equal(mask_before, vc.image_to_array(again.mask)), "mask untouched by regenerate")
    check(len(again.results) == 1, "still one result")
    res2 = vc.image_to_array(again.results[0].image)
    check(res2[..., 1].sum() > res2[..., 0].sum() * 0.0 and not np.array_equal(res2, res_px),
          "result replaced by the new answer")

    # 7. camera view + restore
    if vp is not None:
        res0 = (scene.render.resolution_x, scene.render.resolution_y)
        cam0 = scene.camera
        with bpy.context.temp_override(**vp):
            check(bpy.ops.rextools3.ai_tex_view_layer(index=0) == {'FINISHED'}, "view through layer camera")
            rv = vp["area"].spaces.active.region_3d
            check(scene.camera == lay.find(uid)[1].camera and rv.view_perspective == 'CAMERA', "camera view set")
            check(scene.render.resolution_x == scene.render.resolution_y, "square render resolution")
            check(scene.get("rex_ai_tex_saved_res") is not None, "resolution saved on the scene")
            check(bpy.ops.rextools3.ai_tex_view_restore() == {'FINISHED'}, "restore view")
            check(rv.view_perspective != 'CAMERA' and scene.camera == cam0, "view restored")
        check((scene.render.resolution_x, scene.render.resolution_y) == res0, "resolution restored")
        check(scene.get("rex_ai_tex_saved_res") is None, "scene key removed")
    else:
        print("SKIP no 3D viewport area: camera view / restore not exercised")

    # 8. second layer, painting canvas swap
    cam2 = cap.make_camera(scene, "AITex_Cam_AIT_Sphere_2")
    region, rv3d, space, _ = fake_view(False)
    cap.fit_square_to_view(cam2, region, rv3d, space, scene)
    uid2 = lay.add_layer(obj, cam2, 1024)
    check(obj.rex_ai_tex.layers[0].uid == uid2 and obj.rex_ai_tex.active_index == 0, "new layer on top, active")
    run_job(obj, uid2, (0.3, 0.3, 1.0))
    check(lay.find(uid2)[1].status == 'READY', "second layer READY")
    mix_names = [n.name for n in mat.node_tree.nodes if n.name.startswith("AITex_Mix_")]
    check(sorted(mix_names) == sorted([f"AITex_Mix_{uid}", f"AITex_Mix_{uid2}"]), "two mix nodes")
    check(base_link_node(mat).name == f"AITex_Mix_{uid2}", "top layer feeds Base Color")
    check(mat.node_tree.nodes[f"AITex_Mix_{uid2}"].inputs[6].links[0].from_node.name == f"AITex_Mix_{uid}",
          "lower layer feeds the upper mix")
    ctx = bpy.context.temp_override(**vp) if vp else None
    try:
        if ctx:
            ctx.__enter__()
        r = bpy.ops.rextools3.ai_tex_paint_mask()
        check(r == {'FINISHED'} and bpy.context.mode == 'PAINT_TEXTURE', "paint mask enters Texture Paint")
        ip = scene.tool_settings.image_paint
        check(ip.canvas == lay.find(uid2)[1].mask, "canvas is the active layer's mask")
        obj.rex_ai_tex.active_index = 1
        check(ip.canvas == lay.find(uid)[1].mask, "canvas follows active_index")
        obj.rex_ai_tex.active_index = 0
        check(bpy.ops.rextools3.ai_tex_paint_done() == {'FINISHED'} and bpy.context.mode == 'OBJECT',
              "paint done")
        check(not lay.PAINT, "paint state cleared")
        check(bpy.ops.rextools3.ai_tex_reset_mask() == {'FINISHED'}, "reset mask")
        check(vc.image_to_array(lay.find(uid2)[1].mask)[..., :3].min() > 0.99, "mask white again")
        check(bpy.ops.rextools3.ai_tex_move_layer(direction='DOWN') == {'FINISHED'}, "move down")
        check(obj.rex_ai_tex.layers[1].uid == uid2 and base_link_node(mat).name == f"AITex_Mix_{uid}",
              "move rebuilds the chain order")
        check(bpy.ops.rextools3.ai_tex_move_layer(direction='UP') == {'FINISHED'}, "move up")
        check(bpy.ops.rextools3.ai_tex_reproject(index=0) == {'FINISHED'}, "re-project")
    finally:
        if ctx:
            ctx.__exit__(None, None, None)

    # 9. save / load round trip
    sums = {u: vc.image_to_array(lay.find(u)[1].results[0].image)[..., 3].sum() for u in (uid, uid2)}
    path = os.path.join(tempfile.mkdtemp(), "ai_tex_roundtrip.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    obj = bpy.data.objects["AIT_Sphere"]
    mat = obj.material_slots[0].material
    base = bpy.data.images["AIT_Base"]
    for o in bpy.context.view_layer.objects:
        o.select_set(o == obj)
    bpy.context.view_layer.objects.active = obj
    check([l.uid for l in obj.rex_ai_tex.layers] == [uid2, uid], "layers survive save/load")
    for u in (uid, uid2):
        l = lay.find(u)[1]
        check(l.mask is not None and l.camera is not None and l.view_image is not None, f"{u}: mask/camera/view")
        got = vc.image_to_array(l.results[0].image)[..., 3].sum()
        check(abs(got - sums[u]) < 1e-3 * max(1.0, sums[u]), f"{u}: result pixels kept ({got:.1f} vs {sums[u]:.1f})")
    check(base_link_node(mat).name == f"AITex_Mix_{uid2}", "node chain survives save/load")
    job.tc.generate_edit = fake_edit_image
    vp = real_viewport()
    ov = bpy.context.temp_override(**vp) if vp else contextlib.nullcontext()
    ov.__enter__()  # kept alive until the end of the run
    print('after load: active', bpy.context.active_object, 'mode', bpy.context.mode, 'viewport', vp is not None)

    # 10. bake keeps hidden layers, merges visible ones
    lay.find(uid)[1].visible = False
    before = vc.image_to_array(base).copy()
    cams_before = len([o for o in bpy.data.objects if o.type == 'CAMERA'])
    expect = nodes.composite(base, [l for l in obj.rex_ai_tex.layers if l.visible])
    check(bpy.ops.rextools3.ai_tex_bake() == {'FINISHED'}, "bake operator")
    after = vc.image_to_array(base)
    check(np.abs(after - before).max() > 0.05, "bake changed the base pixels")
    check(np.abs(after - expect).max() < 0.01, "bake wrote the composite")
    check([l.uid for l in obj.rex_ai_tex.layers] == [uid], "visible layers deleted, hidden one kept")
    check(len([o for o in bpy.data.objects if o.type == 'CAMERA']) == cams_before - 1, "baked layer camera removed")
    check(f"AITex_Mask_{uid2}" not in bpy.data.images and f"AITex_Res_{uid2}_AIT_Base" not in bpy.data.images,
          "baked layer images removed")
    check(base_link_node(mat).name == f"AITex_Mix_{uid}", "hidden layer still in the chain")

    # 11. delete removes everything and relinks the original source
    imgs_before = len([i for i in bpy.data.images if i.name.startswith("AITex_")])
    check(imgs_before >= 3, f"hidden layer has images ({imgs_before})")
    check(bpy.ops.rextools3.ai_tex_delete_layer('EXEC_DEFAULT', index=0) == {'FINISHED'}, "delete operator")
    check(len(obj.rex_ai_tex.layers) == 0, "no layers left")
    check(not [i for i in bpy.data.images if i.name.startswith("AITex_")], "all AITex_ images removed")
    check(not [o for o in bpy.data.objects if o.name.startswith("AITex_Cam")], "camera objects removed")
    check(not [c for c in bpy.data.cameras if c.name.startswith("AITex_Cam")], "camera data removed")
    check(not [n for n in mat.node_tree.nodes if n.name.startswith("AITex_")], "no AITex nodes left")
    check(base_link_node(mat).type == 'TEX_IMAGE' and base_link_node(mat).image == base,
          "Base Color relinked to the original source")
    ov.__exit__(None, None, None)
    print("ALL OK")


try:
    run()
except Exception:
    import traceback
    traceback.print_exc()
    raise
