"""Hidden Faces: camera-based geometry culling, like Simplygon's "cull occluded geometry".

Orthographic cameras surround the meshes, spread evenly over a sphere or over the
upper hemisphere (Horizon lets the lowest ring dip below or stay above level). Each
camera renders every triangle on the GPU with its face's id as the colour and a depth
test, so each pixel holds the nearest face along its view line. Occluders (other
objects, the ground plane) are drawn with id 0: they block the view but are never
reported.

Only pixels where a face shows its front count, as in a game engine with backface
culling: the underside of a base plate seen from above, or the inside of another
crystal seen through a gap, is not "visible". Back Faces counts them too, for meshes
with flipped normals.

A face is kept when its best camera shows at least Min Visible of it: the most pixels
it covers in any one image, against the pixels it would cover seen face-on with
nothing in front. Faces buried inside the next rock that only poke out a sliver at
an intersection, or sit just under a near-duplicate layer, stay below that and go.
At 0 every face seen by any pixel is kept.

Faces too small to cover a pixel go missing from every image even when they sit in
plain view. Fill covers that, like Simplygon's FillNonVisibleAreaThreshold: a patch
of hidden faces that shares an edge with a visible face and whose area is below the
threshold is counted visible too. Patches with no visible neighbour (shells buried
whole inside another rock) are never filled.

Needs a GPU context, so it runs from the UI but not in background mode.
"""
import math

import numpy as np
import gpu
from mathutils import Matrix, Vector

_DEPTH_FRONT = 8.0     # how far in front of the bounding sphere (in radii) the depth range reaches,
                       # so a ground plane crossing a view line outside the sphere still blocks it
_GROUND_SIZE = 50.0    # ground quad half size, in bounding-sphere radii

_shader = None


def _get_shader():
    global _shader
    if _shader is None:
        info = gpu.types.GPUShaderCreateInfo()
        iface = gpu.types.GPUStageInterfaceInfo("rextools3_face_id_iface")
        iface.flat('FLOAT', "fid")
        info.vertex_in(0, 'VEC3', "pos")
        info.vertex_in(1, 'FLOAT', "id")
        info.vertex_out(iface)
        info.push_constant('MAT4', "mvp")
        info.fragment_out(0, 'VEC4', "FragColor")
        info.vertex_source("void main() { fid = id; gl_Position = mvp * vec4(pos, 1.0); }")
        info.fragment_source(
            "void main() { FragColor = vec4(gl_FrontFacing ? fid : 0.0, gl_FrontFacing ? 0.0 : fid, 0.0, 1.0); }")
        _shader = gpu.shader.create_from_info(info)
    return _shader


def camera_directions(count, mode='SPHERE', horizon=0.0):
    """Unit vectors from the centre towards each camera, evenly spread (golden spiral).
    HEMISPHERE keeps cameras at or above `horizon` radians of elevation (negative goes below)."""
    golden = math.pi * (3.0 - math.sqrt(5.0))
    z_min = -1.0 if mode == 'SPHERE' else math.sin(horizon)
    dirs = []
    for k in range(count):
        z = 1.0 - (k + 0.5) / count * (1.0 - z_min)
        r = math.sqrt(max(0.0, 1.0 - z * z))
        a = k * golden
        dirs.append(Vector((r * math.cos(a), r * math.sin(a), z)))
    return dirs


def _view_projection(direction, centre, radius):
    """Orthographic camera looking at `centre` from `direction`, framing the bounding sphere."""
    z = direction.normalized()
    up = Vector((0.0, 0.0, 1.0)) if abs(z.z) < 0.999 else Vector((0.0, 1.0, 0.0))
    x = up.cross(z).normalized()
    y = z.cross(x)
    view = Matrix((
        (x.x, x.y, x.z, -x.dot(centre)),
        (y.x, y.y, y.z, -y.dot(centre)),
        (z.x, z.y, z.z, -z.dot(centre)),
        (0.0, 0.0, 0.0, 1.0),
    ))
    near, far = radius * _DEPTH_FRONT, -radius      # view z of the near and far planes
    proj = Matrix((
        (1.0 / radius, 0.0, 0.0, 0.0),
        (0.0, 1.0 / radius, 0.0, 0.0),
        (0.0, 0.0, -2.0 / (near - far), (near + far) / (near - far)),
        (0.0, 0.0, 0.0, 1.0),
    ))
    return proj @ view


