"""
Carpisma kontrolu: Oklid mesafe alani (EDF) + kapsul (kalin cizgi) modeli.
Referans: Ecker et al. 2025, "Efficient Collision Detection for Long and Slender Robotic Links in Euclidean
Distance Fields" (orman vinci). Fikir: sahnedeki engellerden mesafe alani BIR KEZ hesaplanir; uzun ince bir
uzuv (bom, halat+yuk) kapsul olarak modellenir ve eksen boyunca orneklenir. Bir noktada mesafe < yaricap + pay
ise uzuv carpar. Her sorgu birkac trilinear okuma: engel sayisindan bagimsiz.

    edf = EDF.for_site(sites)                          # .npy onbellek (crane/cache/), ilk sefer ~1-2 sn
    edf.check_segment(p0, p1, radius)                  # -> (carpar_mi, en_kucuk_bosluk, nokta)
    check_motion(edf, q0, q1, carry=(sx,sy,sz)|None, boxes=[...])   # eklem uzayinda dogrusal hareket

Statik engeller (binalar, konteynerler, direkler, tabelalar): EDF. Sahadaki YUKLER yer degistirdigi icin
grid'e girmez; analitik kutu mesafesiyle kontrol edilir (her komutta grid'i yeniden hesaplamamak icin).
Zemin engel degil (yuk zemine konur). Kamyonun kendisi (kabin, kasa) kapsam disi.
"""
import hashlib
import json
import math
import os

import numpy as np

import crane_geometry as g
import obstacles

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "cache")
RES = 0.25                                   # voxel (m)
BOUNDS = ((-56.0, 56.0), (-20.0, 20.0), (0.0, 20.0))   # vincin erisebilecegi hacim + pay
MARGIN = 0.30                                # emniyet payi (m)
BOOM_R = 0.35                                # bom kapsul yaricapi
HOOK_R = 0.40                                # bos kanca blogu
STEP = 0.20                                  # kapsul ekseni ornekleme araligi (m)
FAR = 10.0                                   # grid disi: "uzak"
VOXEL_CORR = RES * math.sqrt(3) / 2          # voxel merkezine olculen mesafe -> yuzeye (temkinli)
EDF_VERSION = 2                              # rasterlestirme degisince artir: eski .npy onbellegi gecersiz olur


def _occupancy(prims, bounds=BOUNDS, res=RES):
    (x0, x1), (y0, y1), (z0, z1) = bounds
    xs = np.arange(x0 + res / 2, x1, res)
    ys = np.arange(y0 + res / 2, y1, res)
    zs = np.arange(z0 + res / 2, z1, res)
    occ = np.zeros((len(xs), len(ys), len(zs)), dtype=bool)
    for p in prims:
        if p[0] == "box":
            (cx, cy, cz), (sx, sy, sz) = p[1], p[2]
            ix = (xs >= cx - sx / 2) & (xs <= cx + sx / 2)
            iy = (ys >= cy - sy / 2) & (ys <= cy + sy / 2)
            iz = (zs >= cz - sz / 2) & (zs <= cz + sz / 2)
            occ[np.ix_(ix, iy, iz)] = True
            if not (ix.any() and iy.any() and iz.any()):          # voxelden ince parca: en yakin voxeli doldur
                i, j, k = (int(np.clip(np.argmin(abs(a - c)), 0, len(a) - 1)) for a, c in ((xs, cx), (ys, cy), (zs, cz)))
                if x0 <= cx <= x1 and y0 <= cy <= y1 and z0 <= cz <= z1:
                    occ[i, j, k] = True
        else:
            _, (cx, cy, cz), r, length, axis = p[:5]
            if axis == "z":                                          # ince direk voxel merkezlerinin arasindan
                rr = max(r, res * math.sqrt(2) / 2)                  # kacmasin: en az yarim voxel kosegeni
                m2 = ((xs[:, None] - cx) ** 2 + (ys[None, :] - cy) ** 2) <= rr ** 2
                iz = (zs >= cz - length / 2) & (zs <= cz + length / 2)
                occ[:, :, iz] |= m2[:, :, None]
            else:                                                    # x ekseni (hangar kemeri)
                m2 = ((ys[:, None] - cy) ** 2 + (zs[None, :] - cz) ** 2) <= r ** 2
                ix = (xs >= cx - length / 2) & (xs <= cx + length / 2)
                occ[ix] |= m2[None, :, :]
    return occ


