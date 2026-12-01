"""Job queue shared between Blender and the RexTools3 Chrome extension for Tripo Studio.

Blender queues a *job* (image-to-3D, or UV/texture on an external model). The extension, running inside a
logged-in Tripo Studio tab, claims it, performs the Studio web calls with the user's own session, reports
progress and uploads the finished model file back. Pure Python (no bpy) so it is easy to test.
"""
import os
import time
import uuid
import threading

_LOCK = threading.RLock()
JOBS = {}
_RUNNERS = {}  # runner_id -> {"seen": float, "logged_in": bool, "credits": int}

# Updated by the extension heartbeat (core/tripo_bridge_http.py).
STATE = {
    "runner_seen": 0.0,   # last heartbeat from a Tripo Studio tab
    "logged_in": False,   # the tab has captured the session headers it needs
    "credits": -1,        # Tripo wallet balance reported by the tab
}

RUNNER_TIMEOUT = 20.0     # seconds without heartbeat before the tab counts as gone
FINISHED = ("done", "failed", "cancelled")


def _sync_state_locked(now=None):
    if now is None:
        now = time.time()
    stale = [rid for rid, info in _RUNNERS.items() if (now - info["seen"]) >= RUNNER_TIMEOUT]
    for rid in stale:
        _RUNNERS.pop(rid, None)

    if not _RUNNERS:
        STATE["runner_seen"] = 0.0
        STATE["logged_in"] = False
        return

    STATE["runner_seen"] = max(info["seen"] for info in _RUNNERS.values())
    logged_runners = [info for info in _RUNNERS.values() if info["logged_in"]]
    STATE["logged_in"] = bool(logged_runners)
    with_credits = [info for info in logged_runners if info["credits"] >= 0]
    if with_credits:
        STATE["credits"] = max(with_credits, key=lambda info: info["seen"])["credits"]


def _touch_active_runner():
    with _LOCK:
        now = time.time()
        prev = _RUNNERS.get("job")
        _RUNNERS["job"] = {
            "seen": now,
            "logged_in": True,
            "credits": prev["credits"] if prev else -1,
        }
        _sync_state_locked(now)


def runner_ready() -> bool:
    with _LOCK:
        _sync_state_locked()
        return (time.time() - STATE["runner_seen"]) < RUNNER_TIMEOUT and STATE["logged_in"]


def runner_connected() -> bool:
    with _LOCK:
        _sync_state_locked()
        return (time.time() - STATE["runner_seen"]) < RUNNER_TIMEOUT


def heartbeat(logged_in: bool, credits=None, runner_id="default") -> bool:
    with _LOCK:
        now = time.time()
        _sync_state_locked(now)
        before = (
            (now - STATE["runner_seen"]) < RUNNER_TIMEOUT and STATE["logged_in"],
            (now - STATE["runner_seen"]) < RUNNER_TIMEOUT,
            STATE["credits"],
        )
        rid = str(runner_id or "default")
        prev_credits = _RUNNERS.get(rid, {}).get("credits", -1)
        parsed_credits = int(credits) if isinstance(credits, (int, float)) and credits >= 0 else prev_credits
        _RUNNERS[rid] = {
            "seen": now,
            "logged_in": bool(logged_in),
            "credits": parsed_credits,
        }
        _sync_state_locked(now)
        after = (
            (now - STATE["runner_seen"]) < RUNNER_TIMEOUT and STATE["logged_in"],
            (now - STATE["runner_seen"]) < RUNNER_TIMEOUT,
            STATE["credits"],
        )
        return before != after


def create_job(kind: str, params: dict, files: dict, out_dir: str) -> dict:
    """files maps an input name (e.g. 'image', 'model') to a path on disk."""
    job = {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "params": dict(params),
        "files": {k: v for k, v in files.items() if v},
        "out_dir": out_dir,
        "status": "queued",       # queued -> running -> done | failed | cancelled
        "progress": 0,
        "message": "Waiting for Tripo Studio tab...",
        "result_path": "",
        "error": "",
        "created": time.time(),
    }
    with _LOCK:
        JOBS[job["id"]] = job
        _prune()
    return job


def _prune(keep=30):
    done = [j for j in JOBS.values() if j["status"] in FINISHED]
    for j in sorted(done, key=lambda x: x["created"])[:-keep]:
        JOBS.pop(j["id"], None)


def get_job(job_id: str):
    with _LOCK:
        return JOBS.get(job_id)


def pending_count() -> int:
    with _LOCK:
        return sum(1 for j in JOBS.values() if j["status"] == "queued")


def claim_next():
    """Atomically hand the oldest queued job to the extension; returns the public job description."""
    with _LOCK:
        queued = sorted((j for j in JOBS.values() if j["status"] == "queued"), key=lambda x: x["created"])
        if not queued:
            return None
        job = queued[0]
        job["status"] = "running"
        job["message"] = "Starting..."
        _touch_active_runner()
        return public_view(job)


def public_view(job: dict) -> dict:
    return {
        "id": job["id"],
        "kind": job["kind"],
        "params": job["params"],
        "files": {name: {"size": os.path.getsize(p) if os.path.isfile(p) else 0, "name": os.path.basename(p)}
                  for name, p in job["files"].items()},
    }


def input_path(job_id: str, name: str) -> str:
    job = get_job(job_id)
    if not job:
        return ""
    path = job["files"].get(name, "")
    return path if path and os.path.isfile(path) else ""


def update(job_id: str, progress=None, message=None) -> bool:
    """Record progress from the extension. Returns False if the job was cancelled."""
    with _LOCK:
        _touch_active_runner()
        job = JOBS.get(job_id)
        if not job:
            return False
        if job["status"] == "cancelled":
            return False
        if isinstance(progress, (int, float)):
            job["progress"] = max(job["progress"], min(99, int(progress)))
        if message:
            job["message"] = str(message)[:160]
        return True


def finish(job_id: str, result_path: str):
    with _LOCK:
        _touch_active_runner()
        job = JOBS.get(job_id)
        if job and job["status"] != "cancelled":
            job["result_path"] = result_path
            job["progress"] = 100
            job["status"] = "done"


def fail(job_id: str, error: str):
    with _LOCK:
        _touch_active_runner()
        job = JOBS.get(job_id)
        if job and job["status"] not in FINISHED:
            job["error"] = str(error)[:300]
            job["status"] = "failed"


def cancel(job_id: str):
    with _LOCK:
        job = JOBS.get(job_id)
        if job and job["status"] not in FINISHED:
            job["status"] = "cancelled"
            job["message"] = "Cancelled"
