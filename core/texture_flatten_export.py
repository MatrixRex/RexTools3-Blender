import filecmp
import os
import shutil
import tempfile
import time

import bpy

from . import export_texture_utils, notify, texture_copy, texture_dilate, texture_flatten


def _same_image(source, destination):
    if filecmp.cmp(source, destination, shallow=False):
        return True
    if os.path.splitext(source)[1].lower() != '.exr':
        return False
    import OpenImageIO as oiio
    import numpy as np

    inputs = []
    try:
        for path in (source, destination):
            image = oiio.ImageInput.open(path)
            if not image:
                return False
            inputs.append(image)
        specs = [image.spec() for image in inputs]
        if (specs[0].width, specs[0].height, specs[0].nchannels) != (specs[1].width, specs[1].height, specs[1].nchannels):
            return False
        pixels = [image.read_image(format=oiio.FLOAT) for image in inputs]
        return all(p is not None for p in pixels) and np.array_equal(pixels[0], pixels[1], equal_nan=True)
    finally:
        for image in inputs:
            image.close()


def _target_path(source, destination, mode):
    versions = texture_copy._versions(destination) if mode == 'VERSION' else []
    latest = versions[-1][1] if versions else destination
    if os.path.isfile(latest) and _same_image(source, latest):
        return None, 'unchanged'
    if not os.path.exists(destination):
        return destination, 'written'
    if mode == 'SKIP':
        return None, 'kept'
    if mode == 'VERSION':
        stem, extension = os.path.splitext(destination)
        number = versions[-1][0] + 1 if versions else 2
        return f"{stem}_v{number:03d}{extension}", 'written'
    return destination, 'written'


def _write(source, destination):
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(destination), suffix='.tmp')
    os.close(descriptor)
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def jobs(context, settings, export_groups):
    result = {}
    used_paths = {}
    for group in export_groups.values():
        effective = group['settings']
        folder = getattr(effective, 'texture_copy_path', '') or settings.texture_copy_path
        if not folder:
            raise ValueError("Set a Texture Copy folder before flattening")
        destination = os.path.normpath(bpy.path.abspath(folder))
        for obj in group['objects']:
            if obj.type != 'MESH':
                continue
            if obj.name not in context.view_layer.objects or obj.hide_viewport:
                raise ValueError(f"'{obj.name}' is not available for baking in the current view layer")
            materials = list(dict.fromkeys(slot.material for slot in obj.material_slots if slot.material))
            for material in materials:
                key = (obj, material, os.path.normcase(destination))
                if key in result:
                    continue
                shader = texture_flatten.principled(material)
                stem = bpy.path.clean_name(obj.name if len(materials) == 1 else f"{obj.name}_{material.name}")
                path_key = os.path.normcase(os.path.join(destination, stem))
                if path_key in used_paths and used_paths[path_key] != key:
                    raise ValueError(f"Flattened texture filename collision for '{stem}'")
                used_paths[path_key] = key
                inputs = {os.path.normcase(os.path.realpath(bpy.path.abspath(image.filepath, library=image.library)))
                          for image in export_texture_utils._collect_images_from_material(material) if image.filepath}
                for channel in texture_flatten.channels(shader):
                    suffix = {'Base Color': 'color', 'Emission': 'emission'}.get(channel, channel.lower())
                    extension = 'exr' if channel == 'Emission' else 'png'
                    output = os.path.normcase(os.path.realpath(os.path.join(destination, f"{stem}_{suffix}.{extension}")))
                    if output in inputs:
                        raise ValueError(f"Flattening would overwrite a source texture for '{obj.name}'; choose a separate Texture Copy folder")
                result[key] = (obj, material, destination, stem)
    return list(result.values())


def execute(operator, context, settings, export_groups):
    start = time.perf_counter()
    try:
        pending = jobs(context, settings, export_groups)
    except ValueError as error:
        operator.report({'ERROR'}, str(error))
        notify.error(str(error))
        return {'CANCELLED'}
    if not pending:
        operator.report({'WARNING'}, "No mesh materials found to flatten")
        return {'CANCELLED'}
    counts = {'written': 0, 'unchanged': 0, 'kept': 0}
    failed = 0
    for obj, material, destination, stem in pending:
        try:
            with tempfile.TemporaryDirectory(prefix='rexport_flatten_') as directory:
                maps = texture_flatten.bake_material(context, obj, material, directory, stem, settings)
                triangles = texture_dilate.uv_triangles([obj], context.evaluated_depsgraph_get()) if settings.texture_dilate else None
                for channel, source, size in maps:
                    if triangles is not None:
                        texture_dilate.dilate_file(source, triangles)
                    target, status = _target_path(source, os.path.join(destination, os.path.basename(source)),
                                                  settings.texture_conflict)
                    if target:
                        _write(source, target)
                    counts[status] += 1
        except Exception as error:
            failed += 1
            message = f"Could not flatten {obj.name} / {material.name}: {error}"
            operator.report({'WARNING'}, message)
            notify.warning(message)
            import traceback
            traceback.print_exc()
    message = (f"Flattened {counts['written']} map(s), {counts['unchanged']} unchanged, "
               f"{counts['kept']} kept, {failed} material(s) failed ({time.perf_counter() - start:.1f}s)")
    operator.report({'INFO'} if not failed else {'WARNING'}, message)
    if failed:
        notify.warning(message)
    elif counts['written']:
        notify.success(message)
    else:
        notify.info(message)
    return {'CANCELLED'} if failed else {'FINISHED'}
