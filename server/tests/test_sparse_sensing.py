import numpy as np
from fastapi.testclient import TestClient

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.sources.simulator import Simulator, default_nodes
from wifisense.tomography import Tomography
from wifisense.web import Hub, create_app


def test_reciprocal_link_is_one_path_and_ap_can_resolve_a_second_peak():
    tomo = Tomography(5, 4, 0.2, 0.35, 3)
    a, b, ap = (0.0, 0.0), (5.0, 4.0), (1.0, 3.6)
    reciprocal = [(a, b), (b, a)]
    args = {"threshold": 0.25, "min_dist": 0.9, "max_peaks": 6, "relative": 0.4, "sigma": 0.5}
    _, single = tomo.detect(reciprocal, np.array([30.0, 30.0]), **args)
    assert len(single) == 1
    with_ap = [*reciprocal, (ap, a), (ap, b)]
    _, peaks = tomo.detect(with_ap, np.array([12.0, 12.0, 12.0, 1.0]), **args)
    assert len(peaks) == 2
    assert np.hypot(peaks[0].x - peaks[1].x, peaks[0].y - peaks[1].y) >= args["min_dist"]
    _, empty = tomo.detect(with_ap, np.zeros(4), **args)
    assert not empty


def test_room_access_point_persists_and_provides_two_transmit_only_links(tmp_path):
    nodes = default_nodes(5, 4)[::3]
    cfg = Config.model_validate({"data_dir": str(tmp_path), "rooms": [
        {"name": "Room", "nodes": nodes},
    ]})
    initial = cfg.model_copy(deep=True)
    ap = {"id": "access-point", "mac": "02:52:00:00:00:01", "x": 1, "y": 3.6, "z": 1.4}
    engine = Engine(cfg)
    client = TestClient(create_app(engine, Hub()))
    response = client.put("/api/rooms/room", json={"access_point": ap})
    assert response.status_code == 200 and response.json()["access_point"] == ap
    reloaded = Engine(initial.model_copy(deep=True))
    samples = []
    simulator = Simulator(reloaded.cfg, samples.append, lambda *_: None, start=100)
    for tick in range(8):
        simulator.step(100 + tick / 20, 1 / 20)
    ap_links = {(sample.tx, sample.rx) for sample in samples if sample.from_ap}
    assert ap_links == {(ap["mac"], node.mac) for node in nodes}
    for sample in samples:
        reloaded.ingest(sample)
    state = reloaded.tick(100.4)
    assert state["rooms"][0]["access_point"] == ap
    assert all(link["rooms"] == ["room"] for link in state["links"])
    assert ap["mac"] not in state["unknown_nodes"]
    response = client.put("/api/rooms/room", json={"name": "Renamed"})
    assert response.json()["access_point"] == ap
    response = client.put("/api/rooms/room", json={"access_point": None})
    assert response.status_code == 200 and response.json()["access_point"] is None
    assert Engine(initial).cfg.rooms[0].access_point is None
