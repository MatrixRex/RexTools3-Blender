"""Load textures exported by Substance 3D Painter onto the Blender materials.

Also owns the timer that watches the Painter bridge outbox, so textures sent
with Painter's "To Blender" button land without touching Blender.
"""

import os

import bpy
from bpy.app.handlers import persistent

from . import notify
from . import painter_bridge as bridge

POLL_INTERVAL = 1.0

# Last word in the exported file name -> Easy PBR input name and colour space.
# Painter's "PBR Metallic Roughness" preset names files
# <mesh>_<texture set>_<Map>(_<colorspace>).<ext>
_MAP_TOKENS = {
    "basecolor": ('Base Color', 'sRGB'),
    "normal": ('Normal', 'Non-Color'),
    "roughness": ('Roughness', 'Non-Color'),
    "metallic": ('Metallic', 'Non-Color'),
    "emissive": ('Emission', 'sRGB'),
    "height": ('Height', 'Non-Color'),
    "opacity": ('Alpha', 'Non-Color'),
    "ambientocclusion": ('AO', 'Non-Color'),
}


def _norm_name(name):
    return "".join(c for c in (name or "").lower() if c.isalnum())


def _norm_path(path):
    return os.path.normcase(os.path.normpath(bpy.path.abspath(path))) if path else ""


def classify(filepath):
    """Map type for an exported texture file, or None."""
    stem = os.path.splitext(os.path.basename(filepath))[0]
    for token in reversed(stem.split("_")):
        hit = _MAP_TOKENS.get(token.lower())
        if hit:
            return hit
    return None


def scan_texture_dir(texture_dir, asset):
    """Group files already exported in `texture_dir` by texture set name.

    Files are named <asset>_<texture set>_<Map>(_<colorspace>).<ext>.
    """
    found = {}
    if not os.path.isdir(texture_dir):
        return found
    prefix = f"{asset}_".lower()
    for name in sorted(os.listdir(texture_dir)):
        path = os.path.join(texture_dir, name)
        if not os.path.isfile(path) or not classify(path):
            continue
        tokens = os.path.splitext(name)[0].split("_")
        map_idx = max(i for i, t in enumerate(tokens) if t.lower() in _MAP_TOKENS)
        set_name = "_".join(tokens[:map_idx])
        if set_name.lower().startswith(prefix):
            set_name = set_name[len(prefix):]
        found.setdefault(set_name, []).append(path)
    return found


def _image_in_material(mat, path):
    if not mat.node_tree:
        return False
    for node in mat.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and node.image and _norm_path(node.image.filepath) == path:
            return True
    return False


def _reload_existing(path):
    reloaded = False
    for img in bpy.data.images:
        if img.source == 'FILE' and _norm_path(img.filepath) == path:
            img.reload()
            reloaded = True
    return reloaded


def objects_for_asset(scene, asset):
    return [o for o in scene.objects if o.type == 'MESH' and bridge.asset_of(o) == asset]


def apply_textures(context, asset, textures, channels, import_height=False):
    """Wire Painter's exported maps into the asset's materials.

    textures: {texture set name: [file paths]}, channels: {texture set name: [channel names]},
    or None when unknown (then every map found is used).
    Returns (materials touched, maps wired, unmatched texture set names).
    """
    from ..operators.pbr_assign import PBR_OT_AssignTexture

    objects = objects_for_asset(context.scene, asset)
    materials = []
    for obj in objects:
        for slot in obj.material_slots:
            if slot.material and slot.material not in materials:
                materials.append(slot.material)
    by_set = {_norm_name(k): (k, v) for k, v in textures.items()}

    touched, wired = 0, 0
    used_sets = set()
    for mat in materials:
        entry = by_set.get(_norm_name(mat.name))
        if not entry:
            continue
        ts_name, files = entry
        used_sets.add(ts_name)
        set_channels = None if channels is None else {c.lower() for c in channels.get(ts_name, [])}
        changed = False
        for filepath in files:
            hit = classify(filepath)
            if not hit or not os.path.isfile(filepath):
                continue
            input_name, colorspace = hit
            if input_name == 'Height' and not import_height:
                continue
            if input_name == 'Emission' and set_channels is not None and "emissive" not in set_channels:
                continue
            path = _norm_path(filepath)
            _reload_existing(path)
            if _image_in_material(mat, path):
                changed = True
                continue
            if PBR_OT_AssignTexture.assign_texture_to_input(
                    context=context, material=mat, input_name=input_name,
                    image_path=filepath, colorspace=colorspace):
                wired += 1
                changed = True
        if changed:
            touched += 1
    unmatched = [k for k in textures if k not in used_sets]
    return touched, wired, unmatched


def handle_reply(context, reply):
    ok = reply.get("ok")
    message = reply.get("message", "")
    asset = reply.get("asset", "")
    if not ok:
        notify.error(f"Painter: {message}")
        return
    if reply.get("kind") != "export":
        notify.success(f"Painter: {message}")
        return

    if not objects_for_asset(context.scene, asset):
        notify.warning(f"Painter sent textures for '{asset}', but no object in this scene is linked to it")
        return
    props = context.scene.rex_painter_bridge_props
    touched, wired, unmatched = apply_textures(
        context, asset, reply.get("textures") or {}, reply.get("channels") or {},
        import_height=props.import_height)
    msg = f"Painter textures loaded on {touched} material(s)"
    if wired:
        msg += f", {wired} new map(s) wired"
    if unmatched:
        notify.warning(f"{msg}. No material named: {', '.join(unmatched)}")
    else:
        notify.success(msg)
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()


def _poll():
    try:
        replies = bridge.read_replies()
        for reply in replies:
            try:
                handle_reply(bpy.context, reply)
            except Exception as e:  # noqa: BLE001
                print(f"[RexTools3] Painter bridge reply failed: {e}")
                notify.error(f"Painter bridge: {e}")
    except Exception as e:  # noqa: BLE001
        print(f"[RexTools3] Painter bridge poll failed: {e}")
    return POLL_INTERVAL


def start_listening():
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=POLL_INTERVAL, persistent=True)


def stop_listening():
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)


@persistent
def _on_load(*_args):
    if any(bridge.asset_of(o) for o in bpy.data.objects):
        start_listening()


def register():
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)
    bpy.app.timers.register(lambda: (_on_load(), None)[1], first_interval=0.5)


def unregister():
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    stop_listening()
