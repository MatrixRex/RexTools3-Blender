"""GPU jump flooding for texture dilation: the nearest covered texel of every texel in a few milliseconds.

1. The UV triangles are drawn into an RGBA8 offscreen (a texel is covered when its centre is in a triangle).
2. Seed pass: every texel within keep_edge px (4-neighbour steps) of a covered one holds its own coordinate,
   the rest hold "none". RGBA32F: x, y, 0, 1 for a seed.
3. Jump flooding, ping-ponging two RGBA32F offscreens: each texel keeps the nearest seed seen at itself or its
   8 neighbours `jump` away, for jumps of half the size down to 1, then 2 and 1 again (JFA+2) to clean up the
   few texels plain JFA gets wrong.
4. Pack pass: each texel's nearest index (row * width + column, image rows top-down) goes into an RGBA8
   offscreen as its 4 little-endian bytes, already flipped to top-down rows, so the read back (all 4 channels:
   reading fewer crashes Blender 5.2 on Vulkan) is the int32 map as it is.

Needs Blender's GPU context, so call it from the main thread of a UI session. Returns False when the image is
too large for the GPU, so the caller falls back to the CPU.
"""
import numpy as np
import gpu

_MAX_TEXELS = 8192 * 8192
_shaders = {}

_COVER_FRAG = "void main() { FragColor = vec4(1.0); }"

_SEED_FRAG = """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 size = textureSize(cover, 0);
    bool hit = false;
    for (int dy = -edge; dy <= edge && !hit; dy++) {
        for (int dx = -edge; dx <= edge; dx++) {
            if (abs(dx) + abs(dy) > edge) continue;
            ivec2 q = p + ivec2(dx, dy);
            if (q.x < 0 || q.y < 0 || q.x >= size.x || q.y >= size.y) continue;
            if (texelFetch(cover, q, 0).r > 0.5) { hit = true; break; }
        }
    }
    FragColor = hit ? vec4(vec2(p), 0.0, 1.0) : vec4(-1.0, -1.0, 0.0, 0.0);
}
"""

_JUMP_FRAG = """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 size = textureSize(seeds, 0);
    vec4 best = texelFetch(seeds, p, 0);
    int best_d = 2147483647;
    if (best.a > 0.5) { ivec2 d = ivec2(best.xy) - p; best_d = d.x * d.x + d.y * d.y; }
    for (int j = -1; j <= 1; j++) {
        for (int i = -1; i <= 1; i++) {
            if (i == 0 && j == 0) continue;
            ivec2 q = p + ivec2(i, j) * jump;
            if (q.x < 0 || q.y < 0 || q.x >= size.x || q.y >= size.y) continue;
            vec4 c = texelFetch(seeds, q, 0);
            if (c.a < 0.5) continue;
            ivec2 d = ivec2(c.xy) - p;
            int dd = d.x * d.x + d.y * d.y;
            if (dd < best_d) { best_d = dd; best = c; }
        }
    }
    FragColor = best;
}
"""


_PACK_FRAG = """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 size = textureSize(seeds, 0);
    // GPU row p.y holds image row p.y, which is GPU row size.y - 1 - p.y
    vec4 c = texelFetch(seeds, ivec2(p.x, size.y - 1 - p.y), 0);
    uint index = 0xFFFFFFFFu;
    if (c.a > 0.5) index = uint(size.y - 1 - int(c.y)) * uint(size.x) + uint(c.x);
    FragColor = vec4(uvec4(index, index >> 8u, index >> 16u, index >> 24u) & 255u) / 255.0;
}
"""

JUMPS_BEFORE = [1]     # 1+JFA: a step of 1 first
JUMPS_AFTER = [2, 1]   # JFA+2


