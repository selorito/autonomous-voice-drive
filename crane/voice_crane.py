"""
voice_crane: SESLI VINC KUMANDASI (CAN hattindaki "Voice ECU").
Mikrofon -> Whisper -> crane_commands.parse -> CAN (vcan0)

    "kırmızı kasayı depoya taşı" -> CRANE_CMD (0x100)  MOVE kirmizi_kasa depo
    "dur"                        -> ESTOP (0x010)       en yuksek oncelik
Arka planda 10 Hz VOICE_HEARTBEAT gonderir; vincten gelen ACK/STATUS'u ekrana yazar.

Kullanim:
    python3 voice_crane.py           # SUREKLI dinleme (VAD) + wake word: "Toros, kırmızı kasayı depoya taşı"
    python3 voice_crane.py --ptt     # bas-konus (Enter -> konus -> Enter), wake word gerekmez
    python3 voice_crane.py --text    # mikrofonsuz: cumleyi klavyeden yaz (yedek demo modu)
    python3 voice_crane.py --latency-log out.csv   # her komutun asama asama gecikmesi (rapor: report.py out.csv)

Yuk hareketi (tasi/al/birak) SESLI ONAY ister: "Kırmızı kasa depo alanına taşınacak. Onaylıyor musun?"
-> "evet" (calisir) / "hayır" ya da 5 sn sessizlik (iptal) / "dur" (acil durdurma). --no-confirm ile kapatilir.
Sesli cevaplar Piper TTS ile (crane/tts.py); ses dosyasi yoksa sadece ekrana yazilir. --no-tts ile kapatilir.

Surekli modda: komut "toros" ile baslamali. Sadece "toros" denirse 6 sn icindeki sonraki cumle kabul edilir.
Wake word degistirmek icin: --wake <kelime>  (ya da asagidaki default="toros" satiri)
"dur" ise wake word ARANMADAN her zaman gecer (acil durdurma).
"""
import argparse
import os
import queue
import sys
import threading
import time

import can
import cantools
import numpy as np
import yaml

from crane_commands import parse_answer
from fast_asr import says_stop, yonelme
from hybrid import CMD_CONF, QUICK_CONF, decide, interpret
from latency import LatencyLog, NullLog
from tts import Speaker

CRANE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(CRANE_DIR)
CAN_INTERFACE = os.environ.get("CAN_INTERFACE", "socketcan")
CAN_CHANNEL = os.environ.get("CAN_CHANNEL", "vcan0")
NMT_OPERATIONAL = 5
ACK_TIMEOUT = 3.0          # yogun CPU'da (Gazebo + Whisper) vincin cevabi 1 sn'yi gecebilir
# Whisper tum cekirdekleri kullanmasin: Gazebo ve vinc kontrolcusune islemci kalsin.
# 6: i9-13900H'de bosta en hizlisi (6 P-cekirdek); Gazebo acikken olculup gerekirse degistirilecek.
WHISPER_THREADS = int(os.environ.get("WHISPER_THREADS", 6))
# Whisper + segmenter ayarlari. Once/sonra olcumu icin ikisi de durur: --asr-profile baseline|fast
#   fast: greedy, Silero ikinci kez calismaz, sicaklik geri dususu yok (temperature=0). Geri dusus, "iptal iptal ..."
#         gibi tekrara giren cozumu 5 kez daha (beam 5 ile) yeniden ceviriyordu -> tek komut 20-30 sn surebiliyordu.
#         min_silence 500: 450 ms'lik cumle ici duraksama bolunmuyor (tests/audio syn_pause450), 400'de bolunuyor.
#         process: Whisper ayri surecte -> ses callback'i ve VAD ile GIL icin yarismaz.
ASR_PROFILES = {
    "baseline": {"whisper": {"beam_size": 5, "vad_filter": True}, "min_silence_ms": 600, "process": False},
    "fast": {"whisper": {"beam_size": 1, "vad_filter": False, "without_timestamps": True,
                         "condition_on_previous_text": False, "temperature": 0.0},
             "min_silence_ms": 500, "process": True},
}
#   early: fast + spekulatif ASR. 200 ms sessizlikte ses Whisper surecine gider; konusma 500 ms'ye kadar
#          yeniden baslamazsa teslim edilen ses aynidir ve hazir sonuc kullanilir (dogruluk degismez, ~300 ms kazanc).
ASR_PROFILES["early"] = {**ASR_PROFILES["fast"], "early_silence_ms": 200}
#   hybrid: early + Vosk hizli yol (crane/fast_asr.py). "dur" Vosk'tan aninda ESTOP; evet/hayir/wake Vosk yeterli;
#           hareket komutu icin Vosk ve Whisper ayni komutu vermeli (crane/hybrid.py decide()).
ASR_PROFILES["hybrid"] = {**ASR_PROFILES["early"], "vosk": True}
#   hybrid_base: Whisper base (small yerine) -- sadece bench'te karsilastirma kolonu, varsayilan DEGIL
ASR_PROFILES["hybrid_base"] = {**ASR_PROFILES["hybrid"], "model": "base"}
ASR_PROFILE = "hybrid"
LAT = NullLog()            # --latency-log verilince LatencyLog olur

