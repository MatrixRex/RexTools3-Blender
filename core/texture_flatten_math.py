"""Math Mode for Flatten Principled: work a Principled input out with numpy instead of baking it.

A bake writes each texel at the render UV map, so a graph whose textures read that same map is plain per-pixel math.
Anything not reproduced here raises Unsupported, and the caller bakes that map instead. Values are linear, rows
bottom-up like Image.pixels; colours end in 3 channels and floats in 1, constants being broadcast.
"""
import numpy as np

from . import fast_png

_LUMA = np.array((0.2126, 0.7152, 0.0722), np.float32)


class Unsupported(Exception):
    pass


def _linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((np.maximum(c, 0.04045) + 0.055) / 1.055) ** 2.4).astype(np.float32)


def _resize(pixels, size, closest):
    width, height = size
    h, w = pixels.shape[:2]
    if (w, h) == (width, height):
        return pixels
    if w % width == 0 and h % height == 0:
        # Whole-number downscale: average each block, so no source texel is skipped.
        fx, fy = w // width, h // height
        if closest:
            return pixels[fy // 2::fy, fx // 2::fx]
        return pixels.reshape(height, fy, width, fx, -1).mean((1, 3), dtype=np.float32)
    if width < w or height < h:
        raise Unsupported("uneven downscale")
    ys = (np.arange(height, dtype=np.float32) + 0.5) * h / height - 0.5
    xs = (np.arange(width, dtype=np.float32) + 0.5) * w / width - 0.5
    if closest:
        return pixels[np.floor(ys + 0.5).astype(int) % h][:, np.floor(xs + 0.5).astype(int) % w]
    y0, x0 = np.floor(ys).astype(int), np.floor(xs).astype(int)
    fy, fx = (ys - y0)[:, None, None], (xs - x0)[None, :, None]
    rows = pixels[y0 % h] * (1 - fy) + pixels[(y0 + 1) % h] * fy
    return rows[:, x0 % w] * (1 - fx) + rows[:, (x0 + 1) % w] * fx


def _blend(kind, a, b, t):
    if kind == 'MIX':
        mixed = b
    elif kind == 'MULTIPLY':
        mixed = a * b
    elif kind == 'ADD':
        mixed = a + b
    elif kind == 'SUBTRACT':
        mixed = a - b
    elif kind == 'LIGHTEN':
        mixed = np.maximum(a, b)
    elif kind == 'DARKEN':
        mixed = np.minimum(a, b)
    elif kind == 'DIFFERENCE':
        mixed = np.abs(a - b)
    elif kind == 'DIVIDE':
        mixed = np.where(b != 0, a / np.where(b != 0, b, 1), a)
    elif kind == 'SCREEN':
        return 1 - ((1 - t) + t * (1 - b)) * (1 - a)
    elif kind == 'OVERLAY':
        return np.where(a < 0.5, a * ((1 - t) + 2 * t * b), 1 - ((1 - t) + 2 * t * (1 - b)) * (1 - a))
    else:
        raise Unsupported(f"{kind} blend")
    return a * (1 - t) + mixed * t


class Evaluator:
    """Evaluates sockets of one material at one size. `uv_name` is the render UV map every object shares, or ''."""

    def __init__(self, size, uv_name, cache):
        self.size = size
        self.uv_name = uv_name
        self.cache = cache  # image pixels, shared by the material's maps
        self.values = {}

    def value(self, socket):
        """The linear value arriving at an input socket."""
        if socket.type not in {'RGBA', 'VALUE'}:
            raise Unsupported(f"{socket.type.lower()} socket")
        if not socket.is_linked:
            return self._constant(socket.type, socket.default_value)
        result = self.source(socket)
        if socket.type == 'VALUE' and result.shape[-1] == 3:
            return (result @ _LUMA)[..., None]
        if socket.type == 'RGBA' and result.shape[-1] == 1:
            return np.repeat(result, 3, -1)
        return result

    def source(self, socket):
        """What a linked input's link carries, before any conversion to the input's own type."""
        link = socket.links[0]
        if link.is_muted or not link.is_valid:
            raise Unsupported("muted or invalid link")
        return self._output(link.from_node, link.from_socket)

    @staticmethod
    def _constant(kind, value):
        return np.array(value[:3] if kind == 'RGBA' else (value,), np.float32)

    def _output(self, node, output):
        key = (node.name, output.identifier)
        if key not in self.values:
            if node.mute:
                raise Unsupported("muted node")
            self.values[key] = self._node(node, output)
        return self.values[key]

    def _node(self, node, output):
        kind = node.type
        inputs = {socket.identifier: socket for socket in node.inputs}
        if kind == 'REROUTE':
            if not node.inputs[0].is_linked:
                raise Unsupported("unlinked reroute")
            link = node.inputs[0].links[0]
            return self._output(link.from_node, link.from_socket)
        if kind in {'RGB', 'VALUE'}:
            return self._constant(output.type, output.default_value)
        if kind == 'TEX_IMAGE':
            return self._texture(node, output.name)
        if kind == 'MIX':
            if node.data_type not in {'RGBA', 'FLOAT'}:
                raise Unsupported(f"{node.data_type} mix")
            suffix = 'Color' if node.data_type == 'RGBA' else 'Float'
            t = self.value(inputs['Factor_Float'])
            if node.clamp_factor:
                t = np.clip(t, 0, 1)
            blend = node.blend_type if suffix == 'Color' else 'MIX'
            result = _blend(blend, self.value(inputs['A_' + suffix]), self.value(inputs['B_' + suffix]), t)
            return np.clip(result, 0, 1) if suffix == 'Color' and node.clamp_result else result
        if kind == 'MIX_RGB':
            t = np.clip(self.value(node.inputs[0]), 0, 1)
            result = _blend(node.blend_type, self.value(node.inputs[1]), self.value(node.inputs[2]), t)
            return np.clip(result, 0, 1) if node.use_clamp else result
        if kind == 'MATH':
            return self._math(node)
        if kind == 'INVERT':
            t = self.value(node.inputs[0])
            color = self.value(node.inputs[1])
            return color * (1 - t) + (1 - color) * t
        if kind == 'SEPARATE_COLOR' and node.mode == 'RGB':
            index = list(node.outputs).index(output)
            return self.value(node.inputs[0])[..., index:index + 1]
        if kind == 'COMBINE_COLOR' and node.mode == 'RGB':
            parts = np.broadcast_arrays(*(self.value(socket) for socket in node.inputs[:3]))
            return np.concatenate(parts, -1)
        raise Unsupported(f"'{node.bl_label}' node")

    def _math(self, node):
        operation = node.operation
        a = self.value(node.inputs[0])
        b = self.value(node.inputs[1])
        if operation == 'ADD':
            result = a + b
        elif operation == 'SUBTRACT':
            result = a - b
        elif operation == 'MULTIPLY':
            result = a * b
        elif operation == 'DIVIDE':
            result = np.where(b != 0, a / np.where(b != 0, b, 1), 0)
        elif operation == 'MINIMUM':
            result = np.minimum(a, b)
        elif operation == 'MAXIMUM':
            result = np.maximum(a, b)
        elif operation == 'MULTIPLY_ADD':
            result = a * b + self.value(node.inputs[2])
        else:
            raise Unsupported(f"{operation} math")
        result = np.asarray(result, np.float32)
        return np.clip(result, 0, 1) if node.use_clamp else result

    def _check_vector(self, socket):
        if not socket.is_linked:
            return
        link = socket.links[0]
        source = link.from_node
        if source.type == 'UVMAP' and not source.from_instancer and (
                not source.uv_map or source.uv_map == self.uv_name):
            return
        if source.type == 'TEX_COORD' and not source.from_instancer and link.from_socket.name == 'UV':
            return
        raise Unsupported("texture coordinates other than the render UV map")

    def _texture(self, node, output):
        image = node.image
        if not image or image.source not in {'FILE', 'GENERATED'}:
            raise Unsupported("missing, tiled or animated image")
        if node.projection != 'FLAT' or node.interpolation not in {'Linear', 'Closest'}:
            raise Unsupported("projection or interpolation")
        self._check_vector(node.inputs['Vector'])
        pixels = self._pixels(image)
        # Sizes are matched on the stored values, as Cycles filters before converting the colour space.
        pixels = _resize(pixels, self.size, node.interpolation == 'Closest')
        channels = pixels.shape[-1]
        if output == 'Alpha':
            if channels == 4 and image.alpha_mode != 'NONE':
                return pixels[..., 3:]
            return np.ones(1, np.float32)
        if channels == 4 and image.alpha_mode in {'STRAIGHT', 'PREMUL'} and pixels[..., 3].min() < 0.999:
            raise Unsupported("colour of a transparent image")
        color = pixels[..., :3] if channels >= 3 else np.repeat(pixels[..., :1], 3, -1)
        space = image.colorspace_settings.name
        if space == 'sRGB' and not image.is_float:
            return _linear(color)
        if space == 'Non-Color' or (space == 'Linear Rec.709' and image.is_float):
            return color
        raise Unsupported(f"'{space}' colour space")

    def _pixels(self, image):
        if image not in self.cache:
            width, height = image.size
            if not width or not height:
                len(image.pixels)  # loads the file, which fills in the size
                width, height = image.size
            if not width or not height:
                raise Unsupported("image has no pixels")
            pixels = np.empty(width * height * image.channels, np.float32)
            image.pixels.foreach_get(pixels)
            self.cache[image] = pixels.reshape(height, width, image.channels)
        return self.cache[image]


def _write_exr(path, result, width, height):
    import OpenImageIO as oiio

    arr = np.asarray(result, dtype=np.float32)
    if arr.ndim == 0:
        arr = arr.reshape(1)
    if arr.ndim == 3:
        src = arr[::-1]
        if src.shape[-1] == 1:
            src = np.broadcast_to(src, (height, width, 3))
        rgb = np.ascontiguousarray(src[..., :3], dtype=np.float32)
    else:
        rgb = np.ascontiguousarray(np.broadcast_to(arr[:3], (height, width, 3)), dtype=np.float32)

    out = oiio.ImageOutput.create(path)
    if not out:
        raise IOError(oiio.geterror() or f"Cannot create {path}")
    spec = oiio.ImageSpec(width, height, 3, oiio.FLOAT)
    spec.attribute("compression", "none")
    spec.attribute("oiio:ColorSpace", "data")
    opened = False
    try:
        if not out.open(path, spec):
            raise IOError(out.geterror())
        opened = True
        if not out.write_image(rgb):
            raise IOError(out.geterror())
    finally:
        if opened:
            out.close()


def flatten(shader, channel, size, uv_name, path, cache):
    """Write one Principled input of `shader` to `path` in the same format a bake saves. Raises Unsupported."""
    if channel == 'Normal':
        raise Unsupported("normal maps are always baked")
    evaluator = Evaluator(size, uv_name, cache)
    hdr = channel == 'Emission'
    if hdr:
        color = shader.inputs.get('Emission Color') or shader.inputs.get('Emission')
        result = evaluator.value(color) * evaluator.value(shader.inputs['Emission Strength'])
    else:
        # As the bake does it, a colour plugged into a value input is saved in colour.
        socket = shader.inputs[channel]
        result = evaluator.source(socket) if socket.is_linked else evaluator.value(socket)
    width, height = size
    if hdr:
        _write_exr(path, result, width, height)
    else:
        is_base = channel == 'Base Color'
        fast_png.write_png_float(
            path,
            result,
            (width, height),
            linear_to_srgb=is_base,
            srgb_chunk=is_base,
            bottom_up=True,
        )
