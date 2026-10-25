"""Meshy API background workers (image-to-3D, UV unwrap, retexture) and API-key / credit helpers."""
import os
import time
import threading
import bpy

from . import meshy_client
from .ai_queue import TASK_STATE, CREDIT_REFRESHERS, _redraw_all_areas


def _get_api_key(context) -> str:
    """Helper to retrieve the configured Meshy API key from preferences, persistent config, or environment."""
    addon_name = ".".join(__package__.split(".")[:3]) if __package__ and __package__.startswith("bl_ext.") else (__package__.partition('.')[0] if __package__ else "RexTools3")
    prefs = context.preferences.addons.get(addon_name)
    if not prefs:
        for name, entry in context.preferences.addons.items():
            if "RexTools" in name:
                prefs = entry
                break

    key = ""
    if prefs and hasattr(prefs, "preferences"):
        key = getattr(prefs.preferences, "meshy_api_key", "").strip()

    if not key:
        from ..core.meshy_client import get_persistent_api_key
        key = get_persistent_api_key()
        if key and prefs and hasattr(prefs, "preferences"):
            try:
                prefs.preferences.meshy_api_key = key
            except Exception:
                pass
    return key


def _refresh_credits_async():
    """Silently refresh Meshy credits balance in a background thread."""
    try:
        props = getattr(getattr(bpy.context, "scene", None), "rex_meshy_props", None)
        if props is not None and props.provider != "MESHY":
            return
        api_key = _get_api_key(bpy.context)
        if not api_key:
            return

        def _worker():
            try:
                bal = meshy_client.check_credit_balance(api_key)
                scene = getattr(bpy.context, "scene", None)
                props = getattr(scene, "rex_meshy_props", None) if scene else None
                if props:
                    props.credit_balance = bal
                    props.credit_status = f"{bal} credits"
                _redraw_all_areas()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()
    except Exception:
        pass


# Map generation_mode enum values to (model_type, ai_model) pairs
_GENERATION_MODE_MAP = {
    "SMART_T2":        ("smart-topology", "meshy-t2"),
    "STANDARD_LATEST": ("standard", "latest"),
    "STANDARD_7_1":    ("standard", "meshy-7.1"),
    "STANDARD_6":      ("standard", "meshy-6"),
    "STANDARD_6_LITE": ("standard", "meshy-6-lite"),
}


def _run_image_to_mesh_worker(task, api_key, image_uri, topology, polycount, symmetry, should_texture, enable_pbr, generation_mode, cache_dir, texture_resolution="4k", extra_view_uris=()):
    try:
        task["status_message"] = "Submitting task to Meshy..."
        task["progress"] = 5
        TASK_STATE["status_message"] = task["status_message"]
        TASK_STATE["progress"] = 5

        model_type, ai_model = _GENERATION_MODE_MAP.get(generation_mode, ("standard", "latest"))

        if extra_view_uris:
            # Multi-view: main image is the front view, extras follow in any order
            task_id = meshy_client.create_multi_image_to_3d_task(
                api_key=api_key,
                image_uris=[image_uri, *extra_view_uris],
                topology=topology,
                target_polycount=polycount,
                should_texture=should_texture,
                enable_pbr=enable_pbr,
                ai_model=ai_model,
                texture_resolution=texture_resolution
            )
            get_task = meshy_client.get_multi_image_to_3d_task
        else:
            task_id = meshy_client.create_image_to_3d_task(
                api_key=api_key,
                image_uri=image_uri,
                model_type=model_type,
                topology=topology,
                target_polycount=polycount,
                symmetry_mode=symmetry,
                should_remesh=True,
                should_texture=should_texture,
                enable_pbr=enable_pbr,
                ai_model=ai_model,
                texture_resolution=texture_resolution
            )
            get_task = meshy_client.get_image_to_3d_task
        task["meshy_task_id"] = task_id
        TASK_STATE["task_id"] = task_id

        # Polling loop
        while task.get("status") not in ("CANCELLED", "FAILED"):
            time.sleep(2.0)
            if task.get("status") == "CANCELLED":
                break
            res = get_task(api_key, task_id)
            status = res.get("status", "").upper()
            progress = res.get("progress", 0)
            task["progress"] = max(progress, task["progress"])
            task["status_message"] = f"Generating 3D Mesh... ({progress}%)"
            TASK_STATE["progress"] = task["progress"]
            TASK_STATE["status_message"] = task["status_message"]

            if status == "SUCCEEDED":
                model_urls = res.get("model_urls", {})
                use_fbx = (model_type == "standard" and topology == "quad")

                if use_fbx:
                    fbx_url = model_urls.get("fbx")
                    if fbx_url:
                        task["status_message"] = "Downloading 3D Model (FBX / Quad)..."
                        out_path = os.path.join(cache_dir, f"meshy_{task_id}.fbx")
                        meshy_client.download_file(fbx_url, out_path)
                    else:
                        glb_url = model_urls.get("glb")
                        if not glb_url:
                            raise meshy_client.MeshyAPIError("No FBX or GLB URL returned by Meshy.")
                        task["status_message"] = "FBX not available, falling back to GLB (triangles)..."
                        out_path = os.path.join(cache_dir, f"meshy_{task_id}.glb")
                        meshy_client.download_file(glb_url, out_path)
                else:
                    glb_url = model_urls.get("glb")
                    if not glb_url:
                        raise meshy_client.MeshyAPIError("Meshy reported success, but no GLB download URL was returned.")
                    task["status_message"] = "Downloading 3D Model..."
                    out_path = os.path.join(cache_dir, f"meshy_{task_id}.glb")
                    meshy_client.download_file(glb_url, out_path)

                task["result_filepath"] = out_path
                task["progress"] = 100
                task["status"] = "COMPLETED"
                TASK_STATE["result_filepath"] = out_path
                TASK_STATE["progress"] = 100
                break
            elif status in ("FAILED", "EXPIRED"):
                error_msg = res.get("task_error", {}).get("message", "Task failed during generation.")
                raise meshy_client.MeshyAPIError(error_msg)

    except Exception as e:
        task["status"] = "FAILED"
        task["error"] = str(e)
        TASK_STATE["error"] = str(e)
    finally:
        TASK_STATE["finished"] = True


