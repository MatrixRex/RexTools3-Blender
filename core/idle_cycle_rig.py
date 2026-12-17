"""The Walk Cycle's rig (role bones, hierarchy-aware space conversion) driven by the idle layers.

FK legs are extra roles (``thigh_l``, ``shin_l``, ``foot_l`` and the right side) solved by
``idle_cycle_plant`` so the feet stay where the character was posed.
"""

from mathutils import Quaternion, Vector

from . import idle_cycle as ic
from . import idle_cycle_weapon as icw
from .walk_cycle_keys import WalkRig

LEG_PARTS = ('thigh', 'shin', 'foot')


class IdleRig(WalkRig):
    def __init__(self, obj, roles, settings, bases=None, legs=None, reach_guards=None, arm_follower=None):
        super().__init__(obj, roles, settings, bases)
        self.legs = legs or {}              # side ('l' / 'r'): LegPlant (FK legs)
        self.reach_guards = reach_guards or []  # LegPlant-like guards for IK legs
        self.arm_follower = arm_follower

    def _hip_motion(self, t):
        if 'hip' not in self.bones:
            return Vector(), Quaternion()
        d, r = self.effective('hip', t)
        return d, r

    def _pivot_state(self, pivot_role, t):
        if pivot_role and pivot_role in self.bones:
            d, r = self.effective(pivot_role, t)
            return d, r, self.bones[pivot_role].head
        return Vector(), Quaternion(), Vector()

    def desired(self, role, t):
        part, _, side = role.partition('_')
        if part in LEG_PARTS and side in self.legs:
            d, r = self._hip_motion(t)
            return None, self.legs[side].solve(d, r)[LEG_PARTS.index(part)]
        if self.arm_follower and part in ('arm', 'forearm', 'hand') and side == self.arm_follower['side']:
            ms = self.arm_follower['main_side']
            d_piv, r_piv, _ = self._pivot_state(self.arm_follower['pivot_role'], t)
            _, r_m_arm = self.effective(f"arm_{ms}", t) if f"arm_{ms}" in self.bones else (Vector(), r_piv)
            _, r_m_fore = self.effective(f"forearm_{ms}", t) if f"forearm_{ms}" in self.bones else (Vector(), r_m_arm)
            _, r_m_hand = self.effective(f"hand_{ms}", t) if f"hand_{ms}" in self.bones else (Vector(), r_m_fore)
            q_arm, q_fore, q_hand = self.arm_follower['solver'].solve(d_piv, r_piv, r_m_arm, r_m_fore, r_m_hand)
            return None, {'arm': q_arm, 'forearm': q_fore, 'hand': q_hand}[part]
        rb = self.bones[role]
        if role == 'weapon':
            pivot_role = 'chest' if 'chest' in self.bones else ('hip' if 'hip' in self.bones else None)
            d_piv, r_piv, h_piv = self._pivot_state(pivot_role, t)
            rot = r_piv @ icw.weapon_sway_rotation(self.s, t)
            loc = None if (rb.parent_role is not None or not rb.can_move) else (h_piv + d_piv + r_piv @ (rb.head - h_piv) - rb.head)
            return loc, rot
        if part in ('forearm', 'hand'):
            _, r_par, _ = self._parent_state(rb, t)
            return None, r_par @ ic.arm_chain_delta(self.s, role, t, rb.direction)
        arm_dir = rb.direction
        if role in self.bases:   # follow-through about the arm as posed, not as it sits at rest
            arm_dir = rb.rot_frame @ (self.bases[role][1] @ Vector((0.0, 1.0, 0.0)))
        pose = ic.evaluate(self.s, role, t, arm_dir=arm_dir)
        if role == 'chest' and not self.s.rotation_only and rb.can_move and self.s.bob > 0.0:
            d_par, r_par, h_par = self._parent_state(rb, t)
            follow = h_par + d_par + r_par @ (rb.head - h_par)
            lift = ic.chest_breath_lift(self.s, t)
            return (follow - rb.head) + r_par @ lift, pose.rot
        return (pose.loc if rb.can_move else None), pose.rot

    def fit_plant(self, times):
        """Lower the hips just enough that every planted leg can reach its ankle at every key."""
        hip = self.bones.get('hip')
        guards = list(self.legs.values()) + list(self.reach_guards)
        if not guards or hip is None or not hip.can_move:
            return
        for _ in range(4):
            self._cache.clear()
            worst = 0.0
            for t, _lin in times:
                d, r = self.effective('hip', t)
                for leg in guards:
                    worst = max(worst, leg.ankle_distance(d, r) - leg.reach * 0.995)
            if worst <= 1e-5:
                break
            self.s.plant_drop += worst * 1.1
        self._cache.clear()
