"""Standalone benchmark and self-check for core/uv_pack. Run with Blender's python (it has numpy):

    "C:/Program Files/Blender Foundation/Blender 5.2/5.2/python/bin/python.exe" -I .agent/scripts/uv_pack_bench.py

Exit code 1 if any assertion fails.
"""
import math
import os
import sys
import time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from core.uv_pack import api, islands  # noqa: E402
from core.uv_pack import island_detect  # noqa: E402
from core.uv_pack.settings import PackSettings  # noqa: E402

TEX = 1024
FAILURES = []


def check(cond, msg):
    if not cond:
        FAILURES.append(msg)
        print("  ASSERT FAILED:", msg)
    return cond


# ---------------------------------------------------------------------------
# Synthetic shapes (each returns triangles (T, 3, 2))
# ---------------------------------------------------------------------------

def rect(w, h, x=0.0, y=0.0):
    a, b, c, d = (x, y), (x + w, y), (x + w, y + h), (x, y + h)
    return np.array([[a, b, c], [a, c, d]], np.float64)


def l_shape(w, h, w1, h1):
    return np.concatenate([rect(w, h1), rect(w1, h - h1, 0.0, h1)])


def disc(r, n=24):
    ang = np.linspace(0, 2 * math.pi, n, endpoint=False)
    p = np.stack([r + r * np.cos(ang), r + r * np.sin(ang)], 1)
    c = np.array([r, r])
    return np.array([[c, p[i], p[(i + 1) % n]] for i in range(n)])


def place_randomly(tris, rng, name, area3d=None, quarter=False):
    ang = rng.integers(0, 4) * math.pi / 2 if quarter else rng.uniform(0, 2 * math.pi)
    t = islands.rotate_pts(tris, ang) + rng.uniform(0, 1, 2)
    return islands.Island(t, area3d=area3d, tag=name)


def set_rects(rng):
    out = []
    for k in range(60):
        w, h = np.exp(rng.uniform(0, math.log(20), 2))
        out.append(place_randomly(rect(w, h), rng, f"rect{k}", quarter=True))
    return out


def set_mixed(rng):
    out = []
    for k in range(40):
        w, h = np.exp(rng.uniform(math.log(2), math.log(20), 2))
        out.append(place_randomly(rect(w, h), rng, f"rect{k}"))
    for k in range(30):
        w, h = rng.uniform(6, 20, 2)
        out.append(place_randomly(l_shape(w, h, w * rng.uniform(.3, .6), h * rng.uniform(.3, .6)), rng, f"L{k}"))
    for k in range(20):
        out.append(place_randomly(disc(rng.uniform(2, 10)), rng, f"disc{k}"))
    for k in range(10):
        w = rng.uniform(1.0, 2.0)
        out.append(place_randomly(rect(w * 12, w), rng, f"strip{k}"))
    return out


def set_strips(rng):
    return [place_randomly(rect(1.0, 20.0 * rng.uniform(0.9, 1.1)), rng, f"strip{k}") for k in range(30)]


def set_duplicates(rng):
    uniq = [rect(8, 5), rect(12, 3), l_shape(10, 10, 4, 4), l_shape(8, 12, 5, 6),
            disc(5), disc(3.5), rect(6, 6), l_shape(14, 7, 6, 3)]
    out = []
    for u, base in enumerate(uniq):
        for c in range(12):
            out.append(place_randomly(base, rng, f"u{u}c{c}", quarter=True))
    return out


def set_small_many(rng, n=500):
    out = []
    for k in range(n):
        t = k % 3
        if t == 0:
            w, h = rng.uniform(1, 12, 2)
            out.append(place_randomly(rect(w, h), rng, f"r{k}"))
        elif t == 1:
            out.append(place_randomly(disc(rng.uniform(1, 5)), rng, f"d{k}"))
        else:
            w, h = rng.uniform(2, 12, 2)
            out.append(place_randomly(l_shape(w, h, w * .5, h * .5), rng, f"l{k}"))
    return out