def _run_uv_unwrap_worker(task, api_key, glb_path, cache_dir):
    try:
        task["status_message"] = "Encoding model & submitting UV unwrap (5 cr)..."
        task["progress"] = 10

        model_uri = meshy_client.encode_file_to_octet_stream_data_uri(glb_path)
        task_id = meshy_client.create_uv_unwrap_task(api_key, model_uri, is_task_id=False)
        task["meshy_task_id"] = task_id

        while task.get("status") not in ("CANCELLED", "FAILED"):
            time.sleep(2.0)
            if task.get("status") == "CANCELLED":
                break
            res = meshy_client.get_uv_unwrap_task(api_key, task_id)
            status = res.get("status", "").upper()
            progress = res.get("progress", 0)
            task["progress"] = max(progress, task["progress"])
            task["status_message"] = f"Unwrapping UVs (5 credits)... ({progress}%)"

            if status == "SUCCEEDED":
                model_urls = res.get("model_urls", {})
                glb_url = model_urls.get("glb")
                if not glb_url:
                    raise meshy_client.MeshyAPIError("UV unwrap succeeded, but no GLB download URL was returned.")

                task["status_message"] = "Downloading unwrapped model..."
                out_path = os.path.join(cache_dir, f"meshy_unwrap_{task_id}.glb")
                meshy_client.download_file(glb_url, out_path)
                task["result_filepath"] = out_path
                task["progress"] = 100
                task["status"] = "COMPLETED"
                break
            elif status in ("FAILED", "EXPIRED"):
                error_msg = res.get("task_error", {}).get("message", "UV Unwrap task failed.")
                raise meshy_client.MeshyAPIError(error_msg)

    except Exception as e:
        task["status"] = "FAILED"
        task["error"] = str(e)
    finally:
        TASK_STATE["finished"] = True


