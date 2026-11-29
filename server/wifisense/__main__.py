"""Start the WiFi Sensing server with its data sources, engine, web interface, and MQTT integration."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import time

import uvicorn

from .config import load_config
from .engine import Engine
from .web import Hub, create_app

log = logging.getLogger("wifisense")


async def amain(config_path: str | None) -> None:
    cfg = load_config(config_path)
    sim = cfg.sources.simulator
    if sim.enabled:
        from .sources.simulator import prepare_config
        prepare_config(cfg)
    engine = Engine(cfg)
    hub = Hub()
    tasks: list[asyncio.Task] = []
    log.info("%d rooms on %d floors: %s", len(cfg.rooms), len(cfg.floors),
             ", ".join(f"{r.name} ({r.floor})" for r in cfg.rooms))

    if sim.enabled:
        from .sources.simulator import Simulator

        def truth(room_id: str, persons: list[dict]) -> None:
            engine.sim_truth[room_id] = persons
        tasks.append(asyncio.create_task(Simulator(cfg, engine.ingest, truth).run()))

    transport = None
    if cfg.sources.udp.enabled:
        from .sources.udp import start_udp
        transport = await start_udp(cfg.sources.udp.host, cfg.sources.udp.port, engine.ingest)

    if cfg.sources.monitor.enabled:
        from .sources.monitor import MonitorReceiver

        MonitorReceiver(cfg.sources.monitor, engine.ingest, engine.known_macs).start()

    mqtt = None
    if cfg.mqtt.enabled:
        from .mqtt_ha import HomeAssistantMqtt

        def on_cmd(cmd: str, room: str | None, payload: str) -> None:
            if cmd == "calibrate":
                engine.start_calibration(float(payload or 30), room)
            elif cmd == "reset_fall" and room:
                engine.reset_fall(room)
            elif cmd == "away" and room is None and payload in ("on", "off"):
                engine.set_away(payload == "on")
        mqtt = HomeAssistantMqtt(cfg, on_cmd)
        engine.layout_listeners.append(mqtt.republish)
        mqtt.start()

    radar = None
    if any(r.radar for r in cfg.rooms):
        from .sources.radar import RadarMqtt

        radar = RadarMqtt(cfg, engine.radar)   # Uses the broker settings from cfg.mqtt.
        engine.layout_listeners.append(radar.resubscribe)
        radar.start()

    async def ticker() -> None:
        period = 1.0 / cfg.detection.tick_hz
        last_mqtt = 0.0
        while True:
            t0 = time.monotonic()
            try:
                state = await asyncio.to_thread(engine.tick)
                await hub.broadcast(state)
                if mqtt and t0 - last_mqtt >= cfg.mqtt.publish_interval_s:
                    mqtt.publish(state)
                    last_mqtt = t0
            except Exception:  # noqa: BLE001
                log.exception("Error in the processing loop")
            await asyncio.sleep(max(0.0, period - (time.monotonic() - t0)))

    tasks.append(asyncio.create_task(ticker()))

    server = uvicorn.Server(uvicorn.Config(create_app(engine, hub), host=cfg.web.host,
                                           port=cfg.web.port, log_level="warning"))
    log.info("Web interface at http://%s:%d", cfg.web.host, cfg.web.port)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: setattr(server, "should_exit", True))
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()
        if transport:
            transport.close()
        if mqtt:
            mqtt.stop()
        if radar:
            radar.stop()


def main() -> None:
    ap = argparse.ArgumentParser(description="WiFi sensing server voor Home Assistant")
    ap.add_argument("-c", "--config", default=os.environ.get("WIFISENSE_CONFIG", "/config/config.yaml"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    asyncio.run(amain(args.config))


if __name__ == "__main__":
    main()
