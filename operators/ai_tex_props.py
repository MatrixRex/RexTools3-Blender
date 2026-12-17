"""Properties for AI Texturing: the projection layers stored on each object (Object.rex_ai_tex) and the panel
settings (Scene.rex_ai_tex_settings).

A layer keeps a camera, a UV-space mask (white = show), the aligned answer and the projected result image(s).
Never keep a layer / result item across layers.add / remove / move or results.add / remove (the reference goes
stale): keep the layer's `uid` and look it up again with core.ai_tex_layers.find.
"""

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy.types import PropertyGroup


def _camera_poll(self, obj):
    return obj.type == 'CAMERA'


def _opacity_update(self, context):
    from ..core import ai_tex_nodes
    ai_tex_nodes.set_opacity(self.id_data, self)


def _on_select(self, context):
    """While painting, the canvas follows the selected layer's mask (no mode change here)."""
    from ..core import ai_tex_layers
    if not ai_tex_layers.painting(context):
        return
    if 0 <= self.active_index < len(self.layers):
        mask = self.layers[self.active_index].mask
        if mask is not None:
            context.scene.tool_settings.image_paint.canvas = mask


class RexAITexResult(PropertyGroup):
    base: PointerProperty(name="Base Texture", type=bpy.types.Image)
    image: PointerProperty(name="Result", type=bpy.types.Image)


class RexAITexLayer(PropertyGroup):
    name: StringProperty(name="Name", default="Projection")
    uid: StringProperty(name="ID")
    camera: PointerProperty(name="Camera", type=bpy.types.Object, poll=_camera_poll)
    mask: PointerProperty(name="Mask", type=bpy.types.Image,
                          description="UV-space mask painted with Texture Paint: white shows the projection")
    view_image: PointerProperty(name="Aligned Answer", type=bpy.types.Image)
    results: CollectionProperty(type=RexAITexResult)
    visible: BoolProperty(name="Visible", default=True, update=_opacity_update,
                          description="Show this projection on the model")
    opacity: FloatProperty(name="Opacity", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
                           update=_opacity_update, description="How strongly this projection shows")
    prompt: StringProperty(name="Prompt", description="The instruction this layer was generated with")
    status: EnumProperty(name="Status", items=[
        ('EMPTY', "Empty", "Nothing generated yet"),
        ('READY', "Ready", "Projected onto the model"),
        ('FAILED', "Failed", "The last generation failed")], default='EMPTY')
    message: StringProperty(name="Message")
    view_pm: FloatVectorProperty(size=16, default=[0.0] * 16, description="Projection x view matrix (row-major)")
    view_vm: FloatVectorProperty(size=16, default=[0.0] * 16, description="View matrix (row-major)")
    view_persp: BoolProperty(default=True)


class RexAITexObject(PropertyGroup):
    layers: CollectionProperty(type=RexAITexLayer)
    active_index: IntProperty(update=_on_select)


class RexAITexSettings(PropertyGroup):
    reference_image: PointerProperty(
        name="Style Reference", type=bpy.types.Image,
        description="Optional image sent along as a style reference")
    prompt: StringProperty(name="Prompt", description="What the texture should look like")
    quality: EnumProperty(name="Quality", items=[
        ('LOW', "Low", "Fastest (about 40 s)"),
        ('MEDIUM', "Medium", "Balanced"),
        ('HIGH', "High", "Best detail, can take minutes")], default='MEDIUM')
    image_model: EnumProperty(name="Image Model", default='gpt-image-2.6-flare', items=[
        ('gpt-image-2.6-flare', "Flare 2.6", "GPT Image 2.6 Flare through Thundercloud"),
        ('gpt-image-2.6-sunburst', "Sunburst 2.6", "GPT Image 2.6 Sunburst through Thundercloud"),
        ('BANANA_3', "Banana 3", "Nano Banana 3 through the agy CLI (slower: it runs an agent; quality is ignored)")])
    mask_resolution: EnumProperty(name="Mask Resolution", items=[
        ('1024', "1K", ""), ('2048', "2K", ""), ('4096', "4K", "")], default='2048')
    depth: FloatProperty(name="Depth", default=0.02, min=0.0, soft_max=1.0, unit='LENGTH',
                         description="How far behind the visible surface the projection still lands at full strength")
    depth_feather: FloatProperty(name="Depth Fade", default=0.05, min=0.001, soft_max=1.0, unit='LENGTH',
                                 description="Distance over which the projection fades out behind the depth limit")
    angle_start: FloatProperty(name="Fade Start", default=50.0, min=0.0, max=89.0, subtype='FACTOR',
                               description="Surfaces turned further away than this (degrees) start to fade")
    angle_end: FloatProperty(name="Fade End", default=80.0, min=1.0, max=90.0, subtype='FACTOR',
                             description="Surfaces turned further away than this (degrees) get nothing")
    show_frame: BoolProperty(name="Show Frame", default=False,
                             description="Draw the square the next generation captures over the viewport")


def register():
    bpy.types.Object.rex_ai_tex = PointerProperty(type=RexAITexObject)
    bpy.types.Scene.rex_ai_tex_settings = PointerProperty(type=RexAITexSettings)


def unregister():
    del bpy.types.Object.rex_ai_tex
    del bpy.types.Scene.rex_ai_tex_settings
