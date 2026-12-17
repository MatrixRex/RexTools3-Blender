"""Spec-driven motion engine: an LLM (or artist) writes a short JSON spec, the solver makes the motion.

Pipeline (see bake.run): timing -> poses -> exaggeration -> spacing/arcs -> overshoot -> foot lock ->
balance -> ballistic -> foot lock -> springs -> squash/stretch + smear -> channels -> pin locked -> step.
Each stage is a plain function in its own module so other rig types (rigs.py adapters) can reuse them.

Agent entry point::

    from <addon>.core.motion import bake
    report = bake.bake(bpy.context, armature, spec_dict_or_json)   # compact QC dict

The spec is stored on the Action (``rex_motion_spec``) so it can be re-baked; see docs/motion_engine.md.
"""