CONFIRM_SEC = 5.0
NEEDS_CONFIRM = {"MOVE", "PICK", "PLACE"}           # yuk hareketi onay ister; HOME ve ESTOP istemez
SONUC_SESLI = {"BUSY": "Vinç meşgul.", "UNKNOWN_LOAD": "Bu yükü tanımıyorum.", "UNKNOWN_AREA": "Bu alanı tanımıyorum.",
               "AREA_FULL": "Hedef alan dolu.", "UNREACHABLE": "Hedefe erişilemiyor.",
               "HOOK_OCCUPIED": "Kancada zaten yük var.", "HOOK_EMPTY": "Kancada yük yok.",
               "BAD_COMMAND": "Geçersiz komut.", "DUPLICATE": "Bu komut zaten alındı.",
               "COLLISION": "Bu hareket bir engele çarpar, yapılmadı."}

SONUC = {"OK": "kabul edildi", "BUSY": "vinç meşgul", "UNKNOWN_LOAD": "bilinmeyen yük",
         "UNKNOWN_AREA": "bilinmeyen alan", "AREA_FULL": "alan dolu", "UNREACHABLE": "erişilemiyor",
         "HOOK_OCCUPIED": "kancada zaten yük var", "HOOK_EMPTY": "kancada yük yok",
         "BAD_COMMAND": "geçersiz komut", "DUPLICATE": "tekrar eden komut",
         "COLLISION": "çarpışma: engel yolda (alternatif yol da yok)"}


