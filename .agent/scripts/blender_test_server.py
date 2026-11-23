"""Job server for a long-lived test Blender (started by blender_test.py; runs inside Blender via --python).

It watches a jobs folder. For every new <name>.py job it:
  1. reloads the RexTools add-on from this repo (unregister, drop its modules, import, register),
  2. loads the factory startup scene (unless the job sets RESET = False),
  3. runs the job with helpers in its namespace (see JobHelpers), capturing print() into <name>.log,
  4. writes <name>.done.
A job may define driver(): a generator that yields seconds to wait, so it can drive the UI with simulated
events between waits (Blender must run with --enable-event-simulate). A job named "stop.py" quits Blender.
The server writes heartbeat.txt every half second so the client knows it is alive.
"""
import contextlib
import io
import os
import sys
import time
import traceback
from pathlib import Path

import bpy

REPO_PARENT = str(Path(__file__).resolve().parents[3])        # folder that holds the RexToolsBlender package
ADDON = Path(__file__).resolve().parents[2].name                 # "RexToolsBlender"
JOBS = Path(os.environ.get("REX_TEST_JOBS", Path(__file__).resolve().parents[1] / "scratch" / "blender_jobs"))
JOBS.mkdir(parents=True, exist_ok=True)
if REPO_PARENT not in sys.path:
    sys.path.insert(0, REPO_PARENT)

_state = {"job": None, "gen": None, "log": None, "ns": None, "beat": 0.0}


def _log(text):
    if _state["log"] is not None:
        _state["log"].write(text)
        _state["log"].flush()


def reload_addon():
    mod = sys.modules.get(ADDON)
    if mod is not None:
        try:
            mod.unregister()
        except Exception:
            _log("[server] unregister failed:\n" + traceback.format_exc())
    for name in [m for m in sys.modules if m == ADDON or m.startswith(ADDON + ".")]:
        del sys.modules[name]
    mod = __import__(ADDON)
    mod.register()
    return mod


def _window():
    return bpy.context.window_manager.windows[0]