def set_dup_density(rng):
    """Identical UV layouts whose 3D area differs slightly (scaled instances), plus filler."""
    base = l_shape(10, 10, 4, 4)
    out = []
    for c in range(6):
        out.append(place_randomly(base, rng, f"inst{c}", area3d=1.0 + 0.02 * c, quarter=True))
    for c in range(6):
        out.append(place_randomly(rect(5, 5), rng, f"sq{c}", area3d=1.0, quarter=True))
    return out


def set_dragon():
    """UV islands of a real game character (108 islands, 2724 triangles): .agent/scratch/dragon_islands.npz."""
    z = np.load(os.path.join(ROOT, ".agent", "scratch", "dragon_islands.npz"))
    tris, counts, area3d = z["tris"], z["counts"], z["area3d"]
    out, start = [], 0
    for k, n in enumerate(counts.tolist()):
        out.append(islands.Island(tris[start:start + n], float(area3d[k]), tag=k))
        start += n
    return out


def set_micro(rng):
    out = [place_randomly(rect(1.0, 1.0), rng, f"tiny{k}") for k in range(200)]
    out += [place_randomly(rect(*rng.uniform(25, 35, 2)), rng, f"big{k}") for k in range(5)]
    return out


# ---------------------------------------------------------------------------
# Independent reference checks
# ---------------------------------------------------------------------------

def ref_raster(tris, shape):
    """Cells whose interior intersects a triangle (separating-axis test). tris in cell units."""
    out = np.zeros(shape, bool)
    eps = 1e-6
    for t in tris:
        lo = np.maximum(np.floor(t.min(0) + eps).astype(int), 0)
        hi = np.minimum(np.ceil(t.max(0) - eps).astype(int), np.array(shape[::-1]))
        if (hi <= lo).any():
            continue
        cx, cy = np.meshgrid(np.arange(lo[0], hi[0]), np.arange(lo[1], hi[1]))
        hit = np.ones(cx.shape, bool)
        for e in range(3):
            d = t[(e + 1) % 3] - t[e]
            ln = math.hypot(*d)
            if ln < 1e-12:
                continue
            n = np.array([-d[1], d[0]]) / ln
            proj = t @ n
            c = (cx + 0.5) * n[0] + (cy + 0.5) * n[1]
            r = 0.5 * (abs(n[0]) + abs(n[1]))
            hit &= (c + r > proj.min() + eps) & (c - r < proj.max() - eps)
        out[lo[1]:hi[1], lo[0]:hi[0]] |= hit
    return out


def dilate_shifts(mask, h):
    out = np.zeros((mask.shape[0] + 2 * h, mask.shape[1] + 2 * h), bool)
    for dy in range(2 * h + 1):
        for dx in range(2 * h + 1):
            out[dy:dy + mask.shape[0], dx:dx + mask.shape[1]] |= mask
    return out