class VoiceECU:
    def __init__(self, bus=None):
        self.db = cantools.database.load_file(os.path.join(CRANE_DIR, "can", "crane.dbc"))
        s = yaml.safe_load(open(os.path.join(CRANE_DIR, "sites.yaml"), encoding="utf-8"))
        self.load_ids = {k: v["can_id"] for k, v in s["yukler"].items()}
        self.area_ids = {k: v["can_id"] for k, v in s["alanlar"].items()}
        self.bus = bus or can.Bus(interface=CAN_INTERFACE, channel=CAN_CHANNEL)
        self.counter = int(time.time()) % 256          # yeniden baslatinca eski sayaca takilmasin
        self.acks = {}
        self.ack_event = threading.Event()
        self.last_status = None
        self.events = queue.Queue()                    # vincten gelen, sesli soylenecek olaylar
        self.running = True
        self.heartbeat_on = True
        self.tx_lock = threading.Lock()                # hizli yol (ESTOP) ve ana dongu ayni anda gonderebilir
        self.last_estop = 0.0
        threading.Thread(target=self.heartbeat_loop, daemon=True).start()
        self.notifier = can.Notifier(self.bus, [self.on_frame])

    def send(self, name, data):
        m = self.db.get_message_by_name(name)
        self.bus.send(can.Message(arbitration_id=m.frame_id, data=m.encode(data), is_extended_id=False))

    def heartbeat_loop(self):
        while self.running:
            if self.heartbeat_on:
                try:
                    self.send("VOICE_HEARTBEAT", {"NmtState": NMT_OPERATIONAL})
                except can.CanError:
                    pass
            time.sleep(0.1)

    def on_frame(self, frame):
        try:
            msg = self.db.get_message_by_frame_id(frame.arbitration_id)
        except KeyError:
            return
        if msg.name == "CRANE_ACK":
            d = msg.decode(frame.data)
            if int(d["Counter"]) == self.counter:
                LAT.mark("t_ack")
                LAT.set(ack=str(d["Result"]))
            self.acks[int(d["Counter"])] = str(d["Result"])
            self.ack_event.set()
        elif msg.name == "CRANE_STATUS":
            d = msg.decode(frame.data)
            status = (str(d["State"]), str(d["AttachedLoad"]))
            if status[0] == "BUSY" and LAT.get("t_can_tx"):
                LAT.mark("t_motion")
            reason = str(d.get("StopReason", "NONE"))
            if status != self.last_status:              # sadece degisince yaz
                prev = self.last_status
                self.last_status = status
                if prev and prev[0] == "BUSY" and status[0] in OLAY_SESLI:
                    text = OLAY_SESLI[status[0]].get(reason)
                    if text:
                        self.events.put(text)
                kanca = "" if status[1] == "NONE" else f", kancada {status[1]}"
                extra = " (vinç kontrolcüsü yanıt vermiyor! crane_controller çalışıyor mu?)" if status[0] == "FAULT" else ""
                print(f"  [vinç] {status[0]}{kanca}{extra}")

    def execute(self, result, timeout=ACK_TIMEOUT, log=True):
        """parse() sonucunu CAN'e gonderir, ACK bekler. Doner: sonuc kodu ya da None.
        log=False: gecikme kaydina yazma (hizli yol baska thread'den, ana dongunun kaydina karismasin)."""
        cmd = result["cmd"]
        with self.tx_lock:
            self.counter = (self.counter + 1) % 256
            if cmd == "ESTOP":
                self.send("ESTOP", {"Source": 1, "Counter": self.counter})
                self.last_estop = time.monotonic()
                if log:
                    LAT.mark("t_can_tx")
                return "ESTOP"
            self.ack_event.clear()
            self.send("CRANE_CMD", {"CmdType": cmd,
                                    "LoadId": self.load_ids.get(result.get("load"), 0),
                                    "AreaId": self.area_ids.get(result.get("area"), 0),
                                    "Counter": self.counter})
        LAT.mark("t_can_tx")
        deadline = time.monotonic() + timeout
        while self.counter not in self.acks and time.monotonic() < deadline:
            self.ack_event.wait(0.05)
            self.ack_event.clear()
        return self.acks.pop(self.counter, None)

    def close(self):
        self.running = False
        self.notifier.stop()
        self.bus.shutdown()


_SITES = yaml.safe_load(open(os.path.join(CRANE_DIR, "sites.yaml"), encoding="utf-8"))
LOAD_SAY = {k: v["isimler"][0] for k, v in _SITES["yukler"].items()}      # "kırmızı kasa"
AREA_SAY = {k: v["isimler"][0] for k, v in _SITES["alanlar"].items()}     # "depo"


def describe(r):
    """Komut -> (onay sorusu, kabul edilince soylenecek cumle)."""
    L = LOAD_SAY.get(r.get("load"), "")
    A = AREA_SAY.get(r.get("area"), "")
    cap = lambda t: t[:1].upper() + t[1:]
    # kisa onay sorusu (~1 sn): "Kırmızı kasa, depoya. Onay?"
    if r["cmd"] == "MOVE":
        return f"{cap(L)}, {yonelme(A)}. Onay?", f"Tamam. {cap(L)} {A} alanına taşınıyor."
    if r["cmd"] == "PICK":
        return f"{cap(L)}, kaldır. Onay?", f"Tamam. {cap(L)} kaldırılıyor."
    if r["cmd"] == "PLACE":
        return f"Yük, {yonelme(A)}. Onay?", f"Tamam. Yük {A} alanına bırakılıyor."
    return None, "Vinç toplanıyor."


OLAY_SESLI = {                                         # gorev bitince / kendiliginden durunca vinc konusur
    "IDLE": {"NONE": "Görev tamamlandı."},
    "STOPPED": {"VISION_MISMATCH": "Kamera farklı bir yük gördü. Görev durduruldu.",
                "HEARTBEAT_LOST": "Kumanda bağlantısı koptu. Vinç durduruldu."},
}

SABIT_CUMLELER = ["Durduruldu.", "Dinliyorum.", "Anlaşılmadı.", "İptal edildi.", "Onay gelmedi, iptal edildi.",
                  "Evet ya da hayır de.", "Vinçten cevap yok.", "Komut reddedildi."]


