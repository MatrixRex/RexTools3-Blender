"""Provider-neutral request specs and registry for AI 3D generators (Meshy, Tripo).

Operators snapshot the UI settings into a spec, ask the active provider for a ``(worker, args)`` pair and
hand it to ``ai_queue._queue_task``. Provider methods run on the main thread; the returned worker runs on
a background thread and drives ``task`` (progress, status_message, result_filepath, status) to completion.
"""
from dataclasses import dataclass

PROVIDER_KEYS = ("MESHY", "TRIPO")


class ProviderError(Exception):
    """Raised on the main thread when a request cannot be started (missing key, no image, ...)."""


@dataclass
class ImageTo3DSpec:
    image_path: str
    polycount: int = 30000
    topology: str = "triangle"       # 'triangle' | 'quad'
    symmetry: str = "auto"           # 'auto' | 'on' | 'off'
    texture: bool = True
    pbr: bool = True
    # Meshy only
    extra_image_paths: tuple = ()    # multi-view: left/back/right; image_path is the front
    mode: str = "SMART_T2"
    texture_resolution: str = "4k"
    # Tripo only
    model_version: str = ""
    texture_quality: str = "detailed"
    delight: bool = True
    name: str = "model"


@dataclass
class UnwrapSpec:
    glb_path: str
    name: str = "model"
    face_count: int = 0


@dataclass
class TextureSpec:
    glb_path: str
    image_path: str
    prompt: str = ""
    pbr: bool = True
    delight: bool = True
    uv_mode: str = "NEW_UNWRAP"      # 'NEW_UNWRAP' | 'PRESERVE' | 'LEGACY_AUTO'
    resolution: str = "4k"
    ai_model: str = "latest"         # Meshy only
    extra_image_paths: tuple = ()    # Meshy only, multi-view: left/back/right; image_path is the front
    texture_quality: str = "detailed"  # Tripo only
    name: str = "model"


@dataclass
class RemeshSpec:
    glb_path: str
    topology: str = "quad"           # 'triangle' | 'quad'
    polycount: int = 5000
    name: str = "model"


class AIProvider:
    key = ""
    label = ""
    uv_cost = ""            # short cost hint shown on the unwrap button, e.g. "5 cr"

    def session(self, context):
        """Main-thread preflight (credentials, connection). Return an opaque object or raise ProviderError."""
        return None

    def image_to_3d(self, session, spec: ImageTo3DSpec, cache_dir: str):
        raise NotImplementedError

    def uv_unwrap(self, session, spec: UnwrapSpec, cache_dir: str):
        raise NotImplementedError

    def texture(self, session, spec: TextureSpec, cache_dir: str):
        raise NotImplementedError

    def remesh(self, session, spec: RemeshSpec, cache_dir: str):
        raise ProviderError(f"Retopology is not available with {self.label}.")


_PROVIDERS = {}


def get_provider(key: str) -> AIProvider:
    key = (key or "MESHY").upper()
    if key not in _PROVIDERS:
        if key == "TRIPO":
            from .tripo_provider import TripoProvider
            _PROVIDERS[key] = TripoProvider()
        else:
            from .meshy_provider import MeshyProvider
            _PROVIDERS[key] = MeshyProvider()
    return _PROVIDERS[key]
