import gzip

import numpy as np

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.protocol import Sample
from wifisense.session import SessionWriter, replay
from wifisense.sources.simulator import Simulator, prepare_config


def test_recorded_simulator_session_replays_with_layout_and_truth(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path / "server"),
        "rooms": [{
            "name": "Study", "width": 5, "depth": 4,
            "exclude_zones": [{"name": "Private", "x": 4.6, "y": 0, "width": .4, "depth": .4}],
        }],
        "sources": {"simulator": {"enabled": True, "persons": 1}},
    })
    prepare_config(cfg)
    source = Engine(cfg)
    path = tmp_path / "sim.csi.gz"
    start = now = 100.0
    with gzip.open(path, "wb") as stream:
        writer = SessionWriter(stream, source, start)
        sim = Simulator(cfg, writer.sample, lambda room, people: writer.truth(room, people, now), start=start)
        a, private, *_ = source.cfg.rooms[0].nodes
        writer.sample(Sample("00:11:22:33:44:55", a.mac, now, -50, np.ones(64)))
        writer.sample(Sample(private.mac, a.mac, now, -50, np.ones(64)))
        assert writer.count == 0
        for step in range(1, 9):
            now = start + step / 4
            sim.step(now, .25)
    state, count, accuracy = replay(path, speed=0)
    assert count == writer.count == 8 * 5 * 4
    assert state["uptime"] == 2
    assert state["rooms"][0]["id"] == "study"
    assert state["rooms"][0]["width"] == 5
    assert all(private.mac not in (link["tx"], link["rx"]) for link in state["links"])
    assert accuracy.stats["ticks"] == 8
    assert accuracy.report()["presence"] == 1
    assert not (source.data_dir / "baseline.json").exists()