def all_phrases():
    """Vincin soyleyebilecegi TUM cumleler (gen_phrases.py bunlari onceden seslendirir)."""
    out = set(SABIT_CUMLELER) | set(SONUC_SESLI.values())
    out.update(t for d in OLAY_SESLI.values() for t in d.values())
    for load in LOAD_SAY:
        for area in AREA_SAY:
            out.update(describe({"cmd": "MOVE", "load": load, "area": area}))
        out.update(describe({"cmd": "PICK", "load": load}))
    for area in AREA_SAY:
        out.update(describe({"cmd": "PLACE", "area": area}))
    out.update(t for t in describe({"cmd": "HOME"}) if t)
    return sorted(out)


# Vinc bunlari soylerken hoparlorden kendi "dur"unu duyabilir -> o sirada STOP yok sayilir (barge-in yanki kurali)
SELF_STOP_PHRASES = {p for p in all_phrases() if says_stop(p)}


def say_events(ecu, speak):
    while not ecu.events.empty():
        text = ecu.events.get()
        print(f"  [vinç] {text}")
        speak(text)


def estop(ecu, speak):
    if time.monotonic() - ecu.last_estop > 1.0:   # hizli yol az once gonderdiyse tekrar gonderme
        ecu.execute({"cmd": "ESTOP"})             # once gonder, sonra konus: durdurma gecikmesin
        print(f"  ■ ACİL DURDURMA gönderildi (0x010, counter {ecu.counter})")
    speak("Durduruldu.")


def vosk_for(fast, timing):
    """Ana segmenter'in son konusmasina dusen Vosk sonucu (hizli yol yoksa None)."""
    if fast is None or not timing.get("t_speech_end"):
        return None
    return fast.results_between(timing["t_speech_start"], timing["t_speech_end"])


def make_voice_confirm(utt, transcribe, speak, timeout=CONFIRM_SEC, timing=lambda: {}, fast=None):
    """Surekli dinleme icin onay fonksiyonu: soruyu sor, cevabi wake word'suz bekle.
    utt: konusma ureteci (sessizlikte None verir). timing(): son konusmanin zaman damgalari.
    fast: hizli yol -> cevap Vosk'tan (Whisper beklenmez); soru okunurken "dur" -> stop.
    Doner: yes | no | stop | timeout."""
    def confirm(question):
        LAT.mark("t_confirm_ask")
        n_stops = len(fast.stops) if fast else 0
        speak(question)
        deadline, retried = time.monotonic() + timeout, False
        for audio in utt:
            if fast is not None and len(fast.stops) > n_stops:
                return "stop"                       # soru okunurken / beklerken "dur" (hizli yol ESTOP'u gonderdi)
            if audio is None:
                if time.monotonic() > deadline:
                    return "timeout"
                continue
            LAT.mark("t_answer_end", timing().get("t_speech_end"), only_first=False)
            v = vosk_for(fast, timing())
            ans = parse_answer(v["text"]) if v and v["conf"] >= QUICK_CONF and v["complete"] else None
            if ans is None:
                ans = parse_answer(transcribe(audio))
            LAT.mark("t_answer_asr", only_first=False)
            if ans:
                return ans
            if retried:
                return "no"
            retried = True                          # anlasilmadi: bir kez daha sor
            speak("Evet ya da hayır de.")
            deadline = time.monotonic() + timeout
        return "timeout"
    return confirm


