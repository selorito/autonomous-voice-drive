"""
Ortak dinleme modulu: SUREKLI mikrofon -> Silero VAD -> konusma parcalari -> (Whisper) -> wake word kapisi.
Hem TurtleBot kumandasi (voice_node.py, ROS) hem vinc kumandasi (crane/voice_crane.py, CAN) kullanir.

    listener = SpeechListener()
    for audio in listener.utterances():       # her biri: bir konusmanin 16 kHz float32 sesi
        text = whisper(audio)
        ok, komut = gate.check(text, is_stop=...)

Silero VAD modeli faster-whisper'in icinde geliyor (ek kurulum yok). 32 ms'lik parcalarla calisir,
LSTM durumu (h, c) parcalar arasinda tasinir -> gercek zamanli.
"""
import os
import queue
import re
import time
from collections import deque

import numpy as np
from rapidfuzz import fuzz

SR = 16000
CHUNK = 512                      # 32 ms (Silero 16 kHz'de 512 ornek ister)
CONTEXT = 64                     # her parcanin onune onceki parcanin son 64 ornegi eklenir


def _vad_model_path():
    import faster_whisper
    assets = os.path.join(os.path.dirname(faster_whisper.__file__), "assets")
    onnx = [f for f in os.listdir(assets) if f.startswith("silero") and f.endswith(".onnx")]
    if not onnx:
        raise FileNotFoundError(f"Silero VAD modeli bulunamadi: {assets}")
    return os.path.join(assets, sorted(onnx)[-1])


class StreamingVAD:
    """Parca parca calisan Silero VAD. Her 512 ornekte bir konusma olasiligi (0..1) dondurur."""

    def __init__(self):
        import onnxruntime
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self.session = onnxruntime.InferenceSession(_vad_model_path(), providers=["CPUExecutionProvider"],
                                                    sess_options=opts)
        self.reset()

    def reset(self):
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros(CONTEXT, dtype=np.float32)

    def __call__(self, chunk):
        x = np.concatenate([self.context, chunk.astype(np.float32)])[None, :]
        prob, self.h, self.c = self.session.run(None, {"input": x, "h": self.h, "c": self.c})
        self.context = chunk[-CONTEXT:].astype(np.float32)
        return float(np.asarray(prob).reshape(-1)[0])


class LevelGate:
    """Arka plan seviyesine gore konusma kapisi. Silero insan sesini seviyeden bagimsiz 'konusma' sayar: arkada
    surekli konusan insanlar (ugultu) varsa VAD hic dusmez ve konusma ancak max_speech_s'de kesilir. Kapi: son
    window_s'nin pct. yuzdelik RMS'i arka plan; bundan gate_db yukarida olmayan parca icin VAD olasiligi 0 sayilir.
    Kapi SADECE arka plan da konusmaya benziyorsa (pencerenin pct. yuzdelik VAD olasiligi >= active_p) devrededir:
    sessiz ortamda ve motor gurultusunde kapali (olcum: acik kalinca motor 10 dB'de erkek sesinin kisa "Dur!"u
    kayboluyordu). Olcum (tests/audio, 205 dosya): ugultu 20/10 dB'de dogru segment 42 -> 180, 1 -> 172."""

    def __init__(self, gate_db=4.0, window_s=4.0, pct=30, active_p=0.3):
        n = int(window_s * SR / CHUNK)
        self.levels, self.probs = deque(maxlen=n), deque(maxlen=n)
        self.k, self.pct, self.active_p = 10 ** (gate_db / 20), pct, active_p

    def __call__(self, chunk, p):
        rms = float(np.sqrt(np.mean(np.square(chunk)))) + 1e-9
        self.levels.append(rms)
        self.probs.append(p)
        if len(self.levels) < 15 or np.percentile(self.probs, self.pct) < self.active_p:
            return p
        return p if rms >= np.percentile(self.levels, self.pct) * self.k else 0.0


