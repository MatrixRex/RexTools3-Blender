import bpy
from bpy.props import BoolProperty, FloatProperty, IntProperty
from bpy.types import Operator
from mathutils import Matrix

from ..core import box_retopo, notify, plane_grid_retopo
from .box_retopo_ops import _low_name


class REXTOOLS3_OT_plane_grid_retopo(Operator):
    """Build a blocky low poly for each selected mesh from a grid cut along its big flat sides.
Handles shapes Box Retopo can't: hollow boxes, recesses, L-shapes, blocks on several sides"""
    bl_idname = "rextools3.plane_grid_retopo"
    bl_label = "Plane Grid Retopo"
    bl_options = {'REGISTER', 'UNDO'}

    tolerance: FloatProperty(
        name="Tolerance",
        description="Flat sides closer than this, as a fraction of the object's thinnest size, "
                    "count as one plane. Higher: fewer, simpler blocks",
        default=0.015, min=0.002, soft_max=0.1, precision=3,
    )
    min_plane: FloatProperty(
        name="Min Plane Size",
        description="Smallest flat area that becomes a plane, as a fraction of the whole surface. "
                    "Lower picks up smaller steps but also crack walls",
        default=0.01, min=0.001, soft_max=0.1, precision=3,
    )
    fill: FloatProperty(
        name="Fill",
        description="How much of a grid cell must be inside the high poly to keep it solid",
        default=0.5, min=0.05, max=0.95, subtype='FACTOR',
    )
    samples: IntProperty(
        name="Samples",
        description="Points tested per cell along each axis (this many cubed)",
        default=3, min=1, max=6,
    )
    merge_faces: BoolProperty(
        name="Merge Faces",
        description="Merge flat neighbouring faces into n-gons. Off: keep the grid quads, all quads",
        default=True,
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
            bm = None
            if len(tris):
                bm = plane_grid_retopo.build(co, tris, self.tolerance, self.min_plane,
                                             self.samples, self.fill, self.merge_faces)
            if bm is None:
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
            notify.warning("Plane Grid Retopo found nothing solid in the selection")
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