def handle(ecu, text, gate=None, confirm=None, speak=None, vosk=None, beep=None, hybrid=False):
    """Bir cumleyi isler. gate: wake word kapisi (surekli mod). confirm(soru) -> 'yes'|'no'|'stop'|'timeout'.
    vosk: hizli yolun ayni konusma icin sonucu {"text", "conf"} -> karar hybrid.decide() ile (iki taniyici uyusmali).
    hybrid: hizli yol acik -> hareket icin iki bagimsiz kontrol sart (iki taniyici ya da taniyici + sesli onay).
    beep: sadece wake word denince "Dinliyorum." yerine kisa bip."""
    speak = speak or (lambda t: print(f"  🔊 {t}"))
    if not text.strip() and not (vosk and vosk["text"]):   # bos Enter / sessiz kayit: hicbir sey yapma
        return
    w = interpret(text, gate)
    v = interpret(vosk["text"], gate, vosk["conf"], complete=vosk.get("complete", True)) if vosk and vosk["text"] else None
    d = decide(v, w, two_checks=hybrid, operator_confirms=confirm is not None)
    if gate is not None:
        gate.commit({"ESTOP": "stop", "ARMED": "armed", "SEND": "ok"}.get(d["action"], w["status"]))
    LAT.mark("t_parse")
    r = d["result"] or {"cmd": None, "reason": d["reason"]}
    LAT.set(status=w["status"], decision=f"{d['action']}: {d['reason']}",
            cmd=" ".join(str(x) for x in (r["cmd"], r.get("load"), r.get("area")) if x) or "NONE")
    if v is not None:
        print(f"  vosk: '{v['text']}' (güven {v['conf']:.2f}) -> {d['action']} ({d['reason']})")
    if d["action"] == "IGNORE":
        print("  · wake word yok -> yok sayıldı")
        return
    if d["action"] == "ARMED":
        print("  ◉ dinliyorum... (komutu söyle)")
        beep() if beep else speak("Dinliyorum.")
        return
    if d["action"] == "ESTOP":
        estop(ecu, speak)
        return
    if d["action"] == "REJECT":
        print(f"  ✗ ANLAŞILMADI: tanıyıcılar uyuşmadı ({d['reason']}) -> CAN'e bir şey gönderilmedi")
        speak("Anlaşılmadı.")
        return
    if r["cmd"] is None:
        print(f"  ✗ ANLAŞILMADI: {r['reason']} -> CAN'e bir şey gönderilmedi")
        speak("Anlaşılmadı.")
        return

    desc = " ".join(str(v) for v in (r["cmd"], r.get("load"), r.get("area")) if v)
    question, ok_text = describe(r)
    if confirm is not None and r["cmd"] in NEEDS_CONFIRM:
        ans = confirm(question)
        if ans == "stop":
            estop(ecu, speak)
            return
        if ans != "yes":
            print(f"  ✗ {desc}: onay yok ({ans}) -> iptal, CAN'e bir şey gönderilmedi")
            speak("İptal edildi." if ans == "no" else "Onay gelmedi, iptal edildi.")
            return
        print("  ✓ onaylandı")
    send_command(ecu, r, speak)


def handle_preconfirm(ecu, audio, vosk, transcribe, gate, confirm, speak):
    """Onayli hareket, hizli akis: Vosk'un tam ve guvenli sonucuyla soru HEMEN sorulur; Whisper (200 ms
    sessizlikte baslamis spekulatif cozum) soru okunurken biter. "evet" gelince iki taniyici yine uyusmali
    (decide); uyusmazsa hareket yok. Operatorun algiladigi gecikme: komut -> soru ve evet -> hareket."""
    import copy
    gate_before = copy.copy(gate)                # Whisper metni, Vosk'unkiyle ayni kapi durumunda yorumlansin
    v = interpret(vosk["text"], gate, vosk["conf"], complete=vosk["complete"])
    gate.commit("ok")
    r = v["r"]
    desc = " ".join(str(x) for x in (r["cmd"], r.get("load"), r.get("area")) if x)
    LAT.mark("t_parse")
    LAT.set(status="ok", cmd=desc, decision="ASK: vosk (whisper soru sırasında)")
    print(f"  vosk: '{v['text']}' (güven {v['conf']:.2f}) -> soru hemen, Whisper soru sırasında doğruluyor")
    question, _ = describe(r)
    ans = confirm(question)
    text = transcribe(audio)                     # cogunlukla soru okunurken bitmis olur
    LAT.mark("t_asr")
    LAT.set(text=text)
    d = decide(v, interpret(text, gate_before))
    LAT.set(decision=f"ASK->{d['action']}: {d['reason']}")
    if ans == "stop" or d["action"] == "ESTOP":
        estop(ecu, speak)
        return
    if ans != "yes":
        print(f"  ✗ {desc}: onay yok ({ans}) -> iptal, CAN'e bir şey gönderilmedi")
        speak("İptal edildi." if ans == "no" else "Onay gelmedi, iptal edildi.")
        return
    if d["action"] != "SEND":
        print(f"  ✗ onaylandı ama Whisper doğrulamadı ({d['reason']}) -> CAN'e bir şey gönderilmedi")
        speak("Anlaşılmadı.")
        return
    print("  ✓ onaylandı, Whisper doğruladı")
    send_command(ecu, d["result"], speak)


