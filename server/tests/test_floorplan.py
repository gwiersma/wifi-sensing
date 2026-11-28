"""Floor plan image endpoints and calibration (issue #32)."""
import json

import pytest
from fastapi.testclient import TestClient

from wifisense.config import Config, Floor
from wifisense.engine import Engine
from wifisense.web import MAX_PLAN_BYTES, Hub, create_app

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
SVG = b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'


@pytest.fixture
def setup(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Woonkamer", "floor": "Begane grond", "width": 5, "depth": 4},
                  {"name": "Slaapkamer", "floor": "Eerste verdieping", "width": 4, "depth": 3.5}],
    })
    eng = Engine(cfg)
    return TestClient(create_app(eng, Hub())), cfg, eng


def _upload(c, floor, data, content_type, name="plan"):
    return c.put(f"/api/floors/{floor}/plan", files={"file": (name, data, content_type)})


def _stored(tmp_path):
    folder = tmp_path / "floorplans"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_upload_get_delete(setup, tmp_path):
    c, cfg, eng = setup
    assert c.get("/api/floors/begane_grond/plan").status_code == 404   # No image yet
    r = _upload(c, "begane_grond", PNG, "image/png")
    assert r.status_code == 200, r.text
    assert r.json()["plan"]["format"] == "png" and r.json()["plan"]["version"] == 1
    assert (tmp_path / "floorplans" / "begane_grond.png").read_bytes() == PNG
    got = c.get("/api/floors/begane_grond/plan")
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    # The floor plan is part of the live state.
    assert eng.tick(1000.0)["floors"][0]["plan"]["format"] == "png"
    # Replacing it with another format removes the old file.
    r = _upload(c, "begane_grond", JPEG, "image/jpeg")
    assert r.json()["plan"]["version"] == 2
    assert _stored(tmp_path) == ["begane_grond.jpg"]
    assert c.get("/api/floors/begane_grond/plan").headers["content-type"] == "image/jpeg"
    assert c.get("/api/floors/Begane grond/plan").content == JPEG   # Lookup by name
    r = c.delete("/api/floors/begane_grond/plan")
    assert r.status_code == 200 and r.json()["plan"] is None
    assert _stored(tmp_path) == []
    assert c.get("/api/floors/begane_grond/plan").status_code == 404


def test_svg_is_served_sandboxed(setup):
    c, cfg, eng = setup
    assert _upload(c, "begane_grond", SVG, "image/svg+xml").status_code == 200
    got = c.get("/api/floors/begane_grond/plan")
    assert got.headers["content-type"] == "image/svg+xml"
    csp = got.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "style-src 'unsafe-inline'" in csp and "sandbox" in csp


@pytest.mark.parametrize("data,content_type", [
    (b"GIF89a" + b"\x00" * 32, "image/gif"),        # Type not allowed
    (b"%PDF-1.7\n", "application/pdf"),
    (b"just text", "text/plain"),
    (JPEG, "image/png"),                            # Magic bytes do not match the type
    (b"not really a png", "image/png"),
    (PNG, "image/jpeg"),
    (b"<html><script>alert(1)</script></html>", "image/svg+xml"),
    (PNG, "image/svg+xml"),
])
def test_rejects_wrong_type_or_magic_bytes(setup, tmp_path, data, content_type):
    c, cfg, eng = setup
    assert _upload(c, "begane_grond", data, content_type).status_code == 400
    assert _stored(tmp_path) == []
    assert eng._floor("begane_grond").plan is None


def test_requires_multipart_file_field(setup):
    c, cfg, eng = setup
    assert c.put("/api/floors/begane_grond/plan", files={"other": ("x", PNG, "image/png")}).status_code == 400
    assert c.put("/api/floors/begane_grond/plan", content=PNG,
                 headers={"Content-Type": "image/png"}).status_code == 400


def test_size_limit(setup, tmp_path):
    c, cfg, eng = setup
    just_over = PNG + b"\x00" * (MAX_PLAN_BYTES + 1 - len(PNG))
    assert _upload(c, "begane_grond", just_over, "image/png").status_code == 413
    far_over = PNG + b"\x00" * (MAX_PLAN_BYTES + 512 * 1024)   # Refused on Content-Length
    assert _upload(c, "begane_grond", far_over, "image/png").status_code == 413
    assert _stored(tmp_path) == []
    at_limit = PNG + b"\x00" * (MAX_PLAN_BYTES - len(PNG))
    assert _upload(c, "begane_grond", at_limit, "image/png").status_code == 200
    assert (tmp_path / "floorplans" / "begane_grond.png").stat().st_size == MAX_PLAN_BYTES


