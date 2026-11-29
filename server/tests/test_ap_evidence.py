"""Router -> node links as presence/occupancy evidence for the node's room."""
import numpy as np

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.link import Link, LinkScore

A, B, AP = "aa:00:00:00:00:01", "aa:00:00:00:00:02", "f0:9f:c2:00:00:01"


def setup(tmp_path, **room):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Room", "width": 5, "depth": 4, **room,
                   "nodes": [{"id": "a", "mac": A, "x": 0, "y": 0}, {"id": "b", "mac": B, "x": 5, "y": 4}]}],
    })
    eng = Engine(cfg)
    for tx, rx, ap in ((A, B, False), (B, A, False), (AP, A, True), (AP, B, True)):
        link = Link(tx, rx)
        link.from_ap = ap
        eng.links[(tx, rx)] = link
    return eng, eng.rooms["room"]


def scores(node_total=0.0, ap_total=0.0, ap_motion=0.0):
    return {(A, B): LinkScore(0.0, node_total, node_total), (B, A): LinkScore(0.0, node_total, node_total),
            (AP, A): LinkScore(ap_motion, ap_total - ap_motion, ap_total),
            (AP, B): LinkScore(ap_motion, ap_total - ap_motion, ap_total)}


def test_router_links_join_room_evidence(tmp_path):
    eng, rt = setup(tmp_path)
    rt.process(100.0, scores(), eng.posture, calibrating=False, links=eng.links)
    assert sorted(rt.ap_keys) == [(AP, A), (AP, B)]
    assert sorted(rt.keys) == [(A, B), (B, A)]               # positions still use node links only


def test_router_links_alone_can_show_presence(tmp_path):
    eng, rt = setup(tmp_path)
    rt.process(100.0, scores(node_total=0.0, ap_total=5.0, ap_motion=3.0), eng.posture,
               calibrating=False, links=eng.links)
    assert rt.presence


def test_router_motion_breaks_quiet(tmp_path):
    eng, rt = setup(tmp_path)
    rt.process(100.0, scores(ap_total=0.5, ap_motion=0.5), eng.posture, calibrating=False, links=eng.links)
    assert rt.quiet_since is None


def test_privacy_rooms_skip_router_links(tmp_path):
    eng, rt = setup(tmp_path, shared_walls=["left"])
    rt.process(100.0, scores(ap_total=5.0, ap_motion=3.0), eng.posture, calibrating=False, links=eng.links)
    assert rt.ap_keys == [] and not rt.presence


def test_can_be_turned_off(tmp_path):
    eng, rt = setup(tmp_path)
    eng.cfg.detection.use_ap_links = False
    rt.process(100.0, scores(ap_total=5.0, ap_motion=3.0), eng.posture, calibrating=False, links=eng.links)
    assert rt.ap_keys == []
