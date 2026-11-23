"""Speed slider for the Walk Cycle Creator: 0 is the walk set in the panel, 1 is a full sprint.

The panel values describe the walk. Speed scales them toward a run (longer stride, higher knees,
more bob, less heel strike, forward lean, shorter planted time until both feet leave the ground)
and, optionally, shortens the cycle. No bpy here.
"""

RUN_DUTY = 0.3          # a sprint: each foot is down for less than a third of the cycle
CADENCE_GAIN = 0.3      # share of the cycle length removed at full speed

# name: (factor at speed 0, factor at speed 1)
SCALES = {
    'stride': (1.0, 2.0),
    'hip_bob': (1.0, 1.8),
    'hip_sway': (1.0, 0.5),
    'hip_rotation': (1.0, 0.8),
    'chest_rotation': (1.0, 1.3),
    'foot_roll': (1.0, 0.3),
    'arm_swing': (1.0, 1.9),
    'arm_swing_angle': (1.0, 1.8),
}


def _lerp(a, b, k):
    return a + (b - a) * k


def factor(name, speed):
    lo, hi = SCALES[name]
    return _lerp(lo, hi, speed)


def active(props):
    """The speed in effect: quadrupeds use their gait presets instead."""
    return 0.0 if props.walk_mode == 'QUADRUPEDAL' else props.speed


def stride_factor(props):
    """How much the walk stride is multiplied at the current speed (Sprint Stride at full speed)."""
    return _lerp(1.0, props.speed_stride, active(props))


def lift_factor(props):
    """How much the step height is multiplied at the current speed (Sprint Foot Lift at full speed)."""
    return _lerp(1.0, props.speed_lift, active(props))


def gap_factor(props):
    """Share of the standing foot spacing kept at the current speed (Sprint Foot Gap at full speed)."""
    return _lerp(1.0, props.speed_foot_gap, active(props))


def effective_stride(props):
    return props.stride_length * stride_factor(props)


def effective_cycle_length(props):
    return cycle_length(props.cycle_length, active(props), props.speed_cadence)


def duty(walk_duty, speed):
    return _lerp(walk_duty, min(walk_duty, RUN_DUTY), speed)


def lean(full_lean, speed):
    return full_lean * speed


def cycle_length(length, speed, follows):
    """Frames for one cycle. Running steps faster, so the cycle shrinks with speed."""
    if not follows:
        return length
    return max(4, round(length * (1.0 - CADENCE_GAIN * speed)))


def describe(speed):
    if speed < 0.05:
        return "Walk"
    if speed < 0.35:
        return "Brisk walk"
    if speed < 0.6:
        return "Jog"
    if speed < 0.85:
        return "Run"
    return "Sprint"
