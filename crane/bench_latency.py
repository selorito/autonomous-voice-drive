"""
Gecikme + dogruluk benchmark'i: tests/audio/*.wav dosyalarini GERCEK ZAMANLI hizda dinleyiciye besler
(mikrofon gibi) ve voice_crane'in gercek kod yolunu calistirir: VAD -> Segmenter -> Whisper -> handle() -> CAN.
Her optimizasyon ayni veriyle olculur.

    python3 crane/bench_latency.py --latency-log out.csv                 # sahte vinc (sanal CAN), Gazebo gerekmez
    python3 crane/bench_latency.py --can --latency-log out.csv           # gercek vcan0 + start_demo.sh zinciri
    python3 crane/bench_latency.py --profile fast --load 6               # 6 cekirdek mesgul (Gazebo benzetimi)
    python3 report.py out.csv

Sahte vinc: CRANE_CMD'ye hemen ACK OK + STATUS BUSY doner -> ack/motion sutunlari sadece yazilim gecikmesi.
Gercek vinc gecikmesi icin --can (Gazebo acik, vinc IDLE). --can ile kaldirma komutlari GERCEKTEN calisir.
Onay sorusu sorulmaz (--no-confirm gibi); "answer" satirlari parse_answer() ile olculur.
"""
import argparse
import csv
import multiprocessing
import os
import sys
import threading
import time
import wave

import numpy as np

CRANE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(CRANE_DIR)
sys.path[:0] = [CRANE_DIR, REPO_DIR]

import can                                                       # noqa: E402
import voice_crane as vc                                         # noqa: E402
from audio_listener import SR, FileStream, WakeGate   # noqa: E402
from crane_commands import parse_answer                         # noqa: E402
from latency import LatencyLog                                   # noqa: E402
from report import latency_report                                # noqa: E402

MOTION = {"MOVE", "PICK", "PLACE", "HOME"}


def load_wav(path):
    with wave.open(path) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1, f"{path}: 16 kHz mono olmali"
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


class FakeCrane:
    """Sanal CAN'de vinc ECU taklidi: CRANE_CMD -> ACK OK + BUSY, 0.3 sn sonra IDLE; ESTOP -> STOPPED."""

    def __init__(self, db, channel):
        self.db = db
        self.bus = can.Bus(interface="virtual", channel=channel)
        self.notifier = can.Notifier(self.bus, [self.on_frame])

    def send(self, name, data):
        m = self.db.get_message_by_name(name)
        self.bus.send(can.Message(arbitration_id=m.frame_id, data=m.encode(data), is_extended_id=False))

    def status(self, state):
        self.send("CRANE_STATUS", {"State": state, "TasksLeft": 0, "AttachedLoad": "NONE", "StopReason": "NONE"})

    def on_frame(self, frame):
        name = self.db.get_message_by_frame_id(frame.arbitration_id).name
        if name == "CRANE_CMD":
            d = self.db.decode_message(frame.arbitration_id, frame.data)
            self.send("CRANE_ACK", {"Counter": d["Counter"], "Result": "OK"})
            self.status("BUSY")
            threading.Timer(0.3, self.status, ("IDLE",)).start()
        elif name == "ESTOP":
            self.status("STOPPED")

    def close(self):
        self.notifier.stop()
        self.bus.shutdown()


def burn():
    while True:
        pass


def run_file(path, row, listener, transcribe, ecu, sent, fast=None):
    """Bir dosyayi isler. Doner: (sonuc, duyulanlar). sonuc: CAN'e giden son komut | ARMED | NONE | yes/no/stop."""
    audio = load_wav(path)
    gate = WakeGate(["toros"])
    listener.reset()
    sent.clear()
    outcome, heard, armed = None, [], False
    for utt in listener.utterances(stream=FileStream(listener, audio)):
        timing = dict(listener.last_timing)
        if row["kind"] == "answer":                    # onay cevabi: make_voice_confirm ile ayni sira
            vc.LAT.begin(timing, source=row["file"], expected=row["expected"], audio_sec=round(len(utt) / SR, 2))
            v = vc.vosk_for(fast, timing)
            ans = parse_answer(v["text"]) if v and v["conf"] >= vc.QUICK_CONF and v["complete"] else None
            text = v["text"] if ans else transcribe(utt)
            ans = ans or parse_answer(text)
            vc.LAT.mark("t_parse")
            vc.LAT.set(status="answer", cmd=ans or "NONE", text=text, vosk=v["text"] if v else "")
            heard.append(text)
            outcome = outcome or ans
        else:
            vc.process_utterance(ecu, utt, timing, transcribe, gate, fast, confirm=None, speak=lambda t: None,
                                 beep=lambda: None, source=row["file"], expected=row["expected"])
            heard.append(vc.LAT.get("text") or f"[vosk] {vc.LAT.get('vosk')}")
            armed = time.monotonic() < gate.armed_until
        vc.LAT.end(wait_motion=True)
    if row["kind"] == "answer":
        return outcome or "NONE", heard
    if sent:
        return sent[-1], heard
    return ("ARMED" if armed else "NONE"), heard


