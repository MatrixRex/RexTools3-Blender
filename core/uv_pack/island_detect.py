"""UV island detection and polygon triangulation on flat arrays (what a mesh gives via foreach_get). No bpy."""
import numpy as np


def fan_triangles(loop_start, loop_total, face_mask=None):
    """Fan-triangulate polygons. Returns loop-index triples (T, 3) and the face index of each triangle."""
    ok = loop_total >= 3
    if face_mask is not None:
        ok &= face_mask
    faces = np.flatnonzero(ok)
    n = (loop_total[faces] - 2).astype(np.int64)
    f = np.repeat(faces, n)
    k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    l0 = loop_start[f].astype(np.int64)
    return np.stack([l0, l0 + k + 1, l0 + k + 2], axis=1), f


def components(n, a, b):
    """Connected components of a graph with n nodes and edges (a, b): the smallest node id of each."""
    parent = np.arange(n)
    while True:
        pa, pb = parent[a], parent[b]
        lo, hi = np.minimum(pa, pb), np.maximum(pa, pb)
        m = lo != hi
        if not m.any():
            return parent
        np.minimum.at(parent, hi[m], lo[m])
        while True:
            pp = parent[parent]
            if (pp == parent).all():
                break
            parent = pp


def find_islands(loop_vertex, loop_face, uv, face_mask, num_faces, tol=1e-6):
    """Island index per face (-1 where face_mask is False). Two faces are connected when they share a
    mesh vertex and the loop UVs at that vertex are equal within tol."""
    loops = np.flatnonzero(face_mask[loop_face])
    face = loop_face[loops]
    vert = loop_vertex[loops]
    uvs = np.asarray(uv, np.float64)[loops]
    cell = 2.0 * tol
    ea, eb = [], []
    for ou in (0.0, 0.5):
        for ov in (0.0, 0.5):
            qu = np.floor(uvs[:, 0] / cell + ou).astype(np.int64)
            qv = np.floor(uvs[:, 1] / cell + ov).astype(np.int64)
            order = np.lexsort((qv, qu, vert))
            same = (vert[order][1:] == vert[order][:-1]) & (qu[order][1:] == qu[order][:-1]) \
                & (qv[order][1:] == qv[order][:-1])
            ea.append(face[order][:-1][same])
            eb.append(face[order][1:][same])
    ea, eb = np.concatenate(ea), np.concatenate(eb)
    parent = components(num_faces, ea, eb)
    out = np.full(num_faces, -1, np.int64)
    sel = np.flatnonzero(face_mask)
    if len(sel):
        _, inv = np.unique(parent[sel], return_inverse=True)
        out[sel] = inv
    return out
