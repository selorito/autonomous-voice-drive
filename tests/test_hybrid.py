"""Hibrit karar tablosu: decide(vosk, whisper). Guvenlik kurali 1-3 burada kilitlenir."""
import pytest

from audio_listener import WakeGate
from hybrid import decide, interpret

MOVE = "toros kırmızı kasayı depoya taşı"


def V(text, conf=1.0, complete=True, gate=None):
    return interpret(text, gate or WakeGate(["toros"]), conf, now=0.0, complete=complete)


def W(text, gate=None):
    return interpret(text, gate or WakeGate(["toros"]), now=0.0)


@pytest.mark.parametrize("vosk, whisper, action", [
    # STOP: hangisi duyarsa
    (V("dur"), None, "ESTOP"),                                   # Vosk yeter, Whisper beklenmez
    (V("vinç dur"), W("vinci tur"), "ESTOP"),                    # Whisper kacirdi, Vosk yakaladi
    (V("toros"), W("toros dur"), "ESTOP"),                       # Vosk kacirdi, Whisper yakaladi
    (V("dur", conf=0.5), None, "WAIT"),                          # dusuk guvenli Vosk STOP: Whisper'a birak
    (V("dur", conf=0.5), W("dur"), "ESTOP"),
    (V(MOVE), W("toros kırmızı kasayı depoya taşı dur"), "ESTOP"),
    # wake word
    (V("toros"), None, "ARMED"),
    (V("toros", complete=False), None, "WAIT"),                  # "Toros, dur." -> Vosk 'dur'u kacirdi: bekle
    (V("toros", conf=0.6), None, "WAIT"),
    (None, W("toros"), "ARMED"),
    # hareket: iki taniyici uyusmali
    (V(MOVE), None, "WAIT"),
    (V(MOVE), W(MOVE), "SEND"),
    (V(MOVE, conf=0.6), W(MOVE), "SEND"),                        # uyusma varsa dusuk Vosk guveni de yeter
    (V("toros mavi kasayı depoya taşı"), W(MOVE), "REJECT"),     # farkli yuk
    (V("toros kırmızı kasayı stoka taşı"), W(MOVE), "REJECT"),   # farkli alan
    (V(MOVE), W("toros kırmızı kasa nerede"), "REJECT"),         # Whisper onaylamadi
    (V(MOVE), W("bugün hava güzel"), "REJECT"),
    (V("toros sakın kırmızı kasayı taşıma"), W(MOVE), "REJECT"),  # Vosk emin: olumsuz
    (V("toros kırmızı kasayı mavi kasayı taşı"), W(MOVE), "REJECT"),  # Vosk emin: iki yuk
    (V("toros kırmızı", conf=0.5), W(MOVE), "REJECT"),           # Vosk emin degil + onay yok: tek kontrol yetmez
    (None, W(MOVE), "REJECT"),                                   # Vosk hic duymadi + onay yok
    # hareket uretmemeli
    (V("toros sakın kırmızı kasayı taşıma"), W("toros sakın kırmızı kasayı taşıma"), "NONE"),
    (V(MOVE[6:]), W(MOVE[6:]), "IGNORE"),                        # wake word yok
    (V("yok"), W("bugün hava çok güzel"), "IGNORE"),
    (V("toros kırmızı kasa"), W("toros kırmızı kasa nerede"), "NONE"),
])
def test_decide_table(vosk, whisper, action):
    d = decide(vosk, whisper)
    assert d["action"] == action, d
    if action == "SEND":
        assert d["result"] == whisper["r"]
    if action in ("REJECT", "NONE", "IGNORE", "WAIT", "ARMED"):
        assert d["result"] is None or d["result"]["cmd"] is None    # CAN'e hicbir sey gitmez


@pytest.mark.parametrize("vosk, whisper, confirms, action", [
    (V("toros kırmızı", conf=0.5), W(MOVE), True, "SEND"),       # ikinci kontrol: operatorun "evet"i
    (None, W(MOVE), True, "SEND"),
    (None, W("toros vinci topla"), True, "REJECT"),              # HOME onay sormaz: iki taniyici sart
    (V("toros vinci topla"), W("toros vinci topla"), False, "SEND"),
    (V("toros sakın kırmızı kasayı taşıma"), W(MOVE), True, "REJECT"),   # Vosk emin "olumsuz": onayla bile yok
])
def test_two_independent_checks(vosk, whisper, confirms, action):
    """Olcum: motor 5 dB'de Whisper tek basina 'götürme'yi 'götür', 'kırmızı kasa nerede'yi 'kırmızı kasayı
    depoya taşı' duydu. Hareket icin iki taniyici ya da taniyici + operator onayi sart."""
    assert decide(vosk, whisper, operator_confirms=confirms)["action"] == action


def test_single_recognizer_mode_keeps_old_behavior():
    """Vosk yoksa (--asr-profile early, --text): Whisper/klavye tek basina karar verir."""
    assert decide(None, W(MOVE), two_checks=False)["action"] == "SEND"


def test_send_only_when_both_agree_or_vosk_unsure():
    """Hareket SEND ise ya iki taniyici ayni komutu verdi ya da Vosk emin degildi/yoktu."""
    for v in [V(MOVE), V("toros mavi kasayı depoya taşı"), V("yok"), None, V("toros", conf=0.3)]:
        d = decide(v, W(MOVE))
        if d["action"] == "SEND" and v is not None and v["r"]["cmd"] is not None:
            assert v["r"] == W(MOVE)["r"]


def test_gate_peek_does_not_change_state():
    g = WakeGate(["toros"])
    assert g.peek("toros", now=0.0) == ("armed", "")
    assert g.peek("kırmızı kasayı depoya taşı", now=1.0)[0] == "no_wake"      # peek kapiyi acmadi
    g.commit("armed", now=0.0)
    assert g.peek("kırmızı kasayı depoya taşı", now=1.0)[0] == "ok"
    assert g.check("kırmızı kasayı depoya taşı", now=1.0)[0] == "ok"
    assert g.peek("kırmızı kasayı depoya taşı", now=1.5)[0] == "no_wake"      # check kapiyi kapatti
