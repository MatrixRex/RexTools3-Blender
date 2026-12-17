# Motion Engine: spec reference

An LLM (or an artist) writes a short JSON **motion spec**. The solver in `core/motion/` turns it into
keys, the same way every time: spacing, arcs, ballistic flight, foot lock, balance, springs, overshoot and squash.
Never key bones by hand when a spec can do it. Change the spec and re-bake.

- Panel: `3D Viewport > Sidebar > RexTools3 > Animation Tools > Motion Engine` (Pose Mode).
- Python: `from <addon>.core.motion import bake; report = bake.bake(bpy.context, armature, spec)`;
  `bake.rebake(bpy.context, armature)` re-solves from the spec stored on the action.
- The spec is stored on the Action as `rex_motion_spec`, and the QC report as `rex_motion_qc` (also in the Text `Rex Motion QC`).

## Schema

```text
{ "rig": "humanoid",          rig adapter (only humanoid today)
  "fps": 30, "start": 1,      timeline frame of f 0
  "style": "toon",            toon | snappy | realistic: defaults for physics, toon and secondary
  "on_twos": false,           true = keys every 2 frames, constant interpolation
  "map": {"pelvis": "Hips"},  optional bone overrides; otherwise Rex rig map or name detection
  "beats": [ beat, ... ],     at least 2, in time order
  "physics":   {"gravity_scale": 1.6, "height": null, "foot_lock": true, "ballistic": true, "balance": 1.0},
  "secondary": {"spine": spring, "head": spring, "arms": spring},   null removes a chain
  "toon":      {"squash_stretch": 0.22, "exaggeration": 0.15, "overshoot": 0.25, "arc": 0.2, "smear": 0} }

beat   = {"pose": NAME, "f": 12, "role": "action", "ease": "fast_in", "hold": 0, "amount": 1.0,
          "dir": 0, "move": [side_m, fwd_m], "add": {"head": {"turn": -8}}}
spring = {"stiffness": 0-1, "damp": 0-1, "delay": frames per bone, "inertia": 0-1}
```

Only `pose` and `f` are required. Leave out anything the style already sets. That keeps a spec at 150 to 300 tokens.

**pose**
- a library name (below), or a Blender pose asset (an Action marked as asset) with that name;
- `"@start"`: the artist's pose on the start frame (the current pose if you are standing on it);
- `"@locked:N"`: the artist's keyed pose on spec frame N, kept exactly (role `artist_key`, `f` = N).

**role** sets the default ease and what the solver does:

| role | default ease | effect |
|---|---|---|
| `key` | ease_in_out | plain key pose |
| `anticipation` | slow_in | cushions into the wind-up |
| `action` | fast_in | arrives at speed, then overshoots and settles; counts as an intended hit in QC |
| `air` | slow_in | airborne. The beat before the first `air` beat is takeoff, the beat after the last one is landing. |
| `settle` | ease_in_out | soft wobble into the end pose, never exaggerated |
| `artist_key` | ease_in_out | set automatically for `@locked` |

**ease** (spacing used to *arrive* at the beat): `linear, ease_in_out, slow_in` (decelerate into it),
`slow_out` (accelerate away), `fast_in` (hit), `snap` (late and fast), `overshoot`, `anticipate`, `hold`.

**amount** scales the change from the previous beat (1.3 = bigger). **hold** holds the pose for that many frames, with a small drift so it never goes dead.
**dir** turns the whole body in degrees (positive = to its left). **move** is the root position relative to the start in metres
`[to its left, forward]`. Repeat it on later beats to stay there. **add** adds to the pose's library channels for this
beat only: numbers are added, `aim` replaces.

**physics.height** (metres) sets the jump height. Airtime follows from gravity and later beats shift with the landing
(not when a `@locked` beat comes after takeoff). Without it, the frames set the airtime and the height follows.

## Pose library (humanoid)

`stand, idle, crouch, extend, tuck, land, absorb, fight_stance, punch_r_wind, punch_r, wave_r_up, wave_r_in, wave_r_out`.
They live in `core/motion/poses.py` and are written on body axes, so one definition fits any humanoid:

- `pelvis`: `drop`, `fwd`, `side` (share of leg length), `bend`, `turn`, `tilt` (degrees)
- `spine`, `chest`, `neck`, `head`: `bend` (forward), `turn` (to own left), `tilt` (to own left)
- limbs (`upper_arm`, `forearm`, `hand`, `thigh`, `shin`, `foot`): `aim: [out, fwd, up]`. A name without `_l`/`_r` applies to both sides.

Roles a pose leaves out keep the previous beat's pose. While the feet are planted the legs are solved by foot lock,
so leg aims only steer the knees and the airborne pose.

## Examples (also in `core/motion/examples/`)

Jump forward:
```json
{"rig":"humanoid","fps":30,"style":"toon",
 "beats":[{"pose":"@start","f":0},
  {"pose":"crouch","f":8,"role":"anticipation"},
  {"pose":"extend","f":12,"role":"action","move":[0,0.15]},
  {"pose":"tuck","f":19,"role":"air"},
  {"pose":"land","f":27,"role":"action","move":[0,0.9]},
  {"pose":"absorb","f":31,"role":"action","move":[0,0.95]},
  {"pose":"stand","f":44,"role":"settle","move":[0,0.95]}],
 "physics":{"gravity_scale":1.6}}
```

Punch:
```json
{"rig":"humanoid","fps":30,"style":"snappy",
 "beats":[{"pose":"@start","f":0},{"pose":"fight_stance","f":8},
  {"pose":"punch_r_wind","f":14,"role":"anticipation","hold":2},
  {"pose":"punch_r","f":19,"role":"action","hold":3},
  {"pose":"fight_stance","f":34,"role":"settle"}],
 "secondary":{"arms":{"stiffness":0.7,"damp":0.4}}}
```

Idle to wave:
```json
{"rig":"humanoid","fps":30,"style":"toon",
 "beats":[{"pose":"@start","f":0},{"pose":"idle","f":10},
  {"pose":"wave_r_up","f":20,"role":"action","ease":"slow_in","add":{"head":{"turn":-8}}},
  {"pose":"wave_r_in","f":27},{"pose":"wave_r_out","f":34},{"pose":"wave_r_in","f":41},
  {"pose":"wave_r_up","f":48},{"pose":"idle","f":62,"role":"settle"}],
 "secondary":{"arms":{"stiffness":0.55,"damp":0.35}}}
```

Keep an artist's middle pose: key it (say on spec frame 20), then add `{"pose":"@locked:20","role":"air"}` in time order.

## Editing loop for an LLM

1. Write or change the spec (small diffs: move a frame, change an `amount`, `ease` or `add`).
2. Bake, then read the QC report. Look only at `issues`:
   - `foot slide`, `leg cannot reach`: the pelvis is too high or too far. Lower `drop`, shorten `move`, add frames.
   - `joint limits`: a pose bends a joint too far. Reduce `amount` or change `aim`.
   - `velocity spikes`: a pop. Give the beat more frames or a softer `ease`. Spikes on an `@locked` frame come from the artist's key.
   - `COM off support`: the body leans past the feet. Reduce `bend`/`fwd`, or accept it for a lunge.
   - `ballistic blend clamped`: the push-off or absorb is too short for the jump speed.
3. Spring `delay` is for loose chains (head, spine, tails). Keep it at 0 on driven limbs.

## Pipeline (core/motion)

`spec.py` (parse and defaults) → `stages.timing` → `poses.resolve` (library, assets, @start, @locked, exaggeration)
→ `stages.spacing` (eases and root arcs) → `stages.overshoot` → `ik.foot_lock` → `stages.balance` → `stages.ballistic`
→ `stages.pin_poses` → `ik.foot_lock` → `secondary.springs` → `stages.com_flight` → `ik.clamp_hinges` → `toon.squash_stretch`/`smear`
→ `channels.from_pose` → pin exact → `channels.write` → `qc.report`.

New rig types add an adapter in `rigs.py` (roles, legs, chains, masses, hinges) and a pose library in `poses.py`.