def judge(kind, expected, got):
    """Doner: (dogru_mu, yanlis_eylem_mi, kacan_stop_mu)."""
    if kind == "answer":
        return got == expected, got == "yes" and expected != "yes", expected == "stop" and got != "stop"
    head = got.split()[0]
    false_action = head in MOTION and got != expected
    return got == expected, false_action, expected == "ESTOP" and got != "ESTOP"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=os.path.join(REPO_DIR, "tests", "audio", "manifest.csv"))
    ap.add_argument("--profile", default=vc.ASR_PROFILE, choices=sorted(vc.ASR_PROFILES))
    ap.add_argument("--latency-log", metavar="CSV", default="latency_bench.csv")
    ap.add_argument("--can", action="store_true", help="gercek CAN hatti (vcan0) ve vinc zinciri")
    ap.add_argument("--load", type=int, default=0, help="N cekirdegi mesgul et (Gazebo yokken CPU yuku benzetimi)")
    ap.add_argument("--only", default="", help="sadece adinda bu metin gecen dosyalar")
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()

    rows = [r for r in csv.DictReader(open(args.manifest, encoding="utf-8")) if args.only in r["file"]]
    audio_dir = os.path.dirname(args.manifest)
    burners = [multiprocessing.Process(target=burn, daemon=True) for _ in range(args.load)]
    for b in burners:
        b.start()

    fake = None
    if args.can:
        ecu = vc.VoiceECU()
    else:
        ecu = vc.VoiceECU(bus=can.Bus(interface="virtual", channel="bench"))
        fake = FakeCrane(ecu.db, "bench")
    sent = []
    execute = ecu.execute

    def recording_execute(result, **kw):
        sent.append(" ".join(str(v) for v in (result["cmd"], result.get("load"), result.get("area")) if v))
        return execute(result, **kw)
    ecu.execute = recording_execute

    vc.LAT = LatencyLog(args.latency_log)
    prof = vc.ASR_PROFILES[args.profile]
    print(f"Profil: {args.profile} {prof}  | CPU yükü: {args.load} çekirdek | CAN: {'vcan0' if args.can else 'sanal'}")
    transcribe = vc.make_transcriber("toros", args.profile, verbose=bool(os.environ.get("BENCH_VERBOSE")))
    listener = vc.make_listener(transcribe, args.profile)
    fast = vc.make_fast_path(listener, ecu, "toros", args.profile)

    n_ok = n_false = n_missed = n = 0
    try:
        for _ in range(args.repeat):
            for row in rows:
                got, heard = run_file(os.path.join(audio_dir, row["file"]), row, listener, transcribe, ecu, sent, fast)
                ok, false_action, missed = judge(row["kind"], row["expected"], got)
                n += 1
                n_ok += ok
                n_false += false_action
                n_missed += missed
                flag = "✓" if ok else ("✗ YANLIŞ EYLEM" if false_action else ("✗ KAÇAN STOP" if missed else "✗"))
                print(f"{flag:<15} {row['file']:<34} beklenen {row['expected']:<24} sonuç {got:<24} | "
                      + " / ".join(heard))
                if args.can and got.split()[0] in MOTION:
                    print("   (--can: vinç bitirsin diye bekleniyor)")
                    while ecu.last_status and ecu.last_status[0] == "BUSY":
                        time.sleep(0.2)
    finally:
        vc.LAT.close()
        ecu.close()
        if fake:
            fake.close()
        for b in burners:
            b.terminate()

    print(f"\nDoğruluk: {n_ok}/{n}   Yanlış eylem: {n_false}   Kaçan STOP: {n_missed}")
    print(f"Gecikme (ms, konuşma sonundan itibaren) -> {args.latency_log}")
    latency_report([{k: str(v) for k, v in r.items()} for r in vc.LAT.rows])


if __name__ == "__main__":
    main()