def send_command(ecu, r, speak):
    """Komutu CAN'e gonder, vincin cevabini soyle."""
    desc = " ".join(str(v) for v in (r["cmd"], r.get("load"), r.get("area")) if v)
    _, ok_text = describe(r)
    code = ecu.execute(r)
    if code is None:
        print(f"  ! {desc} gönderildi ama vinçten cevap yok "
              f"(kontrol: 'ros2 node list' -> /crane_controller ve /can_bridge birer kez olmalı)")
        speak("Vinçten cevap yok.")
    elif code == "OK":
        print(f"  ✓ {desc} -> vinç: {SONUC['OK']}")
        speak(ok_text)
    else:
        print(f"  ✗ {desc} -> vinç: {SONUC.get(code, code)}")
        speak(SONUC_SESLI.get(code, "Komut reddedildi."))


def _load_whisper(wake, opts, model_name=None):
    """Whisper'i yukler. Doner: ses -> metin fonksiyonu."""
    from faster_whisper import WhisperModel
    sys.path.insert(0, REPO_DIR)
    from voice_node import MODEL, DEVICE, COMPUTE, SR
    MODEL = model_name or MODEL
    # Isimler + "Dur.": tam komut cumlesi ya da "iptal" yazilirsa Whisper gurultude onlari uyduruyor (olcum: motor
    # 5 dB'de "kırmızı kasa nerede" -> "kırmızı kasayı depoya taşı" = yanlis eylem). "Dur." kalir: olmadan erkek
    # sesinin kisa "Dur!"u "Bıdık/Buzuk" duyuluyordu (0/3 -> 3/3); sizarsa sonucu yanlis durdurma, guvenli taraf.
    prompt = (f"{wake.capitalize()}. Dur. Yükler: {', '.join(LOAD_SAY.values())}. "
              f"Alanlar: {', '.join(AREA_SAY.values())}.")
    model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE, cpu_threads=WHISPER_THREADS)
    model.transcribe(np.zeros(SR, dtype=np.float32), language="tr")

    def run(audio):
        segs, _ = model.transcribe(audio, language="tr", initial_prompt=prompt, **opts)
        return " ".join(s.text.strip() for s in segs)
    return run


def _whisper_worker(conn, wake, opts, model_name=None):
    """Ayri surec: ses al -> metin gonder."""
    run = _load_whisper(wake, opts, model_name)
    conn.send("ready")
    while True:
        try:
            audio = conn.recv()
        except EOFError:                         # ana surec kapandi
            return
        if audio is None:
            return
        conn.send(run(audio))


def make_transcriber(wake="toros", profile=None, verbose=True):
    """Whisper modelini (profile gore ayni ya da ayri surecte) yukler. Doner: transcribe(ses) -> metin."""
    from audio_listener import SR
    prof = ASR_PROFILES[profile or ASR_PROFILE]
    opts = prof["whisper"]
    print(f"Whisper yükleniyor ({WHISPER_THREADS} çekirdek; değiştirmek için WHISPER_THREADS=...) "
          f"{prof.get('model', 'small')} {'ayrı süreçte ' if prof['process'] else ''}{opts}")
    if prof["process"]:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")            # temiz surec: ROS/CAN thread'leri kopyalanmaz
        conn, child = ctx.Pipe()
        ctx.Process(target=_whisper_worker, args=(child, wake, opts, prof.get("model")), daemon=True).start()
        if conn.recv() != "ready":
            raise RuntimeError("Whisper sureci baslamadi")
        pending = []                             # spekulatif gonderilmis, sonucu henuz okunmamis seslerin ozeti
        done = {}                                # okunmus ama henuz istenmemis sonuclar (onay sorusu sirasinda)
        key = lambda a: hash(a.tobytes())        # noqa: E731

        def prefetch(audio):
            if len(pending) < 2:
                conn.send(audio)
                pending.append(key(audio))

        def run(audio):
            k = key(audio)
            if k in done:
                return done.pop(k)
            while pending:                       # sonuclar gonderim sirasiyla gelir
                sent, text = pending.pop(0), conn.recv()
                if sent == k:
                    return text
                done[sent] = text
                while len(done) > 4:
                    done.pop(next(iter(done)))
            conn.send(audio)
            return conn.recv()
    else:
        run = _load_whisper(wake, opts, prof.get("model"))
        prefetch = None

    def transcribe(audio):
        t = time.time()
        text = run(audio)
        if verbose:
            print(f"  duyulan: '{text}'  ({len(audio) / SR:.1f} sn ses, {(time.time() - t) * 1000:.0f} ms)")
        return text
    transcribe.prefetch = prefetch
    return transcribe


