import bpy
from bpy.app.handlers import persistent

def set_scene_frame_range(scene, start, end):
    if scene.frame_start == start and scene.frame_end == end:
        return
    # Prevent frame_start from being clamped by current frame_end when expanding or shifting
    if start > scene.frame_end:
        scene.frame_end = end
        scene.frame_start = start
    else:
        scene.frame_start = start
        scene.frame_end = end

def _apply_range(scene, start, end):
    set_scene_frame_range(scene, int(round(start)), int(round(end)))

def _action_range(obj):
    """Scene-time range of the action assigned to obj, or None if it has no usable action.

    Action.frame_range honours the action's Manual Frame Range and otherwise covers its keys.
    """
    anim_data = getattr(obj, "animation_data", None)
    if not anim_data:
        return None

    action = anim_data.action
    if not action or action.is_empty:
        return None

    start, end = action.frame_range

    # In tweak mode the action's frames are remapped by the strip being tweaked
    if anim_data.use_tweak_mode:
        for track in anim_data.nla_tracks:
            for strip in track.strips:
                if strip.active and strip.action == action:
                    offset = strip.frame_start - (strip.action_frame_start * strip.scale)
                    return (start * strip.scale) + offset, (end * strip.scale) + offset

    return start, end

def _object_strips(obj):
    anim_data = getattr(obj, "animation_data", None)
    if not anim_data:
        return []
    return [strip for track in anim_data.nla_tracks if not track.mute for strip in track.strips]

def update_frame_range(scene):
    if not getattr(scene, "rex_auto_frame_range", False):
        return

    # In handlers, context can be fragile. We gather target objects.
    active = None
    target_objs = []
    try:
        active = bpy.context.view_layer.objects.active
        if active:
            target_objs.append(active)
        for obj in bpy.context.selected_objects:
            if obj != active:
                target_objs.append(obj)
    except Exception:
        pass

    # 1. The current action decides the range: the active object's, as shown in the
    # Action Editor. If it has none (e.g. the mesh of a selected rig is active),
    # use the actions on the other selected objects.
    active_range = _action_range(active) if active else None
    if active_range:
        _apply_range(scene, *active_range)
        return

    ranges = [r for r in map(_action_range, target_objs) if r]
    if ranges:
        _apply_range(scene, min(r[0] for r in ranges), max(r[1] for r in ranges))
        return

    # 2. No current action: use the selected NLA strips, on the targets first, then in the scene
    selected_strips = [s for obj in target_objs for s in _object_strips(obj) if s.select]
    if not selected_strips and hasattr(scene, "objects"):
        selected_strips = [s for obj in scene.objects for s in _object_strips(obj) if s.select]

    # 3. Nothing selected: use the unmuted strips on the targets
    strips = selected_strips or [s for obj in target_objs for s in _object_strips(obj) if not s.mute]
    if strips:
        _apply_range(scene, min(s.frame_start for s in strips), max(s.frame_end for s in strips))

@persistent
def auto_frame_range_handler(scene, depsgraph=None):
    # This handler can be called with different arguments depending on the event
    # We use scene directly if available, otherwise get from context
    if not scene:
        scene = bpy.context.scene
    update_frame_range(scene)

def draw_timeline_header(self, context):
    layout = self.layout
    scene = context.scene

    layout.separator()
    layout.prop(scene, "rex_auto_frame_range",
                text="Auto Range",
                toggle=True,
                icon='TIME')

def register():
    # Append handler to depsgraph_update_post to catch keyframe changes and object switching
    if auto_frame_range_handler not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(auto_frame_range_handler)

    # Append the UI to animation timeline headers
    header_classes = ["TIME_HT_header", "DOPESHEET_HT_header", "NLA_HT_header", "GRAPH_HT_header"]
    for header_name in header_classes:
        header = getattr(bpy.types, header_name, None)
        if header:
            header.append(draw_timeline_header)

def unregister():
    # Remove handler
    if auto_frame_range_handler in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(auto_frame_range_handler)

    # Remove the UI from headers
    header_classes = ["TIME_HT_header", "DOPESHEET_HT_header", "NLA_HT_header", "GRAPH_HT_header"]
    for header_name in header_classes:
        header = getattr(bpy.types, header_name, None)
        if header:
            try:
                header.remove(draw_timeline_header)
            except Exception:
                pass

