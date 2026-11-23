"""UV checker preview: a viewport-only Geometry Nodes modifier that sets a checker material.

The material only lands on the evaluated mesh, so the object's material slots and the
mesh's materials are never touched. Turning it off just removes the modifier.
"""
import bpy

MATERIAL_NAME = "RexUVChecker"
IMAGE_NAME = "RexUVChecker_Grid"
NODE_GROUP_NAME = "RexUVChecker_GN"
MODIFIER_NAME = "RexUVChecker"
SCENE_COLOR_KEY = "rex_uv_checker_color_type"


def get_modifier(obj):
    if obj is None:
        return None
    mod = obj.modifiers.get(MODIFIER_NAME)
    if mod is not None and mod.type == 'NODES':
        return mod
    return None


def any_applied(scene):
    return any(get_modifier(obj) is not None for obj in scene.objects)


def get_checker_material(pattern='COLOR_GRID', resolution=1024):
    img = bpy.data.images.get(IMAGE_NAME)
    if img is None or tuple(img.size) != (resolution, resolution):
        if img is not None:
            bpy.data.images.remove(img)
        img = bpy.data.images.new(IMAGE_NAME, resolution, resolution)
    img.generated_type = pattern

    mat = bpy.data.materials.get(MATERIAL_NAME)
    if mat is None:
        mat = bpy.data.materials.new(MATERIAL_NAME)
        mat.use_nodes = True
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links
        bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
        tex = nodes.new("ShaderNodeTexImage")
        tex.location = (-400, 300)
        uv = nodes.new("ShaderNodeTexCoord")
        uv.location = (-600, 300)
        links.new(uv.outputs["UV"], tex.inputs["Vector"])
        if bsdf:
            links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])

    tex = next((n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE'), None)
    if tex:
        tex.image = img
        # Solid view's Texture color shows the active image node
        mat.node_tree.nodes.active = tex
    return mat


def get_node_group(mat):
    ng = bpy.data.node_groups.get(NODE_GROUP_NAME)
    if ng is None or ng.bl_idname != 'GeometryNodeTree':
        ng = bpy.data.node_groups.new(NODE_GROUP_NAME, 'GeometryNodeTree')
        ng.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        ng.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        nodes = ng.nodes
        gin = nodes.new("NodeGroupInput")
        gin.location = (-300, 0)
        set_mat = nodes.new("GeometryNodeSetMaterial")
        set_mat.location = (0, 0)
        gout = nodes.new("NodeGroupOutput")
        gout.location = (300, 0)
        ng.links.new(gin.outputs[0], set_mat.inputs["Geometry"])
        ng.links.new(set_mat.outputs["Geometry"], gout.inputs[0])

    set_mat = next((n for n in ng.nodes if n.bl_idname == "GeometryNodeSetMaterial"), None)
    if set_mat:
        set_mat.inputs["Material"].default_value = mat
    return ng


def apply(obj, node_group):
    mod = get_modifier(obj)
    if mod is None:
        mod = obj.modifiers.new(MODIFIER_NAME, 'NODES')
    mod.node_group = node_group
    mod.show_render = False
    mod.show_in_editmode = True
    mod.show_expanded = False
    return mod


def remove(obj):
    mod = get_modifier(obj)
    if mod is None:
        return False
    obj.modifiers.remove(mod)
    return True


def set_solid_texture(scene, shading):
    if shading.type == 'SOLID' and shading.color_type != 'TEXTURE':
        scene[SCENE_COLOR_KEY] = shading.color_type
        shading.color_type = 'TEXTURE'


def restore_solid_color(scene, shading):
    prev = scene.get(SCENE_COLOR_KEY)
    if prev is None:
        return
    if shading is not None and shading.type == 'SOLID' and shading.color_type == 'TEXTURE':
        try:
            shading.color_type = prev
        except TypeError:
            pass
    del scene[SCENE_COLOR_KEY]


def cleanup_unused():
    ng = bpy.data.node_groups.get(NODE_GROUP_NAME)
    if ng is not None and ng.users == 0:
        bpy.data.node_groups.remove(ng)
    mat = bpy.data.materials.get(MATERIAL_NAME)
    if mat is not None and mat.users == 0:
        bpy.data.materials.remove(mat)
    img = bpy.data.images.get(IMAGE_NAME)
    if img is not None and img.users == 0:
        bpy.data.images.remove(img)
