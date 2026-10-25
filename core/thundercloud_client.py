"""Thundercloud client: the studio's OpenAI-compatible router (Responses API, image_generation tool).

Pure Python, no bpy: every function here is safe to call from a worker thread.
The key comes from THUNDERCLOUD_KEY or the Codex config written by the Thundercloud setup script
(same lookup as Asset Studio's tc.ts).
"""
import os
import re
import json
import base64
import urllib.request
import urllib.error

BASE_URL = os.environ.get("THUNDERCLOUD_URL", "https://thundercloud.tg.studio/v1")

DEFAULT_CHAT_MODEL = "gpt-6.1-sol"
DEFAULT_IMAGE_MODEL = "gpt-image-2"


class TCError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def load_key() -> str:
    key = os.environ.get("THUNDERCLOUD_KEY", "").strip()
    if key:
        return key
    codex_home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    cfg = os.path.join(codex_home, "config.toml")
    try:
        with open(cfg, "r", encoding="utf-8") as f:
            m = re.search(r'experimental_bearer_token\s*=\s*"([^"]+)"', f.read())
        if m:
            return m.group(1)
    except OSError:
        pass
    return ""


def _request(path: str, body: dict = None, timeout: int = 900) -> dict:
    key = load_key()
    if not key:
        raise TCError("No Thundercloud key. Run the Thundercloud Codex setup or set THUNDERCLOUD_KEY.", 401)
    req = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise TCError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}", e.code) from None
    except urllib.error.URLError as e:
        raise TCError(f"Cannot reach Thundercloud: {e.reason}") from None
    except (TimeoutError, OSError) as e:
        raise TCError(f"Thundercloud request failed: {e}") from None


def _data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _output_text(resp: dict) -> str:
    if resp.get("output_text"):
        return resp["output_text"]
    parts = []
    for item in resp.get("output", []):
        for c in item.get("content", []) or []:
            if c.get("type") in ("output_text", "text"):
                parts.append(c.get("text", ""))
    return "".join(parts)


def list_models() -> list:
    data = _request("/models", timeout=30)
    return sorted(m.get("id", "") for m in data.get("data", []) if m.get("id"))


def edit_image(prompt: str, image_png: bytes, mask_png: bytes = None, references=(),
               chat_model: str = DEFAULT_CHAT_MODEL, image_model: str = DEFAULT_IMAGE_MODEL,
               quality: str = "medium", background: str = "opaque") -> bytes:
    """Edit image_png as the prompt says; returns PNG bytes.

    mask_png applies to the first image: transparent pixels may change, opaque pixels stay.
    background: "opaque" (default; left free, the model may answer the masked area with a transparent hole),
    "transparent" or "auto".
    The router ignores the requested size and answers with a roughly square ~1.5 MP image.
    """
    tool = {"type": "image_generation", "model": image_model, "size": "1024x1024",
            "quality": quality, "output_format": "png"}
    if background != "auto":
        tool["background"] = background
    if mask_png:
        tool["input_image_mask"] = {"image_url": _data_url(mask_png)}
    content = [{"type": "input_text", "text": prompt},
               {"type": "input_image", "image_url": _data_url(image_png)}]
    content += [{"type": "input_image", "image_url": _data_url(r)} for r in references if r]
    resp = _request("/responses", {
        "model": chat_model,
        "input": [{"role": "user", "content": content}],
        "tools": [tool],
        "tool_choice": {"type": "image_generation"},
    })
    for item in resp.get("output", []):
        if item.get("type") == "image_generation_call" and item.get("result"):
            return base64.b64decode(item["result"])
    raise TCError(f"No image returned. Model said: {_output_text(resp)[:300]}")
