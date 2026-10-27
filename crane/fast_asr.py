"""
Hizli yol: Vosk (vosk-model-small-tr) + kisitli sozluk. Whisper'in yaninda calisir.

Whisper her sesi 30 sn'ye tamamladigi icin "dur" bile ~1 sn surer. Vosk akis halinde calisir; konusma bitince
FinalResult() ~10-15 ms'de tam sonucu verir. Vosk'un kendi endpoint'i ve kismi sonuclari ~1 sn gecikmeli
oldugu icin bitis anini Silero VAD (STOP_SILENCE_MS sessizlik) belirler.

    FastPath  : ayri thread. Her 32 ms parca -> Silero + Vosk. Sessizlikte Vosk'u bitirir; sonucta guvenli
                bir "dur" varsa on_stop() HEMEN cagrilir (ana dongu Whisper ya da TTS'te bloklu olsa bile).
                Vinc konusurken de dinler (barge-in); kendi sesinde "dur" geciyorsa STOP'u yok sayar.
    vocabulary: sozluk sites.yaml + crane_commands + wake word'den uretilir (ekli halleriyle), elle liste yok.

Kurulum (bir kez):
    pip install vosk
    mkdir -p models && cd models && wget https://alphacephei.com/vosk/models/vosk-model-small-tr-0.3.zip \\
        && unzip vosk-model-small-tr-0.3.zip && rm vosk-model-small-tr-0.3.zip
"""
import json
import os
import queue
import threading
import time
from collections import deque

import numpy as np

import crane_commands as cc

CRANE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(CRANE_DIR)
MODEL_DIR = os.environ.get("VOSK_MODEL", os.path.join(REPO_DIR, "models", "vosk-model-small-tr-0.3"))
SR = 16000
STOP_SILENCE_MS = 160            # bu kadar sessizlikte Vosk sonucu alinir (STOP karari burada)
STOP_CONF = 0.6                  # "dur" icin kelime guveni esigi (olcum: erkek sesi "dur dur dur" 0.45-0.76)
STOP_CONF_TTS = 0.95             # vinc konusurken (yanki riski) daha siki
KEEP_SEC = 30.0                  # sonuclar bu kadar sure tutulur
COVER_SEC = 0.25                 # Vosk'un son kelimesi konusma sonundan en fazla bu kadar once bitmeli

# ---------------- Sozluk (Turkce ek uretimi) ----------------
# Tuzak kelimeler: kisitli sozluk sesi en yakin kelimeye zorlar. "Durum raporu ver" sozlukte yokken "durun"
# (STOP) duyuluyordu (olcum: 3/3 yanlis STOP). "dur" ile baslayan siradan kelimeler sozlukte olunca Vosk onlari secer.
# Elle liste kuralina bilincli istisna: modelin sozlugu disaridan okunamiyor, bu kelimeler komut degil.
TUZAK = {"durum", "durumu", "durumda", "durak", "durağa", "duruş", "durdu"}
UNLU = "aeıioöuü"
KALIN = "aıou"
SERT = "fstkçşhp"                # fıstıkçı şahap: -dan/-tan, -da/-ta
DORTLU = {"a": "ı", "ı": "ı", "o": "u", "u": "u", "e": "i", "i": "i", "ö": "ü", "ü": "ü"}


def _son_unlu(w):
    return next((c for c in reversed(w) if c in UNLU), "e")


def ekli_haller(w):
    """kasa -> kasa, kasayı, kasaya, kasadan, kasada, ... ; blok -> bloğu, bloğa, bloktan ...
    Belirtme (-ı), yonelme (-a), ayrilma (-dan), bulunma (-da); unlu uyumu + unsuz yumusamasi."""
    v = _son_unlu(w)
    iki, dort = ("a" if v in KALIN else "e"), DORTLU[v]
    out = {w}
    if w[-1] in UNLU:
        out |= {w + "y" + dort, w + "y" + iki, w + "n" + iki, w + "n" + dort}   # depoyu, depoya, alanına (alanı+na)
    else:
        govdeler = {w} | ({w[:-1] + cc.YUMUSAMA[w[-1]]} if w[-1] in cc.YUMUSAMA else set())
        for g in govdeler:
            out |= {g + dort, g + iki}
    d = "t" if w[-1] in SERT else "d"
    out |= {w + d + iki + "n", w + d + iki}
    if w[-1] in UNLU:
        out |= {w + "nd" + iki + "n", w + "nd" + iki}                           # alanından
    return out


def yonelme(isim):
    """'depo' -> 'depoya', 'stok alanı' -> 'stok alanına' (kisa onay sorusu icin)."""
    *bas, son = isim.split()
    v = _son_unlu(son)
    iki = "a" if v in KALIN else "e"
    if son[-1] in UNLU:
        son += ("n" if son.endswith(("ı", "i", "u", "ü")) and bas else "y") + iki
    else:
        son += iki
    return " ".join(bas + [son])


