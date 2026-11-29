"""A drifted baseline must not lock a room in "occupied" (field test finding)."""
import numpy as np

from wifisense.link import Baseline, Link, LinkFeatures

TICK_HZ = 4.0
ADAPT_S = 900.0
DRIFT_AFTER_S = 1200.0


def calibrated_link() -> Link:
    link = Link("aa:00:00:00:00:01", "aa:00:00:00:00:02")
    link.baseline = Baseline(profile=np.ones(32, dtype=np.float32), rssi=-50.0, motion_mu=0.01,
                             motion_sigma=0.005, static_mu=0.01, static_sigma=0.005,
                             rssi_sigma=1.0, calibrated=True)
    return link


def drifted() -> LinkFeatures:
    # a static change (moved furniture): profile shifted, no motion at all
    profile = np.ones(32, dtype=np.float32)
    profile[:16] *= 1.15
    profile[16:] *= 0.85
    return LinkFeatures(motion=0.01, profile=profile, rssi=-53.0, n=40)


def run(link: Link, seconds: float, drift_ok: bool, t0: float = 0.0) -> float:
    f = drifted()
    t = t0
    for _ in range(int(seconds * TICK_HZ)):
        sc = link.score(f)
        link.update_auto_baseline(f, sc, TICK_HZ, ADAPT_S, t, DRIFT_AFTER_S, drift_ok)
        t += 1 / TICK_HZ
    return link.score(f).total


def test_drift_locked_in_without_fix():
    link = calibrated_link()
    f = drifted()
    sc = link.score(f)
    assert sc.static > 1.0 and sc.motion == 0.0
    link.update_auto_baseline(f, sc, TICK_HZ, ADAPT_S)         # old call: no adaptation
    assert link.score(f).total == sc.total


def test_still_link_follows_drift_after_a_while():
    link = calibrated_link()
    start = link.score(drifted()).total
    assert start > 3.0
    # within the waiting time nothing changes
    assert run(link, DRIFT_AFTER_S - 60, drift_ok=True) == start
    # then it follows: quiet again within ~an hour of the change
    assert run(link, 2400, drift_ok=True, t0=DRIFT_AFTER_S - 60) < 1.0


def test_breathing_or_bed_holds_the_baseline():
    link = calibrated_link()
    start = link.score(drifted()).total
    assert run(link, 3 * 3600, drift_ok=False) == start


def test_motion_restarts_the_wait():
    link = calibrated_link()
    run(link, DRIFT_AFTER_S - 10, drift_ok=True)
    moving = LinkFeatures(motion=0.2, profile=drifted().profile, rssi=-53.0, n=40)
    sc = link.score(moving)
    assert sc.motion > 0
    link.update_auto_baseline(moving, sc, TICK_HZ, ADAPT_S, DRIFT_AFTER_S, DRIFT_AFTER_S, True)
    assert link._still_since is None
    start = link.score(drifted()).total
    assert run(link, 120, drift_ok=True, t0=DRIFT_AFTER_S) == start
