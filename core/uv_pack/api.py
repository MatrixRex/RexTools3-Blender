"""Public entry point: pack(islands, settings) -> PackResult. No bpy."""
import time
from typing import List, Optional

import numpy as np

from .diagnosis import diagnose
from .islands import Island, prepare
from .layout import build_layout
from .driver import run_search
from .settings import Diagnosis, PackResult, PackSettings
from .stacking import find_groups


def pack(islands: List[Island], settings: Optional[PackSettings] = None, **overrides) -> PackResult:
    t0 = time.perf_counter()
    settings = settings or PackSettings()
    for k, v in overrides.items():
        setattr(settings, k, v)
    n = len(islands)
    if n == 0:
        return PackResult(False, [], 0.0, 0.0, 0.0, 0, 0.0, 0, Diagnosis(summary="No islands to pack"),
                          [], settings.padding_px(), settings.grid())

    preps = prepare(islands, settings)
    all_reps, dup_of = find_groups(preps, settings)
    if settings.stack_duplicates:
        reps, stack_of = all_reps, dup_of
    else:
        reps, stack_of = list(range(n)), {}

    outcome = run_search(preps, reps, settings, t0)
    layout = build_layout(preps, reps, stack_of, outcome, settings)
    diag = diagnose(preps, layout, stack_of, dup_of, outcome.scale, settings)
    ok = layout.valid and layout.coverage >= settings.min_coverage
    if not layout.valid:
        diag.summary = "Internal layout error: islands overlap"

    uv_area = np.array([i.uv_area() for i in islands], np.float64)
    scales = np.array([t.scale for t in layout.transforms], np.float64)
    texels = float((scales * uv_area).sum() / uv_area.sum()) * settings.texture_size if uv_area.sum() > 0 else 0.0
    stack_list = [stack_of[i][0] if i in stack_of else i for i in range(n)]
    return PackResult(ok, layout.transforms, layout.coverage, outcome.scale, texels, outcome.iterations,
                      time.perf_counter() - t0, n, diag, stack_list, settings.padding_px(), settings.grid(),
                      outcome.grid, outcome.budget_exceeded)