class JobHelpers:
    """Handy for UI tests. ov is a context override for the biggest 3D View."""

    def __init__(self):
        self.refresh()

    def refresh(self):
        self.win = _window()
        self.area = max((a for a in self.win.screen.areas if a.type == 'VIEW_3D'), key=lambda a: a.width * a.height)
        self.region = next(r for r in self.area.regions if r.type == 'WINDOW')
        self.ov = dict(window=self.win, area=self.area, region=self.region)
        self.rv3d = self.area.spaces.active.region_3d

    def to_window(self, world_point):
        """Window pixel (x, y) of a world point in the 3D View."""
        from bpy_extras import view3d_utils
        c = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, world_point)
        return int(self.region.x + c.x), int(self.region.y + c.y)

    def key(self, k, x=None, y=None, **mods):
        x = self.region.x + self.region.width // 2 if x is None else x
        y = self.region.y + self.region.height // 2 if y is None else y
        self.win.event_simulate(k, 'PRESS', x=x, y=y, **mods)
        self.win.event_simulate(k, 'RELEASE', x=x, y=y, **mods)

    def move(self, x, y, **mods):
        self.win.event_simulate('MOUSEMOVE', 'NOTHING', x=int(x), y=int(y), **mods)

    def drag(self, points, step=0.02, **mods):
        """Generator: press at the first point, move through the rest, release. Use with `yield from`."""
        x0, y0 = points[0]
        self.win.event_simulate('LEFTMOUSE', 'PRESS', x=int(x0), y=int(y0), **mods)
        yield 0.05
        for x, y in points[1:]:
            self.move(x, y, **mods)
            yield step
        x1, y1 = points[-1]
        self.win.event_simulate('LEFTMOUSE', 'RELEASE', x=int(x1), y=int(y1), **mods)
        yield 0.15

    def line(self, x0, y0, x1, y1, n=20):
        return [(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n) for i in range(n + 1)]

    def redraw(self):
        """Draw the window now. With simulated input Blender only redraws on events, so after changing the view
        from a script the 3D View's matrices (used to aim) stay stale until this runs."""
        with bpy.context.temp_override(window=self.win):
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)
        self.refresh()

    def warm_up(self):
        """Generator: a fresh window drops its first simulated events; send a few harmless ones."""
        for i in range(6):
            self.move(self.region.x + 30 + i, self.region.y + 30)
            yield 0.03

    def screenshot(self, name):
        path = str(JOBS / f"{name}.png")
        with bpy.context.temp_override(**self.ov):
            bpy.ops.screen.screenshot(filepath=path)
        return path

    def paint_scene(self, res=1024, segments=32, float_image=False):
        """UV sphere with an image material in Texture Paint with the 3D Paint tool; returns (obj, image)."""
        with bpy.context.temp_override(**self.ov):
            for o in list(bpy.data.objects):
                bpy.data.objects.remove(o)
            bpy.ops.mesh.primitive_uv_sphere_add(radius=1, segments=segments, ring_count=max(3, segments // 2))
            obj = bpy.context.active_object
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.uv.smart_project(island_margin=0.01)
            bpy.ops.object.mode_set(mode='OBJECT')
            img = bpy.data.images.new("Tex", res, res, float_buffer=float_image)
            img.generated_color = (0.5, 0.5, 0.5, 1)
            mat = bpy.data.materials.new("M")
            node = mat.node_tree.nodes.new("ShaderNodeTexImage")
            node.image = img
            mat.node_tree.links.new(node.outputs[0], mat.node_tree.nodes["Principled BSDF"].inputs[0])
            obj.data.materials.append(mat)
            bpy.ops.view3d.view_selected()
            bpy.ops.ed.undo_push(message="setup")
            bpy.ops.bristle.start()  # needs the Bristle add-on
            bpy.ops.ed.undo_push(message="Enter 3D Paint")
        self.redraw()
        return obj, img


def _say(*args):
    print("##", *args)


def _start(job):
    log = open(job.with_suffix(".log"), "w", encoding="utf-8")
    _state.update(job=job, log=log, gen=None)
    try:
        source = job.read_text(encoding="utf-8")
        if job.stem == "stop":
            log.write("[server] stopping\n")
            log.close()
            job.with_suffix(".done").write_text("ok")
            bpy.ops.wm.quit_blender()
            return
        reload_addon()
        reset = "RESET = False" not in source
        if reset:
            with bpy.context.temp_override(window=_window()):
                bpy.ops.wm.read_homefile(use_factory_startup=True)
        _state["phase_start"] = time.perf_counter()
        _state["reset"] = reset
    except Exception:
        _log("[server] setup failed:\n" + traceback.format_exc())
        _finish("error")
        return
    _state["source"] = source


def _run_job_body():
    """Second tick of a job (after the reset scene settled): exec it, then step its driver if any."""
    job = _state["job"]
    ns = {"__name__": "__job__", "__file__": str(job), "bpy": bpy, "say": _say, "T": JobHelpers(),
          "ADDON": sys.modules[ADDON], "JOBS": JOBS}
    _state["ns"] = ns
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            exec(compile(_state["source"], str(job), "exec"), ns)
            if "driver" in ns:
                _state["gen"] = ns["driver"]()
    except Exception:
        buf.write("[server] job failed:\n" + traceback.format_exc())
        _log(buf.getvalue())
        _finish("error")
        return
    _log(buf.getvalue())
    if _state["gen"] is None:
        _finish("ok")


def _step_driver():
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            wait = next(_state["gen"])
    except StopIteration:
        _log(buf.getvalue())
        _finish("ok")
        return 0.1
    except Exception:
        buf.write("[server] driver failed:\n" + traceback.format_exc())
        _log(buf.getvalue())
        _finish("error")
        return 0.1
    _log(buf.getvalue())
    return max(0.0, float(wait or 0.0))


def _finish(status):
    job = _state["job"]
    log = _state["log"]
    elapsed = time.perf_counter() - _state.get("phase_start", time.perf_counter())
    if log is not None:
        log.write(f"[server] {status} in {elapsed:.1f} s\n")
        log.close()
    job.with_suffix(".done").write_text(status)
    _state.update(job=None, gen=None, log=None, ns=None, source=None)


def _tick():
    now = time.time()
    if now - _state["beat"] > 0.5:
        (JOBS / "heartbeat.txt").write_text(f"{now} {os.getpid()}")
        _state["beat"] = now
    if _state["job"] is not None:
        if _state.get("source") is not None and _state["ns"] is None:
            _run_job_body()
            return 0.05
        if _state["gen"] is not None:
            return _step_driver()
        return 0.05
    pending = sorted((p for p in JOBS.glob("*.py") if not p.with_suffix(".done").exists()
                      and not p.with_suffix(".log").exists()), key=lambda p: p.stat().st_mtime)
    if pending:
        _start(pending[0])
        return 0.3      # let the fresh scene settle before running the job
    return 0.2


bpy.app.timers.register(_tick, first_interval=1.0, persistent=True)
print(f"[blender_test_server] watching {JOBS}")
