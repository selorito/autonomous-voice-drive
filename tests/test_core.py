"""Komut esleme, wake kapisi, geometri/IK, DBC ve sites.yaml tutarliligi (hizli, ROS/ses yok)."""
import math
import os

import cantools
import pytest
import yaml

import crane_geometry as g
from audio_listener import WakeGate
from crane_commands import parse, parse_answer

CRANE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "crane")
SITES = yaml.safe_load(open(os.path.join(CRANE, "sites.yaml"), encoding="utf-8"))
DB = cantools.database.load_file(os.path.join(CRANE, "can", "crane.dbc"))


@pytest.mark.parametrize("text, expected", [
    ("kırmızı kasayı depoya taşı", {"cmd": "MOVE", "load": "kirmizi_kasa", "area": "depo"}),
    ("beton bloğu al", {"cmd": "PICK", "load": "beton_blok"}),                 # unsuz yumusamasi
    ("stoktan beyaz kasayı al", {"cmd": "PICK", "load": "beyaz_kasa"}),        # -dan: kaynak, hedef degil
    ("atölyeye bırak", {"cmd": "PLACE", "area": "atolye"}),
    ("kırmızı kasayı yükleme alanına götür", {"cmd": "MOVE", "load": "kirmizi_kasa", "area": "sevkiyat"}),
    ("vinci topla", {"cmd": "HOME"}),
    ("dur", {"cmd": "ESTOP"}),
    ("kırmızı kasayı taşı hayır dur", {"cmd": "ESTOP"}),                      # dur her yerde
    ("emendur", {"cmd": "ESTOP"}),                                             # Whisper gurultude: "hemen dur"
    ("vinci tur", {"cmd": "ESTOP"}),                                           # sertlesme: "vinç dur"
])
def test_parse_commands(text, expected):
    assert parse(text) == expected


@pytest.mark.parametrize("text", [
    "sakın kırmızı kasayı taşıma",                    # olumsuz (kural 2)
    "mavi kasayı depoya götürme",
    "kırmızı kasayı ve mavi kasayı depoya taşı",      # iki yuk (kural 2)
    "kırmızı kasayı depoya ve stoka taşı",            # iki hedef
    "kırmızı kasa nerede",                            # fiil yok (kural 3)
    "kırmızı kasayı taşı",                            # hedef yok
    "durum raporu ver",                               # 'durum' dur degil
    "bugün hava çok güzel",
])
def test_parse_no_motion(text):
    assert parse(text)["cmd"] is None


@pytest.mark.parametrize("text, ans", [("evet", "yes"), ("evet onaylıyorum", "yes"), ("hayır", "no"),
                                       ("iptal", "no"), ("evet hayır", None), ("evet dur", "stop"), ("bilmem", None)])
def test_parse_answer(text, ans):
    assert parse_answer(text) == ans


def test_wake_gate():
    gate = WakeGate(["toros"])
    assert gate.check("toros kırmızı kasayı depoya taşı", now=0) == ("ok", "kırmızı kasayı depoya taşı")
    assert gate.check("kırmızı kasayı depoya taşı", now=1)[0] == "no_wake"
    assert gate.check("dur", is_stop=True, now=2)[0] == "stop"                 # kural 1: wake istemez
    assert gate.check("toros", now=3)[0] == "armed"
    assert gate.check("mavi kasayı al", now=3 + WakeGate.ARM_SEC - 0.1)[0] == "ok"
    assert gate.check("toros", now=10)[0] == "armed"
    assert gate.check("mavi kasayı al", now=10 + WakeGate.ARM_SEC + 0.1)[0] == "no_wake"
    assert WakeGate(["vinç"]).check("vince kırmızı kasayı al", now=0)[0] == "ok"   # vinç -> vince


@pytest.mark.parametrize("x, y, bx", [(-28.8, -10.2, -28.0), (13.2, -7.8, 14.0), (-8.8, 10.2, -8.0), (30.0, 9.0, 34.0)])
def test_ik_roundtrip(x, y, bx):
    boom = g.boom_above(x, y, 0.0, bx)
    q = {**g.HOME, "bx": bx, **boom, "hoist": g.HOIST_MIN}
    tx, ty, _ = g.tip(q)
    assert math.hypot(tx - x, ty - y) < 1e-6
    z_hook = g.GROUND_Z + 1.1 + g.SLING
    h = g.hoist_for(boom, z_hook, bx)
    assert abs(g.hook_point({**q, "hoist": h})[2] - z_hook) < 1e-6


def test_ik_unreachable():
    with pytest.raises(g.Unreachable):
        g.boom_above(40.0, 9.0, 0.0, 0.0)


def test_dbc_matches_sites_yaml():
    cmd = DB.get_message_by_name("CRANE_CMD")
    for sig, table in (("LoadId", SITES["yukler"]), ("AreaId", SITES["alanlar"])):
        choices = cmd.get_signal_by_name(sig).choices
        for name, v in table.items():
            assert str(choices[v["can_id"]]) == name


def test_dbc_ack_codes_cover_voice_responses():
    import voice_crane
    codes = {str(v) for v in DB.get_message_by_name("CRANE_ACK").get_signal_by_name("Result").choices.values()}
    assert set(voice_crane.SONUC_SESLI) <= codes and "COLLISION" in codes


def test_dbc_roundtrip_and_estop_priority():
    m = DB.get_message_by_name("CRANE_CMD")
    data = {"CmdType": "MOVE", "LoadId": "kirmizi_kasa", "AreaId": "sevkiyat", "Counter": 42}
    assert {k: str(v) if not isinstance(v, int) else v for k, v in m.decode(m.encode(data)).items()} == data
    ids = [msg.frame_id for msg in DB.messages]
    assert DB.get_message_by_name("ESTOP").frame_id == min(ids)              # kural 1: en yuksek oncelik