class Segmenter:
    """VAD olasiliklarindan konusma baslangic/bitisini bulur (histerezisli durum makinesi).

    threshold     : konusma basladi esigi
    neg_threshold : konusma bitti esigi (daha dusuk -> kelime aralarindaki kisa dususlerde kesmez)
    min_silence_ms: bu kadar sessizlik -> konusma bitti
    min_speech_ms : bundan kisa sesler (oksuruk, tik) atilir. 150: kisa "Dur!" (erkek sesi ~190 ms) 250'de atiliyordu
    pre_roll_ms   : baslangictan once tutulan ses (ilk hece kesilmesin)
    max_speech_s  : bundan uzun konusma zorla kesilir
    early_silence_ms: bu kadar sessizlikte on_early(ses) cagrilir (spekulatif ASR). Konusma min_silence'a kadar
                    yeniden baslamazsa teslim edilen ses on_early'ye verilenle AYNIDIR (last_timing["early"] = True).
    """

    def __init__(self, threshold=0.5, neg_threshold=0.35, min_silence_ms=600, min_speech_ms=150,
                 pre_roll_ms=300, max_speech_s=8.0, early_silence_ms=None, level_gate=True):
        ms = 1000 * CHUNK / SR
        self.threshold, self.neg_threshold = threshold, neg_threshold
        self.min_silence = int(min_silence_ms / ms)
        self.early = int(early_silence_ms / ms) if early_silence_ms else None
        self.on_early = None
        self.min_speech = int(min_speech_ms / ms)
        self.max_chunks = int(max_speech_s * 1000 / ms)
        self.pre_roll = deque(maxlen=int(pre_roll_ms / ms))
        self.vad = StreamingVAD()
        self.gate = LevelGate() if level_gate else (lambda chunk, p: p)
        self.last_timing = {}            # son teslim edilen konusmanin zaman damgalari (gecikme olcumu)
        self._reset()

    def _reset(self):
        self.speaking = False
        self.buf = []
        self.speech_chunks = 0
        self.silence = 0
        self.t_start = self.t_last_speech = None
        self.early_sent = False

    def push(self, chunk, t=None):
        """Bir 512'lik parca ver. Bir konusma bittiyse sesini dondurur, yoksa None.
        t: parcanin geldigi an (time.monotonic). Konusma teslim edilince self.last_timing dolar:
        t_speech_end = son konusmali parcanin geldigi an, t_segment = konusmanin teslim edildigi an."""
        t = time.monotonic() if t is None else t
        p = self.gate(chunk, self.vad(chunk))
        if not self.speaking:
            self.pre_roll.append(chunk)
            if p >= self.threshold:
                self.speaking = True
                self.buf = list(self.pre_roll)
                self.pre_roll.clear()
                self.speech_chunks, self.silence = 1, 0
                self.t_start = self.t_last_speech = t
            return None

        self.buf.append(chunk)
        if p >= self.neg_threshold:
            self.speech_chunks += 1
            self.silence = 0
            self.t_last_speech = t
            self.early_sent = False              # konusma devam etti: spekulatif sonuc gecersiz
        else:
            self.silence += 1
            if (self.on_early and self.silence == self.early and self.speech_chunks >= self.min_speech
                    and self.silence < self.min_silence):
                self.on_early(self._trimmed())
                self.early_sent = True

        ended = self.silence >= self.min_silence
        too_long = len(self.buf) >= self.max_chunks
        if not (ended or too_long):
            return None
        audio = self._trimmed()
        keep = self.speech_chunks >= self.min_speech
        if keep:
            self.last_timing = {"t_speech_start": self.t_start, "t_speech_end": self.t_last_speech,
                                "t_segment": time.monotonic(), "early": self.early_sent and not too_long}
        self._reset()
        return audio if keep else None

    def _trimmed(self):
        return np.concatenate(self.buf[: len(self.buf) - max(0, self.silence - 3)])   # sondaki sessizligi kirp


class SpeechListener:
    """Mikrofonu surekli dinler, her konusmayi ayri bir ses parcasi olarak verir."""

    def __init__(self, **segmenter_kwargs):
        self.segmenter = Segmenter(**segmenter_kwargs)
        self.q = queue.Queue()
        self.paused = False
        self.taps = []                   # ek kuyruklar (orn. Vosk hizli yolu): paused iken de ses alirlar (barge-in)

    def _callback(self, indata, frames, t, status):
        item = (indata[:, 0].copy(), t if isinstance(t, float) else time.monotonic())   # FileStream: sesin zamani
        for tap in self.taps:
            tap.put(item)
        if not self.paused:
            self.q.put(item)

    @property
    def last_timing(self):
        """Son verilen konusmanin zaman damgalari: t_speech_start, t_speech_end, t_segment."""
        return self.segmenter.last_timing

    def utterances(self, idle=False, stream=None):
        """Konusmalari verir. idle=True ise konusma yokken ~0.1 sn'de bir None verir
        (cagiran taraf zaman asimi kontrol edebilsin, orn. onay beklerken).
        stream: mikrofon yerine baska kaynak (orn. FileStream); bitince (stream.done) uretec de biter."""
        if stream is None:
            import sounddevice as sd
            stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=CHUNK,
                                    callback=self._callback)
        with stream:
            while True:
                try:
                    chunk, t = self.q.get(timeout=0.1)
                except queue.Empty:
                    if getattr(stream, "done", False):
                        return
                    if idle:
                        yield None
                    continue
                if len(chunk) != CHUNK:
                    continue
                audio = self.segmenter.push(chunk, t)
                if audio is not None:
                    yield audio

    def drain(self):
        """Isleme sirasinda biriken sesi at (orn. sistemin kendi sesli cevabi duyulmasin)."""
        while not self.q.empty():
            self.q.get_nowait()

    def reset(self):
        """Yarim kalmis konusmayi ve VAD durumunu sifirla (sistem konustuktan sonra)."""
        self.drain()
        self.segmenter._reset()
        self.segmenter.pre_roll.clear()
        self.segmenter.vad.reset()
        self.segmenter.last_timing = {}