class EDF:
    def __init__(self, dist, bounds=BOUNDS, res=RES):
        self.dist = dist
        self.bounds, self.res = bounds, res
        self.origin = np.array([b[0] + res / 2 for b in bounds])

    @classmethod
    def build(cls, prims, bounds=BOUNDS, res=RES):
        from scipy.ndimage import distance_transform_edt
        occ = _occupancy(prims, bounds, res)
        dist = (distance_transform_edt(~occ) * res).astype(np.float32)
        return cls(dist, bounds, res)

    @classmethod
    def for_site(cls, sites, cache=True, verbose=False):
        """sites.yaml sozlugu -> EDF. Engeller degismedikce .npy onbellekten yuklenir."""
        prims = obstacles.primitives(sites)
        key = hashlib.sha1(json.dumps([prims, BOUNDS, RES, EDF_VERSION], default=str).encode()).hexdigest()[:12]
        path = os.path.join(CACHE_DIR, f"edf_{key}.npy")
        if cache and os.path.exists(path):
            return cls(np.load(path))
        import time
        t = time.perf_counter()
        edf = cls.build(prims)
        if verbose:
            print(f"EDF hesaplandi: {edf.dist.shape} voxel, {time.perf_counter() - t:.2f} sn -> {path}")
        if cache:
            os.makedirs(CACHE_DIR, exist_ok=True)
            np.save(path, edf.dist)
        return edf

    def distance(self, pts):
        """Noktalar (N,3) -> en yakin engel yuzeyine mesafe (m), trilinear. Grid disi -> FAR."""
        from scipy.ndimage import map_coordinates
        idx = (np.asarray(pts, dtype=np.float64) - self.origin) / self.res
        d = map_coordinates(self.dist, idx.T, order=1, mode="constant", cval=FAR)
        return d - VOXEL_CORR

    def check_segment(self, p0, p1, radius, margin=MARGIN):
        """Kapsul (p0-p1, yaricap) engele carpiyor mu? Doner: (carpar, en_kucuk_bosluk, en_yakin_nokta)."""
        pts = segment_points(p0, p1)
        clearance = self.distance(pts) - radius
        i = int(np.argmin(clearance))
        return bool(clearance[i] < margin), float(clearance[i]), tuple(pts[i])


def segment_points(p0, p1, step=STEP):
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    n = max(2, int(np.ceil(np.linalg.norm(p1 - p0) / step)) + 1)
    return p0 + (p1 - p0) * np.linspace(0, 1, n)[:, None]


def box_distance(pts, center, size):
    """Noktalardan eksen hizali kutuya mesafe (icerde 0)."""
    d = np.abs(pts - np.asarray(center)) - np.asarray(size) / 2
    return np.linalg.norm(np.maximum(d, 0), axis=1)


def capsules(q, carry=None):
    """Vinc pozu -> kapsuller [(ad, p0, p1, yaricap)]. carry: kancadaki yukun boyutu (sx, sy, sz) ya da None.
    Bom: mafsal -> bom ucu. Halat: bom ucu -> kanca (bos) ya da yukun tabani (yuklu, yaricap = yarim kosegen)."""
    sx, sy = g.slew_axis(q["bx"])
    c, s = math.cos(q["slew"]), math.sin(q["slew"])
    pivot = (sx + g.PIVOT_FWD * c, sy + g.PIVOT_FWD * s, g.H0)
    tip = g.tip(q)
    hook = g.hook_point(q)
    out = [("bom", pivot, tip, BOOM_R)]
    if carry is None:
        out.append(("kanca", tip, hook, HOOK_R))
    else:
        r = math.hypot(carry[0], carry[1]) / 2
        bottom = (hook[0], hook[1], hook[2] - g.SLING - carry[2] + r)   # kapsul ucu yukun tabanina degsin
        out.append(("yuk", tip, bottom, r))
    return out


