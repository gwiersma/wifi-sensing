"""Manage opt-in, authenticated firmware updates for placed ESP32 nodes."""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from .engine import Engine

Chip = Literal["esp32", "esp32s3", "esp32c3", "esp32c6"]
CHIP_ID = {"esp32": 0, "esp32s3": 9, "esp32c3": 5, "esp32c6": 13}
MAX_IMAGE = 0x140000  # Match the OTA slot size in firmware/partitions.csv.
ONLINE_FOR = 20
JOB_TIMEOUT = 180
ACTIVE = {"queued", "offered", "downloading", "rebooting"}
MAC_PATTERN = r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$"


class Heartbeat(BaseModel):
    mac: str = Field(pattern=MAC_PATTERN)
    chip: Chip
    version: str = Field(min_length=1, max_length=32)
    build: str = Field(pattern=r"^[0-9a-f]{64}$")
    boot: str = Field(pattern=r"^[0-9a-f]{16}$")
    status: Literal["ready", "downloading", "rebooting", "failed"]
    job: str = Field(pattern=r"^(?:[0-9a-f]{32})?$")
    progress: int = Field(ge=0, le=100)


class UpdateRequest(BaseModel):
    mac: str | None = Field(default=None, pattern=MAC_PATTERN)


@dataclass(frozen=True)
class Image:
    data: bytes
    version: str
    build: str

    @classmethod
    def parse(cls, chip: Chip, data: bytes) -> Image:
        if (len(data) < 208 or len(data) > MAX_IMAGE or data[0] != 0xE9 or
                int.from_bytes(data[12:14], "little") != CHIP_ID[chip] or
                data[32:36] != b"\x32\x54\xcd\xab" or
                data[80:112].split(b"\0", 1)[0] != b"wifisense_node"):
            raise HTTPException(422, "Select an application image built for this WiFi Sensing chip")
        try:
            version = data[48:80].split(b"\0", 1)[0].decode()
        except UnicodeDecodeError as exc:
            raise HTTPException(422, "Invalid firmware version") from exc
        if not version or not version.isprintable() or not any(data[176:208]):
            raise HTTPException(422, "Missing firmware build information")
        return cls(data, version, data[176:208].hex())


@dataclass
class Job:
    id: str
    image: Image
    boot: str
    touched: float
    status: str = "queued"
    progress: int = 0

    def expire(self, now: float) -> None:
        if self.status in ACTIVE and now - self.touched > JOB_TIMEOUT:
            self.status = "timeout"


def router(engine: Engine) -> APIRouter:
    api = APIRouter(prefix="/api/ota")
    latest: dict[str, tuple[float, Heartbeat]] = {}
    images: dict[Chip, Image] = {}
    jobs: dict[str, Job] = {}

    def authenticate(request: Request, *, node: bool = False) -> None:
        cfg = engine.cfg.ota
        if not cfg.enabled:
            raise HTTPException(404, "OTA is disabled")
        expected = cfg.node_token if node else cfg.admin_token
        provided = request.headers.get("authorization", "")
        if not secrets.compare_digest(provided.encode(), f"Bearer {expected}".encode()):
            raise HTTPException(401, "Invalid OTA token")

    def placed_nodes() -> dict[str, str]:
        with engine.lock:
            return {n.mac: n.id for room in reversed(engine.cfg.rooms) for n in room.nodes}

    @api.get("/status")
    async def status(request: Request):
        authenticate(request)
        now = time.monotonic()
        nodes = []
        placed = placed_nodes()
        for mac in (latest.keys() | jobs.keys()) - placed.keys():
            latest.pop(mac, None)
            jobs.pop(mac, None)
        for mac, name in placed.items():
            last = latest.get(mac)
            job = jobs.get(mac)
            if job:
                job.expire(now)
            nodes.append({
                "mac": mac, "name": name, "chip": last[1].chip if last else None,
                "version": last[1].version if last else None,
                "online": bool(last and now - last[0] <= ONLINE_FOR),
                "status": job.status if job else None, "progress": job.progress if job else 0,
                "can_update": bool(last and now - last[0] <= ONLINE_FOR and last[1].chip in images
                                   and (not job or job.status not in ACTIVE)),
            })
        return {"images": {chip: image.version for chip, image in images.items()}, "nodes": nodes}

    @api.put("/firmware/{chip}")
    async def upload(chip: Chip, request: Request):
        authenticate(request)
        image = bytearray()
        async for chunk in request.stream():
            if len(image) + len(chunk) > MAX_IMAGE:
                raise HTTPException(413, "Firmware exceeds the OTA partition size")
            image.extend(chunk)
        parsed = Image.parse(chip, bytes(image))
        images[chip] = parsed
        return {"version": parsed.version}

    @api.post("/update")
    async def trigger(update: UpdateRequest, request: Request):
        authenticate(request)
        placed = placed_nodes()
        if update.mac is not None and update.mac not in placed:
            raise HTTPException(404, "Unknown placed node")
        now = time.monotonic()
        started = []
        for mac in (placed if update.mac is None else (update.mac,)):
            last = latest.get(mac)
            if not last or now - last[0] > ONLINE_FOR or last[1].chip not in images:
                continue
            if job := jobs.get(mac):
                job.expire(now)
                if job.status in ACTIVE:
                    continue
            node = last[1]
            jobs[mac] = Job(secrets.token_hex(16), images[node.chip], node.boot, now)
            started.append(mac)
        if not started:
            raise HTTPException(409, "No eligible online nodes with matching firmware")
        return {"started": started}

    @api.post("/node", response_class=PlainTextResponse)
    async def heartbeat(beat: Heartbeat, request: Request):
        authenticate(request, node=True)
        if beat.mac not in placed_nodes():
            raise HTTPException(404, "Unknown placed node")
        now = time.monotonic()
        latest[beat.mac] = (now, beat)
        if not (job := jobs.get(beat.mac)):
            return ""
        job.expire(now)
        if job.status not in ACTIVE:
            return ""
        if beat.status == "ready":
            if beat.boot != job.boot:
                if job.status == "queued":
                    job.boot = beat.boot
                else:
                    job.status = "complete" if beat.build == job.image.build else "rolled_back"
                    if job.status == "complete":
                        job.progress = 100
                    return ""
            if job.status in {"queued", "offered"}:
                job.status = "offered"
                return job.id
        elif beat.job == job.id and beat.boot == job.boot:
            job.status, job.progress, job.touched = beat.status, beat.progress, now
        return ""

    @api.get("/image/{mac}/{job_id}")
    async def download(mac: str, job_id: str, request: Request):
        authenticate(request, node=True)
        job = jobs.get(mac)
        if job:
            job.expire(time.monotonic())
        if mac not in placed_nodes() or not job or job.id != job_id or job.status not in {"offered", "downloading"}:
            raise HTTPException(404, "Update image not available")
        return Response(job.image.data, media_type="application/octet-stream")

    return api
