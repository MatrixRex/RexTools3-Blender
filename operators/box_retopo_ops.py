import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy.types import Operator
from mathutils import Matrix

from ..core import box_retopo, notify


def _low_name(name):
    for suffix in ("_high", "_High", "_HIGH"):
        if name.endswith(suffix):
            return name[:-len(suffix)] + "_low"
    return name + "_low"


class REXTOOLS3_OT_box_retopo(Operator):
    """Build a clean low poly for each selected box-like mesh (crates, pillars, pedestals):
the mesh is read as a stack of rectangular sections along a world axis, then every face
is snapped flat onto the high surface"""
    bl_idname = "rextools3.box_retopo"
    bl_label = "Box Retopo"
    bl_options = {'REGISTER', 'UNDO'}

    axis: EnumProperty(
        name="Stack Axis",
        description="World axis the sections are stacked along",
        items=[('Z', "Z", "Sections stacked up the Z axis"),
               ('X', "X", "Sections stacked along the X axis"),
               ('Y', "Y", "Sections stacked along the Y axis")],
        default='Z',
    )
    tolerance: FloatProperty(
        name="Tolerance",
        description="How far a side must move, as a fraction of the object's width, to start a new "
                    "section. Higher: fewer, simpler sections",
        default=0.025, min=0.002, soft_max=0.2, precision=3,
    )
    min_feature: FloatProperty(
        name="Min Feature",
        description="Shortest dent kept, as a fraction of the object's height. Shorter dents that come "
                    "back to the same size are read as cracks and ignored",
        default=0.06, min=0.0, soft_max=0.3, precision=3,
    )
    slices: IntProperty(
        name="Slices",
        description="How many slices the high poly is measured in along the stack axis",
        default=200, min=16, soft_max=600,
    )
    snap: BoolProperty(
        name="Snap to Surface",
        description="Move each face flat onto the high surface and rebuild the corners where faces "
                    "meet, so sides stay flat and corners sharp",
        default=True,
    )
    inset: FloatProperty(
        name="Inset",
        description="Push every face in by this distance (negative pushes out)",
        default=0.0, soft_min=-0.05, soft_max=0.05, precision=4, subtype='DISTANCE', unit='LENGTH',
    )

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        depsgraph = context.evaluated_depsgraph_get()
        sources = [o for o in context.selected_objects if o.type == 'MESH']
        made, failed = [], []
        for src in sources:
            co, tris = box_retopo.read_world_mesh(src, depsgraph)
            if len(tris) == 0:
                failed.append(src.name)
                continue
            rings = box_retopo.build_rings(co, tris, self.axis, self.slices, self.tolerance, self.min_feature)
            if not rings:
                failed.append(src.name)
                continue
            bm = box_retopo.rings_to_bmesh(rings)
            if self.snap:
                size = float(max(co.max(axis=0) - co.min(axis=0)))
                box_retopo.snap_planes(bm, co, tris, reach=size * 0.05)
            box_retopo.inset(bm, self.inset)

            origin = src.matrix_world.translation.copy()
            bm.transform(Matrix.Translation(-origin))
            name = _low_name(src.name)
            me = bpy.data.meshes.new(name)
            bm.to_mesh(me)
            bm.free()
            low = bpy.data.objects.new(name, me)
            low.location = origin
            for col in src.users_collection:
                col.objects.link(low)
            made.append(low)

        if not made:
            notify.warning("Box Retopo found no box-like shape in the selection")
            return {'CANCELLED'}

        for o in context.selected_objects:
            o.select_set(False)
        for low in made:
            low.select_set(True)
        context.view_layer.objects.active = made[-1]

        faces = sum(len(o.data.polygons) for o in made)
        msg = f"Built {len(made)} low poly mesh{'es' if len(made) > 1 else ''} ({faces} faces)"
        if failed:
            notify.warning(msg + f". Skipped: {', '.join(failed)}")
        else:
            notify.success(msg)
        return {'FINISHED'}