def verify(name, isl, res, st):
    """Overlap, bounds and coverage checks recomputed from the output transforms only."""
    G = st.grid()
    h = st.half_pad(G)
    acc = np.zeros((G, G), np.uint8)
    canvas = np.zeros((G, G), bool)
    for i, (isn, tr) in enumerate(zip(isl, res.transforms)):
        uv = islands.apply_transform(isn.tris.astype(np.float64), tr)
        if not check(uv.min() >= -1e-9 and uv.max() <= 1 + 1e-9, f"{name}: island {i} outside [0,1]"):
            return
        cells = uv * G
        lo = np.floor(cells.reshape(-1, 2).min(0) + 1e-6).astype(int)
        local = cells - lo
        hi = np.ceil(local.reshape(-1, 2).max(0) - 1e-6).astype(int)
        m = ref_raster(local, (max(hi[1], 1), max(hi[0], 1)))
        canvas[lo[1]:lo[1] + m.shape[0], lo[0]:lo[0] + m.shape[1]] |= m
        if res.stack_of[i] != i:
            # A stacked member must sit inside its representative's raster (a few cells of slack).
            r = res.stack_of[i]
            ruv = islands.apply_transform(isl[r].tris.astype(np.float64), res.transforms[r]) * G
            rlo = np.floor(ruv.reshape(-1, 2).min(0) + 1e-6).astype(int)
            rl = ruv - rlo
            rhi = np.ceil(rl.reshape(-1, 2).max(0) - 1e-6).astype(int)
            rm = ref_raster(rl, (max(rhi[1], 1), max(rhi[0], 1)))
            rc = np.zeros((G, G), bool)
            rc[rlo[1]:rlo[1] + rm.shape[0], rlo[0]:rlo[0] + rm.shape[1]] = rm
            mc = np.zeros((G, G), bool)
            mc[lo[1]:lo[1] + m.shape[0], lo[0]:lo[0] + m.shape[1]] = m
            outside = int((mc & ~rc).sum())
            check(outside <= 0.02 * max(int(mc.sum()), 1) + 4,
                  f"{name}: stacked island {i} has {outside} cells outside its representative")
            continue
        d = dilate_shifts(m, h)
        y0, x0 = lo[1] - h, lo[0] - h
        if not check(y0 >= 0 and x0 >= 0 and y0 + d.shape[0] <= G and x0 + d.shape[1] <= G,
                     f"{name}: island {i} dilated mask leaves the atlas"):
            return
        acc[y0:y0 + d.shape[0], x0:x0 + d.shape[1]] += d
    check(acc.max() <= 1, f"{name}: dilated masks overlap ({int((acc > 1).sum())} cells)")
    cov = canvas.sum() / float(G * G)
    check(abs(cov - res.coverage) <= 0.005, f"{name}: coverage {res.coverage:.4f} vs recount {cov:.4f}")
    check(res.ok == (res.coverage >= st.min_coverage), f"{name}: ok flag inconsistent with coverage")


def same_transforms(a, b):
    return len(a.transforms) == len(b.transforms) and all(
        x.scale == y.scale and x.rotation == y.rotation and x.translate == y.translate
        for x, y in zip(a.transforms, b.transforms))


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

ROWS = []
# Coverage of the packer before fix 2 (bands of at most 14 rectangles, 128 search grid), same settings.
BEFORE = {"dragon": 0.5333, "rects": 0.8165, "mixed": 0.6307, "many500": 0.4263, "micro": 0.6884, "tex2048": 0.8071}


def run(name, isl, repro=True, **kw):
    kw = dict({"texture_size": TEX}, **kw)
    st = PackSettings(**kw)
    t = time.perf_counter()
    res = api.pack(isl, st)
    sec = time.perf_counter() - t
    ROWS.append((name, len(isl), res.coverage, res.scale, sec, res.ok, res.iterations))
    verify(name, isl, res, st)
    check(res.placed_grid == st.grid(), f"{name}: placed_grid {res.placed_grid} != grid {st.grid()}")
    if not repro:
        return res, sec
    # Reproducibility: a generous time budget and a fixed iteration cap so the clock never ends a phase.
    rep = PackSettings(**dict(kw, time_budget=120.0, max_iters=6))
    r1, r2 = api.pack(isl, rep), api.pack(isl, rep)
    check(same_transforms(r1, r2), f"{name}: same seed gave different transforms")
    return res, sec


def check_detect():
    """2x2 quads with a seam down the middle must give two islands and eight fan triangles."""
    pos = [(x, y) for y in range(3) for x in range(3)]
    quads = [(0, 1, 4, 3), (1, 2, 5, 4), (3, 4, 7, 6), (4, 5, 8, 7)]
    shift = [0.0, 1.0, 0.0, 1.0]
    loop_vert = np.array([v for q in quads for v in q])
    uv = np.array([(pos[v][0] + shift[f] * 5, pos[v][1]) for f, q in enumerate(quads) for v in q], np.float32)
    start = np.arange(4) * 4
    total = np.full(4, 4)
    tri, tri_face = island_detect.fan_triangles(start, total)
    check(len(tri) == 8, "detect: expected 8 fan triangles")
    face = np.repeat(np.arange(4), 4)
    isl = island_detect.find_islands(loop_vert, face, uv, np.ones(4, bool), 4)
    check(isl[0] == isl[2] and isl[1] == isl[3] and isl[0] != isl[1], f"detect: wrong islands {isl.tolist()}")
    isl = island_detect.find_islands(loop_vert, face, uv, np.array([True, False, True, False]), 4)
    check(isl.tolist() == [0, -1, 0, -1], f"detect: wrong masked islands {isl.tolist()}")


