import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy.types import Operator

from ..core import notify, sphere_from_ring


class REXTOOLS3_OT_sphere_from_ring(Operator):
    """Build a half or full sphere from a selected closed ring of edges. The ring becomes the equator and
the dome follows its outline. A half sphere goes to the side with no faces yet (Flip to swap)"""
    bl_idname = "rextools3.sphere_from_ring"
    bl_label = "Sphere From Ring"
    bl_options = {'REGISTER', 'UNDO'}

    shape: EnumProperty(
        name="Shape",
        items=(('HALF', "Half", "One dome on the free side of the ring"),
               ('FULL', "Full", "Domes on both sides of the ring")),
        default='HALF',
    )
    cap: EnumProperty(
        name="Top",
        items=(('GRID', "Quad Grid", "All-quad top patch (rings with an even vertex count)"),
               ('POLE', "Pole", "Triangle fan around a single pole vertex")),
        default='GRID',
    )
    segments: IntProperty(
        name="Segments",
        description="Face rows from the ring to the top. 0: a quarter of the ring's vertex count",
        default=0, min=0, max=128,
    )
    height: FloatProperty(
        name="Height",
        description="Dome height relative to the ring radius. 1: round",
        default=1.0, min=0.0, soft_max=3.0,
    )
    corner: IntProperty(
        name="Grid Rotation",
        description="Ring vertex where the quad grid's first corner sits",
        default=0, min=0, max=1024,
    )
    flip: BoolProperty(name="Flip", description="Build the half sphere on the other side", default=False)

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.row().prop(self, "shape", expand=True)
        layout.row().prop(self, "cap", expand=True)
        layout.prop(self, "segments")
        layout.prop(self, "height")
        if self.cap == 'GRID':
            layout.prop(self, "corner")
        if self.shape == 'HALF':
            layout.prop(self, "flip")

    def execute(self, context):
        total, skipped, notes = 0, 0, []
        for obj in context.objects_in_mode_unique_data:
            if obj.type != 'MESH':
                continue
            me = obj.data
            bm = bmesh.from_edit_mesh(me)
            rings, bad = sphere_from_ring.find_rings(bm)
            skipped += bad
            if not rings:
                continue
            faces, done, obj_notes = sphere_from_ring.build_spheres(
                bm, rings, full=self.shape == 'FULL', segments=self.segments, height=self.height,
                cap=self.cap, corner=self.corner, flip=self.flip)
            notes += obj_notes
            if not faces:
                continue
            total += done
            for f in bm.faces:
                f.select_set(False)
            for f in faces:
                f.select_set(True)
            bm.select_flush_mode()
            bm.normal_update()
            bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)

        if not total:
            notify.warning("Sphere From Ring: select one or more closed edge rings")
            return {'CANCELLED'}
        msg = f"Sphere From Ring: built on {total} ring" + ("s" if total > 1 else "")
        if skipped:
            msg += f", skipped {skipped} open selection" + ("s" if skipped > 1 else "")
        if notes:
            msg += f" ({notes[0]})"
        notify.success(msg)
        return {'FINISHED'}
