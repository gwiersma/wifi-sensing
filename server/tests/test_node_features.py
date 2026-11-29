import numpy as np
import pytest

from wifisense.breathing import estimate
from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.protocol import FEATURE_HEADER, FeatureSample, build_feature_packet, build_packet, parse_packet
from wifisense.sources.simulator import Simulator, prepare_config


TX = "02:00:00:00:00:01"
RX = "02:00:00:00:00:02"
MASK = np.array([False, True, True, True, True, True])


def window(t, profiles, rssis, channels=(0, 1, 2, 3)):
    channels = np.array(channels)
    return FeatureSample(
        TX, RX, t, True, 0.5, len(profiles), np.mean(rssis), np.std(rssis),
        MASK, profiles.mean(axis=0), profiles.var(axis=0),
        channels, np.array([0.4, 0.2]), profiles[:2, channels],
    )


def test_feature_datagram_and_mixed_links(tmp_path):
    engine = Engine(Config(data_dir=str(tmp_path)))
    profiles = np.array([[0.7, 0.9, 1.1, 1.0, 1.3], [0.8, 0.8, 1.2, 1.1, 1.1]])
    recent = profiles[::-1] + np.array([0.1, 0, 0.1, -0.2, 0])
    rssis = [-43, -52, -56, -64]
    for t, p, r in [(1.5, profiles, rssis[:2]), (2.0, recent, rssis[2:])]:
        packet = build_feature_packet(window(t, p, r))
        assert len(packet) == FEATURE_HEADER.size + 1 + 4 * 5 + 4 + 2 * 2 * 5
        s = parse_packet(packet, t)
        assert isinstance(s, FeatureSample) and s.count == 2 and s.from_ap
        np.testing.assert_array_equal(s.valid_mask, MASK)
        np.testing.assert_allclose(s.breathing, p[:, :4], atol=1 / 4096)
        assert abs(s.rssi_std - np.std(r)) <= 1 / 256
        assert parse_packet(packet[:-1], t) is None
        assert parse_packet(packet + b"\0", t) is None
        channel_offset = FEATURE_HEADER.size + 1 + 4 * 5
        invalid = packet[:channel_offset] + packet[channel_offset + 1:channel_offset + 2] + packet[channel_offset + 1:]
        assert parse_packet(invalid, t) is None
        engine.ingest(s)

    for t in (1.25, 1.5, 1.75, 2.0):
        engine.ingest(parse_packet(build_packet(RX, TX, -53, [0, 5] * 6), t))
    f = engine.links[TX, RX].features(2.0, 1.0)
    assert f.n == 4 and engine.links[TX, RX].count == 4
    assert f.rssi == np.mean(rssis)
    assert engine.links[TX, RX].features(2.25, 1.0).n == 4
    assert engine.links[TX, RX].features(2.75, 1.0) is None
    all_profiles = np.concatenate([profiles, recent])
    np.testing.assert_allclose(f.profile, all_profiles.mean(axis=0), atol=1 / 4096)
    assert abs(f.motion - all_profiles.std(axis=0).mean()) < 0.0002
    assert engine.links[RX, TX].features(2.0, 1.0).motion == 0.0


def test_sparse_feature_breathing_preserves_subcarrier_identity():
    from wifisense.link import Link

    link = Link(TX, RX, buffer_s=30)
    for i in range(1, 61):
        t = i / 2
        ages = np.array([0.4, 0.2])
        phases = (t - ages)[:, None] * 2 * np.pi * 0.25 + np.arange(5)
        profiles = 1 + 0.03 * np.sin(phases)
        channels = [0, 1, 2, 3] if i % 3 else [4, 2, 1, 0]
        s = parse_packet(build_feature_packet(window(t, profiles, [-55, -56], channels)), t)
        link.add(s)
    series = link.breathing_series(30.0, 25.0)
    assert series.shape[1] == 4
    assert abs(estimate([(series, 1.0)]).bpm - 15.0) < 0.3


@pytest.mark.parametrize("duration", [250, 500])
def test_simulator_emits_feature_packets(duration):
    cfg = Config.model_validate({
        "rooms": [{"name": "Room"}],
        "sources": {"simulator": {"enabled": True, "persons": 0, "features": True, "feature_window_ms": duration}},
    })
    prepare_config(cfg)
    samples = []
    sim = Simulator(cfg, samples.append, lambda *_: None, start=1000)
    count = duration // 50
    for i in range(1, count + 1):
        sim.step(1000 + i / 20, 1 / 20)
    assert len(samples) == 30
    assert all(isinstance(s, FeatureSample) and s.count == count and s.duration == duration / 1000 for s in samples)


def test_feature_links_report_rssi_and_are_not_recorded(tmp_path):
    import io

    from wifisense.session import SessionWriter

    engine = Engine(Config(data_dir=str(tmp_path)))
    profiles = np.array([[0.7, 0.9, 1.1, 1.0, 1.3], [0.8, 0.8, 1.2, 1.1, 1.1]])
    s = window(1.0, profiles, [-50, -54])
    engine.ingest(s)
    assert engine.links[TX, RX].last_rssi == -52
    writer = SessionWriter(io.BytesIO(), engine, 0.0)
    writer.allowed.add((TX, RX))
    writer.sample(s)
    assert writer.count == 0
