"""ensure_base_textures on an empty material, no material, and a UV-less mesh."""
import importlib
import bpy

base = importlib.import_module(f"{ADDON.__name__}.core.ai_tex_base")
vc = importlib.import_module(f"{ADDON.__name__}.core.view_capture")

bpy.ops.mesh.primitive_cylinder_add()
obj = bpy.context.view_layer.objects.active
mat = bpy.data.materials.new("Empty")
mat.use_nodes = True
obj.data.materials.append(mat)
assert not vc.target_images(obj)
assert base.ensure_base_textures(obj, 256) == 1
img = vc.target_images(obj)[0]
assert img.size[0] == 256, img.size
assert base.ensure_base_textures(obj, 256) == 0

bpy.ops.mesh.primitive_cube_add()
o2 = bpy.context.view_layer.objects.active
assert base.ensure_base_textures(o2, 128) == 1
assert o2.material_slots[0].material and vc.target_images(o2)

o2.data.uv_layers.clear() if hasattr(o2.data.uv_layers, "clear") else None
try:
    base.ensure_base_textures(o2, 128)
    if not o2.data.uv_layers:
        raise AssertionError("expected no-UV error")
except RuntimeError as e:
    print("no-UV ok:", e)
print("ALL OK")
