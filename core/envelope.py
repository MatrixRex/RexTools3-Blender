"""Envelope: the high poly with its cracks, chips and grooves filled in.

A low poly for baking should follow the silhouette and skip surface damage, so the
retopo methods read this envelope instead of the raw mesh. It is a morphological
closing done with Blender's own modifiers on a temporary object:

1. every shell is made to enclose material: holes are filled, and a shell that turns out
   to enclose air instead (a niche interior, a relief) gets a backing behind it,
2. voxel remesh unites the shells into one solid,
3. grow by the radius (displace along normals) and voxel remesh, so any gap narrower
   than twice the radius seals up,
4. shrink back by the radius and voxel remesh, which restores the outer surface while
   the sealed gaps stay filled,
5. decimate, so the retopo steps that follow have a mesh they can chew.
"""
import bmesh
import bpy
import numpy as np


def _shells(bm):
    """Connected groups of faces."""
    seen = set()
    for f0 in bm.faces:
        if f0.index in seen:
            continue
        shell, stack = [], [f0]
        seen.add(f0.index)
        while stack:
            f = stack.pop()
            shell.append(f)
            for e in f.edges:
                for g in e.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        stack.append(g)
        yield shell


def _signed_volume(faces):
    return sum(f.calc_center_median().dot(f.normal) * f.calc_area() for f in faces) / 3.0


def _closed_copy(src, thickness):
    """Mesh copy of src in which every shell encloses solid material.

    Holes are filled, which is right for shells like a block with an open bottom. A shell
    whose filled volume comes out negative (its normals point into the space it encloses)
    is a surface with air in front of it, such as a niche interior or a relief: there the
    lids are wrong, so they are dropped and the surface gets a backing of the given
    thickness instead. The generator's normals decide which side the material is on.
    """
    me = src.data.copy()
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-6)
    bm.faces.index_update()
    bm.normal_update()
    shells = list(_shells(bm))
    for faces in shells:
        rim = list({e for f in faces for e in f.edges if e.is_boundary})
        lids = bmesh.ops.holes_fill(bm, edges=rim, sides=0)["faces"] if rim else []
        bm.normal_update()
        if _signed_volume(faces + lids) >= 0.0:
            continue
        if not rim:
            bmesh.ops.reverse_faces(bm, faces=faces)
            continue
        if lids:
            bmesh.ops.delete(bm, geom=lids, context='FACES_ONLY')
        bmesh.ops.solidify(bm, geom=faces, thickness=thickness)
    bm.to_mesh(me)
    bm.free()
    me.materials.clear()
    return me


def _read(obj, depsgraph):
    ev = obj.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        me.calc_loop_triangles()
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        tris = np.empty(len(me.loop_triangles) * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tris)
    finally:
        ev.to_mesh_clear()
    m = np.array(obj.matrix_world)
    return co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3], tris.reshape(-1, 3)


def build(context, src, radius, voxel, target_tris=12000):
    """World-space (co, tris) of src's envelope. radius and voxel are world distances."""
    scale0 = max(abs(q) for q in src.matrix_world.to_scale()) or 1.0
    me = _closed_copy(src, max(2.0 * radius, 3.0 * voxel) / scale0)
    tmp = bpy.data.objects.new("_rex_envelope", me)
    tmp.matrix_world = src.matrix_world.copy()
    context.scene.collection.objects.link(tmp)
    try:
        scale = max(abs(s) for s in src.matrix_world.to_scale()) or 1.0
        v, r = voxel / scale, radius / scale    # modifiers work in object space

        def remesh(name):
            m = tmp.modifiers.new(name, 'REMESH')
            m.mode = 'VOXEL'
            m.voxel_size = v
            m.use_smooth_shade = False

        def displace(name, strength):
            m = tmp.modifiers.new(name, 'DISPLACE')
            m.direction = 'NORMAL'
            m.mid_level = 0.0
            m.strength = strength

        remesh("unite")
        if r > 0:
            displace("grow", r)
            remesh("seal")
            displace("shrink", -r)
            remesh("restore")
        depsgraph = context.evaluated_depsgraph_get()
        co, tris = _read(tmp, depsgraph)
        if len(tris) > target_tris:
            m = tmp.modifiers.new("decimate", 'DECIMATE')
            m.decimate_type = 'COLLAPSE'
            m.ratio = target_tris / len(tris)
            depsgraph = context.evaluated_depsgraph_get()
            co, tris = _read(tmp, depsgraph)
    finally:
        bpy.data.objects.remove(tmp)
        bpy.data.meshes.remove(me)
    return co, tris
