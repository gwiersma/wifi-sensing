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



def test_microsecond_bursts_do_not_inflate_the_rate():
    # field test: UDP datagrams arriving microseconds apart showed links at "105 Hz"
    link = Link("tx", "rx")
    t = 100.0
    for _ in range(10):                    # 10 s at 20 Hz, delivered in bursts of 4
        for burst in range(5):
            for packet in range(4):
                add_sample(link, t + burst * 0.2 + packet * 1e-6)
        t += 1.0
    assert 18.0 <= link.rate_hz <= 22.0


def test_rate_resets_after_a_gap():
    link = Link("tx", "rx")
    for i in range(40):
        add_sample(link, 100.0 + i * 0.05)
    add_sample(link, 120.0)                # long silence: start over
    assert link.rate_hz == 0.0

