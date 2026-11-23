import math

import bmesh
import bpy
from bpy.props import FloatProperty, IntProperty
from bpy.types import Operator

from ..core import notify, straighten_loops


class REXTOOLS3_OT_straighten_loops(Operator):
    """Take the wobble out of edge loops (common on AI meshes) without changing the shape.
Vertices move only sideways across their loops and stay on the original surface, so curvature,
silhouette and volume are kept. Boundaries (mirror seams) and sharp edges only slide along themselves.
Edit Mode: the selected vertices, or the whole mesh when nothing is selected. Object Mode: every
selected mesh"""
    bl_idname = "rextools3.straighten_loops"
    bl_label = "Straighten Loops"
    bl_options = {'REGISTER', 'UNDO'}

    strength: FloatProperty(
        name="Strength",
        description="Share of the correction applied per pass",
        default=1.0, min=0.0, max=1.0, subtype='FACTOR',
    )
    iterations: IntProperty(
        name="Iterations",
        description="Passes. More passes take out more wobble; each move is still capped and checked",
        default=8, min=1, max=50,
    )
    radius: IntProperty(
        name="Window",
        description="Loop vertices on each side used to judge the line. Larger takes out longer, "
                    "slower wobbles; smaller only removes zigzags",
        default=3, min=1, max=10,
    )
    even: FloatProperty(
        name="Even Spacing",
        description="Also even out the spacing along loops. 0 keeps the existing spacing",
        default=0.0, min=0.0, max=1.0, subtype='FACTOR',
    )
    sharp_angle: FloatProperty(
        name="Keep Sharp",
        description="Edges folded more than this are kept as creases and only slide along themselves "
                    "(edges marked Sharp always are). 180: off",
        default=math.radians(60.0), min=math.radians(1.0), max=math.radians(180.0), subtype='ANGLE',
    )

    @classmethod
    def poll(cls, context):
        if context.mode == 'EDIT_MESH':
            return True
        return context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects)

    def _run(self, bm, verts):
        sharp = self.sharp_angle if self.sharp_angle < math.radians(179.9) else None
        return straighten_loops.straighten_loops(
            bm, verts, iterations=self.iterations, strength=self.strength, radius=self.radius,
            sharp_angle=sharp, along=self.even)

    def execute(self, context):
        moved, meshes = 0, 0

        if context.mode == 'EDIT_MESH':
            for obj in context.objects_in_mode_unique_data:
                if obj.type != 'MESH':
                    continue
                me = obj.data
                bm = bmesh.from_edit_mesh(me)
                verts = [v for v in bm.verts if v.select and not v.hide]
                if not verts:
                    verts = [v for v in bm.verts if not v.hide]
                stats = self._run(bm, verts)
                if stats['moved']:
                    meshes += 1
                    moved += stats['moved']
                    bm.normal_update()
                    bmesh.update_edit_mesh(me, loop_triangles=True, destructive=False)
        else:
            done = set()
            for obj in context.selected_objects:
                if obj.type != 'MESH' or obj.data in done:
                    continue
                done.add(obj.data)
                bm = bmesh.new()
                bm.from_mesh(obj.data)
                stats = self._run(bm, [v for v in bm.verts if not v.hide])
                if stats['moved']:
                    meshes += 1
                    moved += stats['moved']
                    bm.to_mesh(obj.data)
                    obj.data.update()
                bm.free()

        if not moved:
            notify.info("Straighten Loops: nothing to move")
            return {'CANCELLED'}
        notify.success(f"Straighten Loops: {moved} vertices straightened"
                       + (f" on {meshes} meshes" if meshes > 1 else ""))
        return {'FINISHED'}