def make_listener(transcribe, profile=None):
    """Profile gore SpeechListener; spekulatif ASR varsa segmenter'a baglar."""
    from audio_listener import SpeechListener
    prof = ASR_PROFILES[profile or ASR_PROFILE]
    listener = SpeechListener(min_silence_ms=prof["min_silence_ms"], early_silence_ms=prof.get("early_silence_ms"))
    if prof.get("early_silence_ms") and transcribe.prefetch:
        listener.segmenter.on_early = transcribe.prefetch
    return listener


def make_fast_path(listener, ecu, wake="toros", profile=None, speaker=None):
    """Profilde vosk varsa hizli yolu baslatir: 'dur' ana donguyu beklemeden ESTOP gonderir. Yoksa None."""
    if not ASR_PROFILES[profile or ASR_PROFILE].get("vosk"):
        return None
    from fast_asr import FastPath, Vosk

    def on_stop(ev):
        ecu.execute({"cmd": "ESTOP"}, log=False)
        ev["t_tx"] = time.monotonic()
        if speaker is not None:
            speaker.stop()                           # vinc konusuyorsa sussun
        print(f"\n  ■ ACİL DURDURMA (hızlı yol: '{ev['text']}', güven {ev['conf']:.2f}, "
              f"konuşma sonundan {1000 * (ev['t_tx'] - ev['t_speech_end']):.0f} ms)")

    def self_speech():
        now = speaker.now_playing if speaker is not None else None
        return now is not None, now in SELF_STOP_PHRASES or says_stop(now or "")

    fast = FastPath(listener, Vosk(wake), on_stop, self_speech)
    fast.start()
    return fast


def say_fast_stops(fast, speak):
    """Hizli yolun gonderdigi ESTOP'lari sesli bildir (her biri bir kez)."""
    for ev in list(fast.stops) if fast else []:
        if not ev.get("spoken"):
            ev["spoken"] = True
            speak("Durduruldu.")


def process_utterance(ecu, audio, timing, transcribe, gate, fast=None, confirm=None, speak=None, beep=None,
                      **fields):
    """Ana dongunun bir konusmasi (voice_crane ve bench_latency ayni kodu calistirir)."""
    from audio_listener import SR
    speak = speak or (lambda t: print(f"  🔊 {t}"))
    LAT.begin(timing, audio_sec=round(len(audio) / SR, 2), **fields)
    v = vosk_for(fast, timing)
    if v is not None:
        LAT.set(vosk=f"{v['text']} ({v['conf']:.2f})")
    stop = fast.stop_between(timing["t_speech_start"], timing["t_speech_end"]) if fast else None
    if stop is not None:                              # hizli yol bu konusmada zaten durdurdu
        LAT.mark("t_parse", stop["t_detect"])
        LAT.mark("t_can_tx", stop.get("t_tx"))
        LAT.set(status="stop", cmd="ESTOP", decision="ESTOP: vosk hızlı yol")
        say_fast_stops(fast, speak)
        return
    if v is not None and gate is not None:            # sadece "toros": Whisper beklemeden bip
        d = decide(interpret(v["text"], gate, v["conf"], complete=v["complete"]), None)
        if d["action"] == "ARMED":
            gate.commit("armed")
            LAT.mark("t_parse")
            LAT.set(status="armed", cmd="NONE", decision=f"ARMED: {d['reason']}")
            print(f"  vosk: '{v['text']}' -> ◉ dinliyorum... (komutu söyle)")
            beep() if beep else speak("Dinliyorum.")
            return
        vi = interpret(v["text"], gate, v["conf"], complete=v["complete"])
        if (confirm is not None and vi["status"] == "ok" and vi["r"]["cmd"] in NEEDS_CONFIRM
                and v["complete"] and v["conf"] >= CMD_CONF):
            handle_preconfirm(ecu, audio, v, transcribe, gate, confirm, speak)
            return
    text = transcribe(audio)
    LAT.mark("t_asr")
    LAT.set(text=text)
    handle(ecu, text, gate, confirm=confirm, speak=speak, vosk=v, beep=beep, hybrid=fast is not None)