def test_unknown_floor_and_path_traversal(setup, tmp_path):
    c, cfg, eng = setup
    assert _upload(c, "zolder", PNG, "image/png").status_code == 404
    assert c.get("/api/floors/zolder/plan").status_code == 404
    assert c.delete("/api/floors/zolder/plan").status_code == 404
    assert c.put("/api/floors/zolder/plan-calibration", json={"opacity": 0.3}).status_code == 404
    for evil in ("..%2F..%2Fescape", "%2e%2e", "..%5Cescape", "begane_grond%2F..%2F..%2Fescape"):
        assert _upload(c, evil, PNG, "image/png").status_code == 404
        assert c.get(f"/api/floors/{evil}/plan").status_code == 404
    # A floor ID from config.yaml that is not a safe file name is refused.
    cfg.floors.append(Floor(name="Evil", id="../escape", level=5))
    assert _upload(c, "Evil", PNG, "image/png").status_code == 400
    assert c.get("/api/floors/Evil/plan").status_code == 400
    assert _stored(tmp_path) == []
    assert not list(tmp_path.parent.glob("escape*")) and not list(tmp_path.glob("escape*"))


def test_calibration_persisted_and_reloaded(setup, tmp_path):
    c, cfg, eng = setup
    _upload(c, "begane_grond", PNG, "image/png")
    body = {"x0": -1.5, "y0": 2.0, "scale_m_per_px": 0.02, "rotation_deg": 90, "opacity": 0.4}
    r = c.put("/api/floors/begane_grond/plan-calibration", json=body)
    assert r.status_code == 200 and r.json()["plan"] == {"format": "png", "version": 1, **body}
    # Partial updates keep the other fields.
    r = c.put("/api/floors/begane_grond/plan-calibration", json={"opacity": 0.7})
    assert r.json()["plan"]["x0"] == -1.5 and r.json()["plan"]["opacity"] == 0.7
    for bad in ({"scale_m_per_px": 0}, {"opacity": 1.5}, {"rotation_deg": 720}):
        assert c.put("/api/floors/begane_grond/plan-calibration", json=bad).status_code == 422
    saved = json.loads((tmp_path / "layout.json").read_text())
    assert saved["version"] == 2
    plan = next(f for f in saved["floors"] if f["id"] == "begane_grond")["plan"]
    assert plan == {"format": "png", "version": 1, **body, "opacity": 0.7}
    # Renaming the floor keeps its plan, and a fresh engine reloads it.
    assert c.put("/api/floors/begane_grond", json={"name": "Ground"}).json()["plan"]["opacity"] == 0.7
    eng2 = Engine(Config.model_validate({"data_dir": str(tmp_path)}))
    floor = eng2._floor("begane_grond")
    assert floor.name == "Ground" and floor.plan.scale_m_per_px == 0.02 and floor.plan.rotation_deg == 90
    assert eng2.floor_plan_file("begane_grond")[1] == "png"
    # Deleting an empty floor also removes its image.
    eng2.upsert_room({"floor": "Eerste verdieping"}, "woonkamer")
    eng2.delete_floor("begane_grond")
    assert _stored(tmp_path) == []


def test_calibration_without_image(setup):
    c, cfg, eng = setup
    r = c.put("/api/floors/eerste_verdieping/plan-calibration", json={"scale_m_per_px": 0.05})
    assert r.status_code == 200 and r.json()["plan"]["format"] is None
    assert c.get("/api/floors/eerste_verdieping/plan").status_code == 404


def test_old_layout_without_plan_still_loads(tmp_path):
    old = {"version": 2, "floors": [{"name": "Begane grond", "id": "begane_grond", "level": 0}],
           "rooms": [{"name": "Woonkamer", "floor": "Begane grond"}]}
    (tmp_path / "layout.json").write_text(json.dumps(old))
    eng = Engine(Config.model_validate({"data_dir": str(tmp_path)}))
    assert eng._floor("begane_grond").plan is None
    assert eng.cfg.room("woonkamer") is not None
    assert eng.tick(1000.0)["floors"][0]["plan"] is None
