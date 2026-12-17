"""Motion spec: parse, fill style defaults, validate, and store on the Action.

The raw spec (what the LLM/artist wrote) is what gets stored, so diffs stay small; ``normalize`` makes
the full working copy the solver reads. See docs/motion_engine.md for the schema.
"""

import copy
import json

from . import ease

SPEC_PROP = "rex_motion_spec"
QC_PROP = "rex_motion_qc"
ROLES = ('key', 'anticipation', 'action', 'air', 'settle', 'artist_key')
ROLE_EASE = {'anticipation': 'slow_in', 'action': 'fast_in', 'air': 'slow_in',
             'settle': 'ease_in_out', 'artist_key': 'ease_in_out', 'key': 'ease_in_out'}

def _SPRING(s, d, delay, inertia=1.0):
    return {'stiffness': s, 'damp': d, 'delay': delay, 'inertia': inertia}


STYLES = {
    'toon': {
        'physics': {'gravity_scale': 1.6, 'balance': 1.0},
        'toon': {'squash_stretch': 0.22, 'exaggeration': 0.15, 'smear': 0, 'arc': 0.2, 'overshoot': 0.25},
        'secondary': {'spine': _SPRING(0.6, 0.45, 0.5), 'head': _SPRING(0.55, 0.4, 1.0),
                      'arms': _SPRING(0.45, 0.35, 0.0, 0.5)},
    },
    'snappy': {
        'physics': {'gravity_scale': 2.0, 'balance': 0.8},
        'toon': {'squash_stretch': 0.15, 'exaggeration': 0.25, 'smear': 1, 'arc': 0.15, 'overshoot': 0.35},
        'secondary': {'spine': _SPRING(0.75, 0.4, 0.5), 'head': _SPRING(0.7, 0.35, 1.0),
                      'arms': _SPRING(0.6, 0.3, 0.0, 0.5)},
    },
    'realistic': {
        'physics': {'gravity_scale': 1.0, 'balance': 1.0},
        'toon': {'squash_stretch': 0.0, 'exaggeration': 0.0, 'smear': 0, 'arc': 0.1, 'overshoot': 0.1},
        'secondary': {'spine': _SPRING(0.6, 0.7, 0.5), 'head': _SPRING(0.55, 0.65, 1.0),
                      'arms': _SPRING(0.45, 0.6, 0.0, 0.5)},
    },
}
DEFAULTS = {'rig': 'humanoid', 'fps': 30, 'start': 1, 'style': 'toon', 'on_twos': False, 'map': {},
            'physics': {'ballistic': True, 'foot_lock': True, 'height': None}}


def loads(source):
    """Spec dict from a dict, JSON text, or a path to a .json file."""
    if isinstance(source, dict):
        return copy.deepcopy(source)
    text = str(source).strip()
    if not text.startswith('{'):
        with open(text, encoding='utf-8') as f:
            text = f.read()
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f'Spec is not valid JSON: {e}') from None
    if not isinstance(data, dict):
        raise ValueError('Spec must be a JSON object')
    return data


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def locked_frame(pose):
    """N for '@locked:N', True for bare '@locked', else None."""
    if not isinstance(pose, str) or not pose.startswith('@locked'):
        return None
    _, _, n = pose.partition(':')
    return int(n) if n.strip() else True


def normalize(raw):
    """(full spec, warnings). Raises ValueError on input the solver cannot use."""
    style = raw.get('style', DEFAULTS['style'])
    if style not in STYLES:
        raise ValueError(f'Unknown style {style!r}; use one of {", ".join(STYLES)}')
    spec = _merge(_merge(DEFAULTS, STYLES[style]), {k: v for k, v in raw.items() if k != 'beats'})
    warnings = []
    beats = []
    for i, b in enumerate(raw.get('beats') or []):
        if not isinstance(b, dict) or 'pose' not in b:
            raise ValueError(f'beat {i}: needs a "pose"')
        beat = {'pose': b['pose'], 'hold': int(b.get('hold', 0)), 'amount': float(b.get('amount', 1.0)),
                'dir': float(b.get('dir', 0.0)), 'move': list(b.get('move', [0.0, 0.0]))[:2],
                'add': b.get('add') or {}, 'index': i}
        lock = locked_frame(b['pose'])
        if lock is not None:
            beat['role'] = 'artist_key'
            if lock is not True:
                beat['f'] = lock
        role = b.get('role', beat.get('role', 'key'))
        if role not in ROLES:
            raise ValueError(f'beat {i}: unknown role {role!r}')
        beat['role'] = role
        if 'f' not in beat:
            if 'f' not in b:
                raise ValueError(f'beat {i}: needs a frame "f"')
            beat['f'] = int(b['f'])
        elif 'f' in b and int(b['f']) != beat['f']:
            warnings.append(f'beat {i}: "f" differs from @locked frame; using {beat["f"]}')
        name = b.get('ease', ROLE_EASE[role])
        if name not in ease.PRESETS:
            raise ValueError(f'beat {i}: unknown ease {name!r}')
        beat['ease'] = name
        beats.append(beat)
    if len(beats) < 2:
        raise ValueError('A spec needs at least two beats')
    if beats[0]['pose'] != '@start' and beats[0]['f'] != 0:
        warnings.append('first beat is not at f 0')
    for a, b in zip(beats, beats[1:]):
        if b['f'] < a['f'] + a['hold'] + 1:
            raise ValueError(f'beat {b["index"]} (f {b["f"]}) must come after beat {a["index"]} '
                             f'(f {a["f"]} + hold {a["hold"]})')
    spec['beats'] = beats
    spec['fps'] = max(1, int(spec['fps']))
    spec['start'] = int(spec['start'])
    for name, chain in list(spec.get('secondary', {}).items()):
        if chain is None or chain is False:
            del spec['secondary'][name]
            continue
        spec['secondary'][name] = _merge(_SPRING(0.5, 0.5, 1.0), chain)
    return spec, warnings


def store(action, raw):
    action[SPEC_PROP] = json.dumps(raw, separators=(',', ':'))


def stored(action):
    """Raw spec stored on ``action``, or None."""
    text = action.get(SPEC_PROP) if action else None
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None
