"""
Carpisma kontrolu benchmark'i: EDF (mesafe alani + kapsul) ve kure ayristirmasi (EDF'siz, analitik).
    python3 crane/bench_collision.py
Ayni hareketler, ayni kapsuller; olculen: tek kapsul sorgusu, tek hareket (20-50 poz), sonuc uyumu.
"""
import math
import time

import numpy as np
import yaml

import collision as col
import crane_geometry as g
import obstacles


def timeit(fn, n):
    fn()
    t = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t) / n * 1e6          # mikrosaniye


def main():
    sites = yaml.safe_load(open(col.os.path.join(col.HERE, "sites.yaml"), encoding="utf-8"))
    t = time.perf_counter()
    edf = col.EDF.for_site(sites, cache=False)
    build = time.perf_counter() - t
    prims = obstacles.primitives(sites)
    print(f"Sahne: {len(prims)} primitif | EDF {edf.dist.shape} = {edf.dist.size / 1e6:.1f} M voxel "
          f"({col.RES} m), hesaplama {build:.2f} sn (bir kez, sonra .npy onbellek), {edf.dist.nbytes / 1e6:.0f} MB")

    rng = np.random.default_rng(0)
    motions = []
    for _ in range(40):
        q0 = {**g.HOME, "bx": float(rng.uniform(-45, 45)), "outrig": 1.0, "luff": float(rng.uniform(0.3, 1.2)),
              "tele": float(rng.uniform(0, 6)), "hoist": g.HOIST_MIN, "slew": float(rng.uniform(-math.pi, math.pi))}
        motions.append((q0, {"slew": q0["slew"] + float(rng.uniform(-2.5, 2.5))}, (1.2, 1.2, 1.1)))

    q, tgt, carry = motions[0]
    _, p0, p1, r = col.capsules(q)[0]
    n_seg = len(col.segment_points(p0, p1))
    seg_us = timeit(lambda: edf.check_segment(p0, p1, r), 2000)
    edf_us = np.mean([timeit(lambda m=m: col.check_motion(edf, *m), 20) for m in motions])
    sph_us = np.mean([timeit(lambda m=m: col.check_motion_spheres(prims, *m), 2) for m in motions])
    n_pts = np.mean([len(np.concatenate([col.segment_points(a, b) for _, a, b, _ in col.capsules(qq, carry)]))
                     * col.n_samples(m0, tg) for (m0, tg, carry) in motions
                     for qq in [m0]])
    agree = sum((col.check_motion(edf, *m) is None) == (col.check_motion_spheres(prims, *m) is None) for m in motions)
    miss = sum(col.check_motion(edf, *m) is None and col.check_motion_spheres(prims, *m) is not None for m in motions)
    print(f"\n| Yöntem | Tek kapsül (bom, {n_seg} nokta) | Tek hareket (~{n_pts:.0f} nokta) | Not |")
    print("|---|---|---|---|")
    print(f"| EDF + kapsül | {seg_us:.0f} µs | {edf_us / 1000:.2f} ms | engel sayısından bağımsız |")
    print(f"| Küre ayrıştırması | – | {sph_us / 1000:.1f} ms | ~ küre × {len(prims)} primitif |")
    print(f"\nUyum: {agree}/{len(motions)} harekette aynı karar; EDF'nin kaçırdığı çarpışma: {miss} "
          f"(EDF voxel payı kadar temkinli)")


if __name__ == "__main__":
    main()
