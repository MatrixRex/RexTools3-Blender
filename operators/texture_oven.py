import os
import bpy
from ..core import texture_oven_core as core
from ..core import notify, pbr_converter
from .pbr_assign import PBR_OT_AssignTexture
from .object_auto_rename_low_high import MESH_OT_auto_rename_high_low

class REXTOOLS3_OT_texture_oven_assign_object(bpy.types.Operator):
    bl_idname = "rextools3.texture_oven_assign_object"
    bl_label = "Assign Selection"
    bl_description = "Assign active object to the slot"
    bl_options = {'REGISTER', 'UNDO'}

    role: bpy.props.StringProperty(default="target")

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def execute(self, context):
        props = context.scene.rex_texture_oven_props
        active_obj = context.active_object

        if self.role == "target":
            props.target_object = active_obj
            notify.success(f"Target set to: {active_obj.name}")
        elif self.role == "source":
            props.source_object = active_obj
            notify.success(f"Source set to: {active_obj.name}")
        
        return {'FINISHED'}


class REXTOOLS3_OT_texture_oven_auto_add(bpy.types.Operator):
    bl_idname = "rextools3.texture_oven_auto_add"
    bl_label = "Auto Add"
    bl_description = ("Fill Target (Low) and Source (High) from the selection using _low/_high names. "
                      "With one object selected, its partner is found in the scene by name")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    @staticmethod
    def find_partner(anchor, candidates):
        base = MESH_OT_auto_rename_high_low.clean_base_name(anchor.name).lower()
        for obj in candidates:
            if obj != anchor and obj.type == 'MESH'                     and MESH_OT_auto_rename_high_low.clean_base_name(obj.name).lower() == base:
                return obj
        return None

    def execute(self, context):
        props = context.scene.rex_texture_oven_props
        selected = [o for o in context.selected_objects if o.type == 'MESH']

        if len(selected) == 2:
            pair = selected
        else:
            anchor = context.active_object if context.active_object in selected else selected[0]
            partner = (self.find_partner(anchor, selected)
                       or self.find_partner(anchor, context.view_layer.objects))
            if not partner:
                notify.error(f"No low/high partner found for '{anchor.name}'")
                return {'CANCELLED'}
            pair = [anchor, partner]

        low, high = MESH_OT_auto_rename_high_low.detect_low_high(pair, context)
        props.target_object = low
        props.source_object = high
        notify.success(f"Low: {low.name}  |  High: {high.name}")
        return {'FINISHED'}


class REXTOOLS3_OT_texture_oven_clear_object(bpy.types.Operator):
    bl_idname = "rextools3.texture_oven_clear_object"
    bl_label = "Clear"
    bl_description = "Clear object from the slot"
    bl_options = {'REGISTER', 'UNDO'}

    role: bpy.props.StringProperty(default="target")

    def execute(self, context):
        props = context.scene.rex_texture_oven_props

        if self.role == "target":
            props.target_object = None
        elif self.role == "source":
            props.source_object = None
            
        return {'FINISHED'}


class REXTOOLS3_OT_texture_oven_bake(bpy.types.Operator):
    bl_idname = "rextools3.texture_oven_bake"
    bl_label = "Bake Textures"
    bl_description = "Bake the chosen maps from Source to Target with Cycles, save them and assign them with Easy PBR"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = context.scene.rex_texture_oven_props
        return (props.target_object is not None and props.source_object is not None
                and len(props.bake_maps) > 0)

    def execute(self, context):
        props = context.scene.rex_texture_oven_props
        results = core.bake_textures(context, props)
        if not results:
            return {'CANCELLED'}

        mat = props.target_object.active_material
        pbr_converter.ensure_easy_pbr_mapping(mat)
        failed = []
        # Base Color first so the AO multiply wraps the albedo chain
        for input_name in ('Base Color', 'AO', 'Normal'):
            if input_name not in results:
                continue
            path, colorspace = results[input_name]
            if not PBR_OT_AssignTexture.assign_texture_to_input(context, mat, input_name, path, colorspace):
                failed.append(input_name)

        if failed:
            notify.warning(f"Baked, but could not assign: {', '.join(failed)}")
        else:
            folder = os.path.dirname(next(iter(results.values()))[0])
            notify.success(f"Baked {len(results)} map(s) to {folder}")
        return {'FINISHED'}
