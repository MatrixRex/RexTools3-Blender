import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy.types import Operator
from mathutils import Matrix

from ..core import box_retopo, loop_retopo, notify
from .box_retopo_ops import _low_name


class REXTOOLS3_OT_loop_retopo(Operator):
    """Build a low poly from rings around one axis, the way a pillar, column, statue or
vase is modelled by hand: cross-section loops joined by quads. Cracks and chips narrower
than the fill width are ignored"""
    bl_idname = "rextools3.loop_retopo"
    bl_label = "Loop Retopo"
    bl_options = {'REGISTER', 'UNDO'}

    axis: EnumProperty(
        name="Axis",
        description="World axis the rings are stacked along",
        items=[('Z', "Z", "Rings stacked up the Z axis"),
               ('X', "X", "Rings stacked along the X axis"),
               ('Y', "Y", "Rings stacked along the Y axis")],
        default='Z',
    )
    tolerance: FloatProperty(
        name="Tolerance",
        description="How far the rings may stray from the high poly, as a fraction of the "
                    "object's width. Lower: more rings and more corners per ring",
        default=0.05, min=0.005, soft_max=0.2, precision=3, step=0.5,
    )
    fill: FloatProperty(
        name="Crack Fill",
        description="Cracks and chips narrower than this fraction of the tolerance are filled "
                    "before the rings are read. 0 keeps every dent",
        default=1.0, min=0.0, soft_max=3.0, precision=2, step=10,
    )
    min_feature: FloatProperty(
        name="Min Feature",
        description="Shortest section kept, as a fraction of the object's height. Shorter "
                    "ledges are merged into their neighbour",
        default=0.04, min=0.0, soft_max=0.2, precision=3, step=0.5,
    )
    slices: IntProperty(
        name="Slices",
        description="How many cross-sections the high poly is read in along the axis",
        default=200, min=16, soft_max=600,
    )
    caps: BoolProperty(
        name="Cap Ends",
        description="Close the first and last ring with a face",
        default=True,
    )
    max_tris: IntProperty(
        name="Max Analysed Triangles",
        description="High polys above this are decimated on a temporary copy before analysis",
        default=60000, min=2000, soft_max=300000,
    )

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        from .region_retopo_ops import _read_reduced
        depsgraph = context.evaluated_depsgraph_get()
        sources = [o for o in context.selected_objects if o.type == 'MESH']
        made, failed = [], []
        for src in sources:
            co, tris = _read_reduced(src, depsgraph, self.max_tris)
            bm = None
            if len(tris):
                bm = loop_retopo.build(co, tris, self.axis, self.slices, self.tolerance,
                                       self.min_feature, self.fill, self.caps)
            if bm is None or not bm.faces:
                if bm is not None:
                    bm.free()
                failed.append(src.name)
                continue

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
            notify.warning("Loop Retopo found no cross-sections along that axis")
            return {'CANCELLED'}

        for o in context.selected_objects:
            o.select_set(False)
        for low in made:
            low.select_set(True)
        context.view_layer.objects.active = made[-1]

        verts = sum(len(o.data.vertices) for o in made)
        msg = f"Built {len(made)} low poly mesh{'es' if len(made) > 1 else ''} ({verts} vertices)"
        if failed:
            notify.warning(msg + f". Skipped: {', '.join(failed)}")
        else:
            notify.success(msg)
        return {'FINISHED'}