def main():
    global LAT
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="store_true", help="mikrofon yerine klavyeden cumle")
    ap.add_argument("--ptt", action="store_true", help="bas-konus (Enter) modu, wake word yok")
    ap.add_argument("--wake", default="toros", help="wake word (varsayilan: toros)")
    ap.add_argument("--no-confirm", action="store_true", help="yuk hareketlerinde onay sorma")
    ap.add_argument("--no-tts", action="store_true", help="sesli cevap verme, sadece ekrana yaz")
    ap.add_argument("--voice", default="tr_TR-dfki-medium", help="Piper ses modeli (crane/voices/<ad>.onnx)")
    ap.add_argument("--latency-log", metavar="CSV", help="her konusmanin asama asama gecikmesini CSV'ye ekle")
    ap.add_argument("--asr-profile", default=ASR_PROFILE, choices=sorted(ASR_PROFILES),
                    help="Whisper/segmenter ayar seti (once/sonra olcumu icin)")
    args = ap.parse_args()
    if args.latency_log:
        LAT = LatencyLog(args.latency_log)
        print(f"Gecikme kaydı: {args.latency_log}")
    speaker = Speaker(voice=args.voice, enabled=not args.no_tts)

    ecu = VoiceECU()
    print(f"Sesli kumanda CAN'e bağlı: {CAN_INTERFACE}/{CAN_CHANNEL}")

    sys.path.insert(0, REPO_DIR)
    if args.text:
        print("Hazır (klavye modu). Örnek: 'kırmızı kasayı depoya taşı', 'beton bloğu al', 'dur'")

        def confirm_text(question):
            speaker.say(question)
            return parse_answer(input("  (evet / hayır) > ")) or "no"
        try:
            while True:
                line = input("\n> ")
                say_events(ecu, speaker.say)              # klavye modunda olaylar Enter'da soylenir
                handle(ecu, line, confirm=None if args.no_confirm else confirm_text, speak=speaker.say)
        except (KeyboardInterrupt, EOFError):
            pass
        finally:
            ecu.close()
            LAT.close()
        return

    from voice_node import record_push_to_talk
    transcribe = make_transcriber(args.wake, args.asr_profile)

    try:
        if args.ptt:
            print("Hazır (bas-konuş). Enter -> konuş -> Enter.")

            def confirm_ptt(question):
                speaker.say(question)
                input("  [Enter] cevabını söyle (evet / hayır)...")
                print("  ● Kayıt... (bitince Enter)")
                return parse_answer(transcribe(record_push_to_talk())) or "no"
            while True:
                input("\n[Enter] konuşmaya başla...")
                say_events(ecu, speaker.say)
                print("  ● Kayıt... (bitince Enter)")
                handle(ecu, transcribe(record_push_to_talk()),
                       confirm=None if args.no_confirm else confirm_ptt, speak=speaker.say)
        else:
            from audio_listener import WakeGate
            gate = WakeGate([args.wake])
            listener = make_listener(transcribe, args.asr_profile)
            speaker.listener = listener                 # konusurken ana hatti durdur (hizli yol dinler)
            fast = make_fast_path(listener, ecu, args.wake, args.asr_profile, speaker)
            utt = listener.utterances(idle=True)        # konusma yokken None verir (zaman asimi icin)

            confirm_voice = make_voice_confirm(utt, transcribe, speaker.say, timing=lambda: listener.last_timing,
                                               fast=fast)
            print(f"Hazır (sürekli dinleme{', Vosk hızlı yol' if fast else ''}). Komutlar '{args.wake}' ile başlar: "
                  f"'{args.wake.capitalize()}, kırmızı kasayı depoya taşı'. 'Dur' her zaman geçer.")
            for audio in utt:
                if audio is None:
                    say_fast_stops(fast, speaker.say)
                    say_events(ecu, speaker.say)
                    continue
                print("\n  ▶ konuşma algılandı")
                process_utterance(ecu, audio, listener.last_timing, transcribe, gate, fast,
                                  confirm=None if args.no_confirm else confirm_voice, speak=speaker.say,
                                  beep=speaker.beep, source="mic")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        ecu.close()
        LAT.close()


if __name__ == "__main__":
    main()
