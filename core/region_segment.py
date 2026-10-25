"""Region Retopo, step 1: split the high poly into near-flat regions.

Starts dense, one region per triangle, and keeps merging the neighbouring pair that
fits one plane best, so the result goes from fine to coarse. A merge is allowed only
while the merged region stays within the tolerance of its best-fit plane, which is
what makes the density follow the shape: flat areas merge into a few big regions,
curved ones stop early and keep many, as strips along the direction that doesn't
bend.

A merge is also refused when it would:
- fold the region round a corner (its normals spread too far), or
- give it a hole (a ring has no single outline to become a face).
"""
import heapq

import numpy as np


class Regions:
    """Per-region running sums, enough to refit a plane after any merge."""

    def __init__(self, co, tris):
        t = co[tris]
        a, b, c = t[:, 0], t[:, 1], t[:, 2]
        cr = np.cross(b - a, c - a)
        ln = np.linalg.norm(cr, axis=1)
        self.area = ln * 0.5
        self.normal = np.divide(cr, ln[:, None], out=np.zeros_like(cr), where=ln[:, None] > 0)
        m = t.mean(axis=1)
        self.s1 = self.area[:, None] * m
        # Second moment of a triangle: A/12 * (sum of v v^T + 9 m m^T)
        vv = np.einsum('tki,tkj->tij', t, t)
        self.s2 = (self.area / 12.0)[:, None, None] * (vv + 9.0 * np.einsum('ti,tj->tij', m, m))
        self.sn = self.area[:, None] * self.normal
        self.tris = tris


def plane_error(area, s1, s2):
    """Mean squared distance to the best-fit plane, and that plane's normal."""
    if area <= 0:
        return 0.0, np.array((0.0, 0.0, 1.0))
    mu = s1 / area
    cov = s2 / area - np.outer(mu, mu)
    w, v = np.linalg.eigh(cov)
    return max(float(w[0]), 0.0), v[:, 0]


def segment(co, tris, tolerance, max_angle_cos=0.9, min_area=0.0):
    """Region label per triangle, from the greedy fine-to-coarse merge."""
    rg = Regions(co, tris)
    nt = len(tris)
    tol2 = tolerance * tolerance

    area = rg.area.astype(np.float64).tolist()
    s1 = [rg.s1[i] for i in range(nt)]
    s2 = [rg.s2[i] for i in range(nt)]
    sn = [rg.sn[i] for i in range(nt)]
    verts = [set(tris[i].tolist()) for i in range(nt)]
    n_edges = [3] * nt
    n_faces = [1] * nt
    members = [[i] for i in range(nt)]
    alive = [True] * nt
    version = [0] * nt

    # Triangle adjacency through shared edges
    edge_owner = {}
    nbrs = [dict() for _ in range(nt)]
    for i, (a, b, c) in enumerate(tris.tolist()):
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            j = edge_owner.get(key)
            if j is None:
                edge_owner[key] = i
            elif j != i:
                nbrs[i][j] = nbrs[i].get(j, 0) + 1
                nbrs[j][i] = nbrs[j].get(i, 0) + 1

    def merged_cost(i, j):
        a = area[i] + area[j]
        if a <= 0:
            return 0.0
        n = sn[i] + sn[j]
        if np.linalg.norm(n) / a < max_angle_cos:
            return None
        err, _ = plane_error(a, s1[i] + s1[j], s2[i] + s2[j])
        if err > tol2:
            return None
        # Squared distance summed over the area, so small regions merge first
        return err * a

    heap = []

    def push(i, j):
        c = merged_cost(i, j)
        if c is not None:
            heapq.heappush(heap, (c, i, j, version[i], version[j]))

    for i in range(nt):
        for j in nbrs[i]:
            if i < j:
                push(i, j)

    while heap:
        _c, i, j, vi, vj = heapq.heappop(heap)
        if not (alive[i] and alive[j]) or version[i] != vi or version[j] != vj:
            continue
        # Keep regions as disks: Euler characteristic V - E + F must stay 1
        small, big = (i, j) if len(verts[i]) < len(verts[j]) else (j, i)
        shared_v = sum(1 for v in verts[small] if v in verts[big])
        shared_e = nbrs[i][j]
        chi = (len(verts[i]) + len(verts[j]) - shared_v) - (n_edges[i] + n_edges[j] - shared_e) \
            + (n_faces[i] + n_faces[j])
        if chi != 1:
            continue

        # Merge small into big
        area[big] += area[small]
        s1[big] = s1[big] + s1[small]
        s2[big] = s2[big] + s2[small]
        sn[big] = sn[big] + sn[small]
        verts[big] |= verts[small]
        n_edges[big] += n_edges[small] - shared_e
        n_faces[big] += n_faces[small]
        members[big].extend(members[small])
        members[small] = []
        verts[small] = set()
        alive[small] = False
        del nbrs[big][small]
        del nbrs[small][big]
        for k, cnt in nbrs[small].items():
            nbrs[k].pop(small, None)
            nbrs[k][big] = nbrs[k].get(big, 0) + cnt
            nbrs[big][k] = nbrs[big].get(k, 0) + cnt
        nbrs[small] = {}
        version[big] += 1
        for k in nbrs[big]:
            push(big, k)

    # Leftover slivers (cracks, chips) go to the neighbour they share most border with
    if min_area > 0:
        for i in sorted((r for r in range(nt) if alive[r]), key=lambda r: area[r]):
            if not alive[i] or area[i] >= min_area or not nbrs[i]:
                continue
            k = max(nbrs[i], key=nbrs[i].get)
            small, big = i, k
            area[big] += area[small]
            s1[big] = s1[big] + s1[small]
            s2[big] = s2[big] + s2[small]
            sn[big] = sn[big] + sn[small]
            members[big].extend(members[small])
            members[small] = []
            alive[small] = False
            del nbrs[big][small]
            del nbrs[small][big]
            for q, cnt in nbrs[small].items():
                nbrs[q].pop(small, None)
                nbrs[q][big] = nbrs[q].get(big, 0) + cnt
                nbrs[big][q] = nbrs[big].get(q, 0) + cnt
            nbrs[small] = {}

    labels = np.empty(nt, dtype=np.int64)
    planes = {}
    for new_id, r in enumerate(r for r in range(nt) if alive[r]):
        labels[members[r]] = new_id
        _err, n = plane_error(area[r], s1[r], s2[r])
        if np.dot(n, sn[r]) < 0:
            n = -n
        planes[new_id] = (s1[r] / area[r] if area[r] > 0 else co[tris[members[r][0]]].mean(0), n)
    return labels, planes


