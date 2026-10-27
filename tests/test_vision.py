"""vision_core sentetik sahneler: kamera geometrisiyle (world_to_pixel) yukleri koyu beton zemine cizip
tespit + siniflandirma + piksel->saha donusumunu dogrular. Gunes/golge, tek/iki yuk, farkli bom pozlari."""
import itertools
import math
import os

import numpy as np
import pytest
import yaml

cv2 = pytest.importorskip("cv2")
import crane_geometry as g   # noqa: E402
import vision_core as vc     # noqa: E402

CRANE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "crane")
SITES = yaml.safe_load(open(os.path.join(CRANE, "sites.yaml"), encoding="utf-8"))
LOADS = list(SITES["yukler"])
CONCRETE = np.array([85, 85, 87])            # aydinlatilmis beton ~0.33


def render(q, loads, shadow=False):
    """loads: [(ad, x, y)] -> RGB goruntu (kameradan tam asagi)."""
    img = np.tile(CONCRETE, (g.CAM_H, g.CAM_W, 1)).astype(np.float32)
    for name, x, y in loads:
        y_ = SITES["yukler"][name]
        sx, sy, sz = SITES["yuk_tipleri"][y_["tip"]]
        top = g.GROUND_Z + sz
        corners = [vc.world_to_pixel(x + dx * sx / 2, y + dy * sy / 2, top, q)
                   for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        rgb = [255 * float(c) for c in y_["renk"].split()[:3]]
        cv2.fillPoly(img, [np.array(corners, np.int32)], rgb)
    if shadow:                                                    # sol yari golgede (vinç/bina golgesi)
        img[:, : g.CAM_W // 2] *= 0.7
    return np.clip(img, 0, 255).astype(np.uint8)


def pose_above(x, y, slew0=0.0, bx=None):
    bx = x + 2.0 if bx is None else bx                           # kule ekseni yaklasik alanin x'inde
    boom = g.boom_above(x, y, slew0, bx)
    return {**g.HOME, "bx": bx, "outrig": 1.0, **boom, "hoist": g.HOIST_MIN}


SCENES = list(itertools.product(LOADS, [(-30.0, -9.0), (12.0, -9.0), (-10.0, 9.0)], [0.0, 1.5], [False, True]))


@pytest.mark.parametrize("name, area_xy, bx_shift, shadow", SCENES)
def test_single_load(name, area_xy, bx_shift, shadow):
    x, y = area_xy[0] + 1.2, area_xy[1] - 1.2 * (1 if area_xy[1] > 0 else -1)
    q = pose_above(x, y, bx=area_xy[0] + 2.0 + bx_shift)
    dets, _ = vc.detect(render(q, [(name, x, y)], shadow), q, SITES)
    assert [d["name"] for d in dets] == [name]
    assert math.hypot(dets[0]["x"] - x, dets[0]["y"] - y) < 0.3


@pytest.mark.parametrize("a, b", [(a, b) for a, b in itertools.combinations(LOADS, 2)])
def test_two_loads_side_by_side(a, b):
    """Iki yuk yan yana (slot araligi 2.4 m): ikisi de dogru adla ve yerinde."""
    ax, ay = 12.0, -9.0
    pts = {a: (ax - 1.2, ay + 1.2), b: (ax + 1.2, ay + 1.2)}
    q = pose_above(ax, ay + 1.2)
    dets = {d["name"]: d for d in vc.detect(render(q, [(n, *p) for n, p in pts.items()]), q, SITES)[0]}
    assert set(dets) == {a, b}
    for n, (x, y) in pts.items():
        assert math.hypot(dets[n]["x"] - x, dets[n]["y"] - y) < 0.3


def test_wrong_load_is_seen_as_other_name():
    """Kontrolcunun VISION_MISMATCH karari icin: beklenen yerde baska yuk varsa adi farkli doner."""
    x, y = 13.2, -10.2
    q = pose_above(x, y)
    dets, _ = vc.detect(render(q, [("mavi_kasa", x, y)]), q, SITES)
    assert [d["name"] for d in dets] == ["mavi_kasa"]


def test_pixel_world_roundtrip():
    q = pose_above(-28.8, -10.2)
    for x, y, z in [(-28.8, -10.2, 1.13), (-27.0, -9.0, 0.03), (-30.0, -11.5, 0.83)]:
        u, v = vc.world_to_pixel(x, y, z, q)
        wx, wy = vc.pixel_to_world(u, v, q, z)
        assert abs(wx - x) < 1e-6 and abs(wy - y) < 1e-6
