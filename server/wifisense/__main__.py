"""Start the WiFi Sensing server with its data sources, engine, web interface, and MQTT integration."""
from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import signal
import time
from pathlib import Path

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

    proxy = {"forwarded_allow_ips": "*"} if cfg.auth.trust_proxy else {}
    server = uvicorn.Server(uvicorn.Config(create_app(engine, hub), host=cfg.web.host,
                                           port=cfg.web.port, log_level="warning", **proxy))
    log.info("Web interface at http://%s:%d", cfg.web.host, cfg.web.port)
    if cfg.auth.mode == "none":
        log.warning("Web authentication is off (auth.mode: none): anyone who can reach port %d has full access. "
                    "Enable auth.mode: oidc before exposing the UI beyond your LAN.", cfg.web.port)
    else:
        log.info("OIDC login enabled for %s", cfg.auth.public_base_url)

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
    ap = argparse.ArgumentParser(description="WiFi sensing server for Home Assistant")
    ap.add_argument("-c", "--config", default=os.environ.get("WIFISENSE_CONFIG", "/config/config.yaml"))
    ap.add_argument("-v", "--verbose", action="store_true")
    commands = ap.add_subparsers(dest="command")
    capture = commands.add_parser("record", help="Record a CSI session from configured sources")
    capture.add_argument("-c", "--config", default=argparse.SUPPRESS)
    capture.add_argument("--out", type=Path, required=True)
    capture.add_argument("--duration", type=float, default=600)
    playback = commands.add_parser("replay", help="Feed a recorded CSI session through the engine")
    playback.add_argument("session", type=Path)
    playback.add_argument("--speed", type=float, default=1, help="Playback speed, or 0 for no waiting")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    try:
        if args.command == "record":
            from .session import record
            if not math.isfinite(args.duration) or args.duration <= 0:
                capture.error("--duration must be a positive number")
            count = asyncio.run(record(load_config(args.config), args.out, args.duration))
            print(f"Recorded {count} samples to {args.out}")
        elif args.command == "replay":
            from .evaluate import print_report
            from .session import replay
            if not math.isfinite(args.speed) or args.speed < 0:
                playback.error("--speed must be zero or a positive number")
            state, count, accuracy = replay(args.session, speed=args.speed)
            print(f"Replayed {count} samples across {len(state['rooms'])} rooms")
            if accuracy.stats["ticks"]:
                print_report(accuracy.report(), "Recorded session")
        else:
            asyncio.run(amain(args.config))
    except (OSError, ValueError, EOFError) as exc:
        if args.command:
            ap.error(str(exc))
        raise


if __name__ == "__main__":
    main()
