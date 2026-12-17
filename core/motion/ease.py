"""Animator spacing presets: map segment time u in [0, 1] to progress s (may leave [0, 1])."""

PRESETS = {
    'linear': "Even spacing",
    'ease_in_out': "Cushion out of the last key and into the next",
    'slow_in': "Cushion into the next key (decelerate)",
    'slow_out': "Cushion out of the last key (accelerate)",
    'fast_in': "Hit the next key at speed (strong acceleration)",
    'snap': "Hold back, then snap to the next key late",
    'overshoot': "Pass the next key and come back (settles afterwards)",
    'anticipate': "Pull back first, then go",
    'hold': "Stay, then pop on the next key (stepped)",
}

BACK = 1.70158


def _clamp(u):
    return 0.0 if u < 0.0 else 1.0 if u > 1.0 else u


def ease(name, u, strength=1.0):
    u = _clamp(u)
    if name == 'linear':
        return u
    if name == 'slow_in':
        return 1.0 - (1.0 - u) ** 2.4
    if name == 'slow_out':
        return u ** 2.4
    if name == 'fast_in':
        return u ** 3
    if name == 'snap':
        v = _clamp((u - 0.35) / 0.65)
        return 1.0 - (1.0 - v) ** 3
    if name == 'overshoot':
        c = BACK * strength
        w = u - 1.0
        return 1.0 + (c + 1.0) * w ** 3 + c * w * w
    if name == 'anticipate':
        c = BACK * 0.6 * strength
        return (c + 1.0) * u ** 3 - c * u * u
    if name == 'hold':
        return 1.0 if u >= 1.0 else 0.0
    return u * u * (3.0 - 2.0 * u)   # ease_in_out


def arrives_fast(name):
    """True when the preset reaches the key with speed (overshoot/settle can follow)."""
    return name in {'fast_in', 'linear', 'slow_out', 'anticipate'}
