"""
Hibrit tanima karari: Vosk (hizli, kisitli sozluk) + Whisper (genis, yavas). Saf fonksiyon, tablo testli.

    decide(vosk, whisper) -> {"action": ..., "result": parse_sonucu, "reason": ...}

Girdiler: interpret() ciktisi {"status": wake kapisi durumu, "r": parse() sonucu, "conf": en dusuk kelime guveni,
"complete": Vosk konusmanin tamamini sozlukte buldu mu} ya da None (Vosk sonucu yok / Whisper henuz bitmedi).

Kurallar (guvenlik kurali 1-3 ile tutarli):
  STOP     : hangisi duyarsa duysun -> ESTOP (yanlis durdurma guvenli taraftir). Vosk icin guven >= STOP_CONF.
  wake     : sadece "toros" -> Vosk yeterli (guven >= QUICK_CONF ve konusmanin tamami), Whisper beklenmez.
             "Toros, dur." -> Vosk "dur"u kacirirsa sonuc eksiktir -> Whisper beklenir (STOP kacmaz).
  hareket  : Vosk ve Whisper AYNI komutu verirse -> SEND.
             Farkli komut, ya da Vosk komut verip Whisper vermezse -> REJECT (hicbir sey gonderilmez).
             Vosk komut vermedi: Vosk emin ve "olumsuz/belirsiz" dediyse -> REJECT; Vosk emin degilse (sozluk disi
             kelime, dusuk guven) Whisper'in komutu ancak operator sesli onay verecekse gecer; onaysiz -> REJECT.
             Yani hareket icin her zaman IKI bagimsiz kontrol: iki taniyici, ya da taniyici + operatorun "evet"i.
  Whisper henuz bitmediyse ve STOP/wake degilse -> WAIT.
"""
from crane_commands import parse

MOTION = {"MOVE", "PICK", "PLACE", "HOME"}
CONFIRMED = {"MOVE", "PICK", "PLACE"}                # sesli onay sorulan komutlar (voice_crane.NEEDS_CONFIRM)
STOP_CONF = 0.6                  # tests/audio olcumu: 0.85 -> 0.6 temizde STOP 34/41 -> 37/41, yanlis STOP ayni
QUICK_CONF = 0.85
CMD_CONF = 0.85


def interpret(text, gate, conf=1.0, now=None, complete=True):
    """Metin -> {"status", "r", "conf"}. gate=None: wake kapisi yok (onay cevabi, bas-konus)."""
    r = parse(text)
    status = "ok"
    if gate is not None:
        status, rest = gate.peek(text, is_stop=(r["cmd"] == "ESTOP"), now=now)
        if status == "ok":
            r = parse(rest)
        elif status != "stop":
            r = {"cmd": None, "reason": "wake word yok" if status == "no_wake" else "sadece wake word"}
    return {"status": status, "r": r, "conf": conf, "text": text, "complete": complete}


def _key(r):
    return (r.get("cmd"), r.get("load"), r.get("area"))


def decide(vosk, whisper, two_checks=True, operator_confirms=False):
    """two_checks: hibrit mod (Vosk var) -> hareket icin iki bagimsiz kontrol sart: iki taniyici ayni komutu
    vermeli, ya da Whisper'in komutundan sonra operator sesli onay verecek (operator_confirms, MOVE/PICK/PLACE).
    Olcum (tests/audio, motor 5 dB): Whisper tek basina "götürme"yi "götür", "kırmızı kasa nerede"yi
    "kırmızı kasayı depoya taşı" duydu -> tek taniyiciyla hareket yanlis eylem uretti."""
    v_stop = vosk is not None and vosk["r"]["cmd"] == "ESTOP" and vosk["conf"] >= STOP_CONF
    w_stop = whisper is not None and whisper["r"]["cmd"] == "ESTOP"
    if v_stop or w_stop:
        return {"action": "ESTOP", "result": {"cmd": "ESTOP"}, "reason": "vosk" if v_stop else "whisper"}

    if whisper is None:
        if vosk is not None and vosk["status"] == "armed" and vosk["conf"] >= QUICK_CONF and vosk["complete"]:
            return {"action": "ARMED", "result": None, "reason": "vosk: sadece wake word"}
        return {"action": "WAIT", "result": None, "reason": "whisper bekleniyor"}

    w_cmd = whisper["r"]["cmd"] if whisper["status"] == "ok" else None
    v_cmd = vosk["r"]["cmd"] if vosk is not None and vosk["status"] == "ok" else None
    w_motion, v_motion = w_cmd in MOTION, v_cmd in MOTION

    if w_motion and v_motion:
        if _key(whisper["r"]) == _key(vosk["r"]):
            return {"action": "SEND", "result": whisper["r"], "reason": "vosk + whisper aynı"}
        return {"action": "REJECT", "result": None,
                "reason": f"vosk {' '.join(filter(None, _key(vosk['r'])))} / whisper {' '.join(filter(None, _key(whisper['r'])))}"}
    if v_motion:
        return {"action": "REJECT", "result": None, "reason": f"whisper onaylamadı ({whisper['r'].get('reason')})"}
    if w_motion:
        vosk_sure = vosk is not None and vosk["conf"] >= CMD_CONF and vosk["status"] == "ok" and vosk["r"]["cmd"] is None
        if vosk_sure and vosk["r"].get("reason", "").startswith(("olumsuz", "birden fazla")):
            return {"action": "REJECT", "result": None, "reason": f"vosk: {vosk['r']['reason']}"}
        if not two_checks:                           # tek taniyicili mod (Vosk yok): eski davranis
            return {"action": "SEND", "result": whisper["r"], "reason": "whisper"}
        if operator_confirms and w_cmd in CONFIRMED:  # ikinci kontrol: operatorun sesli "evet"i
            return {"action": "SEND", "result": whisper["r"], "reason": "whisper + operatör onayı (vosk emin değil)"}
        return {"action": "REJECT", "result": None, "reason": "tek tanıyıcı duydu, ikinci kontrol yok (vosk emin değil)"}

    if whisper["status"] == "armed" or (vosk is not None and vosk["status"] == "armed" and whisper["status"] != "ok"):
        return {"action": "ARMED", "result": None, "reason": "sadece wake word"}
    if whisper["status"] == "no_wake":
        return {"action": "IGNORE", "result": None, "reason": "wake word yok"}
    return {"action": "NONE", "result": whisper["r"], "reason": whisper["r"].get("reason", "")}
