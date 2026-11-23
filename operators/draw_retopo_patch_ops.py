import bmesh
from bpy.types import Operator

from ..core import notify
from ..core.draw_retopo_patch import pick_patch
from .draw_retopo_ops import DrawRetopoModal


class REXTOOLS3_OT_tweak_retopo_patch(DrawRetopoModal, Operator):
    """Tweak the selected rectangle of quads like a new Draw Retopo quad: drag corners, drag a side to bend it,
scroll over a side to change its cuts, then press Apply. Faces around the patch stretch to follow its sides;
a changed cut count on a side joined to them collapses into its vertices with triangles"""
    bl_idname = "rextools3.tweak_retopo_patch"
    bl_label = "Tweak Quad Patch"
    bl_options = {'REGISTER', 'UNDO'}

    def _begin(self, context):
        picked = pick_patch(bmesh.from_edit_mesh(self.obj.data), self.obj.matrix_world)
        if picked is None:
            notify.warning("Select a rectangle of quads to tweak")
            return False
        self.quad, self.patch = picked
        self.state = 'TWEAK'
        self._rebuild_quad(auto=False)
        return True


def register():
    pass


def unregister():
    pass
