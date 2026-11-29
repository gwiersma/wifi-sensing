"""Per-room automatic recalibration after a long quiet period (no HA "away" needed)."""
import numpy as np

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.link import Baseline, Link, LinkFeatures, LinkScore, QUIET_MIN

STEP = 0.25


def setup(tmp_path, after_s=60.0):
    macs = ["aa:00:00:00:00:01", "aa:00:00:00:00:02"]
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "calibration": {"room_auto_after_s": after_s, "room_auto_interval_h": 1},
        "rooms": [{"name": "Room", "width": 5, "depth": 4,
                   "nodes": [{"id": "a", "mac": macs[0], "x": 0, "y": 0, "z": 0.5},
                             {"id": "b", "mac": macs[1], "x": 5, "y": 4, "z": 1.7}]}],
    })
    eng = Engine(cfg)
    for tx, rx in ((macs[0], macs[1]), (macs[1], macs[0])):
        link = Link(tx, rx)
        link.baseline = Baseline(profile=np.ones(16, dtype=np.float32), rssi=-60.0, motion_mu=0.01,
                                 motion_sigma=0.005, static_mu=0.01, static_sigma=0.005, rssi_sigma=1.0,
                                 calibrated=True)
        eng.links[(tx, rx)] = link
    return eng, eng.rooms["room"]


def quiet_feature() -> LinkFeatures:
    profile = np.ones(16, dtype=np.float32)
    profile[:8] *= 1.01          # tiny residual drift, below the presence threshold
    return LinkFeatures(motion=0.01, profile=profile, rssi=-60.5, n=40)


def tick(eng, rt, t, motion=0.0, total=0.0):
    scores = {}
    for key, link in eng.links.items():
        f = quiet_feature()
        sc = LinkScore(motion=motion, static=total - motion, total=total)
        link.note_quiet(f, sc)
        scores[key] = sc
    rt.process(t, scores, eng.posture, calibrating=False)
    eng._update_room_auto_calibration(t)


def test_quiet_room_gets_new_baseline(tmp_path):
    eng, rt = setup(tmp_path, after_s=60.0)
    t = 100.0
    while t < 100.0 + 59:
        tick(eng, rt, t); t += STEP
    assert "room" not in eng._last_calibrated
    while t < 100.0 + 62:
        tick(eng, rt, t); t += STEP
    assert "room" in eng._last_calibrated
    for link in eng.links.values():
        assert abs(float(link.baseline.profile[0]) - 1.01) < 1e-4
    assert (tmp_path / "baseline.json").exists()


def test_motion_restarts_the_quiet_period(tmp_path):
    eng, rt = setup(tmp_path, after_s=60.0)
    t = 100.0
    while t < 150.0:
        tick(eng, rt, t); t += STEP
    tick(eng, rt, t, motion=1.5, total=1.5); t += STEP      # someone walks through
    assert rt.quiet_since is None
    while t < 200.0:
        tick(eng, rt, t); t += STEP
    assert "room" not in eng._last_calibrated


def test_interval_limits_recalibrations(tmp_path):
    eng, rt = setup(tmp_path, after_s=60.0)
    t = 100.0
    while t < 170.0:
        tick(eng, rt, t); t += STEP
    first = eng._room_auto_at["room"]
    while t < 400.0:
        tick(eng, rt, t); t += STEP
    assert eng._room_auto_at["room"] == first                 # 1 h interval not passed


def test_breathing_blocks_recalibration(tmp_path):
    eng, rt = setup(tmp_path, after_s=60.0)
    t = 100.0
    while t < 200.0:
        tick(eng, rt, t)
        rt.breathing_bpm = 14.0                              # a still person is breathing here
        t += STEP
    assert "room" not in eng._last_calibrated


def test_needs_enough_quiet_features(tmp_path):
    link = Link("aa:00:00:00:00:01", "aa:00:00:00:00:02")
    for _ in range(QUIET_MIN - 1):
        link.note_quiet(quiet_feature(), LinkScore(0.0, 0.0, 0.0))
    assert not link.rebaseline_from_quiet()
    link.note_quiet(quiet_feature(), LinkScore(0.0, 0.0, 0.0))
    assert link.rebaseline_from_quiet()


def test_disabled_with_zero(tmp_path):
    eng, rt = setup(tmp_path, after_s=0.0)
    t = 100.0
    while t < 300.0:
        tick(eng, rt, t); t += STEP
    assert "room" not in eng._last_calibrated