def _run_chained_unwrap_and_retexture_worker(
    task, api_key, glb_path, image_ref_uri, text_prompt, enable_pbr, remove_lighting, uv_mode, cache_dir, ai_model="latest",
    texture_resolution="4k", extra_view_uris=()
):
    try:
        # --- Stage 1: Dedicated UV Unwrap if requested ---
        if uv_mode == 'NEW_UNWRAP':
            task["status_message"] = "Stage 1/2: Submitting Dedicated UV Unwrap (5 cr)..."
            task["progress"] = 5

            model_uri = meshy_client.encode_file_to_octet_stream_data_uri(glb_path)
            unwrap_id = meshy_client.create_uv_unwrap_task(api_key, model_uri, is_task_id=False)
            task["meshy_task_id"] = unwrap_id

            while task.get("status") not in ("CANCELLED", "FAILED"):
                time.sleep(2.0)
                if task.get("status") == "CANCELLED":
                    break
                res = meshy_client.get_uv_unwrap_task(api_key, unwrap_id)
                status = res.get("status", "").upper()
                progress = res.get("progress", 0)
                task["progress"] = int(progress * 0.45)
                task["status_message"] = f"Stage 1/2: Dedicated UV Unwrapping ({progress}%)..."

                if status == "SUCCEEDED":
                    break
                elif status in ("FAILED", "EXPIRED"):
                    err = res.get("task_error", {}).get("message", "UV Unwrap failed.")
                    raise meshy_client.MeshyAPIError(err)

            # Ready for texturing onto the unwrapped task
            retexture_input = unwrap_id
            is_task_id = True
            enable_orig_uv = True
        elif uv_mode == 'PRESERVE':
            model_uri = meshy_client.encode_file_to_octet_stream_data_uri(glb_path)
            retexture_input = model_uri
            is_task_id = False
            enable_orig_uv = True
        else:  # LEGACY_AUTO
            model_uri = meshy_client.encode_file_to_octet_stream_data_uri(glb_path)
            retexture_input = model_uri
            is_task_id = False
            enable_orig_uv = False

        if task.get("status") == "CANCELLED":
            return

        # --- Stage 2: Retexture with Image Style Reference ---
        task["status_message"] = "Stage 2/2: Submitting Retexturing Task..."
        task["progress"] = 50 if uv_mode == 'NEW_UNWRAP' else 5

        retexture_id = meshy_client.create_retexture_task(
            api_key=api_key,
            model_uri_or_task_id=retexture_input,
            image_style_uri=image_ref_uri,
            text_style_prompt=text_prompt,
            enable_original_uv=enable_orig_uv,
            enable_pbr=enable_pbr,
            remove_lighting=remove_lighting,
            is_task_id=is_task_id,
            ai_model=ai_model,
            texture_resolution=texture_resolution,
            multiview_uris=[image_ref_uri, *extra_view_uris] if extra_view_uris else None
        )
        task["meshy_task_id"] = retexture_id

        while task.get("status") not in ("CANCELLED", "FAILED"):
            time.sleep(2.0)
            if task.get("status") == "CANCELLED":
                break
            res = meshy_client.get_retexture_task(api_key, retexture_id)
            status = res.get("status", "").upper()
            progress = res.get("progress", 0)

            base_progress = 50 if uv_mode == 'NEW_UNWRAP' else 0
            scale = 0.5 if uv_mode == 'NEW_UNWRAP' else 1.0
            task["progress"] = int(base_progress + (progress * scale))
            task["status_message"] = f"Generating PBR Textures from image... ({progress}%)"

            if status == "SUCCEEDED":
                model_urls = res.get("model_urls", {})
                glb_url = model_urls.get("glb")
                if not glb_url:
                    raise meshy_client.MeshyAPIError("Retexture succeeded, but no GLB download URL was returned.")

                task["status_message"] = "Downloading textured model..."
                out_path = os.path.join(cache_dir, f"meshy_textured_{retexture_id}.glb")
                meshy_client.download_file(glb_url, out_path)
                task["result_filepath"] = out_path
                task["progress"] = 100
                task["status"] = "COMPLETED"
                break
            elif status in ("FAILED", "EXPIRED"):
                err = res.get("task_error", {}).get("message", "Retexturing task failed.")
                raise meshy_client.MeshyAPIError(err)

    except Exception as e:
        task["status"] = "FAILED"
        task["error"] = str(e)
    finally:
        TASK_STATE["finished"] = True


def _run_remesh_worker(task, api_key, glb_path, topology, polycount, cache_dir):
    try:
        task["status_message"] = "Encoding model & submitting retopology..."
        task["progress"] = 5

        # GLB always triangulates, so quad results come back as FBX
        fmt = "fbx" if topology == "quad" else "glb"
        model_uri = meshy_client.encode_file_to_octet_stream_data_uri(glb_path)
        task_id = meshy_client.create_remesh_task(
            api_key, model_uri, topology=topology, target_polycount=polycount, target_formats=(fmt, "glb")
        )
        task["meshy_task_id"] = task_id

        while task.get("status") not in ("CANCELLED", "FAILED"):
            time.sleep(2.0)
            if task.get("status") == "CANCELLED":
                break
            res = meshy_client.get_remesh_task(api_key, task_id)
            status = res.get("status", "").upper()
            progress = res.get("progress", 0)
            task["progress"] = max(progress, task["progress"])
            task["status_message"] = f"Retopologizing mesh... ({progress}%)"

            if status == "SUCCEEDED":
                model_urls = res.get("model_urls", {})
                url = model_urls.get(fmt)
                if not url:
                    fmt = "glb"
                    url = model_urls.get("glb")
                if not url:
                    raise meshy_client.MeshyAPIError("Remesh succeeded, but no model download URL was returned.")

                task["status_message"] = "Downloading retopologized model..."
                out_path = os.path.join(cache_dir, f"meshy_remesh_{task_id}.{fmt}")
                meshy_client.download_file(url, out_path)
                task["result_filepath"] = out_path
                task["progress"] = 100
                task["status"] = "COMPLETED"
                break
            elif status in ("FAILED", "EXPIRED"):
                error_msg = res.get("task_error", {}).get("message", "Remesh task failed.")
                raise meshy_client.MeshyAPIError(error_msg)

    except Exception as e:
        task["status"] = "FAILED"
        task["error"] = str(e)
    finally:
        TASK_STATE["finished"] = True


def register_credit_refresher():
    if _refresh_credits_async not in CREDIT_REFRESHERS:
        CREDIT_REFRESHERS.append(_refresh_credits_async)


def unregister_credit_refresher():
    if _refresh_credits_async in CREDIT_REFRESHERS:
        CREDIT_REFRESHERS.remove(_refresh_credits_async)
