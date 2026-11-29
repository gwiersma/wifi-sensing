import numpy as np
import pytest

from wifisense.link import Link
from wifisense.protocol import Sample


def add_sample(link: Link, timestamp: float, rssi: float = -48) -> None:
    link.add(Sample(link.tx, link.rx, timestamp, rssi, np.ones(1)))


def test_packet_rate_measures_bursts_over_elapsed_time():
    link = Link("tx", "rx")
    for burst in range(4):
        for packet in range(5):
            add_sample(link, 100.0 + burst / 4 + packet / 100_000)
    add_sample(link, 101.0)
    assert link.count == 21
    assert link.rate_hz == pytest.approx(20.0)

    add_sample(link, 111.0)
    assert link.rate_hz == 0.0


def test_repeated_reads_of_one_burst_cannot_replace_the_baseline():
    link = Link("tx", "rx")
    link.start_calibration()
    for tick in range(5):
        for packet in range(4):
            add_sample(link, 100.0 + tick + packet / 10)
        link.collect_calibration(100.5 + tick, window_s=2.0)
    assert link.finish_calibration()
    original = link.baseline

    link.start_calibration()
    for packet in range(4):
        add_sample(link, 110.0 + packet / 100_000, rssi=-65)
    for tick in range(6):
        link.collect_calibration(110.25 + tick / 4, window_s=2.0)
    assert not link.finish_calibration()
    assert link.baseline is original


def test_calibration_excludes_samples_received_before_start():
    link = Link("tx", "rx")
    for packet in range(8):
        add_sample(link, 100.0 + packet / 10, rssi=-80)
    link.start_calibration()
    for tick in range(5):
        for packet in range(4):
            add_sample(link, 101.0 + tick / 4 + packet / 100, rssi=-48)
        link.collect_calibration(101.125 + tick / 4, window_s=2.0)

    assert link.finish_calibration()
    assert link.baseline is not None
    assert link.baseline.rssi == pytest.approx(-48.0)
