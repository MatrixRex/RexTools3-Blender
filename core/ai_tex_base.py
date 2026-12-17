"""AI Texturing: give an object that has no Base Color image texture one (an empty material, no material, or a
plain Base Color), so there is a texture for the projections to be baked into.

Only unlinked Base Color inputs are given a texture; a Base Color fed by something else is left alone.
"""
import bpy

from . import view_capture as vc

DEFAULT_COLOUR = (0.8, 0.8, 0.8, 1.0)


def _principled(mat):
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is not None:
        return bsdf
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    out = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL'), None)
    if out is None:
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        out.location = (bsdf.location.x + 300, bsdf.location.y)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return bsdf


def _new_image(name, size, colour):
    img = bpy.data.images.new(name, size, size, alpha=False)
    img.generated_color = (*colour[:3], 1.0)
    img.colorspace_settings.name = "sRGB"
    return img


def ensure_base_textures(obj, size):
    """Add a base colour image to every material slot of `obj` that lacks one. Returns the number added.

    Raises RuntimeError when the mesh has no UV map or a slot's Base Color is driven by something that is not
    an image."""
    if obj.type != 'MESH':
        raise RuntimeError("Select a mesh")
    if not obj.data.uv_layers:
        raise RuntimeError(f"'{obj.name}' has no UV map: unwrap it first")
    if not obj.material_slots:
        obj.data.materials.append(None)
    have = vc.target_images(obj)
    added = 0
    for i, slot in enumerate(obj.material_slots):
        if i in have:
            continue
        mat = slot.material
        if mat is None:
            mat = bpy.data.materials.new(f"{obj.name}_Material")
            slot.material = mat
        if not mat.use_nodes:
            mat.use_nodes = True
        nt = mat.node_tree
        bsdf = _principled(mat)
        sock = bsdf.inputs["Base Color"]
        if sock.links:
            raise RuntimeError(f"'{mat.name}': Base Color is driven by something other than an image texture")
        colour = tuple(sock.default_value) if sock.default_value else DEFAULT_COLOUR
        img = _new_image(f"{obj.name}_{mat.name}_BaseColor", size, colour)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.location = (bsdf.location.x - 400, bsdf.location.y + 200)
        nt.links.new(tex.outputs["Color"], sock)
        nt.nodes.active = tex  # Workbench and Texture Paint pick the new texture up
        added += 1
    return added
