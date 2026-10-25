"""Depth-limited, angle-faded decal projection of view images straight into UV textures.

For every texel of every triangle (rasterised in UV space) the world position and normal are rebuilt,
projected into each view, and that view's edit is weighted by:
  - the edit's alpha (the feathered mask)
  - depth: distance behind the first visible surface at that pixel. Full strength up to `depth`,
    gone after `depth + depth_feather`. Reaches cracks and just-hidden faces, never the far side.
  - angle: facing ratio to the eye. Full strength below `angle_start`, gone at `angle_end` (degrees).
Several views blend by those weights, favouring the view that sees a texel most head-on.

With a UV-space mask (surface edits) the mask, not the views, decides where the texture changes: masked
texels no view reached take the colour of the nearest reached texels, so nothing is left as a gap.

The result is an edit layer (colour + strength), not written into the texture (see edit_layer).
Numpy on the CPU (no gpu module). Main thread (reads the mesh).
"""
import numpy as np
import bpy

from .view_edit_image import sample_bilinear
from .mesh_raster import mesh_arrays, project as _project, bary as _bary, rasterize

HEAD_ON = 4.0  # exponent on the facing ratio when blending views: higher favours the most head-on view


def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / max(e1 - e0, 1e-9), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _to_eye(view, p):
    if view["persp"]:
        d = view["eye"] - p
        return d / (np.linalg.norm(d, axis=1, keepdims=True) + 1e-12)
    return np.broadcast_to(-view["fwd"], p.shape)


def _prepare(view, mesh, edit):
    zbuf, _, _ = rasterize(view, mesh)
    eh, ew = edit.shape[:2]
    ys_m, xs_m = np.nonzero(edit[..., 3] > 1e-3)
    sx, sy = view["w"] / ew, view["h"] / eh
    box = None
    if len(xs_m):
        box = (xs_m.min() * sx, (xs_m.max() + 1) * sx, ys_m.min() * sy, (ys_m.max() + 1) * sy)
    xy, d = _project(view, mesh["p"].reshape(-1, 3))
    return dict(view=view, edit=edit, zbuf=zbuf, sx=sx, sy=sy, box=box,
                tri_xy=xy.reshape(-1, 3, 2), tri_d=d.reshape(-1, 3))


def _touches(v, i):
    if v["box"] is None or (v["tri_d"][i] <= 1e-6).all():
        return False
    t = v["tri_xy"][i]
    x0, x1, y0, y1 = v["box"]
    return not (t[:, 0].max() < x0 or t[:, 0].min() > x1 or t[:, 1].max() < y0 or t[:, 1].min() > y1)


def _view_sample(v, P, N):
    """One view at world points P with normals N: edit rgb (n, 3), edit alpha on screen (n,), depth behind the
    first visible surface (n,), facing ratio to the eye (n,)."""
    view, edit = v["view"], v["edit"]
    eh, ew = edit.shape[:2]
    pxy, pd = _project(view, P)
    ex, ey = pxy[:, 0] / v["sx"], pxy[:, 1] / v["sy"]
    onscreen = (ex >= 0) & (ex < ew) & (ey >= 0) & (ey < eh) & (pd > 1e-6)
    e = sample_bilinear(edit, ex, ey)
    zx = np.clip(pxy[:, 0].astype(int), 0, view["w"] - 1)
    zy = np.clip(pxy[:, 1].astype(int), 0, view["h"] - 1)
    return e[:, :3], e[:, 3] * onscreen, pd - v["zbuf"][zy, zx], (N * _to_eye(view, P)).sum(1)


