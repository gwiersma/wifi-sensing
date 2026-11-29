import numpy as np
import pytest

from wifisense import occupancy
from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.link import LinkScore
from wifisense.occupancy import CLASSES, MIN_STEPS, STEP_S, WINDOW_S, OccupancyEstimator, OccupancyModel


def toy_model() -> OccupancyModel:
    rng = np.random.default_rng(0)
    centers = {0: [0.2, 0.5, 0.1], 1: [2.0, 4.0, 1.0], 2: [4.0, 8.0, 2.5]}
    X, y = [], []
    for c, mu in centers.items():
        X += list(rng.normal(mu, 0.2, size=(60, 3)))
        y += [c] * 60
    return OccupancyModel(X, y, k=15)


def test_model_classifies_clear_cases():
    m = toy_model()
    assert np.argmax(m.proba([0.2, 0.5, 0.1])) == 0
    assert np.argmax(m.proba([2.0, 4.0, 1.0])) == 1
    assert np.argmax(m.proba([4.0, 8.0, 2.5])) == 2


def test_estimator_waits_for_evidence_then_follows_window():
    est = OccupancyEstimator(toy_model())
    t = 0.0
    for _ in range(MIN_STEPS - 1):
        est.update(t, [2.0, 4.0, 1.0]); t += STEP_S
    assert est.estimate() is None
    est.update(t, [2.0, 4.0, 1.0]); t += STEP_S
    assert est.estimate()["class"] == "one"
    # updates faster than STEP_S are ignored
    n = len(est.steps)
    est.update(t - STEP_S / 2, [4.0, 8.0, 2.5])
    assert len(est.steps) == n
    # a minute later only the new situation counts
    for _ in range(int(WINDOW_S / STEP_S) + 2):
        est.update(t, [4.0, 8.0, 2.5]); t += STEP_S
    e = est.estimate()
    assert e["class"] == "several" and e["confidence"] > 0.5
    assert set(e["probabilities"]) == set(CLASSES)
    est.reset()
    assert est.estimate() is None


def test_shipped_model_loads():
    m = occupancy.default_model()
    assert m is not None and m.Z.shape[1] == len(occupancy.FEATURES)
    assert set(np.unique(m.y)) == {0, 1, 2}


def make_engine(tmp_path, nodes: int) -> Engine:
    macs = [f"aa:00:00:00:00:{i:02x}" for i in range(nodes)]
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Room", "width": 5, "depth": 4,
                   "nodes": [{"id": f"n{i}", "mac": m, "x": 5.0 * (i % 2), "y": 4.0 * (i // 2 % 2), "z": 1.0}
                             for i, m in enumerate(macs)]}],
    })
    return Engine(cfg)


def busy_scores(rt, total: float, motion: float) -> dict:
    pos = list(rt.positions)
    return {(a, b): LinkScore(motion=motion, static=total - motion, total=total)
            for a in pos for b in pos if a != b}


def test_two_node_room_gets_estimate_and_count_floor(tmp_path):
    eng = make_engine(tmp_path, 2)
    rt = eng.rooms["room"]
    rt.occupancy.model = toy_model()
    assert rt.sparse()
    t = 100.0
    for _ in range(MIN_STEPS + 3):
        rt.process(t, busy_scores(rt, 6.0, 2.5), eng.posture, calibrating=False)
        t += STEP_S
    state = rt.state(t, None)
    assert state["occupancy"]["class"] == "several"
    assert state["presence"] is True
    assert state["count"] >= 2


def test_estimate_is_presence_evidence_but_never_for_empty(tmp_path):
    eng = make_engine(tmp_path, 2)
    rt = eng.rooms["room"]
    rt.occupancy.model = toy_model()
    t = 100.0
    for _ in range(MIN_STEPS + 3):
        rt.process(t, busy_scores(rt, 0.2, 0.1), eng.posture, calibrating=False)
        t += STEP_S
    s = rt.state(t, None)
    assert s["occupancy"]["class"] == "empty"
    assert s["presence"] is False and s["count"] == 0


def test_calibration_resets_estimate(tmp_path):
    eng = make_engine(tmp_path, 2)
    rt = eng.rooms["room"]
    rt.occupancy.model = toy_model()
    t = 100.0
    for _ in range(MIN_STEPS + 1):
        rt.process(t, busy_scores(rt, 2.0, 1.0), eng.posture, calibrating=False)
        t += STEP_S
    assert rt.occupancy.estimate() is not None
    rt.process(t, busy_scores(rt, 2.0, 1.0), eng.posture, calibrating=True)
    assert rt.occupancy.estimate() is None


@pytest.mark.parametrize("nodes", [3, 4])
def test_rooms_with_more_nodes_keep_tomography_count(tmp_path, nodes):
    eng = make_engine(tmp_path, nodes)
    rt = eng.rooms["room"]
    assert not rt.sparse()
    rt.process(100.0, busy_scores(rt, 6.0, 2.5), eng.posture, calibrating=False)
    assert rt.state(100.0, None)["occupancy"] is None



def test_estimate_expires_when_links_go_silent():
    est = OccupancyEstimator(toy_model())
    t = 0.0
    for _ in range(MIN_STEPS + 2):
        est.update(t, [4.0, 8.0, 2.5]); t += STEP_S
    assert est.estimate()["class"] == "several"
    # nodes unplugged: no features any more, only ticks
    est.update(t + WINDOW_S + 1, None)
    assert est.estimate() is None


def test_room_without_live_links_loses_presence(tmp_path):
    eng = make_engine(tmp_path, 2)
    rt = eng.rooms["room"]
    rt.occupancy.model = toy_model()
    t = 100.0
    for _ in range(MIN_STEPS + 3):
        rt.process(t, busy_scores(rt, 6.0, 2.5), eng.posture, calibrating=False)
        t += STEP_S
    assert rt.presence
    hold = eng.cfg.detection.person_hold_s
    for _ in range(int((WINDOW_S + hold) / STEP_S) + 5):
        rt.process(t, {}, eng.posture, calibrating=False)    # no scores: links timed out
        t += STEP_S
    s = rt.state(t, None)
    assert s["presence"] is False and s["count"] == 0 and s["occupancy"] is None
