"""Nano Banana 3 through the agy (Antigravity) CLI: the agent's built-in image generator edits a picture we hand it
as files in a temp folder and saves the answer next to them.

Pure Python, no bpy: safe on a worker thread. Needs `agy` signed in (PATH or %LOCALAPPDATA%\agy\bin).
"""
import os
import shutil
import subprocess
import tempfile

TIMEOUT = 600
RESULT = "result.png"


class AgyError(Exception):
    pass


def _exe():
    path = shutil.which("agy")
    if path:
        return path
    local = os.path.join(os.environ.get("LOCALAPPDATA", ""), "agy", "bin", "agy.exe")
    if os.path.isfile(local):
        return local
    raise AgyError("agy CLI not found. Install Antigravity CLI and sign in.")


def generate_edit(prompt: str, image_png: bytes, references=()) -> bytes:
    """Restyle image_png as the prompt says (references = style images); returns the answer's image file bytes."""
    exe = _exe()
    with tempfile.TemporaryDirectory(prefix="rex_agy_") as work:
        with open(os.path.join(work, "input.png"), "wb") as f:
            f.write(image_png)
        names = []
        for i, ref in enumerate(r for r in references if r):
            name = f"reference_{i + 1}.png"
            with open(os.path.join(work, name), "wb") as f:
                f.write(ref)
            names.append(name)
        task = (f"Use your image generation tool to edit the image input.png in the current directory as the "
                f"instructions below say, and save the finished image as {RESULT} in the current directory. "
                f"Do not change anything else and do not write any other files.")
        if names:
            task += " Style reference images: " + ", ".join(names) + "."
        task += "\n\n" + prompt
        try:
            run = subprocess.run([exe, "-p", task, "--dangerously-skip-permissions", "--print-timeout",
                                  f"{TIMEOUT}s"], cwd=work, capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=TIMEOUT + 60,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise AgyError("agy timed out") from None
        out = os.path.join(work, RESULT)
        if not os.path.isfile(out):
            raise AgyError(f"agy produced no image. {(run.stdout or run.stderr or '').strip()[-300:]}")
        with open(out, "rb") as f:
            return f.read()
