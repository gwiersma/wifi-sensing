"""Receive CSI packets from the ESP32 nodes."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from ..protocol import FeatureSample, Sample, parse_packet

log = logging.getLogger(__name__)


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, sink: Callable[[Sample | FeatureSample], None]):
        self.sink = sink
        self.bad = 0

    def datagram_received(self, data: bytes, addr) -> None:
        s = parse_packet(data, time.monotonic())
        if s is None:
            self.bad += 1
            if self.bad in (1, 100, 10000):
                log.warning("Invalid packet from %s (%d total)", addr[0], self.bad)
            return
        self.sink(s)


async def start_udp(host: str, port: int, sink: Callable[[Sample | FeatureSample], None]):
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _Proto(sink), local_addr=(host, port), allow_broadcast=True)
    log.info("UDP CSI receiver listening on %s:%d", host, port)
    return transport
