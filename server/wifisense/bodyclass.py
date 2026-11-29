"""Body class per tracked person: adult, child, pet or unknown.

Physics: a body only disturbs links at heights it occupies.
- An **adult** standing or walking reaches the high band (>= 1.35 m at the person).
- A **child** (~1.0-1.4 m) reaches the low and middle bands, barely the high band.
- A **pet** (cats, small/medium dogs: 0.25-0.6 m) only the lowest band, weakly
  (small cross-section), so the static disturbance is small too.

A standing child looks like a sitting adult, so adult/child is decided only
while the person is moving (upright). Thresholds come from simulator feature
distributions (see ``evaluate.py --kinds``); they should be checked against
real recordings.

Votes accumulate over the track's life; the class is sticky. A track that once
showed clear human evidence never becomes a pet. This matters because pets do
not count as people for presence.
"""
from __future__ import annotations

from dataclasses import dataclass

CLASSES = ("adult", "child", "pet", "unknown")

PET_MAX_HIGH_REL = 0.15
PET_MAX_MID_REL = 0.35
ADULT_MIN_HIGH_REL = 0.70     # while moving
CHILD_MAX_HIGH_REL = 0.55     # while moving
MOVING_MOTION = 2.0
MIN_PET_TICKS = 12
MIN_HUMAN_VOTES = 6
MIN_SHARE = 0.7


@dataclass
class BodyVotes:
    pet: int = 0
    human: int = 0
    adult: int = 0
    child: int = 0

    def add(self, features, label: str, speed: float = 0.0) -> None:
        """Add one tick of evidence from PostureFeatures, the raw posture label
        and the tracker speed."""
        f = features
        if f is None or not f.has_height:
            return
        # Height decides: a pet never reaches the middle band, people (even lying
        # down) do. Disturbance strength is not used: a pet right on a link can
        # disturb it as much as a person further away.
        pet_like = f.high_rel < PET_MAX_HIGH_REL and f.mid_rel < PET_MAX_MID_REL
        if pet_like:
            self.pet += 1
        else:
            self.human += 1
        moving = label == "walking" or f.motion > MOVING_MOTION or speed > 0.3
        if moving and not pet_like:
            if f.high_rel >= ADULT_MIN_HIGH_REL:
                self.adult += 1
            elif f.high_rel <= CHILD_MAX_HIGH_REL:
                self.child += 1

    def counts_as_person(self, body_class: str) -> bool:
        """Whether this track is evidence that a *person* is present.

        Decided humans count; pets don't. An undecided track only counts once it
        has shown some human evidence (a person entering gets there in ~1.5 s),
        so a pet does not flash 'someone home' while it is being classified."""
        if body_class in ("adult", "child"):
            return True
        if body_class == "pet":
            return False
        total = self.pet + self.human
        return self.adult + self.child > 0 or (self.human >= 6 and self.human / max(total, 1) >= 0.6)

    def pet_leaning(self) -> bool:
        """Undecided, but so far it only looks like a pet: don't treat it as a person yet."""
        total = self.pet + self.human
        return self.adult + self.child == 0 and total >= 4 and self.pet / total >= 0.6

    def decide(self) -> tuple[str, float]:
        """Return (class, confidence)."""
        upright_votes = self.adult + self.child
        total = self.pet + self.human
        if upright_votes == 0 and total >= MIN_PET_TICKS and self.pet / total >= 0.9:
            return "pet", round(self.pet / total, 2)
        if upright_votes >= MIN_HUMAN_VOTES:
            share_adult = self.adult / upright_votes
            if share_adult >= MIN_SHARE:
                return "adult", round(share_adult, 2)
            if 1 - share_adult >= MIN_SHARE:
                return "child", round(1 - share_adult, 2)
        return "unknown", 0.0


class BodyMemory:
    """Remembers decided classes per location in a room.

    A person sitting or lying still can drop out of tracking and come back as
    a new, undecided track; adult/child can only be re-decided while moving.
    A new undecided track at a spot where a classified person was recently
    seen is very likely the same person, so it inherits that class.
    """

    def __init__(self, radius: float = 1.2, max_age_s: float = 600.0):
        self.radius, self.max_age_s = radius, max_age_s
        self.entries: list[dict] = []     # {x, y, cls, conf, t}

    def remember(self, x: float, y: float, cls: str, conf: float, now: float) -> None:
        self.entries = [e for e in self.entries
                        if (e["x"] - x) ** 2 + (e["y"] - y) ** 2 > self.radius ** 2]
        self.entries.append({"x": x, "y": y, "cls": cls, "conf": conf, "t": now})

    def recall(self, x: float, y: float, now: float) -> dict | None:
        self.entries = [e for e in self.entries if now - e["t"] <= self.max_age_s]
        near = [e for e in self.entries if (e["x"] - x) ** 2 + (e["y"] - y) ** 2 <= self.radius ** 2]
        return max(near, key=lambda e: e["t"]) if near else None

    def clear(self) -> None:
        self.entries = []

    @staticmethod
    def seed(votes: BodyVotes, cls: str) -> None:
        """Give an undecided track enough votes to carry the remembered class."""
        if cls == "pet":
            votes.pet += MIN_PET_TICKS
        elif cls in ("adult", "child"):
            setattr(votes, cls, getattr(votes, cls) + MIN_HUMAN_VOTES)
            votes.human += MIN_HUMAN_VOTES
