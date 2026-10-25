import math
import time

import bmesh
import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy.types import Operator
from mathutils import Vector

from ..core import notify, hidden_faces


def _triangles(world_verts, tris, face_ids):
    """Flatten loop triangles into (N*3, 3) positions and (N*3,) ids for the GPU."""
    if not tris:
        return np.zeros((0, 3), np.float32), np.zeros(0, np.float32)
    corners = np.array(tris, dtype=np.int64).reshape(-1)
    positions = np.asarray(world_verts, dtype=np.float32)[corners]
    ids = np.repeat(np.asarray(face_ids, dtype=np.float32), 3)
    return positions, ids


class REXTOOLS3_OT_select_hidden_faces(Operator):
    """Select or delete faces no camera around the mesh can see, like the parts of a rock buried in
the next rock of a cluster. All meshes in Edit Mode block each other"""
    bl_idname = "rextools3.select_hidden_faces"
    bl_label = "Select Hidden Faces"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(
        name="Action",
        items=[
            ('SELECT', "Select", "Select the hidden faces"),
            ('DELETE', "Delete", "Delete the hidden faces"),
        ],
        default='SELECT',
    )
    mode: EnumProperty(
        name="Cameras",
        description="Where the cameras looking at the mesh sit",
        items=[
            ('SPHERE', "Sphere", "Cameras all round. For props seen from any side"),
            ('HEMISPHERE', "Hemisphere",
             "Cameras only above the horizon. For things on the ground, or with the bottom deleted"),
        ],
        default='SPHERE',
    )
    camera_count: IntProperty(
        name="Camera Count",
        description="Cameras spread evenly over the sphere or hemisphere. More finds faces seen only "
                    "through narrow gaps",
        default=64, min=8, max=2048,
    )
    resolution: EnumProperty(
        name="Resolution",
        description="Image size each camera renders. Higher sees smaller faces",
        items=[
            ('256', "256", ""), ('512', "512", ""), ('1024', "1024", ""), ('2048', "2048", ""),
        ],
        default='1024',
    )
    horizon: FloatProperty(
        name="Horizon",
        description="Hemisphere only: elevation of the lowest cameras. Negative lets them look slightly "
                    "up from below the horizon",
        default=0.0, min=math.radians(-45.0), max=math.radians(45.0), subtype='ANGLE',
    )
    min_visible: FloatProperty(
        name="Min Visible",
        description="Keep a face only if some camera sees at least this share of it, front side on. "
                    "Removes faces that only poke out a sliver at intersections. 0 keeps every face any "
                    "pixel sees",
        default=10.0, min=0.0, max=100.0, precision=1, subtype='PERCENTAGE',
    )
    back_faces: BoolProperty(
        name="Back Faces",
        description="Faces seen from behind count as visible too. Use for meshes with flipped normals",
        default=False,
    )
    fill: FloatProperty(
        name="Fill Small Patches",
        description="Hidden patches touching visible faces and smaller than this share of the surface "
                    "count as visible. Keeps tiny faces no camera pixel caught, and avoids small holes",
        default=0.1, min=0.0, soft_max=5.0, max=100.0, precision=2, subtype='PERCENTAGE',
    )
    ground: EnumProperty(
        name="Ground",
        description="A floor that blocks the view from below",
        items=[
            ('NONE', "None", "No floor"),
            ('LOWEST', "Lowest Point", "Floor at the lowest point of the meshes"),
            ('CURSOR', "3D Cursor", "Floor at the height of the 3D cursor"),
            ('WORLD', "World Origin", "Floor at Z = 0"),
        ],
        default='NONE',
    )
    other_objects: BoolProperty(
        name="Other Objects Block",
        description="Visible mesh objects that aren't in Edit Mode block the view too",
        default=False,
    )
    only_selected: BoolProperty(
        name="Only Selected",
        description="Only test the current face selection. The rest of the mesh still blocks the view",
        default=False,
        options={'SKIP_SAVE'},
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and context.mode == 'EDIT_MESH'

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.row().prop(self, "action", expand=True)
        layout.row().prop(self, "mode", expand=True)
        layout.prop(self, "camera_count")
        layout.prop(self, "resolution")
        row = layout.row()
        row.enabled = self.mode == 'HEMISPHERE'
        row.prop(self, "horizon")
        layout.prop(self, "min_visible")
        layout.prop(self, "fill")
        layout.prop(self, "ground")
        layout.prop(self, "back_faces")
        layout.prop(self, "other_objects")
        layout.prop(self, "only_selected")

    def execute(self, context):
        if bpy.app.background:
            notify.error("Hidden Faces needs the GPU and doesn't run in background mode")
            return {'CANCELLED'}
        start = time.perf_counter()

        # Targets: every mesh in Edit Mode. Ids 1.. map to (target index, face index); 0 only blocks.
        targets, keys, positions, ids = [], [], [], []
        for obj in context.objects_in_mode_unique_data:
            if obj.type != 'MESH':
                continue
            bm = bmesh.from_edit_mesh(obj.data)
            bm.faces.ensure_lookup_table()
            bm.verts.index_update()
            mw = obj.matrix_world
            world = [mw @ v.co for v in bm.verts]
            t = len(targets)
            targets.append((obj, bm))
            face_id = []
            for f in bm.faces:
                if self.only_selected and not f.select:
                    face_id.append(0)
                else:
                    keys.append((t, f.index))
                    face_id.append(len(keys))
            loops = bm.calc_loop_triangles()
            p, i = _triangles(world, [[l.vert.index for l in tri] for tri in loops],
                              [face_id[tri[0].face.index] for tri in loops])
            positions.append(p)
            ids.append(i)

        if not keys:
            notify.warning("No faces to test")
            return {'CANCELLED'}

        all_target = np.concatenate(positions)
        lo, hi = all_target.min(axis=0), all_target.max(axis=0)

        if self.other_objects:
            depsgraph = context.evaluated_depsgraph_get()
            in_mode = {o.data for o, _bm in targets}
            for obj in context.visible_objects:
                if obj.type != 'MESH' or obj.data in in_mode:
                    continue
                ev = obj.evaluated_get(depsgraph)
                me = ev.to_mesh()
                try:
                    me.calc_loop_triangles()
                    mw = obj.matrix_world
                    p, i = _triangles([mw @ v.co for v in me.vertices],
                                      [tuple(t.vertices) for t in me.loop_triangles],
                                      [0] * len(me.loop_triangles))
                    positions.append(p)
                    ids.append(i)
                finally:
                    ev.to_mesh_clear()

        # Frame the target meshes; occluders outside the bounding sphere still block view lines into it.
        centre = Vector(((lo + hi) * 0.5).tolist())
        radius = max(float(np.linalg.norm(hi - lo)) * 0.5, 1e-4) * 1.02
        ground_z = {
            'NONE': None,
            'LOWEST': float(lo[2]),
            'CURSOR': context.scene.cursor.location.z,
            'WORLD': 0.0,
        }[self.ground]

        directions = hidden_faces.camera_directions(self.camera_count, self.mode, self.horizon)
        resolution = int(self.resolution)
        try:
            best = hidden_faces.best_view_pixels(
                np.concatenate(positions), np.concatenate(ids), centre, radius,
                directions, resolution, ground_z, self.back_faces)
        except Exception as e:
            notify.error(f"Hidden Faces: GPU render failed ({e})")
            return {'CANCELLED'}

        # World area of every face, and whether its best camera saw at least Min Visible of it
        areas, total = {}, 0.0
        for t, (obj, bm) in enumerate(targets):
            mw = obj.matrix_world
            for f in bm.faces:
                corners = [mw @ v.co for v in f.verts]
                a = sum(((corners[i] - corners[0]).cross(corners[i + 1] - corners[0])).length
                        for i in range(1, len(corners) - 1)) * 0.5
                areas[(t, f.index)] = a
                total += a
        px = hidden_faces.pixel_area(radius, resolution)
        threshold = self.min_visible / 100.0
        hidden = set()
        for n, key in enumerate(keys, 1):
            seen = int(best[n]) if n < len(best) else 0
            if seen == 0 or seen * px < threshold * areas[key]:
                hidden.add(key)

        if self.fill > 0.0 and hidden:
            neighbours = {}
            for t, (obj, bm) in enumerate(targets):
                for f in bm.faces:
                    key = (t, f.index)
                    if key in hidden:
                        neighbours[key] = {(t, l.link_loop_radial_next.face.index) for l in f.loops
                                           if l.link_loop_radial_next.face is not f}
            hidden = hidden_faces.fill_small_patches(hidden, neighbours, areas, total * self.fill / 100.0)

        context.tool_settings.mesh_select_mode = (False, False, True)
        for t, (obj, bm) in enumerate(targets):
            picked = [f for f in bm.faces if (t, f.index) in hidden]
            if self.action == 'DELETE':
                if picked:
                    bmesh.ops.delete(bm, geom=picked, context='FACES')
                bmesh.update_edit_mesh(obj.data)
                continue
            for elems in (bm.verts, bm.edges, bm.faces):
                for elem in elems:
                    elem.select = False
            bm.select_history.clear()
            for f in picked:
                f.select_set(True)
            bm.select_mode = {'FACE'}
            bm.select_flush_mode()
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)

        took = time.perf_counter() - start
        if not hidden:
            notify.info(f"No hidden faces found ({len(keys):,} tested, {took:.1f}s)")
        else:
            verb = "deleted" if self.action == 'DELETE' else "selected"
            notify.success(f"Hidden Faces: {len(hidden):,} of {len(keys):,} {verb} ({took:.1f}s)")
        return {'FINISHED'}
