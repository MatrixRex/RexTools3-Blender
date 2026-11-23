"""Settings and result types for the UV packer. Pure Python, no bpy."""
import math
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

ROTATIONS = ('NONE', 'STEP_90', 'FREE')


def auto_padding_px(texture_size, mips_protected) -> int:
    """Padding that keeps `mips_protected` mip levels free of bleeding: 2^N texels, at any texture size."""
    return 2 ** int(mips_protected)


@dataclass
class PackSettings:
    texture_size: int = 1024
    mips_protected: int = 3
    padding_override: int = 0
    min_coverage: float = 0.70
    rotation: str = 'STEP_90'
    normalize_density: bool = True
    stack_duplicates: bool = False
    time_budget: float = 2.0
    seed: int = 0
    # Search tuning. The heuristic search runs on a coarse grid; the winner is then always re-placed on
    # the full grid (seeded by the coarse positions) so the final layout is at texture resolution.
    search_grid: int = 256
    max_iters: int = 80
    stall: int = 8

    def padding_px(self) -> int:
        if self.padding_override > 0:
            return int(self.padding_override)
        return auto_padding_px(self.texture_size, self.mips_protected)

    def grid(self) -> int:
        return min(int(self.texture_size), 2048)

    def search_grid_size(self) -> int:
        """Largest power of two <= min(grid, search_grid); always divides the full grid."""
        cap = max(16, min(self.grid(), int(self.search_grid)))
        return 1 << (cap.bit_length() - 1)

    def pad_cells(self, grid: Optional[int] = None) -> float:
        g = self.grid() if grid is None else grid
        return self.padding_px() * g / float(self.texture_size)

    def half_pad(self, grid: Optional[int] = None) -> int:
        """Dilation radius in cells: two masks dilated by this are >= padding apart."""
        return max(0, int(math.ceil(self.pad_cells(grid) / 2.0 - 1e-9)))


@dataclass
class IslandTransform:
    """uv' = scale * R(rotation) @ uv + translate."""
    scale: float = 1.0
    rotation: float = 0.0
    translate: Tuple[float, float] = (0.0, 0.0)


@dataclass
class WasteEntry:
    index: int
    tag: Any
    waste: float   # bbox area - island area, as a fraction of the atlas
    ratio: float   # island area / bbox area


@dataclass
class Diagnosis:
    waste: List[WasteEntry] = field(default_factory=list)
    too_long: List[int] = field(default_factory=list)
    micro: List[int] = field(default_factory=list)
    stacking_gain: float = 0.0   # estimated coverage if duplicates were stacked
    summary: str = ""


@dataclass
class PackResult:
    ok: bool
    transforms: List[IslandTransform]
    coverage: float
    scale: float                 # achieved global scale (UV units per normalised island unit)
    texels_per_uv: float         # area-weighted texels per original UV unit
    iterations: int
    seconds: float
    island_count: int
    diagnosis: Diagnosis
    stack_of: List[int] = field(default_factory=list)   # per island: representative index (itself if not stacked)
    padding_px: int = 0
    grid: int = 0
    placed_grid: int = 0            # grid the final positions were found on (== grid after the full-grid step)
    budget_exceeded: bool = False   # the time budget could not be met (e.g. very many islands)