def sample(obj, views, edits, targets, uv_mask=None, bleed_px=2.0, sd=None):
    """Everything about the projection that does not depend on the depth / angle settings (the slow part).

    targets: {image name: set of material slot indices using it}.
    sd (surface edits, same size as uv_mask): signed distance in metres to the painted edge (see
    surface_mask.signed_distance), so `shade` can grow and soften the mask live.
    Returns {image name: texel samples}, for `shade`.
    """
    mesh = mesh_arrays(obj)
    vs = [_prepare(v, mesh, e) for v, e in zip(views, edits)]
    nv = len(vs)
    out = {}
    for name, slots in targets.items():
        tw, th = bpy.data.images[name].size
        tris = []
        for i in np.nonzero(np.isin(mesh["mat"], list(slots)))[0]:
            hit = [k for k, v in enumerate(vs) if _touches(v, i)]
            if uv_mask is not None:
                mh, mw = uv_mask.shape
                tm = mesh["uv"][i] * (mw, mh)
                mx0, my0 = np.floor(tm.min(0)).astype(int)
                mx1, my1 = np.ceil(tm.max(0)).astype(int)
                if uv_mask[max(my0, 0):max(my1 + 1, 1), max(mx0, 0):max(mx1 + 1, 1)].max(initial=0) < 0.01:
                    continue
            elif not hit:
                continue
            tris.append((i, hit))
        if not tris:
            continue
        # Texels are kept relative to the box these triangles can reach.
        uvs = mesh["uv"][[i for i, _ in tris]].reshape(-1, 2) * (tw, th)
        ox, oy = np.clip(np.floor(uvs.min(0) - bleed_px - 1).astype(int), 0, None)
        ex_, ey_ = np.minimum(np.ceil(uvs.max(0) + bleed_px + 1).astype(int), (tw - 1, th - 1))
        bw, bh = int(ex_ - ox + 1), int(ey_ - oy + 1)
        parts = []
        for i, hit in tris:
            t = mesh["uv"][i] * (tw, th)
            x0, y0 = np.floor(t.min(0) - bleed_px).astype(int)
            x1, y1 = np.ceil(t.max(0) + bleed_px).astype(int)
            x0, y0, x1, y1 = max(x0, ox), max(y0, oy), min(x1, ex_), min(y1, ey_)
            if x0 > x1 or y0 > y1:
                continue
            ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
            b, alt = _bary(t, xs + 0.5, ys + 0.5)
            if b is None:
                continue
            dist = (b * alt[:, None, None]).min(0)  # signed texel distance to the triangle's edge
            keep = dist >= -bleed_px
            if not keep.any():
                continue
            bk = np.clip(b[:, keep], -0.5, 1.5).T
            P = bk @ mesh["p"][i]
            N = bk @ mesh["n"][i]
            N /= np.linalg.norm(N, axis=1, keepdims=True) + 1e-12
            n = len(P)
            rgb = np.zeros((n, nv, 3), np.float32)
            alpha = np.zeros((n, nv), np.float32)
            behind = np.zeros((n, nv), np.float32)
            facing = np.zeros((n, nv), np.float32)
            for k in hit:
                rgb[:, k], alpha[:, k], behind[:, k], facing[:, k] = _view_sample(vs[k], P, N)
            ky, kx = ys[keep] - oy, xs[keep] - ox
            parts.append((ky * bw + kx, dist[keep], rgb, alpha, behind, facing))
        if not parts:
            continue
        idx, dist, rgb, alpha, behind, facing = [np.concatenate(p) for p in zip(*parts)]
        # A texel near a UV edge can be reached by several triangles: keep the one it lies furthest inside.
        order = np.lexsort((dist, idx))
        last = np.r_[idx[order][1:] != idx[order][:-1], True]
        sel = order[last]
        idx = idx[sel]
        ky, kx = idx // bw, idx % bw
        sm = dict(oy=int(oy), ox=int(ox), bh=bh, bw=bw, ky=ky, kx=kx, strength=None, fill=None,
                  rgb=rgb[sel], alpha=alpha[sel], behind=behind[sel], facing=facing[sel])
        if uv_mask is not None:
            mh, mw = uv_mask.shape
            u, v = (kx + ox + 0.5) / tw * mw, (ky + oy + 0.5) / th * mh
            sm["strength"] = sample_bilinear(uv_mask, u, v).astype(np.float32)
            if sd is not None:
                sm["sd"] = sample_bilinear(sd, u, v).astype(np.float32)
            sm["fill"] = _gap_colours(sm)
        out[name] = sm
    return out


def _gap_colours(sm):
    """Colours for masked texels the views may miss, worked out once from a generous blend of the views
    (any visible, front-facing sample) and spread into the holes. `shade` uses them for whatever its settings
    leave uncovered, so slider moves never redo this."""
    a_v = sm["alpha"] * (sm["behind"] < 0.5) * (sm["facing"] > 0.05)
    w_v = a_v * np.clip(sm["facing"], 1e-3, 1.0) ** HEAD_ON
    den = w_v.sum(1)
    col = (sm["rgb"] * w_v[..., None]).sum(1) / np.maximum(den, 1e-8)[:, None]
    bh, bw, ky, kx = sm["bh"], sm["bw"], sm["ky"], sm["kx"]
    rgb = np.zeros((bh, bw, 3), np.float32)
    covered = np.zeros((bh, bw), bool)
    rgb[ky, kx] = col
    covered[ky, kx] = den > 1e-6
    gaps = np.zeros((bh, bw), bool)
    gaps[ky, kx] = (sm["strength"] > 0.02) & ~(den > 1e-6)
    if gaps.any() and covered.any():
        _fill_gaps(rgb, covered, gaps)
    return rgb[ky, kx]


