"""Sleep monitoring per bed zone.

For every zone marked ``bed: true`` this keeps track of:

- ``in_bed``: someone is lying/sitting in the zone. It turns on after
  ``ENTER_S`` seconds and off after ``LEAVE_S`` seconds, so turning over or a
  short tracking gap does not flip it. A person lying very still may drop out
  of tracking; while the room still shows presence and breathing, that counts
  as still in bed.
- ``restlessness``: 0-100, from local motion while in bed (smoothed over ~1 min).
- ``breathing_bpm``: from the person in bed (or the room-wide estimate).
- ``out_of_bed_count``: times someone left the bed since the last 18:00.

This is an estimate for comfort/automation use. It is not a medical device.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

ENTER_S = 20.0
LEAVE_S = 30.0
RESTLESS_TAU_S = 60.0
RESTLESS_FULL_SCALE = 4.0     # local motion score that maps to 100 %
RESET_HOUR = 18               # local time at which the night counters reset


@dataclass
class BedState:
    in_bed: bool = False
    candidate_since: float | None = None   # inside the zone, not yet "in bed"
    absent_since: float | None = None      # in bed, but nobody seen in the zone
    restlessness: float = 0.0
    breathing_bpm: float | None = None
    out_of_bed_count: int = 0
    in_bed_since_wall: float | None = None
    night_key: str = ""

    def as_dict(self) -> dict:
        return {"in_bed": self.in_bed, "restlessness": round(self.restlessness),
                "breathing_bpm": None if self.breathing_bpm is None else round(self.breathing_bpm, 1),
                "out_of_bed_count": self.out_of_bed_count,
                "in_bed_since": self.in_bed_since_wall}


def night_key(wall: float) -> str:
    """Identifier of the 'night' a wall-clock time belongs to (resets at 18:00 local)."""
    lt = time.localtime(wall - RESET_HOUR * 3600)
    return f"{lt.tm_year}-{lt.tm_yday}"


def update(state: BedState, now: float, dt: float, wall: float, occupants: list,
           room_present: bool, room_breathing: float | None) -> None:
    """Advance one bed's state.

    ``occupants`` are tracks inside the bed zone (objects with ``posture``,
    ``breathing_bpm`` and a ``motion`` attribute or feature)."""
    key = night_key(wall)
    if key != state.night_key:
        state.night_key, state.out_of_bed_count = key, 0

    resting = [t for t in occupants if t.posture in ("lying", "sitting")]
    if not state.in_bed:
        if resting:
            state.candidate_since = state.candidate_since if state.candidate_since is not None else now
            if now - state.candidate_since >= ENTER_S:
                state.in_bed, state.absent_since, state.in_bed_since_wall = True, None, wall
        else:
            state.candidate_since = None
    else:
        # still in bed while someone is in the zone, or the person went out of
        # sight but the room still shows presence and breathing
        still_there = bool(occupants) or (room_present and room_breathing is not None)
        if still_there:
            state.absent_since = None
        else:
            state.absent_since = state.absent_since if state.absent_since is not None else now
            if now - state.absent_since >= LEAVE_S:
                state.in_bed, state.candidate_since, state.in_bed_since_wall = False, None, None
                state.out_of_bed_count += 1

    if state.in_bed:
        motion = max((getattr(t, "motion", 0.0) for t in occupants), default=0.0)
        level = min(100.0, 100.0 * motion / RESTLESS_FULL_SCALE)
        a = min(1.0, dt / RESTLESS_TAU_S) if dt > 0 else 0.0
        state.restlessness += a * (level - state.restlessness)
        rates = [t.breathing_bpm for t in occupants if t.breathing_bpm is not None]
        state.breathing_bpm = rates[0] if rates else room_breathing
    else:
        state.restlessness, state.breathing_bpm = 0.0, None
