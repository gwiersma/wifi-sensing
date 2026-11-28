"""Webinterface + REST/WebSocket API."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .engine import Engine

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class CalibrateReq(BaseModel):
    duration: float = 30.0
    room: str | None = None      # None = alle ruimtes


class RecordReq(BaseModel):
    label: str
    duration: float = 15.0
    room: str | None = None


class LayoutReq(BaseModel):
    nodes: list[dict]


class RoomReq(BaseModel):
    name: str | None = None
    floor: str | None = None
    width: float | None = None
    depth: float | None = None
    plan_x: float | None = None
    plan_y: float | None = None
    zones: list[dict] | None = None
    nodes: list[dict] | None = None
    exclude_zones: list[dict] | None = None
    shared_walls: list[str] | None = None
    shared_wall_margin: float | None = None


class Hub:
    """Houdt WebSocket-clients bij en stuurt elke tick de nieuwe state."""

    def __init__(self):
        self.clients: set[WebSocket] = set()

    async def broadcast(self, state: dict) -> None:
        if not self.clients:
            return
        msg = json.dumps(state)
        dead = []
        for ws in list(self.clients):
            try:
                await asyncio.wait_for(ws.send_text(msg), timeout=2)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


def create_app(engine: Engine, hub: Hub) -> FastAPI:
    app = FastAPI(title="wifisense", docs_url="/api/docs")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    async def state():
        return engine.state

    @app.post("/api/calibrate")
    async def calibrate(req: CalibrateReq):
        try:
            engine.start_calibration(max(5.0, min(req.duration, 300.0)), req.room)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    @app.post("/api/training/record")
    async def record(req: RecordReq):
        try:
            engine.start_recording(req.label, max(3.0, min(req.duration, 120.0)), req.room)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    @app.post("/api/training/clear")
    async def clear():
        engine.clear_training()
        return {"ok": True}

    @app.get("/api/rooms/{room_id}/layout")
    async def get_layout(room_id: str):
        room = engine.cfg.room(room_id)
        if room is None:
            raise HTTPException(404, "onbekende ruimte")
        return {"nodes": [n.model_dump() for n in room.nodes]}

    @app.put("/api/rooms/{room_id}/layout")
    async def put_layout(room_id: str, req: LayoutReq):
        try:
            engine.set_layout(room_id, req.nodes)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    # ---------------------------------------------- ruimtes & zones beheren
    def _room_json(room):
        return room.model_dump()

    @app.get("/api/rooms")
    async def list_rooms():
        return {"floors": [f.model_dump() for f in engine.cfg.floors],
                "rooms": [_room_json(r) for r in engine.cfg.rooms]}

    @app.post("/api/rooms")
    async def create_room(req: RoomReq):
        try:
            return _room_json(engine.upsert_room(req.model_dump(exclude_none=True)))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.put("/api/rooms/{room_id}")
    async def update_room(room_id: str, req: RoomReq):
        """Wijzig naam/verdieping/afmetingen/plattegrondpositie/zones (velden die je weglaat blijven)."""
        try:
            return _room_json(engine.upsert_room(req.model_dump(exclude_none=True), room_id))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/rooms/{room_id}")
    async def delete_room(room_id: str):
        try:
            engine.delete_room(room_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    @app.get("/api/rooms/{room_id}/activity")
    async def activity(room_id: str):
        """Activiteitskaart (0..255 per cel, per houding) + voorgestelde zones."""
        try:
            return engine.room_activity(room_id)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e

    @app.delete("/api/rooms/{room_id}/activity")
    async def reset_activity(room_id: str):
        try:
            engine.reset_activity(room_id)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        hub.clients.add(sock)
        try:
            if engine.state:
                await sock.send_text(json.dumps(engine.state))
            while True:
                await sock.receive_text()   # alleen om disconnects te zien
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(sock)

    return app