def shade(samples, depth=0.03, depth_feather=0.08, angle_start=40.0, angle_end=75.0, fill_gaps=True, reach=None):
    """Weight the cached samples by the depth / angle settings and blend the views (fast: no geometry).

    fill_gaps: with a UV mask, give masked texels no view reached the colour of the nearest reached ones; without
    it they keep the texture, so depth and angle decide how far the edit reaches (also used between the steps of
    a sequential edit).
    reach (surface edits, metres): the blend margin. The layer covers everything up to it; the mask edge itself
    (Edge Grow / Softness) is applied by the material, from the signed distance (see edit_layer).
    Returns (stats, layers) with layers = {image name: (oy, ox, rgb (h, w, 3), alpha (h, w))}, the edit over a box
    of the texture starting at texel (oy, ox).
    """
    stats = dict(texels=0, filled=0)
    layers = {}
    cos_s, cos_e = np.cos(np.radians(angle_start)), np.cos(np.radians(angle_end))
    for name, sm in samples.items():
        a_v = sm["alpha"] * (1.0 - _smoothstep(depth, depth + depth_feather, sm["behind"]))
        a_v = a_v * _smoothstep(cos_e, cos_s, sm["facing"])
        w_v = a_v * np.clip(sm["facing"], 1e-3, 1.0) ** HEAD_ON
        den = w_v.sum(1)
        col = (sm["rgb"] * w_v[..., None]).sum(1) / np.maximum(den, 1e-8)[:, None]
        bh, bw, ky, kx = sm["bh"], sm["bw"], sm["ky"], sm["kx"]
        rgb = np.zeros((bh, bw, 3), np.float32)
        wsum = np.zeros((bh, bw), np.float32)
        amax = np.zeros((bh, bw), np.float32)
        rgb[ky, kx] = col
        wsum[ky, kx] = den
        amax[ky, kx] = a_v.max(1)
        if sm["strength"] is None:
            a = amax
        else:
            strength = np.zeros((bh, bw), np.float32)
            if sm.get("sd") is not None:
                strength[ky, kx] = sm["sd"] <= (reach if reach else 0.0) + 1e-4
            else:
                strength[ky, kx] = sm["strength"]
            covered = wsum > 1e-6
            if fill_gaps:
                a = strength
                gaps = (strength > 0.02) & ~covered
                if gaps.any():
                    fill = np.zeros((bh, bw, 3), np.float32)
                    fill[ky, kx] = sm["fill"]
                    rgb[gaps] = fill[gaps]
                    stats["filled"] += int(gaps.sum())
            else:
                # only where the views reach under the depth / angle settings: the rest keeps the texture
                a = strength * np.clip(amax * 1.5, 0, 1)
        a = np.where(a > 1e-4, a, 0.0).astype(np.float32)
        stats["texels"] += int((a > 0).sum())
        layers[name] = (sm["oy"], sm["ox"], rgb, a)
    return stats, layers


def project_views(obj, views, edits, targets, uv_mask=None, depth=0.03, depth_feather=0.08,
                  angle_start=40.0, angle_end=75.0, bleed_px=2.0, fill_gaps=True):
    """`sample` then `shade`: the edit layers for these views and settings (see shade for the result)."""
    return shade(sample(obj, views, edits, targets, uv_mask, bleed_px), depth, depth_feather, angle_start,
                 angle_end, fill_gaps)


def _fill_gaps(rgb, covered, gaps):
    """Masked texels no view reached take the colour of the nearest reached texels (pull-push in texture space:
    the reached colours are averaged down a pyramid and pulled back up into the holes)."""
    w = covered.astype(np.float32)
    levels = [(rgb * w[..., None], w)]
    while min(levels[-1][1].shape) > 2:
        c, ww = levels[-1]
        h, wd = (ww.shape[0] + 1) // 2 * 2, (ww.shape[1] + 1) // 2 * 2
        c = np.pad(c, ((0, h - c.shape[0]), (0, wd - c.shape[1]), (0, 0)))
        ww = np.pad(ww, ((0, h - ww.shape[0]), (0, wd - ww.shape[1])))
        c = c.reshape(h // 2, 2, wd // 2, 2, 3).sum((1, 3))
        ww = ww.reshape(h // 2, 2, wd // 2, 2).sum((1, 3))
        levels.append((c, ww))
    c, ww = levels[-1]
    fill = c / np.maximum(ww, 1e-8)[..., None]
    for c, ww in reversed(levels[:-1]):
        up = np.repeat(np.repeat(fill, 2, 0), 2, 1)[:ww.shape[0], :ww.shape[1]]
        own = c / np.maximum(ww, 1e-8)[..., None]
        t = np.clip(ww, 0, 1)[..., None]
        fill = own * t + up * (1 - t)
    rgb[gaps] = fill[gaps]
    return int(gaps.sum())
