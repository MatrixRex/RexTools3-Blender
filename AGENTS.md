# RexTools3 — Agent Guide

Purpose: Help AI coding agents become productive in the RexTools3 Blender add-on.

## Project Essentials & Quick Orientation

- **Blender add-on** (Python, `bpy`). No pip/venv/pyproject. No external deps. No tests. CI only builds release zips (`.github/workflows/release.yml`, on `v*` tags).
- **Entry**: `__init__.py` → `auto_load.init()` discovers modules from `operators/`, `panels/`, `core/`, `ui/`.
- **Registering classes**: never call `bpy.utils.register_class` directly at module import time. Add class to an `operators/` or `panels/` module; `auto_load` handles ordering via type annotations and `bl_parent_id`.
- **Properties**: define `PropertyGroup` in `properties.py`, register in `register_properties()`, unregister in `unregister_properties()`. Always update both.
- **Keymaps**: register in per-module `register()`/`unregister()` (see `context_aware_select.py`).

## Architecture Quick Reference

```
__init__.py       bl_info, register/unregister, auto_load.init()
auto_load.py      Dynamic discovery + topological sort for registration
properties.py     All PropertyGroups + global PointerProperty registration
operators/        49 files — business logic
panels/           16 files — UI panels
core/             theme.py, notify.py
ui/               Custom viewport overlay (GPU drawing, widget elements, manager)
```

## Important Files and Patterns

- `auto_load.py`: Central to registration. Prefer adding new `Operator`, `Panel`, or `PropertyGroup` classes to `operators/` or `panels/` and rely on `auto_load` to discover them.
- `properties.py`: Defines `PropertyGroup` types and registers global properties on `bpy.types` (e.g., `Scene.bone_rename_props`, `Material.pbr_settings`). Use the same pattern when adding new properties and put update callbacks here. Attach `PointerProperty` instances inside `register_properties()` and remove in `unregister_properties()`.
- `operators/`: Place command logic in individual modules. Keep one or two closely related classes per file (many operator files define both an `Operator` and a small panel; replicate that style). Follow existing naming: `REXTOOLS3_OT_...` or `MESH_OT_...` and set `bl_idname` accordingly (lowercase `module.action`).
- `panels/`: UI panels live here (e.g., `panels/common_tools.py`). Panels should use `bl_category = "RexTools3"` and target `VIEW_3D`, `UI` region.

## Coding Conventions & Constraints

