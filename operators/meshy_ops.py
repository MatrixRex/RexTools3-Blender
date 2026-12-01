import os
import time
import threading
import bpy
from bpy.types import Operator

from ..core import notify
from ..core import meshy_client, ai_queue, meshy_workers, tripo_bridge
from ..core.ai_queue import (
    TASK_STATE, TASK_QUEUE, _queue_task, _cancel_task_by_id, _clean_task_temp_files,
    _set_statusbar_active, _get_cache_dir, _redraw_all_areas, _sync_task_queue_items,
    _replace_or_import_mesh,
)
from ..core.meshy_io import _save_reference_image, _export_temp_glb
from ..core.ai_provider import (
    ProviderError, get_provider, ImageTo3DSpec, UnwrapSpec, TextureSpec, RemeshSpec,
)


def _resolve_image(props, source_attr, path_attr, image_attr, prefix, cache_dir, missing_file_msg, missing_image_msg):
    """Validate the chosen image source and copy it into the cache. Returns (cached_path, display_name) or None."""
    source = getattr(props, source_attr)
    if source == 'FILE':
        filepath = getattr(props, path_attr)
        if not filepath or not os.path.isfile(filepath):
            notify.error(missing_file_msg)
            return None
        name = os.path.basename(filepath)
    else:
        image = getattr(props, image_attr)
        if not image:
            notify.error(missing_image_msg)
            return None
        name = image.name

    saved = _save_reference_image(
        source_type=source,
        filepath=getattr(props, path_attr),
        blender_image=getattr(props, image_attr),
        cache_dir=cache_dir,
        prefix=prefix,
    )
    if not saved or not os.path.isfile(saved):
        notify.error("Could not read the selected image.")
        return None
    props.last_ref_image_filepath = saved
    return saved, name


def _resolve_extra_views(props, source_attr, slot_prefix, prefix, cache_dir):
    """Copy the filled multi-view slots (left/back/right) into the cache. Empty slots are skipped.
    Returns a tuple of cached paths, or None if a filled slot could not be read."""
    source = getattr(props, source_attr)
    paths = []
    for side in ("left", "back", "right"):
        slot = getattr(props, f"{slot_prefix}{side}")
        filepath = bpy.path.abspath(slot.filepath) if slot.filepath else ""
        if source == 'FILE' and not filepath:
            continue
        if source != 'FILE' and not slot.image:
            continue
        saved = _save_reference_image(
            source_type=source,
            filepath=filepath,
            blender_image=slot.image,
            cache_dir=cache_dir,
            prefix=f"{prefix}_{side}",
        )
        if not saved or not os.path.isfile(saved):
            notify.error(f"Could not read the {side.capitalize()} view image.")
            return None
        paths.append(saved)
    return tuple(paths)


