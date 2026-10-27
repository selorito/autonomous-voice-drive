"""
Sahne engelleri: sites.yaml 'engeller' + alan tabelalari -> geometrik primitifler. TEK KAYNAK:
gen_world.py ayni yerlesim fonksiyonlarindan cizer, collision.py ayni primitiflerden mesafe alani cikarir.

Primitifler (dunya koordinati, m):
    ("box", (cx, cy, cz), (sx, sy, sz), ad)
    ("cyl", (cx, cy, cz), yaricap, uzunluk, eksen "x"|"z", ad)
"""
# ---- tip olculeri (gen_world gorselleri de bunlari kullanir) ----
ROOF_OVERHANG, ROOF_T = 0.6, 0.3                     # bina catisi: duvardan tasma, kalinlik
HANGAR_BASE = (24.0, 14.0, 4.0)                      # hangar govdesi; ustunde x ekseninde yarim silindir kemer
HANGAR_ARCH_R = 7.0
CONTAINER = (6.1, 2.44, 2.59)                        # 20' konteyner
CONTAINER_ROW_STEP, CONTAINER_LEVEL_STEP = 2.6, 2.6
POLE_H, POLE_R = 8.0, 0.12                           # aydinlatma diregi
ARM = (0.12, 1.6, 0.12)                              # direk kolu (yola dogru), z = 7.9
ARM_Z, LAMP_Z, LAMP = 7.9, 7.8, (0.5, 0.3, 0.12)
SIGN_OFFSET = 3.6                                    # alan tabelasi: alan merkezine gore kose
SIGN_POLE_R, SIGN_POLE_H = 0.07, 3.0
SIGN_FRAME, SIGN_Z = (2.3, 0.06, 1.1), 3.2


def container_layout():
    """Konteyner yigini: (dx, dy, dz) merkezler. 3 sira; ortadaki 3 kat, digerleri 2 kat."""
    out = []
    for row in range(3):
        for lvl in range(2 if row != 1 else 3):
            out.append((0.0, row * CONTAINER_ROW_STEP, CONTAINER[2] / 2 + 0.005 + lvl * CONTAINER_LEVEL_STEP))
    return out


def lamp_posts(o):
    """Direk sirasi -> [(x, y, yan)], yan: +1 yolun solu (y>0), -1 sagi."""
    return [(x, side * o["y"], side) for x in range(int(o["x_bas"]), int(o["x_son"]) + 1, int(o["aralik"]))
            for side in (1, -1)]


def sign_xy(area):
    """Alan tabelasi (direk + pano) konumu: yoldan uzak kose."""
    side = 1 if area["y"] > 0 else -1
    return area["x"] + SIGN_OFFSET, area["y"] + side * SIGN_OFFSET


def primitives(sites):
    prims = []
    for name, o in sites.get("engeller", {}).items():
        tip = o.get("tip", "bina")
        x, y = o.get("x", 0.0), o.get("y", 0.0)
        if tip == "bina":
            bx, by, bz = o["boyut"]
            prims.append(("box", (x, y, bz / 2), (bx, by, bz), name))
            prims.append(("box", (x, y, bz + ROOF_T / 2), (bx + ROOF_OVERHANG, by + ROOF_OVERHANG, ROOF_T), name))
        elif tip == "hangar":
            sx, sy, sz = HANGAR_BASE
            prims.append(("box", (x, y, sz / 2), HANGAR_BASE, name))
            prims.append(("cyl", (x, y, sz), HANGAR_ARCH_R, sx, "x", name))
        elif tip == "konteyner":
            for dx, dy, dz in container_layout():
                prims.append(("box", (x + dx, y + dy, dz), CONTAINER, name))
        elif tip == "direk_sirasi":
            for px, py, side in lamp_posts(o):
                prims.append(("cyl", (px, py, POLE_H / 2), POLE_R, POLE_H, "z", name))
                prims.append(("box", (px, py - side * ARM[1] / 2, ARM_Z), ARM, name))
                prims.append(("box", (px, py - side * 1.5, LAMP_Z), LAMP, name))
        else:
            raise ValueError(f"bilinmeyen engel tipi: {name}: {tip}")
    for name, a in sites["alanlar"].items():
        sx, sy = sign_xy(a)
        prims.append(("cyl", (sx, sy, SIGN_POLE_H / 2), SIGN_POLE_R, SIGN_POLE_H, "z", f"tabela_{name}"))
        prims.append(("box", (sx, sy, SIGN_Z), SIGN_FRAME, f"tabela_{name}"))
    return prims