def fit_planes(co, tris, labels):
    """(centre, outward normal) per region label, area-weighted least squares."""
    rg = Regions(co, tris)
    planes = {}
    for r in np.unique(labels):
        m = labels == r
        area = float(rg.area[m].sum())
        if area <= 0:
            continue
        _err, n = plane_error(area, rg.s1[m].sum(axis=0), rg.s2[m].sum(axis=0))
        if np.dot(n, rg.sn[m].sum(axis=0)) < 0:
            n = -n
        planes[int(r)] = (rg.s1[m].sum(axis=0) / area, n)
    return planes


def absorb_thin(co, tris, labels, tol):
    """Fold strip-like regions (narrower than tol on average) into the neighbour they share
    the most border with. Bevel-like slivers along edges come from the rounded envelope and
    would otherwise become their own faces. Returns (labels, planes)."""
    labels = labels.copy()
    t = co[tris]
    tri_area = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    n = int(labels.max()) + 1
    area = np.bincount(labels, weights=tri_area, minlength=n)
    perim = np.zeros(n)
    shared = {}
    owner = {}
    for i, (a, b, c) in enumerate(tris.tolist()):
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            if key in owner:
                j = owner.pop(key)
                ra, rb = int(labels[i]), int(labels[j])
                if ra != rb:
                    ln = float(np.linalg.norm(co[u] - co[v]))
                    perim[ra] += ln
                    perim[rb] += ln
                    pair = (ra, rb) if ra < rb else (rb, ra)
                    shared[pair] = shared.get(pair, 0.0) + ln
            else:
                owner[key] = i
    for key, i in owner.items():          # open edges count as border too
        perim[int(labels[i])] += float(np.linalg.norm(co[key[0]] - co[key[1]]))

    nbr = {r: {} for r in range(n)}
    for (a, b), ln in shared.items():
        nbr[a][b] = ln
        nbr[b][a] = ln
    alive = area > 0
    while True:
        cands = [r for r in range(n) if alive[r] and nbr[r] and perim[r] > 0
                 and area[r] / perim[r] < tol * 0.5]
        if not cands:
            break
        r = min(cands, key=lambda q: area[q] / perim[q])
        k = max(nbr[r], key=nbr[r].get)
        labels[labels == r] = k
        area[k] += area[r]
        perim[k] = perim[k] + perim[r] - 2.0 * nbr[r][k]
        del nbr[k][r]
        del nbr[r][k]
        for q, ln in nbr[r].items():
            del nbr[q][r]
            nbr[q][k] = nbr[q].get(k, 0.0) + ln
            nbr[k][q] = nbr[k].get(q, 0.0) + ln
        nbr[r] = {}
        alive[r] = False
    _old, labels = np.unique(labels, return_inverse=True)
    return labels, fit_planes(co, tris, labels)


def world_align(planes, max_angle):
    """Snap region normals that are within max_angle (radians) of a world axis onto it."""
    axes = np.eye(3)
    out = {}
    for r, (c, n) in planes.items():
        k = int(np.abs(n).argmax())
        ax = axes[k] * (1.0 if n[k] >= 0 else -1.0)
        ang = np.arccos(np.clip(float(n @ ax), -1.0, 1.0))
        out[r] = (c, ax if ang <= max_angle else n)
    return out