class REXTOOLS3_OT_meshy_check_balance(Operator):
    """Check the active AI provider's account credit balance"""
    bl_idname = "rextools3.meshy_check_balance"
    bl_label = "Check Credits"
    bl_description = "Check current available credit balance for the selected provider"

    def execute(self, context):
        props = getattr(context.scene, "rex_meshy_props", None)

        if props and props.provider == "TRIPO":
            from .ai_web_bridge import ensure_bridge_server, BRIDGE_STATE
            if not ensure_bridge_server():
                notify.error("Could not start local bridge server on port 28394 (is another Blender instance running?).")
                return {'FINISHED'}
            if tripo_bridge.runner_ready():
                credits = tripo_bridge.STATE["credits"]
                if credits >= 0:
                    notify.success(f"Tripo Connected! Balance: {credits} credits")
                else:
                    notify.success("Tripo Connected!")
            elif tripo_bridge.runner_connected():
                notify.warning("Tripo Studio tab found, but not logged in. Log in on studio.tripo3d.ai.")
            elif (time.time() - BRIDGE_STATE.get("last_client_poll_time", 0.0)) < 5.0:
                notify.warning("Extension connected, but no Tripo Studio tab responded. Open or refresh studio.tripo3d.ai.")
            else:
                notify.warning("RexTools3 Chrome extension not connected. Make sure it is enabled in chrome://extensions.")
            return {'FINISHED'}

        api_key = meshy_workers._get_api_key(context)
        if not api_key:
            notify.error("Please enter your Meshy API Key in RexTools3 Preferences.")
            return {'CANCELLED'}

        def _worker():
            try:
                bal = meshy_client.check_credit_balance(api_key)
                if props:
                    props.credit_balance = bal
                    props.credit_status = f"{bal} credits"
                notify.success(f"Meshy Connected! Balance: {bal} credits")
            except Exception as e:
                if props:
                    props.credit_status = "Connection Error"
                notify.error(f"Meshy Error: {str(e)}")

        threading.Thread(target=_worker, daemon=True).start()
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_image_to_mesh(Operator):
    """Generate 3D mesh from input image with the selected AI provider"""
    bl_idname = "rextools3.meshy_image_to_mesh"
    bl_label = "Generate 3D Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "rex_meshy_props", None)
        return props is not None

    def execute(self, context):
        props = context.scene.rex_meshy_props
        provider = get_provider(props.provider)

        try:
            session = provider.session(context)
        except ProviderError as e:
            notify.error(str(e))
            return {'CANCELLED'}

        cache_dir = _get_cache_dir(context)
        resolved = _resolve_image(
            props, "image_source", "image_filepath", "blender_image", "ref_mesh", cache_dir,
            "Please select a valid image file from disk.",
            "Please pick an active Blender Image datablock.",
        )
        if not resolved:
            return {'CANCELLED'}
        image_path, ref_name = resolved

        is_tripo = provider.key == "TRIPO"
        model_name = props.model_name.strip() or os.path.splitext(ref_name)[0]
        extra_paths = ()
        if props.use_multiview and not is_tripo:
            extra_paths = _resolve_extra_views(props, "image_source", "mv_", "ref_mesh", cache_dir)
            if extra_paths is None:
                return {'CANCELLED'}
        is_smart = (not is_tripo) and props.generation_mode == "SMART_T2"
        spec = ImageTo3DSpec(
            image_path=image_path,
            extra_image_paths=extra_paths,
            polycount=props.polycount_smart if is_smart else props.polycount_standard,
            topology=props.topology,
            symmetry=props.symmetry_mode,
            texture=props.should_texture,
            pbr=props.enable_pbr,
            mode=props.generation_mode,
            texture_resolution=props.texture_resolution,
            model_version=props.tripo_model_version,
            texture_quality=props.tripo_texture_quality,
            delight=True,
            name=model_name,
        )
        try:
            worker, args = provider.image_to_3d(session, spec, cache_dir)
        except ProviderError as e:
            notify.error(str(e))
            return {'CANCELLED'}

        task_title = f"Model: {model_name}"
        _queue_task(
            title=task_title,
            task_type='IMAGE_TO_MESH',
            worker_target=worker,
            worker_args=args,
            target_obj_name="",
            replace_selected=False,
            result_name=model_name,
            has_texture=bool(spec.texture),
        )

        notify.info(f"Queued '{task_title}' for {provider.label} 3D generation.")
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_uv_unwrap_only(Operator):
    """Unwrap active mesh using the selected provider's dedicated UV unwrapper"""
    bl_idname = "rextools3.meshy_uv_unwrap_only"
    bl_label = "Unwrap UVs Only"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "rex_meshy_props", None)
        return (
            props and
            context.active_object and context.active_object.type == 'MESH'
        )

    def execute(self, context):
        props = context.scene.rex_meshy_props
        provider = get_provider(props.provider)
        obj = context.active_object

        try:
            session = provider.session(context)
        except ProviderError as e:
            notify.error(str(e))
            return {'CANCELLED'}

        cache_dir = _get_cache_dir(context)
        temp_glb = os.path.join(cache_dir, f"export_temp_{int(time.time()*1000)}.glb")

        try:
            _export_temp_glb(obj, temp_glb)
        except Exception as e:
            notify.error(f"GLB export failed: {str(e)}")
            return {'CANCELLED'}

        try:
            worker, args = provider.uv_unwrap(
                session,
                UnwrapSpec(glb_path=temp_glb, name=obj.name, face_count=len(obj.data.polygons)),
                cache_dir,
            )
        except ProviderError as e:
            notify.error(str(e))
            _clean_file(temp_glb)
            return {'CANCELLED'}

        task_title = f"UV: {obj.name}"
        _queue_task(
            title=task_title,
            task_type='UV_UNWRAP_ONLY',
            worker_target=worker,
            worker_args=args,
            target_obj_name=obj.name,
            replace_selected=True,
            temp_files=[temp_glb]
        )

        notify.info(f"Queued '{task_title}' for {provider.label} UV unwrapping.")
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_retexture(Operator):
    """Unwrap and texture mesh based on an image style reference"""
    bl_idname = "rextools3.meshy_retexture"
    bl_label = "Unwrap & Texture from Image"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "rex_meshy_props", None)
        return (
            props and
            context.active_object and context.active_object.type == 'MESH'
        )

    def execute(self, context):
        props = context.scene.rex_meshy_props
        provider = get_provider(props.provider)
        obj = context.active_object

        try:
            session = provider.session(context)
        except ProviderError as e:
            notify.error(str(e))
            return {'CANCELLED'}

        cache_dir = _get_cache_dir(context)
        resolved = _resolve_image(
            props, "retexture_image_source", "retexture_image_filepath", "retexture_blender_image",
            "ref_texture", cache_dir,
            "Please select a reference image file.",
            "Please pick a Blender Image datablock for reference.",
        )
        if not resolved:
            return {'CANCELLED'}
        image_path, _ = resolved

        extra_paths = ()
        if props.retexture_use_multiview and provider.key == "MESHY":
            extra_paths = _resolve_extra_views(
                props, "retexture_image_source", "retex_mv_", "ref_texture", cache_dir)
            if extra_paths is None:
                return {'CANCELLED'}

        temp_glb = os.path.join(cache_dir, f"export_retex_{int(time.time()*1000)}.glb")
        try:
            _export_temp_glb(obj, temp_glb)
        except Exception as e:
            notify.error(f"GLB export failed: {str(e)}")
            return {'CANCELLED'}

        spec = TextureSpec(
            glb_path=temp_glb,
            image_path=image_path,
            prompt=props.text_style_prompt,
            pbr=props.retexture_enable_pbr,
            delight=props.remove_lighting,
            uv_mode=props.uv_mode,
            resolution=props.retexture_resolution,
            ai_model=props.retexture_ai_model,
            extra_image_paths=extra_paths,
            texture_quality=props.tripo_texture_quality,
            name=obj.name,
        )
        try:
            worker, args = provider.texture(session, spec, cache_dir)
        except ProviderError as e:
            notify.error(str(e))
            _clean_file(temp_glb)
            return {'CANCELLED'}

        task_title = f"Texture: {obj.name}"
        task_type = 'CHAINED_UNWRAP_TEXTURE' if props.uv_mode == 'NEW_UNWRAP' else 'RETEXTURE'
        _queue_task(
            title=task_title,
            task_type=task_type,
            worker_target=worker,
            worker_args=args,
            target_obj_name=obj.name,
            replace_selected=props.replace_selected,
            temp_files=[temp_glb]
        )

        notify.info(f"Queued '{task_title}' for {provider.label} PBR texturing." if provider.key == "MESHY"
                    else f"Queued '{task_title}' for Tripo texturing.")
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_remesh(Operator):
    """Retopologize the active textured mesh. The textures are re-baked onto the new mesh; the source is kept, hidden, as <name>_high"""
    bl_idname = "rextools3.meshy_remesh"
    bl_label = "Retopo Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "rex_meshy_props", None)
        return (
            props and
            context.active_object and context.active_object.type == 'MESH'
        )

    def execute(self, context):
        props = context.scene.rex_meshy_props
        provider = get_provider(props.provider)
        obj = context.active_object

        try:
            session = provider.session(context)
        except ProviderError as e:
            notify.error(str(e))
            return {'CANCELLED'}

        cache_dir = _get_cache_dir(context)
        temp_glb = os.path.join(cache_dir, f"export_remesh_{int(time.time()*1000)}.glb")
        try:
            _export_temp_glb(obj, temp_glb)
        except Exception as e:
            notify.error(f"GLB export failed: {str(e)}")
            return {'CANCELLED'}

        spec = RemeshSpec(
            glb_path=temp_glb,
            topology=props.retopo_topology,
            polycount=props.retopo_polycount,
            name=obj.name,
        )
        try:
            worker, args = provider.remesh(session, spec, cache_dir)
        except ProviderError as e:
            notify.error(str(e))
            _clean_file(temp_glb)
            return {'CANCELLED'}

        task_title = f"Retopo: {obj.name}"
        _queue_task(
            title=task_title,
            task_type='REMESH',
            worker_target=worker,
            worker_args=args,
            target_obj_name=obj.name,
            replace_selected=False,
            temp_files=[temp_glb]
        )

        notify.info(f"Queued '{task_title}' for {provider.label} retopology.")
        return {'FINISHED'}


