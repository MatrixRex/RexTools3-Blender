"""Run test jobs in a long-lived test Blender instead of launching Blender for every test.

    python .agent/scripts/blender_test.py run path/to/job.py [--timeout 300]   start if needed, run, print log
    python .agent/scripts/blender_test.py start                                start the test Blender
    python .agent/scripts/blender_test.py status
    python .agent/scripts/blender_test.py stop

The test Blender runs .agent/scripts/blender_test_server.py with --factory-startup, Vulkan and
--enable-event-simulate (it ignores real mouse and keyboard input). Each job gets the add-on reloaded from this
repo and a fresh factory scene; see the server's docstring for what a job can use. Set BLENDER to pick the
executable. Jobs, logs and screenshots go to .agent/scratch/blender_jobs/.
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE / "blender_test_server.py"
JOBS = Path(os.environ.get("REX_TEST_JOBS", HERE.parent / "scratch" / "blender_jobs"))
BLENDER = os.environ.get("BLENDER", r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")


def alive(max_age=3.0):
    beat = JOBS / "heartbeat.txt"
    try:
        stamp = float(beat.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    return time.time() - stamp < max_age


def start(wait=90.0):
    if alive():
        print("test Blender already running")
        return True
    JOBS.mkdir(parents=True, exist_ok=True)
    # Leftovers from a crashed run would never be picked up again.
    for p in JOBS.glob("*.log"):
        if not p.with_suffix(".done").exists():
            p.unlink()
    out = open(JOBS / "blender_stdout.txt", "w")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    subprocess.Popen([BLENDER, "--factory-startup", "--gpu-backend", "vulkan", "--enable-event-simulate",
                      "--python", str(SERVER)], stdout=out, stderr=subprocess.STDOUT, creationflags=flags,
                     env=dict(os.environ, REX_TEST_JOBS=str(JOBS)))
    end = time.time() + wait
    while time.time() < end:
        if alive():
            print("test Blender started")
            return True
        time.sleep(0.5)
    print("test Blender did not start; see", JOBS / "blender_stdout.txt")
    return False


def run(job, timeout):
    if not alive() and not start():
        return 2
    src = Path(job)
    name = f"{src.stem}_{int(time.time() * 1000)}"
    target = JOBS / f"{name}.py"
    shutil.copyfile(src, target.with_suffix(".tmp"))
    os.replace(target.with_suffix(".tmp"), target)   # appear complete, never half-written
    done, log = target.with_suffix(".done"), target.with_suffix(".log")
    end = time.time() + timeout
    while time.time() < end:
        if done.exists():
            print(log.read_text(encoding="utf-8"), end="")
            return 0 if done.read_text().strip() == "ok" else 1
        if not alive(10.0):
            print("test Blender stopped responding (crashed?); see", JOBS / "blender_stdout.txt")
            if log.exists():
                print(log.read_text(encoding="utf-8"), end="")
            return 3
        time.sleep(0.2)
    print(f"timed out after {timeout} s")
    if log.exists():
        print(log.read_text(encoding="utf-8"), end="")
    return 4


def stop():
    if not alive():
        print("test Blender not running")
        return 0
    (JOBS / "stop.py").write_text("# stop\n")
    for _ in range(40):
        if not alive(1.5):
            break
        time.sleep(0.25)
    for p in ("stop.py", "stop.log", "stop.done"):
        try:
            (JOBS / p).unlink()
        except OSError:
            pass
    print("test Blender stopped")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("job")
    r.add_argument("--timeout", type=float, default=300.0)
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("status")
    a = ap.parse_args()
    if a.cmd == "run":
        sys.exit(run(a.job, a.timeout))
    if a.cmd == "start":
        sys.exit(0 if start() else 2)
    if a.cmd == "stop":
        sys.exit(stop())
    print("running" if alive() else "not running")


if __name__ == "__main__":
    main()
