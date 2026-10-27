"""crane_controller uctan uca (ROS stub'lari, Gazebo yok): gorev, kamera dogrulamasi, carpisma, STOP.
Guvenlik kurali 5 (kancada yukle yol yok) ve 6 (yanlis yuk -> VISION_MISMATCH) burada kilitlenir."""
import json

import pytest

collision = pytest.importorskip("collision")
import crane_controller as cc    # noqa: E402
from std_msgs.msg import String  # noqa: E402  (tests/ros_stubs.py)

DT = 1.0 / cc.RATE_HZ


@pytest.fixture
def ctrl():
    return cc.CraneController()


def run(ctrl, seconds=None, until=None, vision=None, watch=None):
    """Zamani DT adimlarla ilerletip tick() cagirir. until(ctrl) True olunca durur."""
    n = int((seconds or 900) / DT)
    for _ in range(n):
        ctrl.clock_now += DT
        if vision is not None and ctrl.verify is not None:
            vision(ctrl)
        before = dict(ctrl.q)
        ctrl.tick()
        if watch:
            watch(before, ctrl)
        if until and until(ctrl):
            return True
    return until is None


def idle(c):
    return not c.tasks and c.motion is None and c.verify is None


def ack(ctrl, counter):
    return next(m.data for m in ctrl.published.get("/crane/ack", []) if m.data.startswith(f"{counter} "))


def test_move_via_truck_deck_and_never_drives_with_hooked_load(ctrl):
    def rule5(before, c):
        if abs(c.q["bx"] - before["bx"]) > 1e-6:
            assert c.attached is None, "kancada yukle surus (guvenlik kurali 5)"
    ctrl.on_command(String(data="MOVE kirmizi_kasa sevkiyat #7"))
    assert ack(ctrl, 7).startswith("7 OK")
    assert run(ctrl, until=idle, watch=rule5)
    assert ctrl.site.loads["kirmizi_kasa"]["area"] == "sevkiyat" and ctrl.attached is None
    texts = [m.data for m in ctrl.published["/crane/status"]]
    assert any("kamyon kasasina" in t for t in texts)                        # kasa uzerinden aktarildi
    state = json.loads(ctrl.published["/crane/state"][-1].data)
    assert state["state"] == "IDLE"


def test_wrong_load_under_hook_stops_task(ctrl):
    def camera(c):
        load, x, y, _ = c.verify                                             # beklenen yerde BASKA yuk
        other = "mavi_kasa" if load != "mavi_kasa" else "beyaz_kasa"
        c.on_vision(String(data=json.dumps({"detections": [{"name": other, "x": x, "y": y}]})))
    ctrl.on_command(String(data="MOVE kirmizi_kasa depo #3"))
    run(ctrl, until=lambda c: c.stopped, vision=camera, seconds=300)
    assert ctrl.stopped and ctrl.stop_reason == "VISION_MISMATCH" and ctrl.attached is None
    assert not ctrl.tasks
    run(ctrl, seconds=0.2)
    assert json.loads(ctrl.published["/crane/state"][-1].data)["stop_reason"] == "VISION_MISMATCH"


def test_collision_rejects_and_marks_point(ctrl):
    """Stok alaninin ustunde engel: yuk hicbir park noktasindan alinamaz -> COLLISION, hareket yok."""
    wall = [("box", (-30.0, -9.0, 6.0), (10.0, 10.0, 4.0), "test_engeli")]
    ctrl.edf = collision.EDF.build(wall, ((-45.0, -15.0), (-20.0, 2.0), (0.0, 14.0)))
    ctrl.on_command(String(data="MOVE kirmizi_kasa depo #9"))
    assert ack(ctrl, 9).startswith("9 COLLISION")
    assert not ctrl.tasks and ctrl.motion is None
    assert any(req.state.name == cc.MARKER_MODEL for _, req in ctrl.service_calls)
    assert ctrl.published["/crane/collision_markers"][-1].markers[0].action == 0     # ADD
    run(ctrl, seconds=cc.MARKER_SEC + 0.5)
    assert ctrl.published["/crane/collision_markers"][-1].markers[0].action == 2     # DELETE (gizlendi)


@pytest.mark.parametrize("stop_at", [0.2, 3.0, 12.0, 30.0, 60.0])
def test_stop_at_any_stage(ctrl, stop_at):
    ctrl.on_command(String(data="MOVE beton_blok sevkiyat #5"))
    run(ctrl, seconds=stop_at)
    ctrl.on_command(String(data="STOP #6"))
    assert ack(ctrl, 6).startswith("6 OK")
    assert ctrl.stopped and ctrl.stop_reason == "OPERATOR" and not ctrl.tasks and ctrl.motion is None
    q = dict(ctrl.q)
    run(ctrl, seconds=2.0)
    assert ctrl.q == q                                                       # durduktan sonra hareket yok


def test_busy_rejects_second_command(ctrl):
    ctrl.on_command(String(data="MOVE kirmizi_kasa depo #1"))
    ctrl.on_command(String(data="MOVE mavi_kasa depo #2"))
    assert ack(ctrl, 2).startswith("2 BUSY")