def _shader(name):
    if name not in _shaders:
        info = gpu.types.GPUShaderCreateInfo()
        info.vertex_in(0, 'VEC2', "pos")
        info.fragment_out(0, 'VEC4', "FragColor")
        info.vertex_source("void main() { gl_Position = vec4(pos, 0.0, 1.0); }")
        if name == 'cover':
            info.fragment_source(_COVER_FRAG)
        elif name == 'seed':
            info.sampler(0, 'FLOAT_2D', "cover")
            info.push_constant('INT', "edge")
            info.fragment_source(_SEED_FRAG)
        elif name == 'pack':
            info.sampler(0, 'FLOAT_2D', "seeds")
            info.fragment_source(_PACK_FRAG)
        else:
            info.sampler(0, 'FLOAT_2D', "seeds")
            info.push_constant('INT', "jump")
            info.fragment_source(_JUMP_FRAG)
        _shaders[name] = gpu.shader.create_from_info(info)
    return _shaders[name]


def _batch(shader, positions):
    fmt = gpu.types.GPUVertFormat()
    fmt.attr_add(id="pos", comp_type='F32', len=2, fetch_mode='FLOAT')
    vbo = gpu.types.GPUVertBuf(fmt, len(positions))
    vbo.attr_fill("pos", np.ascontiguousarray(positions, dtype=np.float32))
    return gpu.types.GPUBatch(type='TRIS', buf=vbo)


def _jumps(size):
    jumps = []
    j = 1 << (max(size) - 1).bit_length() - 1
    while j >= 1:
        jumps.append(j)
        j //= 2
    return JUMPS_BEFORE + jumps + JUMPS_AFTER


def nearest_index(tris, width, height, keep_edge=1):
    """Flat index (H*W, int32, rows top-down) of the nearest texel within keep_edge px of a UV triangle, or None
    when no texel is covered, or False when the GPU can't take an image this size."""
    if width * height > _MAX_TEXELS or max(width, height) > gpu.capabilities.max_texture_size_get():
        return False
    if not len(tris):
        return None
    cover_shader, seed_shader, jump_shader, pack_shader = (
        _shader('cover'), _shader('seed'), _shader('jump'), _shader('pack'))
    quad = np.array([(-1, -1), (1, -1), (1, 1), (-1, -1), (1, 1), (-1, 1)], np.float32)
    tri_batch = _batch(cover_shader, tris.reshape(-1, 2) * 2.0 - 1.0)
    quad_batch = _batch(seed_shader, quad)

    cover = gpu.types.GPUOffScreen(width, height, format='RGBA8')
    ping = gpu.types.GPUOffScreen(width, height, format='RGBA32F')
    pong = gpu.types.GPUOffScreen(width, height, format='RGBA32F')
    try:
        gpu.state.blend_set('NONE')
        gpu.state.depth_test_set('NONE')
        gpu.state.face_culling_set('NONE')
        with cover.bind():
            fb = gpu.state.active_framebuffer_get()
            fb.clear(color=(0.0, 0.0, 0.0, 0.0))
            cover_shader.bind()
            tri_batch.draw(cover_shader)
        with ping.bind():
            seed_shader.bind()
            seed_shader.uniform_sampler("cover", cover.texture_color)
            seed_shader.uniform_int("edge", int(keep_edge))
            quad_batch.draw(seed_shader)
        src, dst = ping, pong
        for jump in _jumps((width, height)):
            with dst.bind():
                jump_shader.bind()
                jump_shader.uniform_sampler("seeds", src.texture_color)
                jump_shader.uniform_int("jump", jump)
                quad_batch.draw(jump_shader)
            src, dst = dst, src
        with cover.bind():
            pack_shader.bind()
            pack_shader.uniform_sampler("seeds", src.texture_color)
            quad_batch.draw(pack_shader)
            fb = gpu.state.active_framebuffer_get()
            # Always read all 4 channels: reading fewer crashes Blender 5.2 on Vulkan
            buf = fb.read_color(0, 0, width, height, 4, 0, 'UBYTE')
        index = np.asarray(buf, dtype=np.uint8).reshape(-1).view('<i4').copy()
    finally:
        cover.free()
        ping.free()
        pong.free()
    if index[0] < 0:
        return None     # after flooding every texel has a seed if any texel has one
    return index
