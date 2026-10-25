import math

import bpy
import numpy as np
from bpy.props import BoolProperty, FloatProperty, IntProperty
from bpy.types import Operator
from mathutils import Matrix

from ..core import box_retopo, envelope, notify, region_mesh, region_segment
from .box_retopo_ops import _low_name


def _read_reduced(src, depsgraph, max_tris):
    """World-space mesh of src, decimated on a temporary copy when it has too many triangles."""
    co, tris = box_retopo.read_world_mesh(src, depsgraph)
    if len(tris) <= max_tris:
        return co, tris
    tmp = bpy.data.objects.new("_rex_region_tmp", src.data)
    tmp.matrix_world = src.matrix_world.copy()
    bpy.context.scene.collection.objects.link(tmp)
    try:
        mod = tmp.modifiers.new("Decimate", 'DECIMATE')
        mod.ratio = max_tris / len(tris)
        depsgraph.update()
        co, tris = box_retopo.read_world_mesh(tmp, bpy.context.evaluated_depsgraph_get())
    finally:
        bpy.data.objects.remove(tmp)
    return co, tris


class REXTOOLS3_OT_region_retopo(Operator):
    """Build a baking low poly for each selected mesh from its flat regions. The high poly is
first wrapped in an envelope that fills cracks and chips, so the result follows the
silhouette without caving into surface damage; the envelope is then merged from fine to
coarse into near-flat regions and every region becomes a face"""
    bl_idname = "rextools3.region_retopo"
    bl_label = "Region Retopo"
    bl_options = {'REGISTER', 'UNDO'}

    detail: FloatProperty(
        name="Detail",
        description="How far the low poly may stray from the high poly, as a fraction of the "
                    "object's size. Lower: closer fit, more vertices",
        default=0.008, min=0.002, soft_max=0.05, precision=3, step=0.1,
    )
    use_envelope: BoolProperty(
        name="Envelope",
        description="Fill cracks, chips and grooves before reading the shape, so the low poly "
                    "wraps the silhouette instead of caving into surface damage",
        default=True,
    )
    fill_radius: FloatProperty(
        name="Fill Radius",
        description="Gaps narrower than twice this, as a fraction of the object's size, are "
                    "filled by the envelope. Bigger also melts small details together",
        default=0.01, min=0.002, soft_max=0.05, precision=3, step=0.1,
    )
    voxel: FloatProperty(
        name="Envelope Voxel",
        description="Voxel size the envelope is built at, as a fraction of the object's size. "
                    "Smaller keeps edges crisper and takes longer",
        default=0.004, min=0.001, soft_max=0.02, precision=4, step=0.05,
    )
    world_align: FloatProperty(
        name="World Align",
        description="Faces within this angle of a world axis are made exactly axis-aligned. "
                    "0 keeps every face at its fitted angle",
        default=math.radians(15.0), min=0.0, max=math.radians(45.0), subtype='ANGLE',
    )
    corner_angle: FloatProperty(
        name="Corner Angle",
        description="How much a region's surface may turn before it has to split. Lower: sharper "
                    "corners get their own faces sooner",
        default=math.radians(25.8), min=math.radians(5.0), max=math.radians(60.0), subtype='ANGLE',
    )
    min_region: FloatProperty(
        name="Min Region",
        description="Regions smaller than this, as a fraction of the object's size squared, are "
                    "folded into a neighbour (chips, crack walls)",
        default=0.0005, min=0.0, soft_max=0.01, precision=4, step=0.01,
    )
    refine: BoolProperty(
        name="Refine",
        description="Add vertices wherever the high poly sits more than twice the Detail distance "
                    "from the result, so curved and organic spots get extra density. Adds fans "
                    "of triangles, so off unless the fit matters more than clean faces",
        default=False,
    )
    snap: BoolProperty(
        name="Snap Corners",
        description="Move every vertex to where its regions' planes meet, for flat sides and "
                    "crisp corners",
        default=True,
    )
    quads: BoolProperty(
        name="Quads",
        description="Triangulate the region faces evenly and pair triangles into quads where they "
                    "fit. Off: one n-gon per region",
        default=True,
    )
    smooth_angle: FloatProperty(
        name="Smooth Angle",
        description="Shade smooth, with edges sharper than this kept hard",
        default=math.radians(30.0), min=0.0, max=math.radians(180.0), subtype='ANGLE',
    )
    max_tris: IntProperty(
        name="Analysed Triangles",
        description="The envelope (or the high poly, with Envelope off) is decimated to about this "
                    "many triangles before analysis, to keep it fast",
        default=10000, min=2000, soft_max=100000,
    )

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        depsgraph = context.evaluated_depsgraph_get()
        sources = [o for o in context.selected_objects if o.type == 'MESH']
        made, failed = [], []
        for src in sources:
            raw_co, raw_tris = box_retopo.read_world_mesh(src, depsgraph)
            if len(raw_tris) == 0:
                failed.append(src.name)
                continue
            size = float(np.linalg.norm(raw_co.max(axis=0) - raw_co.min(axis=0)))
            if self.use_envelope:
                co, tris = envelope.build(context, src, self.fill_radius * size, self.voxel * size,
                                          self.max_tris)
            else:
                co, tris = _read_reduced(src, depsgraph, self.max_tris)
            if len(tris) == 0:
                failed.append(src.name)
                continue
            tol = self.detail * size
            labels, planes = region_segment.segment(
                co, tris, tol, math.cos(self.corner_angle), self.min_region * size * size)
            labels, planes = region_segment.absorb_thin(co, tris, labels, tol)
            if self.world_align > 0.0:
                planes = region_segment.world_align(planes, self.world_align)
            bm = region_mesh.build(co, tris, labels, planes, tol, snap=self.snap, quads=False)
            if bm is None:
                failed.append(src.name)
                continue
            if self.refine:
                region_mesh.refine(bm, co, tris, tol * 2.0)
            if self.quads:
                region_mesh.tidy_quads(bm)

            origin = src.matrix_world.translation.copy()
            bm.transform(Matrix.Translation(-origin))
            name = _low_name(src.name)
            me = bpy.data.meshes.new(name)
            bm.to_mesh(me)
            bm.free()
            if hasattr(me, "set_sharp_from_angle"):
                me.set_sharp_from_angle(angle=self.smooth_angle)
            low = bpy.data.objects.new(name, me)
            low.location = origin
            for col in src.users_collection:
                col.objects.link(low)
            made.append(low)

        if not made:
            notify.warning("Region Retopo couldn't build a low poly from the selection")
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