def pixel_area(radius, resolution):
    """World area one pixel covers."""
    return (2.0 * radius / resolution) ** 2


def best_view_pixels(tri_positions, tri_ids, centre, radius, directions, resolution, ground_z=None,
                     back_faces=False):
    """tri_positions: (N*3, 3) float32 world positions, three per triangle.
    tri_ids: (N*3,) float32 face id per vertex (0 = occluder only).
    Returns an array indexed by id: the most pixels that face covers in any single camera."""
    positions, ids = tri_positions, tri_ids
    if ground_z is not None:
        s = radius * _GROUND_SIZE
        cx, cy = centre.x, centre.y
        quad = np.array([
            (cx - s, cy - s, ground_z), (cx + s, cy - s, ground_z), (cx + s, cy + s, ground_z),
            (cx - s, cy - s, ground_z), (cx + s, cy + s, ground_z), (cx - s, cy + s, ground_z),
        ], dtype=np.float32)
        positions = np.concatenate([positions, quad])
        ids = np.concatenate([ids, np.zeros(6, dtype=np.float32)])

    shader = _get_shader()
    fmt = gpu.types.GPUVertFormat()
    fmt.attr_add(id="pos", comp_type='F32', len=3, fetch_mode='FLOAT')
    fmt.attr_add(id="id", comp_type='F32', len=1, fetch_mode='FLOAT')
    vbo = gpu.types.GPUVertBuf(fmt, len(positions))
    vbo.attr_fill("pos", np.ascontiguousarray(positions, dtype=np.float32))
    vbo.attr_fill("id", np.ascontiguousarray(ids, dtype=np.float32))
    batch = gpu.types.GPUBatch(type='TRIS', buf=vbo)

    count = int(ids.max()) + 1 if len(ids) else 1
    best = np.zeros(count, dtype=np.int64)
    offscreen = gpu.types.GPUOffScreen(resolution, resolution, format='RGBA32F')
    try:
        with offscreen.bind():
            fb = gpu.state.active_framebuffer_get()
            gpu.state.depth_test_set('LESS')
            gpu.state.depth_mask_set(True)
            gpu.state.face_culling_set('NONE')
            shader.bind()
            for direction in directions:
                fb.clear(color=(0.0, 0.0, 0.0, 0.0), depth=1.0)
                shader.uniform_float("mvp", _view_projection(direction, centre, radius))
                batch.draw(shader)
                # Always read all 4 channels: on Blender 5.2 (Vulkan) reading fewer channels than the
                # texture has overruns the buffer and crashes Blender.
                buf = fb.read_color(0, 0, resolution, resolution, 4, 0, 'FLOAT')
                pixels = np.asarray(buf)
                view = np.bincount(pixels[..., 0].astype(np.int64).ravel(), minlength=count)[:count]
                if back_faces:
                    view = view + np.bincount(pixels[..., 1].astype(np.int64).ravel(), minlength=count)[:count]
                np.maximum(best, view, out=best)
            gpu.state.depth_test_set('NONE')
            gpu.state.depth_mask_set(False)
    finally:
        offscreen.free()
    best[0] = 0
    return best


def fill_small_patches(hidden, neighbours, areas, max_area):
    """Turn patches of hidden faces that touch a visible face and add up to less than `max_area` visible.
    hidden: set of face keys. neighbours: key -> iterable of keys sharing an edge. Returns the new hidden set."""
    if max_area <= 0.0:
        return set(hidden)
    result = set(hidden)
    done = set()
    for start in hidden:
        if start in done:
            continue
        patch, stack, area, touches_visible = [], [start], 0.0, False
        done.add(start)
        while stack:
            f = stack.pop()
            patch.append(f)
            area += areas[f]
            for n in neighbours[f]:
                if n in hidden:
                    if n not in done:
                        done.add(n)
                        stack.append(n)
                else:
                    touches_visible = True
        if touches_visible and area < max_area:
            result.difference_update(patch)
    return result
