"""Keep FK/IK selection surfaces in sync, including keyed blends and agent edits."""

import json
import bpy
from bpy.app.handlers import persistent

from .humanoid_map import TAG, blend_key


def update_visibility(obj, evaluated=None):
    if obj.type != 'ARMATURE' or TAG not in obj or obj.mode == 'EDIT':
        return
    try:
        data = json.loads(obj[TAG])
        for key, limb in data['limbs'].items():
            blend = float((evaluated if evaluated is not None else obj).get(blend_key(key), 0.0))
            for name in limb['bones']:
                bone = obj.data.bones.get(name)
                if bone and bone.hide != (blend >= 0.999):
                    bone.hide = blend >= 0.999
            for name in (limb['target'], limb['pole']):
                bone = obj.data.bones.get(name)
                if bone and bone.hide != (blend <= 0.001):
                    bone.hide = blend <= 0.001
    except (KeyError, TypeError, ValueError):
        # A damaged or manually renamed rig must not break Blender handlers.
        return


@persistent
def _sync_visibility(scene, *args):
    if not isinstance(scene, bpy.types.Scene):
        scene = bpy.context.scene
    depsgraph = args[0] if args and isinstance(args[0], bpy.types.Depsgraph) else None
    for obj in scene.objects:
        if obj.type == 'ARMATURE' and TAG in obj:
            update_visibility(obj, obj.evaluated_get(depsgraph) if depsgraph else None)


def register_handlers():
    for handlers in (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.frame_change_post,
                     bpy.app.handlers.load_post):
        if _sync_visibility not in handlers:
            handlers.append(_sync_visibility)


def unregister_handlers():
    for handlers in (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.frame_change_post,
                     bpy.app.handlers.load_post):
        if _sync_visibility in handlers:
            handlers.remove(_sync_visibility)
