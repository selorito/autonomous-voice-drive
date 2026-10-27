"""Carpisma kontrolu (EDF + kapsul) ve planlayicinin alternatif yol aramasi."""
import math
import os

import pytest
import yaml

collision = pytest.importorskip("collision")       # scipy gerekli
import crane_geometry as g                          # noqa: E402

from crane_controller import CraneError, Plan, Site   # noqa: E402  (ROS: tests/ros_stubs.py)

CRANE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "crane")
SITES = yaml.safe_load(open(os.path.join(CRANE, "sites.yaml"), encoding="utf-8"))
SMALL = ((-20.0, 20.0), (-15.0, 15.0), (0.0, 16.0))  # test sahnesi: kucuk grid (hizli)


@pytest.fixture(scope="module")
def site_edf():
    return collision.EDF.for_site(SITES)


def test_segment_through_building_collides(site_edf):
    b = SITES["engeller"]["atolye_binasi"]
    y = b["y"] - b["boyut"][1] / 2 + 1.0            # binanin yola bakan kismi (grid y=+-20, vinc erisimi ~15.5)
    hit, clearance, _ = site_edf.check_segment((b["x"] - 12, y, 3.0), (b["x"] + 12, y, 3.0), 0.35)
    assert hit and clearance < 0


def test_segment_in_open_air_is_free(site_edf):
    hit, clearance, _ = site_edf.check_segment((-30.0, 0.0, 12.0), (30.0, 0.0, 12.0), 0.35)   # yolun ustu, direklerin ustu
    assert not hit and clearance > 2.0


def test_lamp_post_is_an_obstacle(site_edf):
    """Ince direk (r=0.12) voxelden ince: yine de engel olarak goruluyor."""
    o = SITES["engeller"]["direkler"]
    hit, _, _ = site_edf.check_segment((o["x_bas"], o["y"] - 1, 4.0), (o["x_bas"], o["y"] + 1, 4.0), 0.1)
    assert hit


def test_edf_agrees_with_sphere_decomposition(site_edf):
    """EDF ile kure ayristirmasi ayni hareketleri ayni sekilde siniflandirir (EDF voxel payi kadar temkinli)."""
    prims = collision.obstacles.primitives(SITES)
    q0 = {**g.HOME, "outrig": 1.0, "luff": math.radians(40), "tele": 2.0, "slew": -math.pi / 2}
    for bx in (-40.0, -12.0, 10.0, 30.0):
        for slew in (math.pi / 2, -math.pi / 2 + 1.0):
            a = collision.check_motion(site_edf, {**q0, "bx": bx}, {"slew": slew})
            b = collision.check_motion_spheres(prims, {**q0, "bx": bx}, {"slew": slew})
            if b is not None:
                assert a is not None, (bx, slew)           # EDF hicbir carpismayi kacirmaz


class _Ctrl:
    def __init__(self, edf, q, attached=None):
        self.site = Site(os.path.join(CRANE, "sites.yaml"))
        self.edf, self.q, self.attached = edf, q, attached
        if attached:
            info = self.site.loads[attached]
            del self.site.occupied[(info["area"], info["slot"])]
            info["area"] = info["slot"] = None


Q0 = {**g.HOME, "bx": 0.0, "outrig": 1.0, "luff": math.radians(40), "tele": 2.0, "hoist": g.HOIST_MIN,
      "slew": -math.pi / 2}                          # bom -y'ye bakiyor, kule ekseni x=-2
TARGET = {"slew": math.pi / 2}                       # +y'ye don: kisa yol +x (slew 0) uzerinden


# Geometri: kule ekseni x=-2; luff 40, L=9.6 -> bom ucu eksenden 8.25 m (x=+6.25 / -10.25), yuk tabani z~5.8.
# luff 70 -> bom ucu eksenden 4.18 m (x=+2.18 / -6.18), yuk ~3 m yukarida.
def test_planner_turns_the_other_way():
    wall = [("box", (5.0, 0.0, 7.0), (1.0, 3.0, 14.0), "duvar")]          # +x yonunde bomun onunde
    plan = Plan(_Ctrl(collision.EDF.build(wall, SMALL), dict(Q0)))
    plan.move(TARGET, "donuluyor")
    assert plan.steps[-1][2].endswith("(diger yonden)")
    assert plan.steps[-1][1]["slew"] < Q0["slew"]                         # -x (slew -pi) uzerinden


def test_planner_lifts_load_over_low_obstacles():
    walls = [("box", (6.25, 0.0, 3.0), (1.0, 3.0, 6.0), "duvar"),         # iki yonde de yukun altinda alcak duvar
             ("box", (-10.25, 0.0, 3.0), (1.0, 3.0, 6.0), "duvar")]
    plan = Plan(_Ctrl(collision.EDF.build(walls, SMALL), dict(Q0), attached="kirmizi_kasa"))
    plan.move(TARGET, "yuk tasiniyor")
    texts = [t for _, _, t in plan.steps]
    assert texts[0] == "yuk yukseltiliyor (engel)" and plan.steps[0][1]["luff"] >= math.radians(69)
    assert plan.s["slew"] in (TARGET["slew"], TARGET["slew"] - 2 * math.pi)


def test_planner_rejects_when_no_path():
    tall = [("box", (5.0, 0.0, 8.0), (6.0, 3.0, 16.0), "duvar"),          # yuksek ve genis: dikleşmek de yetmez
            ("box", (-9.0, 0.0, 8.0), (6.0, 3.0, 16.0), "duvar")]
    plan = Plan(_Ctrl(collision.EDF.build(tall, SMALL), dict(Q0), attached="kirmizi_kasa"))
    with pytest.raises(CraneError) as e:
        plan.move(TARGET, "yuk tasiniyor")
    assert e.value.code == "COLLISION" and e.value.point is not None


@pytest.mark.parametrize("load", ["kirmizi_kasa", "beton_blok"])
@pytest.mark.parametrize("area", ["depo", "atolye", "sevkiyat"])
def test_standard_tasks_still_plan(site_edf, load, area):
    """Gercek sahada standart gorevler reddedilmez (demo bozulmasin); gerekirse yol degisir."""
    ctrl = _Ctrl(site_edf, dict(g.HOME))
    plan = Plan(ctrl)
    plan.fetch(load)
    plan.deliver(load, area, ctrl.site.free_slot(area))
    assert plan.steps
