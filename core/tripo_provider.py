"""Tripo Studio implementation of the AIProvider interface.

There is no Tripo API key: jobs go through core/tripo_bridge.py to the RexTools3 Chrome extension, which
performs the Studio calls inside the logged-in tab and sends the finished model back.
"""
import time

from . import tripo_bridge
from .ai_provider import AIProvider, ProviderError

# Seconds a job may sit unclaimed before we tell the user the Studio tab is missing.
_NO_RUNNER_HINT_AFTER = 8.0


def _run_job_worker(task, kind, params, files, cache_dir):
    job = None
    try:
        job = tripo_bridge.create_job(kind, params, files, cache_dir)
        task["meshy_task_id"] = job["id"]
        task["status_message"] = "Waiting for Tripo Studio tab..."
        started = time.time()

        while task.get("status") not in ("CANCELLED", "FAILED"):
            time.sleep(1.0)
            if task.get("status") == "CANCELLED":
                tripo_bridge.cancel(job["id"])
                break

            status = job["status"]
            if status == "queued":
                if not tripo_bridge.runner_ready() and time.time() - started > _NO_RUNNER_HINT_AFTER:
                    task["status_message"] = "Open studio.tripo3d.ai in Chrome and log in (extension on)..."
                continue

            task["progress"] = max(task.get("progress", 0), job["progress"])
            if job["message"]:
                task["status_message"] = job["message"]

            if status == "done":
                task["result_filepath"] = job["result_path"]
                task["progress"] = 100
                task["status"] = "COMPLETED"
                break
            if status == "failed":
                raise ProviderError(job["error"] or "Tripo job failed.")
            if status == "cancelled":
                task["status"] = "CANCELLED"
                break
    except Exception as e:
        task["status"] = "FAILED"
        task["error"] = str(e)
        if job:
            tripo_bridge.cancel(job["id"])


class TripoProvider(AIProvider):
    key = "TRIPO"
    label = "Tripo"
    uv_cost = "20 cr"

    def session(self, context):
        # A missing Studio tab is not an error here: the extension opens one and the worker shows a hint.
        from ..operators.ai_web_bridge import ensure_bridge_server
        if not ensure_bridge_server():
            raise ProviderError("Could not start the local bridge server (port busy?).")
        return True

    def image_to_3d(self, session, spec, cache_dir):
        params = {
            "name": spec.name,
            "face_limit": int(spec.polycount),
            "quad": spec.topology == "quad",
            "symmetry": spec.symmetry == "on",
            "model_version": spec.model_version,
            "texture": bool(spec.texture),
            "texture_quality": spec.texture_quality,
            "delight": bool(spec.delight),
        }
        return _run_job_worker, ("image_to_3d", params, {"image": spec.image_path}, cache_dir)

    def uv_unwrap(self, session, spec, cache_dir):
        params = {"name": spec.name, "uv": True, "texture": False}
        return _run_job_worker, ("edit_model", params, {"model": spec.glb_path}, cache_dir)

    def texture(self, session, spec, cache_dir):
        if not spec.image_path:
            raise ProviderError("Tripo texturing needs a reference image.")
        params = {
            "name": spec.name,
            "uv": spec.uv_mode == "NEW_UNWRAP",
            "texture": True,
            "texture_quality": spec.texture_quality,
            "delight": bool(spec.delight),
        }
        return _run_job_worker, ("edit_model", params, {"model": spec.glb_path, "image": spec.image_path}, cache_dir)