def vocabulary(wake="toros"):
    """Vosk sozlugu: wake, dur ailesi, evet/hayir, fiiller (olumsuzlar dahil), yuk/alan adlari + ekleri, [unk]."""
    words = set()
    for w in [wake.lower()] + ([wake[:-1] + cc.YUMUSAMA[wake[-1]]] if wake[-1] in cc.YUMUSAMA else []):
        words |= ekli_haller(w) if w == wake.lower() else {w}
    words |= cc.STOP | cc.TASI | cc.KOY | cc.AL | cc.TOPLA | cc.OLUMSUZ | cc.EVET | cc.HAYIR
    words |= TUZAK
    for table in (cc.LOADS, cc.AREAS):
        for names in table.values():
            for name in names:
                words |= set(name[:-1])
                words |= ekli_haller(name[-1])
    return sorted(w for w in words if w.isalpha())


def filter_vocabulary(model, words):
    """Modelin sozlugunde olmayan kelimeleri ayiklar (Vosk bunlari sessizce yok sayar).
    Doner: (kullanilan, eksik). Vosk uyarilari C++ stderr'ine yazdigi icin fd 2 gecici olarak yakalanir."""
    import tempfile
    import vosk
    vosk.SetLogLevel(0)
    with tempfile.TemporaryFile(mode="w+b") as tmp:
        saved = os.dup(2)
        os.dup2(tmp.fileno(), 2)
        try:
            vosk.KaldiRecognizer(model, SR, json.dumps(words + ["[unk]"], ensure_ascii=False))
        finally:
            os.dup2(saved, 2)
            os.close(saved)
            vosk.SetLogLevel(-1)
        tmp.seek(0)
        log = tmp.read().decode("utf-8", "replace")
    missing = {line.rsplit("'", 2)[-2] for line in log.splitlines() if "missing in vocabulary" in line}
    return [w for w in words if w not in missing], sorted(missing)


class Vosk:
    """Kisitli sozluklu Vosk tanıyıcı. feed(parca) / flush() -> {"text", "words": [(kelime, guven, bas, son)]}"""

    def __init__(self, wake="toros", model_dir=MODEL_DIR, verbose=True):
        import vosk
        if not os.path.isdir(model_dir):
            raise FileNotFoundError(f"Vosk modeli yok: {model_dir} (kurulum: crane/fast_asr.py basindaki komutlar)")
        vosk.SetLogLevel(-1)
        self.model = vosk.Model(model_dir)
        self.words, self.missing = filter_vocabulary(self.model, vocabulary(wake))
        if verbose:
            print(f"Vosk sözlüğü: {len(self.words)} kelime"
                  + (f" (modelde olmayan {len(self.missing)}: {' '.join(self.missing[:12])}...)" if self.missing else ""))
        self.rec = vosk.KaldiRecognizer(self.model, SR, json.dumps(self.words + ["[unk]"], ensure_ascii=False))
        self.rec.SetWords(True)

    def feed(self, chunk):
        pcm = (np.clip(chunk, -1, 1) * 32767).astype(np.int16).tobytes()
        if self.rec.AcceptWaveform(pcm):     # Vosk'un kendi endpoint'i: sonucu kaybetme
            return self._parse(self.rec.Result())
        return None

    def flush(self):
        return self._parse(self.rec.FinalResult())

    @staticmethod
    def _parse(raw):
        d = json.loads(raw)
        words = [(w["word"], float(w["conf"]), float(w["start"]), float(w["end"])) for w in d.get("result", [])]
        return {"text": " ".join(w[0] for w in words if w[0] != "[unk]"), "words": words}


def is_stop_word(w):
    return w in cc.STOP


def says_stop(text):
    """Cumlede 'dur' ailesinden bir kelime (ekli halleri dahil: durduruldu) geciyor mu?"""
    return any(w.startswith(tuple(cc.STOP)) for w in cc.normalize(text).split())