def _clean_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


class REXTOOLS3_OT_meshy_cancel_task(Operator):
    """Cancel running AI task or all queued tasks"""
    bl_idname = "rextools3.meshy_cancel_task"
    bl_label = "Cancel Task"

    task_id: bpy.props.StringProperty(name="Task ID", default="")

    @classmethod
    def poll(cls, context):
        return any(t.get("status") in ("RUNNING", "QUEUED") for t in TASK_QUEUE) or getattr(getattr(context.scene, "rex_meshy_props", None), "is_processing", False)

    def execute(self, context):
        if self.task_id:
            _cancel_task_by_id(self.task_id)
            notify.warning("AI task cancelled.")
        else:
            active_tasks = [t for t in TASK_QUEUE if t.get("status") in ("RUNNING", "QUEUED")]
            if active_tasks:
                for t in active_tasks:
                    t["status"] = "CANCELLED"
                    t["status_message"] = "Cancelled"
                    _clean_task_temp_files(t)
                notify.warning(f"Cancelled {len(active_tasks)} AI task(s).")
            else:
                TASK_STATE["cancelled"] = True
                notify.warning("AI task cancelled.")

        props = getattr(context.scene, "rex_meshy_props", None)
        if props:
            _sync_task_queue_items(props)
        if props and not any(t.get("status") in ("RUNNING", "QUEUED") for t in TASK_QUEUE):
            props.is_processing = False
            props.status_message = "Cancelled"
            _set_statusbar_active(False)

        _redraw_all_areas()
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_open_cache(Operator):
    """Open Meshy cache directory in system file browser"""
    bl_idname = "rextools3.meshy_open_cache"
    bl_label = "Open Cache Folder"

    def execute(self, context):
        cache_dir = _get_cache_dir(context)
        import subprocess
        import sys
        if sys.platform == "win32":
            os.startfile(cache_dir)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", cache_dir])
        else:
            subprocess.Popen(["xdg-open", cache_dir])
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_clear_cache(Operator):
    """Delete all cached files in Meshy cache folder"""
    bl_idname = "rextools3.meshy_clear_cache"
    bl_label = "Clear Cache"
    bl_description = "Delete cached GLB models and textures"

    def execute(self, context):
        cache_dir = _get_cache_dir(context)
        count = 0
        if os.path.exists(cache_dir):
            for fname in os.listdir(cache_dir):
                fpath = os.path.join(cache_dir, fname)
                try:
                    if os.path.isfile(fpath):
                        os.remove(fpath)
                        count += 1
                except Exception:
                    pass
        notify.info(f"Cleared {count} cached Meshy files.")
        return {'FINISHED'}


