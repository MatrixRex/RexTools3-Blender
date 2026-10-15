"""Studio Link: lets the standalone Asset Studio app send approved images to AI 3D Studio (Meshy).

A tiny localhost server inside Blender. On start it writes %APPDATA%/AssetStudio/link.json with its port and a
fresh token, so the studio pairs on its own. Security: binds 127.0.0.1 only, checks the Host header and needs
the token (X-Link-Token). Anything touching bpy runs on Blender's main thread through a timer queue.

  GET  /link/hello            Blender version and the open file
  POST /link/load_images      {"items": [{"key", "name", "image", "polycount", "target", "views", "generate"}]} -> {"images": [{"key", "image", "task"?|"error"}]}
                              (loads them; the last one becomes AI 3D Studio's input. Nothing is generated.)
  POST /link/image_to_3d      {"items": [...]} -> {"tasks": [{"key", "task"|"error"}]} (queues generation; older studios)
  GET  /link/status?tasks=a,b {"tasks": {id: {"status", "progress", "message", "error"}}}
"""
import os
import json
import queue
import secrets
import threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

DEFAULT_PORT = 5341
VERSION = 1

STATE = {"server": None, "thread": None, "port": DEFAULT_PORT, "token": "", "received": []}
_main_q = queue.Queue()


def link_file() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "AssetStudio", "link.json")


# ---------------------------------------------------------------------------
# Main-thread bridge (bpy)
# ---------------------------------------------------------------------------

def on_main_thread(fn, timeout=30):
    """Run fn() on Blender's main thread and return its result (raises its exception)."""
    box = {}
    ev = threading.Event()
    _main_q.put((fn, box, ev))
    if not ev.wait(timeout):
        raise TimeoutError("Blender is busy")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def _pump():
    while not _main_q.empty():
        fn, box, ev = _main_q.get()
        try:
            box["result"] = fn()
        except Exception as e:
            box["error"] = e
        ev.set()
    return 0.2 if STATE["server"] else None


# ---------------------------------------------------------------------------
# Blender side
# ---------------------------------------------------------------------------

def _hello():
    import bpy
    return {"app": "rextools-link", "version": VERSION, "blender": bpy.app.version_string,
            "file": bpy.data.filepath or ""}


def _image_to_3d(items):
    from . import studio_blender
    out = studio_blender.image_to_3d(items)
    for r in out:
        if r.get("task"):
            STATE["received"] = (STATE["received"] + [r.get("name", "")])[-20:]
    return out


def _load_images(items):
    from . import studio_blender
    out = studio_blender.load_images(items)
    for r in out:
        if r.get("image"):
            STATE["received"] = (STATE["received"] + [r.get("name", "")])[-20:]
    return out


def _status(ids):
    from .ai_queue import TASK_QUEUE
    want = set(ids)
    tasks = {}
    for t in TASK_QUEUE:
        if t.get("id") in want:
            tasks[t["id"]] = {"status": t.get("status", ""), "progress": t.get("progress", 0),
                              "message": t.get("status_message", ""), "error": str(t.get("error") or "")}
    for i in want - set(tasks):
        tasks[i] = {"status": "UNKNOWN", "progress": 0, "message": "", "error": ""}
    return tasks


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _ok(self):
        host = (self.headers.get("Host", "") or "").lower()
        if host not in (f"127.0.0.1:{STATE['port']}", f"localhost:{STATE['port']}"):
            self._json(421, {"error": "bad host"})
            return False
        if not secrets.compare_digest(self.headers.get("X-Link-Token", ""), STATE["token"] or "-"):
            self._json(401, {"error": "bad token"})
            return False
        return True

    def do_GET(self):
        if not self._ok():
            return
        url = urlparse(self.path)
        try:
            if url.path == "/link/hello":
                return self._json(200, on_main_thread(_hello))
            if url.path == "/link/status":
                ids = [i for i in (parse_qs(url.query).get("tasks") or [""])[0].split(",") if i]
                return self._json(200, {"tasks": on_main_thread(lambda: _status(ids))})
            self._json(404, {"error": "unknown endpoint"})
        except Exception as e:
            self._json(500, {"error": str(e)})

    def do_POST(self):
        if not self._ok():
            return
        url = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            if url.path == "/link/load_images":
                items = body.get("items") or []
                return self._json(200, {"images": on_main_thread(lambda: _load_images(items), timeout=60)})
            if url.path == "/link/image_to_3d":
                items = body.get("items") or []
                return self._json(200, {"tasks": on_main_thread(lambda: _image_to_3d(items), timeout=60)})
            self._json(404, {"error": "unknown endpoint"})
        except Exception as e:
            self._json(500, {"error": str(e)})


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

def start(port: int = DEFAULT_PORT) -> bool:
    import bpy
    if STATE["server"] is not None:
        return True
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        print(f"[Studio Link] cannot listen on {port}: {e}")
        return False
    server.daemon_threads = True
    STATE.update(server=server, port=port, token=secrets.token_urlsafe(24))
    STATE["thread"] = threading.Thread(target=server.serve_forever, daemon=True, name="studio-link")
    STATE["thread"].start()
    if not bpy.app.timers.is_registered(_pump):
        bpy.app.timers.register(_pump, first_interval=0.2, persistent=True)
    try:
        os.makedirs(os.path.dirname(link_file()), exist_ok=True)
        with open(link_file(), "w", encoding="utf-8") as f:
            json.dump({"port": port, "token": STATE["token"], "pid": os.getpid()}, f)
    except OSError as e:
        print(f"[Studio Link] cannot write {link_file()}: {e}")
    return True


def stop():
    server = STATE["server"]
    if server is None:
        return
    STATE["server"] = None
    threading.Thread(target=server.shutdown, daemon=True).start()
    server.server_close()
    try:
        with open(link_file(), "r", encoding="utf-8") as f:
            if json.load(f).get("pid") == os.getpid():
                os.remove(link_file())
    except (OSError, ValueError):
        pass


def running() -> bool:
    return STATE["server"] is not None