class FileStream:
    """Mikrofon yerine ses dizisi: parcalari GERCEK ZAMANLI hizda (32 ms'de bir) listener'a verir.
    Gecikme olcumu icin: tum zincir (VAD, Whisper, parse, CAN) gercek mikrofondaki gibi calisir.

        listener = SpeechListener()
        for audio in listener.utterances(stream=FileStream(listener, wav_16k)): ...
    """

    def __init__(self, listener, audio, realtime=True):
        self.listener, self.audio, self.realtime = listener, audio.astype(np.float32), realtime
        self.done = False
        self._stop = False

    def _run(self):
        t0 = time.monotonic()
        for i in range(len(self.audio) // CHUNK):
            if self._stop:
                break
            t = t0 + (i + 1) * CHUNK / SR          # parca, sonu "kaydedildigi" anda gelir
            if self.realtime:
                time.sleep(max(0.0, t - time.monotonic()))
            # gercek zamanli degilse de zaman damgasi sesin kendi zamani: konusma sonu/kapsama kontrolleri dogru kalsin
            self.listener._callback(self.audio[i * CHUNK:(i + 1) * CHUNK, None], CHUNK, t, None)
        self.done = True

    def __enter__(self):
        import threading
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self._stop = True
        self.thread.join()


def utterances_from_array(audio, **segmenter_kwargs):
    """Test icin: bir ses dosyasini mikrofondan geliyormus gibi parca parca isler.
    Doner: [(baslangic_sn, bitis_sn, ses), ...]"""
    seg = Segmenter(**segmenter_kwargs)
    out, n = [], len(audio) // CHUNK
    for i in range(n):
        a = seg.push(audio[i * CHUNK:(i + 1) * CHUNK])
        if a is not None:
            end = (i + 1) * CHUNK / SR
            out.append((end - len(a) / SR, end, a))
    return out


# ---------------- Wake word kapisi ----------------

def _norm(text):
    text = text.replace("İ", "i").replace("I", "ı").lower()
    return re.sub(r"[^\w\s]", " ", text).split()


class WakeGate:
    """Komut sadece wake word ile baslarsa gecer: "toros, kırmızı kasayı depoya taşı".

    - "dur" (is_stop=True) wake word ARANMADAN gecer: acil durdurma her zaman dinlenir.
    - Sadece wake word soylenirse ("vinç") ARM_SEC saniye boyunca sonraki cumle wake word'suz kabul edilir.
    - Wake word ilk 3 kelime icinde aranir ("tamam vinç ..."), ekleri tolere edilir ("vince", "robotum").
    """
    ARM_SEC = 6.0
    SEARCH_WORDS = 3

    YUMUSAMA = {"k": "ğ", "ç": "c", "t": "d", "p": "b"}     # vinç -> vince, robot -> robodu

    def __init__(self, wake_words, esik=80):
        self.wake = []
        for w in (w.lower() for w in wake_words):
            self.wake.append(w)
            if w[-1] in self.YUMUSAMA:
                self.wake.append(w[:-1] + self.YUMUSAMA[w[-1]])
        self.esik = esik
        self.armed_until = 0.0

    def _wake_index(self, words):
        for i, w in enumerate(words[: self.SEARCH_WORDS]):
            for ww in self.wake:
                if len(ww) <= len(w) <= len(ww) + 3 and fuzz.ratio(ww, w[:len(ww)]) >= self.esik:
                    return i
        return None

    def peek(self, text, is_stop=False, now=None):
        """check() ile ayni sonuc ama kapinin durumunu DEGISTIRMEZ (iki taniyicinin metnini karsilastirmak icin)."""
        now = time.monotonic() if now is None else now
        if is_stop:
            return "stop", text
        words = _norm(text)
        i = self._wake_index(words)
        if i is not None:
            rest = " ".join(words[i + 1:])
            return ("ok", rest) if rest else ("armed", "")
        if now < self.armed_until:
            return "ok", " ".join(words)
        return "no_wake", ""

    def commit(self, status, now=None):
        """peek() sonucunu uygula: 'armed' ise ARM_SEC sn kur, 'ok'/'stop' ise kapat."""
        now = time.monotonic() if now is None else now
        if status == "armed":
            self.armed_until = now + self.ARM_SEC
        elif status in ("ok", "stop"):
            self.armed_until = 0.0

    def check(self, text, is_stop=False, now=None):
        """Doner: (durum, komut_metni). durum: 'ok' | 'armed' | 'stop' | 'no_wake'."""
        status, rest = self.peek(text, is_stop, now)
        self.commit(status, now)
        return status, rest