class REXTOOLS3_OT_meshy_replace_from_last(Operator):
    """Replace active selected mesh with the last downloaded Meshy model"""
    bl_idname = "rextools3.meshy_replace_from_last"
    bl_label = "Replace Selected with Last Model"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "rex_meshy_props", None)
        return (
            props and props.last_result_filepath and
            os.path.isfile(props.last_result_filepath) and
            os.path.getsize(props.last_result_filepath) > 0 and
            context.active_object and context.active_object.type == 'MESH'
        )

    def execute(self, context):
        props = context.scene.rex_meshy_props
        try:
            new_mesh = _replace_or_import_mesh(
                props.last_result_filepath,
                context.active_object.name,
                replace_selected=True
            )
            notify.success(f"Replaced selected mesh with '{new_mesh.name}'!")
            return {'FINISHED'}
        except Exception as e:
            notify.error(f"Replace failed: {str(e)}")
            return {'CANCELLED'}


class REXTOOLS3_OT_meshy_import_last(Operator):
    """Import the last generated Meshy model at the 3D Cursor"""
    bl_idname = "rextools3.meshy_import_last"
    bl_label = "Import Last Model at Cursor"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = getattr(context.scene, "rex_meshy_props", None)
        return (
            props and props.last_result_filepath and
            os.path.isfile(props.last_result_filepath) and
            os.path.getsize(props.last_result_filepath) > 0
        )

    def execute(self, context):
        props = context.scene.rex_meshy_props
        try:
            new_mesh = _replace_or_import_mesh(
                props.last_result_filepath,
                "",
                replace_selected=False
            )
            notify.success(f"Imported model '{new_mesh.name}' at 3D cursor!")
            return {'FINISHED'}
        except Exception as e:
            notify.error(f"Import failed: {str(e)}")
            return {'CANCELLED'}



class REXTOOLS3_OT_meshy_switch_tab(bpy.types.Operator):
    '''Switch the Meshy panel to a specific tab'''
    bl_idname = 'rextools3.meshy_switch_tab'
    bl_label = 'Switch Meshy Tab'

    tab: bpy.props.StringProperty(name='Tab', default='SETTINGS')  # type: ignore

    @classmethod
    def poll(cls, context):
        return getattr(context.scene, 'rex_meshy_props', None) is not None

    def execute(self, context):
        context.scene.rex_meshy_props.active_tab = self.tab
        return {'FINISHED'}


def register():
    ai_queue.remove_legacy_statusbar_callbacks()
    meshy_workers.register_credit_refresher()


def unregister():
    _set_statusbar_active(False)
    ai_queue.remove_legacy_statusbar_callbacks()
    meshy_workers.unregister_credit_refresher()