def interpolate(q0, q1, n):
    """Kontrolcunun yaptigi gibi: tum eksenler birlikte (yumusatma yolu degistirmez, sadece hizi)."""
    for u in np.linspace(0.0, 1.0, n):
        yield {k: q0[k] + (q1.get(k, q0[k]) - q0[k]) * u for k in q0}


def n_samples(q0, q1):
    """20-50 ornek: bom ucunun yolu uzadikca artar."""
    d = math.dist(g.tip(q0), g.tip({**q0, **q1})) + abs(q1.get("hoist", q0["hoist"]) - q0["hoist"])
    return int(min(50, max(20, d / 0.5)))


def check_motion(edf, q0, q1, carry=None, boxes=(), margin=MARGIN):
    """q0 -> q1 hareketi boyunca carpisma. boxes: [(ad, merkez, boyut)] sahadaki yukler.
    Doner: None (serbest) ya da {"t", "link", "obstacle", "point", "clearance"} (ilk carpisma)."""
    q1 = {**q0, **q1}
    pts, rad, meta = [], [], []
    for k, q in enumerate(interpolate(q0, q1, n_samples(q0, q1))):
        for name, p0, p1, r in capsules(q, carry):
            seg = segment_points(p0, p1)
            pts.append(seg)
            rad.append(np.full(len(seg), r))
            meta += [(k, name)] * len(seg)
    pts, rad = np.concatenate(pts), np.concatenate(rad)
    clear = edf.distance(pts) - rad
    obstacle = np.array(["sahne"] * len(pts), dtype=object)
    for bname, center, size in boxes:
        cb = box_distance(pts, center, size) - rad
        closer = cb < clear
        clear = np.where(closer, cb, clear)
        obstacle[closer] = bname
    bad = np.flatnonzero(clear < margin)
    if not len(bad):
        return None
    i = bad[0]
    k, link = meta[i]
    return {"t": k, "link": link, "obstacle": obstacle[i], "point": tuple(float(v) for v in pts[i]),
            "clearance": float(clear[i]), "n_points": len(pts)}


def nearest_obstacle(sites, point):
    """Carpisma noktasina en yakin sahne nesnesinin adi (sesli/yazili mesaj icin)."""
    best, name = FAR, "engel"
    p = np.asarray(point)[None, :]
    for prim in obstacles.primitives(sites):
        if prim[0] == "box":
            d = float(box_distance(p, prim[1], prim[2])[0])
        else:
            c = np.asarray(prim[1])
            d = float(np.linalg.norm((p[0] - c)[:2] if prim[4] == "z" else (p[0] - c)[1:])) - prim[2]
        if d < best:
            best, name = d, prim[-1]
    return name


# ---------------- karsilastirma: kure ayristirmasi (EDF'siz) ----------------
def check_motion_spheres(prims, q0, q1, carry=None, boxes=(), margin=MARGIN):
    """Ayni kapsulleri kureler zinciriyle (STEP aralikli) temsil eder ve her kureyi her primitife karsi
    analitik olarak test eder. EDF yok: maliyet ~ kure sayisi x primitif sayisi. Benchmark/dogrulama icin."""
    q1 = {**q0, **q1}
    boxes_all = [(p[1], p[2]) for p in prims if p[0] == "box"] + [(c, s) for _, c, s in boxes]
    cyls = [p for p in prims if p[0] == "cyl"]
    bc = np.array([b[0] for b in boxes_all])
    bs = np.array([b[1] for b in boxes_all]) / 2
    for q in interpolate(q0, q1, n_samples(q0, q1)):
        for name, p0, p1, r in capsules(q, carry):
            for c in segment_points(p0, p1):
                d = np.linalg.norm(np.maximum(np.abs(c - bc) - bs, 0), axis=1).min()
                for _, cc, cr, length, axis in (p[:5] for p in cyls):
                    if axis == "z":
                        dz = max(abs(c[2] - cc[2]) - length / 2, 0)
                        dr = max(math.hypot(c[0] - cc[0], c[1] - cc[1]) - cr, 0)
                    else:
                        dz = max(abs(c[0] - cc[0]) - length / 2, 0)
                        dr = max(math.hypot(c[1] - cc[1], c[2] - cc[2]) - cr, 0)
                    d = min(d, math.hypot(dz, dr))
                if d - r < margin:
                    return {"link": name, "point": tuple(c)}
    return None
