"""Copy Textures: decide whether a texture needs copying, where it goes, and copy it.

A copied texture is up to date when its modification time equals the source's (copy2 and dilation both stamp the
source's time on it) and it was dilated the same way as now (remembered per destination on the image datablock).
Anything else, newer or older, counts as changed. Changed textures are replaced, skipped, or written as the next
numbered version (Name_v002.png, Name_v003.png, ...), as the user picks.

An image with unsaved edits in Blender is written from memory as a copy (save_copy), so the source on disk and
the image's own saved state stay as they are.
"""
import os
import re
import shutil

_RECORD = "rex_texture_copy"
_MTIME_TOLERANCE = 0.01
last_scaled_size = None


def _record_key(dest_path):
    # ID property keys are capped at 63 characters, so the path is hashed
    import hashlib
    return hashlib.md5(os.path.normcase(os.path.abspath(dest_path)).encode("utf-8")).hexdigest()


def _records(img):
    rec = img.get(_RECORD)
    return rec if rec is not None else {}


def _was_dilated(img, dest_path):
    rec = _records(img).get(_record_key(dest_path))
    return bool(rec and rec.get("dilated"))


def _was_scaled_to(img, dest_path):
    rec = _records(img).get(_record_key(dest_path))
    return int(rec.get("max_size", 0)) if rec else 0


def _remember(img, dest_path, dilated, max_size=0):
    if _RECORD not in img:
        img[_RECORD] = {}
    img[_RECORD][_record_key(dest_path)] = {"dilated": bool(dilated), "max_size": int(max_size)}


def downscale_file(path, max_size):
    """Shrink the image file at `path` in place so its largest side is max_size, keeping the aspect ratio, the
    format and the channels. Never upscales. Returns the new (width, height), or None when nothing changed."""
    import OpenImageIO as oiio

    src = oiio.ImageInput.open(path)
    if not src:
        return None
    try:
        spec = src.spec()
        W, H, C = spec.width, spec.height, spec.nchannels
        if max(W, H) <= max_size:
            return None
        pixel_type = oiio.UINT8 if spec.format.basetype == oiio.UINT8 else (
            oiio.UINT16 if spec.format.basetype == oiio.UINT16 else oiio.FLOAT)
        pixels = src.read_image(0, 0, 0, C, pixel_type)
    finally:
        src.close()
    if pixels is None:
        return None

    scale = max_size / max(W, H)
    new_w, new_h = max(1, round(W * scale)), max(1, round(H * scale))
    buf = oiio.ImageBuf(oiio.ImageSpec(W, H, C, pixel_type))
    buf.set_pixels(oiio.ROI(), pixels.reshape(H, W, C))
    out = oiio.ImageBuf()
    if not oiio.ImageBufAlgo.resize(out, buf, roi=oiio.ROI(0, new_w, 0, new_h, 0, 1, 0, C)):
        raise IOError(out.geterror())
    for key in ("oiio:ColorSpace", "oiio:Gamma", "compression"):
        value = spec.getattribute(key)
        if value is not None:
            out.specmod().attribute(key, value)
    out.specmod().attribute("png:compressionLevel", 3)
    out.specmod().attribute("CompressionQuality", 95)
    if not out.write(path):
        raise IOError(out.geterror())
    return new_w, new_h


def same_file(a, b):
    if not a or not b:
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def is_up_to_date(img, src_path, dest_path, dilate, max_size=0):
    if not os.path.isfile(dest_path):
        return False
    if img.is_dirty:
        return False
    try:
        same_time = abs(os.path.getmtime(src_path) - os.path.getmtime(dest_path)) < _MTIME_TOLERANCE
    except OSError:
        return False
    return same_time and _was_dilated(img, dest_path) == bool(dilate) and _was_scaled_to(img, dest_path) == max_size


def _versions(dest_path):
    """Existing numbered versions of dest_path, oldest first: [(number, path)]."""
    folder, name = os.path.split(dest_path)
    stem, ext = os.path.splitext(name)
    pattern = re.compile(re.escape(stem) + r"_v(\d+)" + re.escape(ext) + "$", re.IGNORECASE)
    found = []
    if os.path.isdir(folder):
        for entry in os.listdir(folder):
            m = pattern.match(entry)
            if m:
                found.append((int(m.group(1)), os.path.join(folder, entry)))
    return sorted(found)


def _next_version(dest_path, versions):
    stem, ext = os.path.splitext(dest_path)
    number = (versions[-1][0] if versions else 1) + 1
    return f"{stem}_v{number:03d}{ext}"


def resolve_target(img, src_path, dest_path, mode, dilate, max_size=0):
    """Where to write, or None to skip. mode: 'REPLACE', 'SKIP' or 'VERSION'."""
    if same_file(src_path, dest_path):
        return None
    if not os.path.exists(dest_path):
        return dest_path
    if src_path and is_up_to_date(img, src_path, dest_path, dilate, max_size):
        return None
    if mode == 'SKIP':
        return None
    if mode == 'VERSION':
        versions = _versions(dest_path)
        if versions and src_path and is_up_to_date(img, src_path, versions[-1][1], dilate, max_size):
            return None
        return _next_version(dest_path, versions)
    return dest_path


