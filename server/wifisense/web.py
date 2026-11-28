"""Web interface with REST and WebSocket APIs."""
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
from .ota import router as ota_router

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class CalibrateReq(BaseModel):
    duration: float = 30.0
    room: str | None = None      # None applies to all rooms.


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
    areas: list[dict] | None = None


class Box(BaseModel):
    x: float
    y: float
    width: float
    depth: float


class ShapeReq(BaseModel):
    boxes: list[Box]


class NewShapeReq(ShapeReq):
    name: str
    floor: str = "Ground floor"


class FloorReq(BaseModel):
    name: str | None = None
    level: int | None = None


class Hub:
    """Track WebSocket clients and send updated state on every tick."""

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
    app.include_router(ota_router(engine))

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/flash", include_in_schema=False)
    async def flash_installer():
        return FileResponse(STATIC / "flash.html")

    @app.get("/ota", include_in_schema=False)
    async def ota_page():
        return FileResponse(STATIC / "ota.html")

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
            raise HTTPException(404, "Unknown room")
        return {"nodes": [n.model_dump() for n in room.nodes]}

    @app.put("/api/rooms/{room_id}/layout")
    async def put_layout(room_id: str, req: LayoutReq):
        try:
            engine.set_layout(room_id, req.nodes)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    # ---------------------------------------------- room and zone management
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
        """Update the name, floor, dimensions, floor-plan position, or zones. Omitted fields retain their values."""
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

    @app.put("/api/rooms/{room_id}/shape")
    async def room_shape(room_id: str, req: ShapeReq):
        """Set the room shape from rectangles in floor-plan coordinates in meters."""
        try:
            return _room_json(engine.set_room_shape(room_id, [b.model_dump() for b in req.boxes]))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/rooms/from-boxes")
    async def room_from_boxes(req: NewShapeReq):
        """Create a room from rectangles drawn in floor-plan coordinates."""
        try:
            return _room_json(engine.set_room_shape(None, [b.model_dump() for b in req.boxes],
                                                    {"name": req.name, "floor": req.floor}))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    # --------------------------------------------------------------- floors
    @app.get("/api/floors")
    async def floors():
        return [f.model_dump() for f in engine.cfg.floors]

    @app.post("/api/floors")
    async def create_floor(req: FloorReq):
        try:
            return engine.upsert_floor(req.model_dump(exclude_none=True)).model_dump()
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.put("/api/floors/{floor_id}")
    async def update_floor(floor_id: str, req: FloorReq):
        try:
            return engine.upsert_floor(req.model_dump(exclude_none=True), floor_id).model_dump()
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/floors/{floor_id}")
    async def delete_floor(floor_id: str):
        try:
            engine.delete_floor(floor_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    @app.post("/api/rooms/{room_id}/reset-fall")
    async def reset_fall(room_id: str):
        try:
            engine.reset_fall(room_id)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        return {"ok": True}

    @app.get("/api/rooms/{room_id}/activity")
    async def activity(room_id: str):
        """Return the activity map (0–255 per cell and posture) and suggested zones."""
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
                await sock.receive_text()   # Wait for client disconnects.
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(sock)

    return app
