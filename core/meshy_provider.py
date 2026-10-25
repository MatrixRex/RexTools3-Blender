"""Meshy implementation of the AIProvider interface (wraps the existing Meshy API workers)."""
from . import meshy_client, notify
from .ai_provider import AIProvider, ProviderError
from .meshy_workers import (
    _get_api_key, _run_image_to_mesh_worker, _run_uv_unwrap_worker,
    _run_chained_unwrap_and_retexture_worker, _run_remesh_worker,
)


class MeshyProvider(AIProvider):
    key = "MESHY"
    label = "Meshy"
    uv_cost = "5 cr"

    def session(self, context):
        api_key = _get_api_key(context)
        if not api_key:
            raise ProviderError("Meshy API key is missing. Set it in RexTools3 Preferences.")
        return api_key

    def image_to_3d(self, api_key, spec, cache_dir):
        if spec.extra_image_paths and spec.mode == "SMART_T2":
            raise ProviderError("Multi-view is not available with Smart Topology T2. Pick a Standard mode.")
        try:
            image_uri = meshy_client.encode_image_file_to_data_uri(spec.image_path)
            extra_uris = [meshy_client.encode_image_file_to_data_uri(p) for p in spec.extra_image_paths]
        except Exception as e:
            raise ProviderError(f"Image encoding error: {e}")
        return _run_image_to_mesh_worker, (
            api_key, image_uri, spec.topology, spec.polycount, spec.symmetry,
            spec.texture, spec.texture and spec.pbr, spec.mode, cache_dir, spec.texture_resolution, extra_uris,
        )

    def uv_unwrap(self, api_key, spec, cache_dir):
        if spec.face_count > 40000:
            notify.warning(f"Model has {spec.face_count:,} faces (> 40,000 limit). Meshy may reject request.")
        return _run_uv_unwrap_worker, (api_key, spec.glb_path, cache_dir)

    def texture(self, api_key, spec, cache_dir):
        try:
            image_uri = meshy_client.encode_image_file_to_data_uri(spec.image_path)
            extra_uris = [meshy_client.encode_image_file_to_data_uri(p) for p in spec.extra_image_paths]
        except Exception as e:
            raise ProviderError(f"Reference image error: {e}")
        return _run_chained_unwrap_and_retexture_worker, (
            api_key, spec.glb_path, image_uri, spec.prompt, spec.pbr, spec.delight,
            spec.uv_mode, cache_dir, spec.ai_model, spec.resolution, extra_uris,
        )

    def remesh(self, api_key, spec, cache_dir):
        return _run_remesh_worker, (api_key, spec.glb_path, spec.topology, spec.polycount, cache_dir)
