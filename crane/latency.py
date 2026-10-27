"""
Sesli komut gecikmesi: her konusma icin asama asama zaman damgasi -> CSV.

    t_speech_end  VAD'e gore konusmanin bittigi an (son konusmali 32 ms parca)
    t_segment     Segmenter sessizligi bekleyip konusmayi teslim etti
    t_asr         Whisper sonucu geldi
    t_parse       parse() bitti
    t_can_tx      CAN'e komut yazildi (CRANE_CMD 0x100 ya da ESTOP 0x010)
    t_ack         vincten CRANE_ACK geldi
    t_motion      CAN'de ilk CRANE_STATUS State=BUSY (controller gorevi baslatti; 10 Hz -> +-100 ms)

Onayli akista ayrica: t_confirm_ask (soru okunmaya basladi), t_answer_end (cevabin konusma sonu),
t_answer_asr. Zamanlar time.monotonic(); CSV'de ayrica t_speech_end'e gore ms (d_*) yazilir.
Rapor: python3 report.py out.csv
"""
import csv
import os
import threading
import time

STAGES = ["t_speech_start", "t_speech_end", "t_segment", "t_asr", "t_parse", "t_confirm_ask",
          "t_answer_end", "t_answer_asr", "t_can_tx", "t_ack", "t_motion"]
FIELDS = ["utt", "source", "text", "vosk", "status", "decision", "cmd", "ack", "expected", "audio_sec"] + STAGES + \
         ["d_" + s[2:] for s in STAGES if s not in ("t_speech_start", "t_speech_end")]
MOTION_WAIT = 5.0            # t_motion bu kadar gelmezse kayit eksik yazilir


class LatencyLog:
    def __init__(self, path):
        new = not os.path.exists(path) or os.path.getsize(path) == 0
        self.f = open(path, "a", newline="", encoding="utf-8")
        self.w = csv.DictWriter(self.f, fieldnames=FIELDS)
        if new:
            self.w.writeheader()
        self.rows = []               # bu oturumda yazilan satirlar (rapor icin)
        self.lock = threading.Lock()
        self.cur = None              # su an islenen konusma
        self.n = 0

    def begin(self, timing=None, **fields):
        """Yeni konusma. timing: listener.last_timing (t_speech_start, t_speech_end, t_segment)."""
        with self.lock:
            self._flush()
            self.n += 1
            self.cur = {"utt": self.n, **(timing or {}), **fields}

    def mark(self, stage, t=None, only_first=True):
        with self.lock:
            if self.cur is not None and not (only_first and self.cur.get(stage)):
                self.cur[stage] = time.monotonic() if t is None else t

    def set(self, **fields):
        with self.lock:
            if self.cur is not None:
                self.cur.update(fields)

    def get(self, stage):
        with self.lock:
            return None if self.cur is None else self.cur.get(stage)

    def waiting_motion(self):
        """CAN'e hareket komutu gitti, ACK OK geldi, hareket henuz gorulmedi mi?"""
        c = self.cur
        return bool(c and c.get("ack") == "OK" and not c.get("t_motion"))

    def end(self, wait_motion=False):
        """Kaydi bitir. wait_motion: t_motion gelene kadar (en fazla MOTION_WAIT) bekle."""
        deadline = time.monotonic() + MOTION_WAIT
        while wait_motion and self.waiting_motion() and time.monotonic() < deadline:
            time.sleep(0.02)
        with self.lock:
            self._flush()

    def _flush(self):
        c, self.cur = self.cur, None
        if c is None:
            return
        t0 = c.get("t_speech_end")
        for s in STAGES:
            if s not in ("t_speech_start", "t_speech_end") and t0 and c.get(s):
                c["d_" + s[2:]] = round(1000 * (c[s] - t0))
        row = {k: c.get(k, "") for k in FIELDS}
        self.w.writerow(row)
        self.rows.append(row)
        self.f.flush()

    def close(self):
        self.end()
        self.f.close()


class NullLog:
    """--latency-log verilmezse: hicbir sey yapmaz."""

    def begin(self, timing=None, **fields): pass
    def mark(self, stage, t=None, only_first=True): pass
    def set(self, **fields): pass
    def get(self, stage): return None
    def waiting_motion(self): return False
    def end(self, wait_motion=False): pass
    def close(self): pass
