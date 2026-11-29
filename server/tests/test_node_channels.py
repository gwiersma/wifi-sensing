import numpy as np
import pytest

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.protocol import FEATURE_HEADER, FEATURE_HEADER_V2, FeatureSample, build_feature_packet, build_packet, parse_packet

A, B, C = "00:00:00:00:00:01", "00:00:00:00:00:02", "00:00:00:00:00:03"
AP1, AP2 = "aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02"


@pytest.fixture
def engine(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Study", "nodes": [
            {"id": "desk", "mac": A, "x": 0, "y": 0},
            {"id": "window", "mac": B, "x": 3, "y": 3},
            {"id": "door", "mac": C, "x": 3, "y": 0},
        ]}],
    })
    return Engine(cfg)


def test_v1_channel_parsed():
    pkt = build_packet(A, B, -50, [1, 2] * 4, channel=11)
    assert parse_packet(pkt, 0).channel == 11
    assert parse_packet(build_packet(A, B, -50, [1, 2] * 4), 0).channel == 6
    assert parse_packet(build_packet(A, B, -50, [1, 2] * 4, channel=0), 0).channel is None


def feature_window(channel=None):
    mask = np.array([False, True, True, True, True, True])
    ch = np.array([0, 1, 2, 3])
    prof = np.ones((2, 5))
    return FeatureSample(AP1, B, 1.0, True, 0.5, 2, -50.0, 1.0, mask, prof.mean(0), prof.var(0),
                         ch, np.array([0.4, 0.2]), prof[:, ch], channel=channel)


def test_feature_header_sizes():
    assert FEATURE_HEADER_V2.size == 30 and FEATURE_HEADER.size == 31


def test_v3_feature_packet_carries_channel():
    packet = build_feature_packet(feature_window(channel=11))
    assert packet[4] == 3 and len(packet) == len(build_feature_packet(feature_window(), 2)) + 1
    parsed = parse_packet(packet, 1.0)
    assert isinstance(parsed, FeatureSample) and parsed.channel == 11 and parsed.from_ap
    assert parse_packet(build_feature_packet(feature_window()), 1.0).channel is None


def test_v2_feature_packet_still_parses_without_channel():
    packet = build_feature_packet(feature_window(channel=11), version=2)
    assert packet[4] == 2
    parsed = parse_packet(packet, 1.0)
    assert isinstance(parsed, FeatureSample) and parsed.channel is None and parsed.from_ap
    assert parse_packet(packet[:-1], 1.0) is None


def test_feature_channel_reaches_engine(engine):
    engine.ingest(parse_packet(build_feature_packet(feature_window(channel=11)), 1.0))
    assert engine.node_channel[B] == 11


def feed(engine, tx, rx, channel, from_ap=False):
    engine.ingest(parse_packet(build_packet(tx, rx, -50, [1, 2] * 4, flags=int(from_ap), channel=channel), 1.0))


def test_nodes_meta_and_channel_warning(engine):
    feed(engine, AP1, A, 6, from_ap=True)
    feed(engine, A, B, 6)
    feed(engine, C, B, 6)
    state = engine.tick(2.0)
    assert state["nodes_meta"][A] == {"channel": 6, "ap": AP1}
    assert state["nodes_meta"][B] == {"channel": 6, "ap": None}
    assert not any("channel" in w for w in state["rooms"][0]["warnings"])

    feed(engine, A, C, 11)
    state = engine.tick(3.0)
    assert state["nodes_meta"][C]["channel"] == 11
    warnings = state["rooms"][0]["warnings"]
    assert any("different WiFi channels (6 / 11)" in w and "BSSID" in w for w in warnings)


def test_ap_warning_and_dutch(engine):
    feed(engine, AP1, A, 6, from_ap=True)
    feed(engine, AP2, B, 6, from_ap=True)
    assert any("different access points" in w for w in engine.tick(2.0)["rooms"][0]["warnings"])
    engine.cfg.language = "nl"
    assert any("verschillende toegangspunten" in w for w in engine.tick(3.0)["rooms"][0]["warnings"])


def test_floor_warning(engine):
    assert engine._channel_warnings([A, B], "floor_") == []
    engine.node_channel.update({A: 1, B: 6})
    assert "this floor" in engine._channel_warnings([A, B], "floor_")[0]
