"""HTTP routes the Tripo Studio extension uses to claim jobs, report progress and return results.

Called from the bridge request handler in operators/ai_web_bridge.py before its own routes.

Browser safety: every route needs the custom ``X-Rex-Bridge`` header (forces a CORS preflight for web
pages) and, when an Origin is sent, it must be Tripo Studio or the extension itself.
"""
import os
import re
import json
from urllib.parse import urlparse, parse_qs

from . import tripo_bridge

ALLOWED_ORIGINS = {"https://studio.tripo3d.ai", "https://www.tripo3d.ai", "https://tripo3d.ai"}
BRIDGE_HEADER = "X-Rex-Bridge"
_JOB_RE = re.compile(r"^/jobs/([0-9a-f]{12})(?:/(input|update|result|fail)(?:/([\w.\-]+))?)?$")


def _origin_ok(origin: str) -> bool:
    return not origin or origin in ALLOWED_ORIGINS or origin.startswith("chrome-extension://")


def _cors(handler, origin: str):
    if origin:
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", f"Content-Type, {BRIDGE_HEADER}")
    handler.send_header("Access-Control-Allow-Private-Network", "true")


def _json(handler, origin, code, payload):
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(code)
    _cors(handler, origin)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _empty(handler, origin, code):
    handler.send_response(code)
    _cors(handler, origin)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def _read_json(handler) -> dict:
    n = int(handler.headers.get("Content-Length", 0) or 0)
    if n <= 0:
        return {}
    try:
        return json.loads(handler.rfile.read(n).decode("utf-8"))
    except Exception:
        return {}


def is_job_route(path: str) -> bool:
    return path.startswith("/jobs") or path == "/bridge/runner"


def handle(handler, method: str) -> bool:
    """Serve a job route. Returns False if `handler.path` is not one of ours."""
    parsed = urlparse(handler.path)
    path = parsed.path.rstrip("/")
    if not is_job_route(path):
        return False

    origin = handler.headers.get("Origin", "")

    if method == "OPTIONS":
        if _origin_ok(origin):
            _empty(handler, origin, 200)
        else:
            _empty(handler, "", 403)
        return True

    if not _origin_ok(origin) or handler.headers.get(BRIDGE_HEADER) != "1":
        _empty(handler, "", 403)
        return True

    if method == "POST" and path == "/bridge/runner":
        data = _read_json(handler)
        changed = tripo_bridge.heartbeat(
            data.get("logged_in", False),
            data.get("credits"),
            runner_id=data.get("runner_id") or "default",
        )
        if changed and hasattr(handler, "_on_runner_state_changed"):
            handler._on_runner_state_changed()
        _json(handler, origin, 200, {"ok": True, "pending": tripo_bridge.pending_count()})
        return True

    if method == "GET" and path == "/jobs/next":
        job = tripo_bridge.claim_next()
        if job is None:
            _empty(handler, origin, 204)
        else:
            _json(handler, origin, 200, job)
        return True

    m = _JOB_RE.match(path)
    if not m:
        _empty(handler, origin, 404)
        return True
    job_id, action, name = m.groups()
    job = tripo_bridge.get_job(job_id)
    if job is None:
        _empty(handler, origin, 404)
        return True

    if method == "GET" and action is None:
        _json(handler, origin, 200, {"status": job["status"]})
    elif method == "GET" and action == "input" and name:
        _send_input(handler, origin, job_id, name)
    elif method == "POST" and action == "update":
        data = _read_json(handler)
        alive = tripo_bridge.update(job_id, data.get("progress"), data.get("message"))
        _json(handler, origin, 200, {"cancelled": not alive})
    elif method == "POST" and action == "fail":
        tripo_bridge.fail(job_id, _read_json(handler).get("error", "Unknown error"))
        _json(handler, origin, 200, {"ok": True})
    elif method == "POST" and action == "result":
        _receive_result(handler, origin, job, parse_qs(parsed.query))
    else:
        _empty(handler, origin, 404)
    return True


def _send_input(handler, origin, job_id, name):
    path = tripo_bridge.input_path(job_id, name)
    if not path:
        _empty(handler, origin, 404)
        return
    handler.send_response(200)
    _cors(handler, origin)
    handler.send_header("Content-Type", "application/octet-stream")
    handler.send_header("Content-Length", str(os.path.getsize(path)))
    handler.end_headers()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            handler.wfile.write(chunk)


def _receive_result(handler, origin, job, query):
    filename = os.path.basename((query.get("filename") or ["tripo_result.glb"])[0])
    filename = re.sub(r"[^\w.\-]", "_", filename) or "tripo_result.glb"
    length = int(handler.headers.get("Content-Length", 0) or 0)
    if length <= 0:
        _json(handler, origin, 400, {"error": "empty result"})
        return

    os.makedirs(job["out_dir"], exist_ok=True)
    final_path = os.path.join(job["out_dir"], f"tripo_{job['id']}_{filename}")
    part_path = final_path + ".part"
    remaining = length
    with open(part_path, "wb") as f:
        while remaining > 0:
            chunk = handler.rfile.read(min(65536, remaining))
            if not chunk:
                break
            f.write(chunk)
            remaining -= len(chunk)
    if remaining > 0:
        os.remove(part_path)
        _json(handler, origin, 400, {"error": "truncated upload"})
        return
    os.replace(part_path, final_path)
    tripo_bridge.finish(job["id"], final_path)
    _json(handler, origin, 200, {"ok": True})
