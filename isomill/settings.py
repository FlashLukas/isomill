"""User settings, stored as JSON next to the user's profile."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path

DEFAULT_PATH = Path.home() / ".isomill" / "settings.json"


@dataclass
class Settings:
    port: str = ""                      # empty = search for the machine
    steps_per_mm_x: float = 250.0       # Wegstr FINE_CORRECTION 2500 steps / 10 mm
    steps_per_mm_y: float = 250.0
    steps_per_mm_z: float = 250.0
    tick_ms: float = 19.7               # measured
    accel: float = 2.0                  # steps/tick per tick (~20 mm/s^2)
    corner_speed: float = 4.0           # steps/tick through sharp corners
    setting_byte: int = 4               # the 0x7F value Wegstr sends; effect unknown
    jog_feed: float = 170.0             # mm/min
    jog_armed: bool = True              # jogs stop on touch, as in Wegstr
    jog_side_check_feed: float = 0.0    # mm/min: sideways jogs at or below check contact after every packet.
                                        # 0 = off. The check was shown NOT to see sideways contact (2026-10-30).
    edge_probe_unverified_enabled: bool = False   # edge/corner/hole probing; validated 2026-10-30
    corner_inset: float = 4.0           # mm along each edge from the corner where it is probed
    corner_lift: float = 1.5            # mm above the probing depth for travel between probes
    hole_max_diameter: float = 3.0      # mm, how far the hole probe searches
    safe_z: float = 2.0                 # work mm, used by go-to-zero and after stop
    lift_on_stop: float = 2.0           # mm
    spindle_spinup_s: float = 2.0
    skip_first_tool_change: bool = True # an M6 before the first cut is the tool already in
    probe_fast: int = 8                 # steps/tick for the first touch
    probe_slow: int = 2                 # steps/tick for the measuring touch
    probe_max_travel: float = 5.0       # mm below the start before giving up
    probe_retract: float = 0.5          # mm between fast and slow touch
    probe_plate: float = 0.0            # mm, thickness of a touch plate if one is used
    map_spacing: float = 5.0            # mm
    map_margin: float = 1.0             # mm around the cut area
    map_clearance: float = 0.5          # mm lift between map points
    map_max_depth: float = 1.0          # mm below the previous point before giving up
    map_speed: int = 10                 # steps/tick down; contact is caught at the exact step
    map_coarse_spacing: float = 12.0    # mm, adaptive mode: the first, coarse grid
    map_tolerance: float = 0.01         # mm, adaptive mode: refine a cell if its check point is off by more
    map_sets_z0: bool = True            # work Z0 = surface at the first map point
    level_segment: float = 1.0          # mm, cut subdivision when applying the map
    arc_tolerance: float = 0.005        # mm
    edge_tool_diameter: float = 0.0     # mm, for XY edge probing
    edge_max_travel: float = 2.0        # mm
    restore_position: bool = True       # continue counting from the last session's position on connect
    limits_enabled: bool = False        # soft limits, in machine coordinates (mm)
    limit_x_min: float = 0.0
    limit_x_max: float = 300.0
    limit_y_min: float = 0.0
    limit_y_max: float = 200.0
    limit_z_min: float = -60.0
    limit_z_max: float = 0.0

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "Settings":
        s = cls()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, _convert(getattr(s, k), v))
        return s

    def save(self, path: Path = DEFAULT_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    def update(self, data: dict) -> None:
        names = {f.name for f in fields(self)}
        for k, v in data.items():
            if k not in names:
                raise ValueError(f"unknown setting {k}")
            setattr(self, k, _convert(getattr(self, k), v))

    def to_dict(self) -> dict:
        return asdict(self)


def _convert(current, value):
    if isinstance(current, bool):
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(float(value))
    return type(current)(value)
