"""Capture the 3D viewport for view edits: a camera matched to the view, a flat unlit render of the
target object, the matrices to project an edit back with, and PNG <-> numpy helpers.

Main thread only (uses bpy).
"""
import os
import tempfile
import numpy as np
import bpy
from mathutils import Matrix


TEMP_CAMERA = "RexViewEdit_Cam"


# ---------------------------------------------------------------------------
# PNG <-> numpy (float32 (H, W, 4), Blender row order)
# ---------------------------------------------------------------------------

def image_to_array(img):
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    return px.reshape(h, w, 4)


def load_png(path):
    img = bpy.data.images.load(path, check_existing=False)
    try:
        img.colorspace_settings.name = "sRGB"
        return image_to_array(img).copy()
    finally:
        bpy.data.images.remove(img)


def png_from_bytes(data: bytes):
    fd, path = tempfile.mkstemp(suffix=".png", prefix="rex_view_edit_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return load_png(path)
    finally:
        _remove(path)


def png_bytes(arr) -> bytes:
    h, w = arr.shape[:2]
    img = bpy.data.images.new("RexViewEdit_tmp", w, h, alpha=True)
    fd, path = tempfile.mkstemp(suffix=".png", prefix="rex_view_edit_")
    os.close(fd)
    try:
        img.pixels.foreach_set(np.ascontiguousarray(arr, np.float32).ravel())
        img.filepath_raw = path
        img.file_format = "PNG"
        img.save()
        with open(path, "rb") as f:
            return f.read()
    finally:
        bpy.data.images.remove(img)
        _remove(path)


def store_preview(name, arr):
    """Keep an array as a Blender image (for looking at in the Image Editor)."""
    h, w = arr.shape[:2]
    img = bpy.data.images.get(name)
    if img is None or tuple(img.size) != (w, h):
        if img is not None:
            bpy.data.images.remove(img)
        img = bpy.data.images.new(name, w, h, alpha=True)
    img.pixels.foreach_set(np.ascontiguousarray(arr, np.float32).ravel())
    img.update()
    return img


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Target textures
# ---------------------------------------------------------------------------

def _upstream_image(node, seen):
    if node is None or node in seen:
        return None
    seen.add(node)
    if node.name.startswith(("ViewEdit_", "AITex_")):
        # View Edit's own preview / layer mix: the original colour comes in on its A input
        if node.type == 'MIX':
            a = node.inputs[6]
            return _upstream_image(a.links[0].from_node, seen) if a.links else None
        return None
    if node.type == 'TEX_IMAGE' and node.image:
        return node.image
    for inp in node.inputs:
        for link in inp.links:
            img = _upstream_image(link.from_node, seen)
            if img:
                return img
    return None


def base_color_image(mat):
    """The image feeding the material's Base Color (through mix/mapping nodes), else its active image node."""
    if not mat or not mat.use_nodes or not mat.node_tree:
        return None
    for node in mat.node_tree.nodes:
        if node.type == 'BSDF_PRINCIPLED':
            sock = node.inputs.get("Base Color")
            if sock and sock.links:
                img = _upstream_image(sock.links[0].from_node, set())
                if img:
                    return img
    active = mat.node_tree.nodes.active
    if active and active.type == 'TEX_IMAGE' and active.image:
        return active.image
    return None


def target_images(obj):
    """{slot index: image} for every material slot with a base colour texture."""
    out = {}
    for i, slot in enumerate(obj.material_slots):
        img = base_color_image(slot.material)
        if img and img.size[0] > 0:
            out[i] = img
    return out


# ---------------------------------------------------------------------------
# View -> camera
# ---------------------------------------------------------------------------

def camera_from_view(scene, region, rv3d, space):
    """A temporary camera that sees exactly what the viewport region shows."""
    wm = rv3d.window_matrix
    cam_data = bpy.data.cameras.get(TEMP_CAMERA) or bpy.data.cameras.new(TEMP_CAMERA)
    cam = bpy.data.objects.get(TEMP_CAMERA)
    if cam is None:
        cam = bpy.data.objects.new(TEMP_CAMERA, cam_data)
    if cam.name not in scene.collection.objects:
        scene.collection.objects.link(cam)
    w, h = region.width, region.height
    cam_data.sensor_fit = 'HORIZONTAL'
    cam_data.sensor_width = 36.0
    if rv3d.is_perspective:
        cam_data.type = 'PERSP'
        cam_data.lens = wm[0][0] * cam_data.sensor_width / 2.0
    else:
        cam_data.type = 'ORTHO'
        cam_data.ortho_scale = 2.0 / wm[0][0]
    cam_data.shift_x = wm[0][2] / 2.0 if rv3d.is_perspective else -wm[0][3] / 2.0
    cam_data.shift_y = (wm[1][2] / 2.0 if rv3d.is_perspective else -wm[1][3] / 2.0) * h / w
    cam_data.clip_start = space.clip_start
    cam_data.clip_end = space.clip_end
    cam.matrix_world = rv3d.view_matrix.inverted()
    cam.hide_render = True
    return cam


def remove_temp_camera():
    cam = bpy.data.objects.get(TEMP_CAMERA)
    if cam:
        bpy.data.objects.remove(cam)
    data = bpy.data.cameras.get(TEMP_CAMERA)
    if data and data.users == 0:
        bpy.data.cameras.remove(data)


def view_from_camera(cam, w, h):
    """Projection data for the decal projector, from the camera the clean view was rendered with."""
    dg = bpy.context.evaluated_depsgraph_get()
    proj = cam.calc_matrix_camera(dg, x=w, y=h)
    view = cam.matrix_world.inverted()
    inv = np.array(cam.matrix_world, np.float64)
    return dict(
        w=w, h=h,
        pm=np.array(proj @ view, np.float64),
        vm=np.array(view, np.float64),
        persp=cam.data.type == 'PERSP',
        eye=inv[:3, 3].copy(),
        fwd=-inv[:3, 2].copy(),
    )


# ---------------------------------------------------------------------------
# Flat render of the target from the camera
# ---------------------------------------------------------------------------

def _save_attrs(obj, names):
    return {n: getattr(obj, n) for n in names}


def _restore_attrs(obj, saved):
    for n, v in saved.items():
        try:
            setattr(obj, n, v)
        except Exception:
            pass


def render_flat(context, cam, target, w, h, isolate=True):
    """Render the target's base colour texture, unlit, on a transparent background. Returns (h, w, 4) float32."""
    scene = context.scene
    render = scene.render
    shading = scene.display.shading
    saved = [
        (scene, _save_attrs(scene, ["camera"])),
        (render, _save_attrs(render, ["resolution_x", "resolution_y", "resolution_percentage", "film_transparent",
                                      "filepath", "pixel_aspect_x", "pixel_aspect_y", "use_border"])),
        (render.image_settings, _save_attrs(render.image_settings, ["file_format", "color_mode", "color_depth"])),
        (shading, _save_attrs(shading, ["light", "color_type", "show_cavity", "show_shadows",
                                        "show_object_outline", "show_specular_highlight", "show_xray",
                                        "show_backface_culling"])),
        (scene.view_settings, _save_attrs(scene.view_settings, ["view_transform", "look", "exposure", "gamma"])),
    ]
    hidden = []
    fd, path = tempfile.mkstemp(suffix=".png", prefix="rex_view_edit_")
    os.close(fd)
    try:
        scene.camera = cam
        render.resolution_x, render.resolution_y, render.resolution_percentage = w, h, 100
        render.pixel_aspect_x = render.pixel_aspect_y = 1.0
        render.use_border = False
        render.film_transparent = True
        render.filepath = path
        render.image_settings.file_format = 'PNG'
        render.image_settings.color_mode = 'RGBA'
        render.image_settings.color_depth = '8'
        shading.light = 'FLAT'
        shading.color_type = 'TEXTURE'
        shading.show_cavity = shading.show_shadows = shading.show_object_outline = False
        shading.show_specular_highlight = shading.show_xray = False
        scene.view_settings.view_transform = 'Standard'
        scene.view_settings.look = 'None'
        scene.view_settings.exposure = 0.0
        scene.view_settings.gamma = 1.0
        if isolate:
            for ob in context.view_layer.objects:
                if ob != target and ob.visible_get():
                    ob.hide_set(True)
                    hidden.append(ob)
        bpy.ops.render.opengl(write_still=True, view_context=False)
        return load_png(path)
    finally:
        for ob in hidden:
            ob.hide_set(False)
        for obj, vals in saved:
            _restore_attrs(obj, vals)
        _remove(path)
