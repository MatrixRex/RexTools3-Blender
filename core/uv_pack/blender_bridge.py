"""The only module of the UV packer that touches bpy: reads islands from meshes, writes transforms back."""
from collections import namedtuple

import bpy
import numpy as np

from .island_detect import fan_triangles, find_islands
from .islands import Island

IslandTag = namedtuple("IslandTag", "obj_name job face_ids")


class MeshJob:
    """One mesh being packed: flat arrays plus the islands found on it."""

    def __init__(self, obj, me, uv_layer, selected_only):
        self.obj = obj
        self.me = me
        self.layer = uv_layer
        npoly, nloop = len(me.polygons), len(me.loops)
        self.loop_start = np.empty(npoly, np.int32)
        self.loop_total = np.empty(npoly, np.int32)
        me.polygons.foreach_get("loop_start", self.loop_start)
        me.polygons.foreach_get("loop_total", self.loop_total)
        self.loop_vert = np.empty(nloop, np.int32)
        me.loops.foreach_get("vertex_index", self.loop_vert)
        uv = np.empty(nloop * 2, np.float32)
        uv_layer.data.foreach_get("uv", uv)
        self.uv = uv.reshape(-1, 2)
        self.loop_face = np.repeat(np.arange(npoly), self.loop_total)
        self.face_mask = np.ones(npoly, bool)
        if selected_only:
            me.polygons.foreach_get("select", self.face_mask)
        self.face_mask &= self.loop_total >= 3
        self.face_island = np.full(npoly, -1, np.int64)   # job-local island index per face
        self.first_island = 0                             # index of this job's first island in the session list
        self.count = 0

    def face_areas(self):
        me = self.me
        npoly = len(me.polygons)
        area = np.empty(npoly, np.float32)
        me.polygons.foreach_get("area", area)
        obj = self.obj
        if obj.modifiers:
            try:
                ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
                em = ev.to_mesh()
                if len(em.polygons) == npoly:
                    em.polygons.foreach_get("area", area)
                ev.to_mesh_clear()
            except RuntimeError:
                pass
        det = abs(obj.matrix_world.to_3x3().determinant())
        return area.astype(np.float64) * det ** (2.0 / 3.0)

    def build_islands(self, first_index, job_index):
        tri, tri_face = fan_triangles(self.loop_start, self.loop_total, self.face_mask)
        if len(tri) == 0:
            return []
        self.face_island = find_islands(self.loop_vert, self.loop_face, self.uv, self.face_mask, len(self.loop_start))
        self.first_island = first_index
        sel_faces = np.flatnonzero(self.face_mask & (self.face_island >= 0))
        n = int(self.face_island.max()) + 1
        self.count = n
        area = np.bincount(self.face_island[sel_faces], weights=self.face_areas()[sel_faces], minlength=n)
        tri_uv = self.uv[tri]
        t_isl = self.face_island[tri_face]
        order = np.argsort(t_isl, kind="stable")
        bounds = np.searchsorted(t_isl[order], np.arange(n + 1))
        f_order = sel_faces[np.argsort(self.face_island[sel_faces], kind="stable")]
        f_bounds = np.searchsorted(self.face_island[f_order], np.arange(n + 1))
        out = []
        for k in range(n):
            tris = tri_uv[order[bounds[k]:bounds[k + 1]]]
            faces = f_order[f_bounds[k]:f_bounds[k + 1]]
            out.append(Island(tris, float(area[k]) if area[k] > 0 else None,
                              IslandTag(self.obj.name, job_index, faces)))
        return out

    def write(self, transforms):
        """Apply this job's slice of the transforms to the loop UVs of its islands."""
        t = transforms[self.first_island:self.first_island + self.count]
        scale = np.array([x.scale for x in t])
        c, s = np.cos([x.rotation for x in t]), np.sin([x.rotation for x in t])
        tx = np.array([x.translate[0] for x in t])
        ty = np.array([x.translate[1] for x in t])
        isl = self.face_island[self.loop_face]
        m = isl >= 0
        k = isl[m]
        u, v = self.uv[m, 0].astype(np.float64), self.uv[m, 1].astype(np.float64)
        new = self.uv.astype(np.float64)
        new[m, 0] = scale[k] * (c[k] * u - s[k] * v) + tx[k]
        new[m, 1] = scale[k] * (s[k] * u + c[k] * v) + ty[k]
        self.layer.data.foreach_set("uv", new.astype(np.float32).ravel())
        self.me.update()

    def select_faces(self, face_ids):
        """Select exactly these faces (and their edges and vertices) so Edit Mode shows them."""
        me = self.me
        sel = np.zeros(len(self.loop_start), bool)
        sel[face_ids] = True
        loop_sel = sel[self.loop_face]
        edge = np.empty(len(me.loops), np.int32)
        me.loops.foreach_get("edge_index", edge)
        vs = np.zeros(len(me.vertices), bool)
        es = np.zeros(len(me.edges), bool)
        vs[self.loop_vert[loop_sel]] = True
        es[edge[loop_sel]] = True
        me.vertices.foreach_set("select", vs)
        me.edges.foreach_set("select", es)
        me.polygons.foreach_set("select", sel)
        me.update()


def _targets(context):
    objs = context.objects_in_mode_unique_data if context.mode == 'EDIT_MESH' else context.selected_objects
    seen, out = set(), []
    for o in objs:
        if o.type != 'MESH' or o.library is not None or o.data.library is not None:
            continue
        if o.data.name in seen:
            continue
        seen.add(o.data.name)
        out.append(o)
    return out


class UVPackSession:
    """Reads islands from the selected meshes and writes the packed UVs back, restoring the mode."""

    def __init__(self, context):
        self.context = context
        self.edit_mode = context.mode == 'EDIT_MESH'
        self.active = context.view_layer.objects.active
        self.targets = _targets(context)
        self.jobs = []
        self.islands = []
        self.skipped = []

    def open(self):
        if self.edit_mode:
            bpy.ops.object.mode_set(mode='OBJECT')
        for obj in self.targets:
            me = obj.data
            layer = me.uv_layers.active
            if layer is None or len(me.polygons) == 0:
                self.skipped.append(obj.name)
                continue
            job = MeshJob(obj, me, layer, self.edit_mode)
            found = job.build_islands(len(self.islands), len(self.jobs))
            if found:
                self.jobs.append(job)
                self.islands.extend(found)

    def apply(self, transforms):
        for job in self.jobs:
            job.write(transforms)

    def select_islands(self, indices):
        """Select the faces of the given islands (edit mode only); everything else is deselected."""
        per_job = {}
        for i in indices:
            tag = self.islands[i].tag
            per_job.setdefault(tag.job, []).append(tag.face_ids)
        for ji, job in enumerate(self.jobs):
            faces = np.concatenate(per_job[ji]) if ji in per_job else np.empty(0, np.int64)
            job.select_faces(faces)

    def close(self):
        if not self.edit_mode:
            return
        if self.active is not None:
            self.context.view_layer.objects.active = self.active
        bpy.ops.object.mode_set(mode='EDIT')