def main():
    check_detect()
    def rng():
        return np.random.default_rng(1234)

    # Real asset at the operator defaults: islands must nest into each other's concave sides (UVPackmaster
    # reaches 0.62 here with a single pass), and the heuristic search must still get its iterations.
    res, sec = run("dragon", set_dragon(), repro=False)
    print("  dragon -> coverage %.4f, %d iterations, %.2f s, budget_exceeded %s" % (
        res.coverage, res.iterations, sec, res.budget_exceeded))
    check(res.coverage >= 0.58, f"dragon: coverage {res.coverage:.3f} < 0.58")
    check(not res.budget_exceeded, "dragon: budget_exceeded at the default 2 s budget")
    check(res.iterations >= 6, f"dragon: only {res.iterations} search iterations (need >= 6)")

    res, _ = run("rects", set_rects(rng()))
    check(res.coverage >= 0.80, f"rects: coverage {res.coverage:.3f} < 0.80")

    res, sec = run("mixed", set_mixed(rng()))
    check(sec <= 3.0, f"mixed: {sec:.2f}s exceeds the 3 s target")

    res, _ = run("strips", set_strips(rng()))
    check(len(res.diagnosis.too_long) > 0, "strips: expected a non-empty too_long")
    print("  strips ->", res.diagnosis.summary)

    dups = set_duplicates(rng())
    plain, _ = run("dup-off", dups)
    stacked, _ = run("dup-on", dups, stack_duplicates=True)
    check(stacked.scale > plain.scale,
          f"duplicates: stacking did not raise scale ({stacked.scale:.4f} vs {plain.scale:.4f})")
    check(len(set(stacked.stack_of)) <= 9, f"duplicates: expected ~8 stack groups, got {len(set(stacked.stack_of))}")
    print("  dup-off ->", plain.diagnosis.summary)

    dd = set_dup_density(rng())
    res, _ = run("dup-dens", dd, stack_duplicates=True)
    check(len(set(res.stack_of)) < len(dd), "dup-dens: expected the scaled instances to be stacked")
    res, _ = run("dup-nrot", dups[:24], stack_duplicates=True, rotation="NONE")
    check(all(abs(t.rotation) < 1e-9 for t in res.transforms), "dup-nrot: rotation=NONE rotated an island")

    res, _ = run("micro", set_micro(rng()))
    check(len(res.diagnosis.micro) > 0, "micro: expected a non-empty micro list")
    print("  micro ->", res.diagnosis.summary)

    # Density normalisation: equal UV area / 3D area afterwards.
    g = rng()
    dens = []
    for k in range(20):
        w, h = np.exp(g.uniform(0, math.log(8), 2))
        dens.append(place_randomly(rect(w, h), g, f"d{k}", area3d=float(g.uniform(0.5, 30.0))))
    res, _ = run("density", dens)
    d = [t.scale ** 2 * isn.uv_area() / isn.area3d for t, isn in zip(res.transforms, dens)]
    check(max(d) / min(d) < 1 + 1e-6, "density: texel density differs between islands")

    # Other rotation modes and texture sizes (grid ratios 1, 4 and 8 between search and full grid).
    sub = set_mixed(rng())[40:70:2]
    run("free", sub, rotation="FREE")
    run("none", sub, rotation="NONE")
    run("tex4096", set_rects(rng())[:30], texture_size=4096)
    run("tex2048", set_mixed(rng())[:50:3], texture_size=2048)
    run("tex256", set_rects(rng())[:10], texture_size=256)

    # Many small islands: the coverage floor guards against coarse-grid rounding waste.
    res, sec = run("many500", set_small_many(rng()), repro=False, time_budget=15.0)
    check(res.coverage >= 0.50, f"many500: coverage {res.coverage:.3f} < 0.50")
    check(sec <= 15.0 * 1.5 + 3.0, f"many500: {sec:.2f}s far above the 15 s budget")

    # Padding and texture size must change the layout: padding is 2^mips texels, not a fraction of the atlas.
    mixed = set_mixed(rng())
    cov = {}
    for pad in (1, 2, 8, 32):
        r, _ = run("pad%d" % pad, mixed, repro=False, padding_override=pad, time_budget=3.0)
        cov[pad] = r.coverage
    print("  padding coverage:", "  ".join("%dpx=%.4f" % (k, v) for k, v in cov.items()))
    check(cov[2] > cov[8] > cov[32], f"padding: coverage not strictly decreasing {cov}")
    check(cov[1] >= cov[2] - 0.01, f"padding: 1 px worse than 2 px {cov}")
    tc = {}
    for ts in (256, 1024, 4096):
        r, _ = run("tex%d-m3" % ts, mixed, repro=False, texture_size=ts, mips_protected=3, time_budget=5.0)
        tc[ts] = r.coverage
    print("  texsize coverage:", "  ".join("%d=%.4f" % (k, v) for k, v in tc.items()))
    check(tc[4096] > tc[1024] > tc[256], f"texsize: coverage not increasing with texture size {tc}")
    # The same must hold at the operator's default time budget (2 s), not only with generous budgets.
    dc = {}
    for pad in (2, 8):
        r, _ = run("dpad%d" % pad, mixed, repro=False, padding_override=pad)
        dc[pad] = r
    print("  default-budget padding coverage:", "  ".join("%dpx=%.4f" % (k, v.coverage) for k, v in dc.items()))
    check(dc[2].coverage > dc[8].coverage, f"default budget: coverage(2px) {dc[2].coverage:.4f} <= coverage(8px) {dc[8].coverage:.4f}")
    check(not same_transforms(dc[2], dc[8]), "default budget: 2 px and 8 px padding gave the identical layout")
    m0, _ = run("dmips0", mixed, repro=False, mips_protected=0)
    m3, _ = run("dmips3", mixed, repro=False, mips_protected=3)
    check(not same_transforms(m0, m3) and m0.coverage > m3.coverage,
          f"default budget: mips 0 ({m0.coverage:.4f}) not tighter than mips 3 ({m3.coverage:.4f})")
    t4, _ = run("dtex4096", mixed, repro=False, texture_size=4096, mips_protected=3)
    t1, _ = run("dtex1024", mixed, repro=False, texture_size=1024, mips_protected=3)
    check(t4.coverage >= t1.coverage, f"default budget: coverage at 4096 ({t4.coverage:.4f}) < at 1024 ({t1.coverage:.4f})")
    r, _ = run("mixed-dflt", mixed, repro=False)
    check(r.iterations > 1, f"mixed-dflt: heuristic search never ran (iterations {r.iterations})")

    # time_budget is a deadline: a tight budget on a heavy set must stay close to it.
    res, sec = run("many-tight", set_small_many(rng(), 300), repro=False, time_budget=1.0)
    check(sec <= 5.0, f"many-tight: {sec:.2f}s far above the 1 s budget")

    print()
    print("%-10s %7s %9s %9s %8s %6s %5s" % ("name", "islands", "coverage", "scale", "seconds", "ok", "iters"))
    for n, c, cov, s, sec, ok, it in ROWS:
        print("%-10s %7d %9.4f %9.5f %8.2f %6s %5d" % (n, c, cov, s, sec, ok, it))
    print()
    print("Coverage before / after the nesting packer (fix 2); BEFORE was measured on the previous packer:")
    print("%-10s %8s %8s" % ("name", "before", "after"))
    after = {r[0]: r[2] for r in ROWS}
    for n, b in BEFORE.items():
        print("%-10s %8.4f %8.4f" % (n, b, after.get(n, float("nan"))))
    print()
    if FAILURES:
        print("FAILED (%d):" % len(FAILURES))
        for f in FAILURES:
            print("  -", f)
        return 1
    print("All assertions passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