| Area            | Rule                                                                                                                       |
| --------------- | -------------------------------------------------------------------------------------------------------------------------- |
| Undo            | `bl_options = {'REGISTER', 'UNDO'}` on data-modifying operators                                                          |
| Polling         | Always use `poll(cls, context)` to gate operator/panel availability                                                      |
| Cross-platform  | `sys.platform` branching for file paths (see `open_folder.py`)                                                         |
| UI overlay      | Custom GPU overlay system in `ui/` — use `core/notify.py` (not `self.report()`)                                     |
| Panel style     | Use `ui/utils.py` helpers: `draw_section()`, `draw_input_group()`, `draw_call_to_action()`                         |
| Theme           | Single source in `core/theme.py` — never hardcode colors                                                                |
| Blender API     | Contains version-gated logic (see `auto_load.get_dependency_from_annotation`). Prefer existing compatibility approaches. |
| Icons           | Do not guess or hallucinate Blender icons. Pick only from the valid set defined in [.agent/allowed_icons.md](file:///e:/Nazmul/RexToolsBlender/.agent/allowed_icons.md). |
| File Sizing & Refactor | Split new large/complex scripts. For existing scripts, ask before refactoring and run automated prechecks to verify functionality. |

## Script Sizing, Modularity & Refactoring

Avoid creating giant, monolithic single-file scripts. Adhere strictly to the following division of responsibility:

- **New Scripts / Features (Proactive Splitting)**:
  - When writing a new feature or script that grows large or complex (> 250-400 lines or handling multiple concerns), **split it into smaller, modular files following best practices**:
    - **Core logic & utilities**: Place external API clients, heavy data manipulation, background threads, or helpers in `core/` (e.g., `core/<feature>_client.py` or `core/<feature>_utils.py`).
    - **Operators**: Keep focused operator classes in `operators/<feature>_ops.py` or a dedicated package/subfolder (e.g., `operators/<feature>/`, which `auto_load` discovers recursively).
    - **Panels**: Keep UI drawing code in `panels/<feature>_panel.py`.
    - **Properties**: Register in `properties.py` or feature-specific `PropertyGroup` modules.
  - Maintain separation of concerns: avoid embedding heavy data processing, file parsing, or HTTP requests directly inside operator `execute()` methods or UI panel drawing code.
- **Existing / Old Scripts (Ask First & Precheck Functionality)**:
  - Do **NOT** unilaterally break up, reorganize, or rewrite existing large scripts without user approval.
  - When working on an existing script that is oversized or complex, **ask the user first** if they want to refactor it into smaller, modular scripts before splitting it up.
  - **Mandatory Prechecks for Refactored Scripts**: Whenever refactoring is approved and executed, you MUST perform automated prechecks to ensure the split scripts retain complete functionality without forcing the user to manually verify:
    1. **Symbol & Registration Parity**: Verify that all `Operator` `bl_idname`s, `Panel` `bl_idname`s, and `PropertyGroup` attributes remain strictly unchanged so keymaps, UI buttons, and property bindings still work.
    2. **Call-Site & Import Audit**: Use `grep_search` across the repository to locate every existing import and reference to the original file/classes, updating all call sites to the new modular locations.
    3. **Syntax & Compilation Precheck**: Run a compilation check (e.g., `py -m compileall <paths>`) or lint check to catch any import errors or circular dependencies immediately.
    4. **Addon Reload & Clean Registration**: Trigger reload via `py .agent/scripts/reload_addon.py` to ensure Blender discovers and registers all new classes via `auto_load` with zero traceback errors.
    5. **State & Settings Preservation**: Confirm property definitions and storage paths (e.g., `context.scene...` or `context.window_manager...`) maintain identical names and defaults so saved user states and `.blend` files remain unbroken.

## Implementation Examples (Copy-Paste Friendly)

### Adding an Operator

Create `operators/my_op.py` with:

```python
import bpy

class REXTOOLS3_OT_my_operator(bpy.types.Operator):
    bl_idname = "rextools3.my_operator"
    bl_label = "My Operator"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def execute(self, context):
        # Operator logic here
        return {'FINISHED'}
```

### Adding Properties

Add `PropertyGroup` subclass in `properties.py` and register/unregister a `PointerProperty`:

```python
# In properties.py
class Rextools3MyProps(bpy.types.PropertyGroup):
    my_bool: bpy.props.BoolProperty(name="My Property")

def register_properties():
    bpy.types.Scene.rextools3_my_props = bpy.props.PointerProperty(type=Rextools3MyProps)
    # Register others...

def unregister_properties():
    del bpy.types.Scene.rextools3_my_props
    # Unregister others...
```

## Build / Lint / Verify

- There are no automated tests in the repo. Manual runtime verification steps:
  - Install the add-on in Blender (use `Edit → Preferences → Add-ons → Install...` pointing to this folder or zip).
  - Enable the add-on and open `3D Viewport → Sidebar → RexTools3` to exercise panels and operators.
  - Save a `.blend` file when testing file-system operators (e.g., `rextools3.open_folder`).
- **Automatic Blender Reload (Blender Lab MCP)**: After completing any code changes or tasks, you MUST run `python .agent/scripts/reload_addon.py` from the workspace root to reload RexTools3 via Blender Lab MCP (`127.0.0.1:9876`, null-byte-delimited JSON `{"type": "execute", "code": ..., "strict_json": true}\0`; falls back to VS Code's Flask server if MCP isn't listening). It reloads the RexTools add-on in place so the MCP server stays alive. Only report reload success when the script prints the reloaded module name; if it times out or fails, report the failure honestly.
- Useful local commands (PowerShell):

```powershell
# Package the installable zip, same as the release workflow (needs Python 3.11+, e.g. Blender's bundled one)
& "C:\Program Files\Blender Foundation\Blender 5.2\5.2\python\bin\python.exe" .github/scripts/build_extension.py <output dir>

# Lint (if pyflakes available in host Python)
python -m pyflakes .
```

## Strict Versioning & Post-Feature Protocol

- **Confirmation Gate (Ask First)**: NEVER bump versions, write CHANGELOG entries, or update README prematurely during development. The agent must first present the completed work and ask the user to confirm that the feature/fix is properly implemented and tested in Blender before modifying versioning or documentation.
- **Strict SemVer Rules (`MAJOR.MINOR.PATCH`)**:
  - **Patch (`x.y.Z+1`)**: Bug fixes, minor improvements, non-breaking tweaks, small polish, or refactors.
  - **Minor (`x.Y+1.0`)**: Completed new features, new operators/panels, substantial enhancements, or new workflow tools.
  - **Major (`X+1.0.0`)**: Breaking architectural changes, major compatibility overhauls, or milestone releases (only when explicitly requested by user).
- **Synchronized Version Files**: Always keep version numbers strictly synchronized across:
  1. `__init__.py` -> `"version": (major, minor, patch)`
  2. `blender_manifest.toml` -> `version = "major.minor.patch"`
  3. `CHANGELOG.md` -> `## [major.minor.patch] - YYYY-MM-DD`
- **Standard Post-Feature Workflow**:
  1. Complete code changes and run `python .agent/scripts/reload_addon.py` to trigger Blender addon reload.
  2. Ask the user to confirm and test that the feature/fix works properly in Blender.
  3. When the user asks to bump the version, follow [.agent/workflows/bump-version.md](file:///e:/Nazmul/RexToolsBlender/.agent/workflows/bump-version.md) end to end without further questions: version files, `CHANGELOG.md` (Keep a Changelog: `Added`, `Changed`, `Fixed`), `README.md`, release checks, commit, `vX.Y.Z` tag and push. The pushed tag makes GitHub build the zip and publish the release.

## Gotchas & Guidelines

- **Small, focused diffs only**: Avoid changing registration mechanics or the `auto_load` algorithm unless fixing a real bug and include tests or manual verification steps.
- **Third-party dependencies**: If adding dependencies, list them in `blender_manifest.toml` `wheels` section and explain why they are required for offline packaging.
- **No registration hacks**: When a class depends on another (e.g., a Panel's `bl_parent_id` or property annotations), rely on `auto_load`'s dependency discovery instead of explicit registration order hacks.
- **Clarification**: For design intent (why a particular operator exists or UX expectations), check `Plan.md` for feature notes and iterate with the repo owner.
- **UV vs Image Editor**: Both editors share `'IMAGE_EDITOR'` as `area.type`. Differentiate them via `area.ui_type` (`'UV'` vs `'VIEW'`). When displaying an image, check for and preserve `'UV'` type to avoid switching a UV Editor area to an Image View.
- **Blender Icons**: Do not hallucinate or guess icon names in panels, operators, or UI elements. Refer to the list of allowed icons in [.agent/allowed_icons.md](file:///e:/Nazmul/RexToolsBlender/.agent/allowed_icons.md) to choose a valid icon.
- **Avoid monolithic files & precheck refactors**: Do not pack complex features into single giant scripts. For new features, proactively split logic into dedicated core/operator/panel modules. For existing scripts, ask user approval first, and always run automated prechecks (symbol parity, import audit, compilation, reload verification) to ensure zero loss of functionality.
- **If you modify this file**: Keep it short and example-driven; avoid generic, project-agnostic advice.