class FastPath(threading.Thread):
    """Ayri thread: mikrofon parcalari -> Silero + Vosk. Ana donguden bagimsiz STOP ve Vosk sonuclari.

    on_stop(event)  : guvenli "dur" duyulunca HEMEN cagrilir (event: t_speech_end, t_detect, text, conf)
    self_speech()   : vinc su an konusuyor mu? -> (konusuyor_mu, cumlede_dur_geciyor_mu)
    results_between(t0, t1): ana segmenter'in konusmasina dusen Vosk sonuclari (birlesik metin, en dusuk guven)
    """

    def __init__(self, listener, vosk_asr, on_stop, self_speech=lambda: (False, False)):
        super().__init__(daemon=True)
        from audio_listener import CHUNK, LevelGate, StreamingVAD
        self.q = queue.Queue()
        listener.taps.append(self.q)
        self.vosk, self.on_stop, self.self_speech = vosk_asr, on_stop, self_speech
        self.vad = StreamingVAD()
        self.gate = LevelGate()
        self.chunk_sec = CHUNK / SR
        self.stop_chunks = int(STOP_SILENCE_MS / 1000 / self.chunk_sec)
        self.results = deque()           # (t_bas, t_son, sonuc)
        self.stops = deque()             # gonderilmis hizli ESTOP'lar
        self.cv = threading.Condition()
        self.t_fed = 0.0                 # en son islenen parcanin zamani
        self.samples = 0                 # Vosk'a verilen toplam ornek (kelime zamani -> monotonic)
        self.marks = deque(maxlen=int(KEEP_SEC / self.chunk_sec))   # (ornek_sayaci, parca_zamani)
        self.speaking, self.silence, self.t_last_speech = False, 0, None
        self.during_tts = False          # bu sonucun penceresinde vinc konustu mu
        self.tts_had_stop = False        # ... ve konustugu cumlede "dur" gecti mi (yanki)

    def _word_time(self, sec):
        """Vosk'un akis icindeki saniyesi -> time.monotonic()"""
        target = sec * SR
        for n, t in reversed(self.marks):
            if n <= target:
                return t + (target - n) / SR
        return self.marks[0][1] if self.marks else time.monotonic()

    def run(self):
        while True:
            chunk, t = self.q.get()
            speaking_tts, tts_has_stop = self.self_speech()
            self.during_tts = self.during_tts or speaking_tts
            self.tts_had_stop = self.tts_had_stop or tts_has_stop
            p = self.gate(chunk, self.vad(chunk))
            self.marks.append((self.samples, t - self.chunk_sec))
            self.samples += len(chunk)
            res = self.vosk.feed(chunk)
            if p >= 0.5 or (self.speaking and p >= 0.35):
                self.speaking, self.silence, self.t_last_speech = True, 0, t
            elif self.speaking:
                self.silence += 1
                if self.silence >= self.stop_chunks:
                    self.speaking = False
                    res = self._merge(res, self.vosk.flush())
            if res and res["words"]:
                self._handle(res, t, self.tts_had_stop)
            if res is not None or not self.speaking:
                self.during_tts = speaking_tts
                self.tts_had_stop = tts_has_stop
            with self.cv:
                self.t_fed = t
                self.cv.notify_all()

    @staticmethod
    def _merge(a, b):
        if not a:
            return b
        return {"text": " ".join(x for x in (a["text"], b["text"]) if x), "words": a["words"] + b["words"]}

    def _handle(self, res, t_detect, tts_has_stop):
        words = [(w, c, self._word_time(s), self._word_time(e)) for w, c, s, e in res["words"]]
        item = {"text": res["text"], "words": words, "t_start": words[0][2], "t_end": words[-1][3],
                "conf": min(c for w, c, _, _ in words if w != "[unk]") if res["text"] else 0.0,
                "t_detect": t_detect, "tts": self.during_tts}
        with self.cv:
            self.results.append(item)
            while self.results and t_detect - self.results[0]["t_detect"] > KEEP_SEC:
                self.results.popleft()
        thr = STOP_CONF_TTS if item["tts"] else STOP_CONF
        stop = [c for w, c, _, _ in words if is_stop_word(w) and c >= thr]
        if not stop:
            return
        if item["tts"] and tts_has_stop:
            print(f"  · vinç kendi sesinde 'dur' söyledi -> STOP yok sayıldı ('{item['text']}')")
            return
        event = {"t_speech_end": item["t_end"], "t_detect": t_detect, "text": item["text"], "conf": max(stop)}
        self.stops.append(event)
        self.on_stop(event)

    def results_between(self, t0, t1, wait=0.4):
        """[t0, t1] araligina dusen Vosk sonuclari. Hizli yol t1'i henuz islemediyse en fazla `wait` sn bekler.
        Doner: {"text", "conf", "words", "complete"} ya da None. complete: Vosk konusmanin sonuna kadar her kelimeyi
        sozlukte buldu ([unk] yok, son kelime konusma sonuna yakin). Degilse Vosk'a tek basina guvenilmez."""
        deadline = time.monotonic() + wait
        with self.cv:
            while self.t_fed < t1 + STOP_SILENCE_MS / 1000 + 0.05 and time.monotonic() < deadline:
                self.cv.wait(0.02)
            hits = [r for r in self.results if r["t_end"] >= t0 - 0.1 and r["t_start"] <= t1 + 0.1]
        if not hits:
            return None
        words = [w for r in hits for w in r["words"]]
        confs = [c for w, c, _, _ in words if w != "[unk]"]
        complete = bool(confs) and len(confs) == len(words) and words[-1][3] >= t1 - COVER_SEC
        return {"text": " ".join(r["text"] for r in hits if r["text"]), "conf": min(confs) if confs else 0.0,
                "words": words, "complete": complete}

    def stop_between(self, t0, t1):
        """Bu konusmada hizli yol ESTOP gonderdi mi? Doner: olay ya da None."""
        return next((e for e in self.stops if t0 - 0.1 <= e["t_speech_end"] <= t1 + 0.1), None)
