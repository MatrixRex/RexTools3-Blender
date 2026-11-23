"""Why a pack wastes space: bbox waste, over-long islands, micro islands and duplicate stacking."""
from typing import Dict, List, Tuple

from .islands import Prepared
from .settings import Diagnosis, WasteEntry


def diagnose(preps: List[Prepared], layout, stack_of: Dict[int, Tuple[int, int]],
             dup_of: Dict[int, Tuple[int, int]], scale: float, settings) -> Diagnosis:
    G = settings.grid()
    s2 = scale * scale
    waste, too_long, micro = [], [], []
    pad_cells = settings.pad_cells(G)
    micro_limit = (2.0 * pad_cells) ** 2
    for i, p in enumerate(preps):
        r = p.rotated(layout.placements[i][0])
        bbox = r.w * r.h * s2
        poly = p.area * s2
        waste.append(WasteEntry(i, p.island.tag, max(bbox - poly, 0.0), poly / bbox if bbox > 0 else 1.0))
        if max(r.w, r.h) * scale > 0.5:
            too_long.append(i)
        if layout.counts[i] < micro_limit:
            micro.append(i)
    waste.sort(key=lambda w: -w.waste)

    # Duplicates that are not stacked yet: estimate the coverage if they were.
    members = [j for j in dup_of if j not in stack_of]
    freed_u = sum(layout.counts[j] for j in members) / float(G * G)
    freed_d = sum(layout.fp_area[dup_of[j][0]] for j in members if dup_of[j][0] in layout.fp_area) / float(G * G)
    packed = max(layout.packed_fraction, 1e-9)
    gain = layout.coverage
    if members and packed - freed_d > 1e-6:
        gain = min(1.0, (layout.coverage - freed_u) * packed / (packed - freed_d))
    gain = max(gain, layout.coverage)

    d = Diagnosis(waste=waste[:10], too_long=too_long, micro=micro, stacking_gain=gain)
    # Space an island costs beyond its own texels: padding plus empty bounding box.
    G2 = float(G * G)
    lost = [max(layout.fp_area[stack_of[i][0] if i in stack_of else i] - layout.counts[i], 0) / G2
            for i in range(len(preps))]
    density_gain = 0.0
    if members and packed - freed_d > 1e-6:
        density_gain = (packed / (packed - freed_d)) ** 0.5 - 1.0
    d.summary = _summary(d, layout, members, waste, lost, freed_d, density_gain)
    return d


def _summary(d: Diagnosis, layout, members, waste, lost, freed_d, density_gain) -> str:
    cands = []
    if d.too_long:
        w = sum(lost[i] for i in d.too_long)
        n = len(d.too_long)
        cands.append((w, f"{n} long island{'s' if n != 1 else ''} waste {w:.0%} - split them or lower density"))
    if members and freed_d > 0.005:
        cands.append((freed_d, f"{len(members)} duplicate islands could be stacked for {density_gain:+.0%} texel density"))
    if d.micro:
        w = max(layout.packed_fraction - layout.coverage, 0.0) * min(1.0, len(d.micro) / max(len(layout.counts), 1))
        n = len(d.micro)
        cands.append((w, f"{n} tiny island{'s' if n != 1 else ''} lose {w:.0%} to padding - merge them or scale them up"))
    top = d.waste[:3]
    if top:
        w = sum(x.waste for x in top)
        cands.append((w * 0.5, f"{len(top)} islands waste {w:.0%} in their bounding boxes - reshape or split them"))
    if not cands:
        return f"Coverage {layout.coverage:.0%}"
    return max(cands, key=lambda c: c[0])[1]