def _resize(pixels, pixel_type, max_size):
    """pixels shrunk so the largest side is max_size, or None when they're already small enough."""
    import OpenImageIO as oiio

    H, W, C = pixels.shape
    if max(W, H) <= max_size:
        return None
    scale = max_size / max(W, H)
    new_w, new_h = max(1, round(W * scale)), max(1, round(H * scale))
    buf = oiio.ImageBuf(oiio.ImageSpec(W, H, C, pixel_type))
    buf.set_pixels(oiio.ROI(), pixels)
    out = oiio.ImageBuf()
    if not oiio.ImageBufAlgo.resize(out, buf, roi=oiio.ROI(0, new_w, 0, new_h, 0, 1, 0, C)):
        raise IOError(out.geterror())
    return out.get_pixels(pixel_type).reshape(new_h, new_w, C)


def _process(source, target, imap, max_size):
    """Worker thread: read source once, dilate from imap and/or shrink to max_size, write target once (a plain
    copy when neither applies). Returns (share filled or None, new (width, height) or None)."""
    from . import texture_dilate

    if imap is None and not max_size:
        if not same_file(source, target):
            shutil.copy2(source, target)
        return None, None
    image = texture_dilate.read_image(source)
    if image is None:
        if not same_file(source, target):
            shutil.copy2(source, target)
        return None, None
    pixels, spec, pixel_type = image
    filled = None
    if imap is not None and imap.index.size == pixels.shape[0] * pixels.shape[1]:
        pixels = texture_dilate.dilate_pixels(pixels, imap)
        filled = imap.filled
    small = _resize(pixels, pixel_type, max_size) if max_size else None
    if small is not None:
        pixels = small
    if filled is None and small is None:
        if not same_file(source, target):
            shutil.copy2(source, target)
        return None, None
    texture_dilate.write_image(target, pixels, spec, pixel_type, 95 if small is not None else None)
    return filled, (small.shape[1], small.shape[0]) if small is not None else None


class WriteBatch:
    """Copies textures with the image reading, dilation and encoding in worker threads.

    write() runs on the main thread (it may save from memory and builds the dilation map, which can use the
    GPU) and queues the file work; finish() waits for it all, stamps times and records on the main thread, and
    calls each write's on_done(filled, scaled_size, error)."""

    def __init__(self, workers=None):
        from concurrent.futures import ThreadPoolExecutor
        self._pool = ThreadPoolExecutor(max_workers=workers or max(1, min(8, os.cpu_count() or 1)))
        self._pending = []

    def write(self, img, src_path, target_path, dilate_tris=None, save_from_memory=None, max_size=0,
              on_done=None):
        from . import texture_dilate

        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        dirty = img.is_dirty
        source = src_path
        if dirty and save_from_memory is not None:
            if not save_from_memory(img, target_path):
                raise IOError(f"couldn't write the unsaved edits of {img.name}")
            source = target_path
        imap = None
        if dilate_tris is not None and len(dilate_tris):
            size = texture_dilate.image_size(source)
            if size and size[0] and size[1]:
                imap = texture_dilate.index_map(dilate_tris, size[0], size[1])
        mtime = os.path.getmtime(src_path) if src_path and os.path.isfile(src_path) and not dirty else None
        future = self._pool.submit(_process, source, target_path, imap, max_size)
        self._pending.append((future, img, target_path, dilate_tris is not None, max_size, mtime, on_done))

    def is_queued(self, path):
        key = os.path.normcase(os.path.abspath(path))
        return any(os.path.normcase(os.path.abspath(p[2])) == key for p in self._pending)

    def drain(self):
        """Finish everything queued so far, keeping the pool for more writes."""
        pending, self._pending = self._pending, []
        for future, img, target_path, dilated, max_size, mtime, on_done in pending:
            filled = scaled = error = None
            try:
                filled, scaled = future.result()
                if mtime is not None:
                    os.utime(target_path, (mtime, mtime))
                _remember(img, target_path, dilated, max_size)
            except Exception as e:
                error = e
            if on_done:
                on_done(filled, scaled, error)

    def finish(self):
        try:
            self.drain()
        finally:
            self._pending.clear()
            self._pool.shutdown()


def write(img, src_path, target_path, dilate_tris=None, save_from_memory=None, max_size=0):
    """Copy (or write from memory, for unsaved edits) and dilate when dilate_tris is given (None = no dilation).
    Returns the share of texels dilation filled, or None when it didn't run. Stamps the source's time on the result
    so the next run sees it as current. max_size > 0 then shrinks the written copy (never the source) to that size;
    the new (width, height) is left in last_scaled_size, or None when it was already small enough.
    One file at a time; use WriteBatch to write several in parallel."""
    global last_scaled_size
    result = {}
    batch = WriteBatch(workers=1)
    batch.write(img, src_path, target_path, dilate_tris, save_from_memory, max_size,
                lambda filled, scaled, error: result.update(filled=filled, scaled=scaled, error=error))
    batch.finish()
    if result.get("error"):
        raise result["error"]
    last_scaled_size = result.get("scaled")
    return result.get("filled")


def save_copy_from_memory(img, target_path):
    """Write the image's current pixels to target_path without changing what Blender thinks is saved."""
    try:
        img.save(filepath=target_path, save_copy=True)
        return os.path.isfile(target_path)
    except Exception as e:
        print(f"[RexTools3] Couldn't write {img.name} from memory: {e}")
        return False
