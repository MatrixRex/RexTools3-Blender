"""Islands: input type, minimum-area-box orientation, density normalisation, shape signatures, transforms."""
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np

HALF_PI = math.pi / 2.0
RECT_FILL = 0.95


@dataclass
class Island:
    tris: np.ndarray               # (T, 3, 2) UV triangles
    area3d: Optional[float] = None
    tag: Any = None

    def __post_init__(self):
        self.tris = np.ascontiguousarray(self.tris, dtype=np.float32).reshape(-1, 3, 2)

    def uv_area(self) -> float:
        return tri_area(self.tris)


def tri_area(tris) -> float:
    t = np.asarray(tris, np.float64)
    a = t[:, 1] - t[:, 0]
    b = t[:, 2] - t[:, 0]
    return float(0.5 * np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum())


def rot_matrix(a: float):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s], [s, c]], np.float64)


def rotate_pts(pts, a: float):
    """Rotate (..., 2) points counter-clockwise by a radians."""
    c, s = math.cos(a), math.sin(a)
    x, y = pts[..., 0], pts[..., 1]
    return np.stack([x * c - y * s, x * s + y * c], axis=-1)


def apply_transform(uv, tr):
    """Apply an IslandTransform to (..., 2) UV coordinates (float64)."""
    p = rotate_pts(np.asarray(uv, np.float64), tr.rotation)
    return p * tr.scale + np.asarray(tr.translate, np.float64)


# ---------------------------------------------------------------------------
# Orientation
# ---------------------------------------------------------------------------

def convex_hull(pts):
    """Andrew's monotone chain. pts (N, 2) -> hull (K, 2) counter-clockwise."""
    p = np.unique(np.asarray(pts, np.float64), axis=0)
    if len(p) < 3:
        return p
    lo, up = [], []
    for q in p.tolist():
        while len(lo) >= 2 and _cross(lo[-2], lo[-1], q) <= 0:
            lo.pop()
        lo.append(q)
    for q in p.tolist()[::-1]:
        while len(up) >= 2 and _cross(up[-2], up[-1], q) <= 0:
            up.pop()
        up.append(q)
    return np.array(lo[:-1] + up[:-1], np.float64)


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def min_area_orientation(pts):
    """Angle th so that rotating pts by th gives the minimum-area axis-aligned box. Returns (th, w, h)."""
    pts = np.asarray(pts, np.float64)
    mn, mx = pts.min(0), pts.max(0)
    aabb = (mx - mn)
    hull = convex_hull(pts)
    if len(hull) < 3:
        return 0.0, float(aabb[0]), float(aabb[1])
    edges = np.roll(hull, -1, axis=0) - hull
    ang = np.arctan2(edges[:, 1], edges[:, 0])
    if len(ang) > 256:
        ang = ang[np.linspace(0, len(ang) - 1, 256).astype(int)]
    c, s = np.cos(ang)[:, None], np.sin(ang)[:, None]
    x = hull[None, :, 0] * c + hull[None, :, 1] * s
    y = -hull[None, :, 0] * s + hull[None, :, 1] * c
    w = x.max(1) - x.min(1)
    h = y.max(1) - y.min(1)
    area = w * h
    i = int(np.argmin(area))
    if aabb[0] * aabb[1] <= area[i] * (1.0 + 1e-6):
        return 0.0, float(aabb[0]), float(aabb[1])
    return float(-ang[i]), float(w[i]), float(h[i])


# ---------------------------------------------------------------------------
# Prepared islands
# ---------------------------------------------------------------------------

@dataclass
class Rotated:
    tris: np.ndarray      # (T, 3, 2) float64, bbox min at the origin, normalised units
    minc: np.ndarray      # (2,) bbox min before the shift
    w: float
    h: float


@dataclass
class Prepared:
    idx: int
    island: Island
    theta: float          # pre-orientation angle
    f: float              # density factor (applied after orientation)
    p0: np.ndarray        # (T, 3, 2) float64: f * R(theta) * uv
    w: float
    h: float
    area: float           # polygon area in normalised units
    is_rect: bool
    angles: List[float] = field(default_factory=list)
    _rot: Dict[int, Rotated] = field(default_factory=dict, repr=False)

    def rotated(self, a: float) -> Rotated:
        key = int(round(a * 1e6))
        r = self._rot.get(key)
        if r is None:
            q = rotate_pts(self.p0, a) if a != 0.0 else self.p0
            m = q.reshape(-1, 2).min(0)
            ext = q.reshape(-1, 2).max(0) - m
            r = Rotated(q - m, m, float(ext[0]), float(ext[1]))
            self._rot[key] = r
        return r


def prepare(islands: List[Island], settings) -> List[Prepared]:
    """Orient every island, derive density factors and the rotation set to try."""
    uv_areas = np.array([i.uv_area() for i in islands], np.float64)
    f = np.ones(len(islands), np.float64)
    if settings.normalize_density:
        a3 = np.array([(i.area3d if i.area3d else 0.0) for i in islands], np.float64)
        ok = (uv_areas > 1e-14) & (a3 > 1e-14)
        if ok.any():
            target = uv_areas[ok].sum() / a3[ok].sum()
            f[ok] = np.sqrt(target * a3[ok] / uv_areas[ok])
    out = []
    for k, isl in enumerate(islands):
        pts = isl.tris.reshape(-1, 2).astype(np.float64)
        if settings.rotation == 'NONE':
            ext = pts.max(0) - pts.min(0)
            th, w, h = 0.0, float(ext[0]), float(ext[1])
        else:
            th, w, h = min_area_orientation(pts)
        p0 = rotate_pts(isl.tris.astype(np.float64), th) * f[k]
        w, h = max(w * f[k], 1e-9), max(h * f[k], 1e-9)
        area = uv_areas[k] * f[k] ** 2
        is_rect = area / (w * h) >= RECT_FILL
        out.append(Prepared(k, isl, th, float(f[k]), p0, w, h, area, bool(is_rect),
                            rotation_set(settings.rotation, is_rect)))
    return out


def rotation_set(mode: str, is_rect: bool) -> List[float]:
    if mode == 'NONE':
        return [0.0]
    if is_rect:
        return [0.0, HALF_PI]
    return [0.0, HALF_PI, math.pi, 3 * HALF_PI]


def free_angles() -> List[float]:
    return [math.radians(15 * k) for k in range(24)]


# ---------------------------------------------------------------------------
# Final transform
# ---------------------------------------------------------------------------

def island_transform(p: Prepared, a: float, s: float, origin_uv):
    """Transform placing the island at rotation a (extra to its pre-orientation), global scale s,
    with its bbox minimum corner at origin_uv (UV units)."""
    from .settings import IslandTransform
    m = p.rotated(a).minc
    tx = origin_uv[0] - s * m[0]
    ty = origin_uv[1] - s * m[1]
    return IslandTransform(scale=float(s * p.f), rotation=float(a + p.theta), translate=(float(tx), float(ty)))
