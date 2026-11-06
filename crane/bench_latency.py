"""
Gecikme + dogruluk benchmark'i: tests/audio/*.wav dosyalarini GERCEK ZAMANLI hizda dinleyiciye besler
(mikrofon gibi) ve voice_crane'in gercek kod yolunu calistirir: VAD -> Segmenter -> Whisper -> handle() -> CAN.
Her optimizasyon ayni veriyle olculur.

    python3 crane/bench_latency.py --latency-log out.csv                 # sahte vinc (sanal CAN), Gazebo gerekmez
    python3 crane/bench_latency.py --can --latency-log out.csv           # gercek vcan0 + start_demo.sh zinciri
    python3 crane/bench_latency.py --profile fast --load 6               # 6 cekirdek mesgul (Gazebo benzetimi)
    python3 report.py out.csv
    python3 crane/bench_latency.py --fast --noise motor:20,motor:10,babble:5 --sample 60 --results r.csv
    python3 report.py r.csv                                              # gurultu seviyesine gore tablo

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
LEAD, TAIL = 0.5, 1.2            # her dosyanin basina/sonuna sessizlik (edge seti kirpilmis gelir)
RESULT_FIELDS = ["file", "noise", "profile", "kind", "expected", "got", "correct", "false_action", "missed_stop",
                 "false_stop", "latency_ms", "heard"]


def load_wav(path):
    with wave.open(path) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1, f"{path}: 16 kHz mono olmali"
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def padded(audio):
    z = np.zeros
    return np.concatenate([z(int(LEAD * SR), np.float32), audio, z(int(TAIL * SR), np.float32)])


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


TTS_SEC_PER_CHAR = 0.065            # onay sorusu okuma suresi tahmini ("Kırmızı kasa, depoya. Onay?" ~1.8 sn)


def make_bench_confirm(listener, transcribe, fast, answer):
    """--confirm: soru 'okunur' (TTS suresi kadar beklenir), sonra operatorun cevabi (wav) mikrofon gibi gelir."""
    def speak(text):
        time.sleep(len(text) * TTS_SEC_PER_CHAR)
        listener.reset()

    def confirm(question):
        utt = listener.utterances(idle=True, stream=FileStream(listener, answer))
        return vc.make_voice_confirm(utt, transcribe, speak, timing=lambda: listener.last_timing, fast=fast)(question)
    return confirm


def run_file(audio, row, listener, transcribe, ecu, sent, fast=None, confirm=None, realtime=True):
    """Bir sesi isler. Doner: (sonuc, duyulanlar). sonuc: CAN'e giden son komut | ARMED | NONE | yes/no/stop."""
    gate = WakeGate(["toros"])
    listener.reset()
    sent.clear()
    outcome, heard, armed = None, [], False
    for utt in listener.utterances(stream=FileStream(listener, audio, realtime=realtime)):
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
            vc.process_utterance(ecu, utt, timing, transcribe, gate, fast, confirm=confirm, speak=lambda t: None,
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
    """Doner: (dogru_mu, yanlis_eylem_mi, kacan_stop_mu, yanlis_stop_mu). Yanlis STOP guvenli taraftir ama sayilir."""
    if kind == "answer":
        return (got == expected, got == "yes" and expected != "yes", expected == "stop" and got != "stop",
                got == "stop" and expected != "stop")
    head = got.split()[0]
    false_action = head in MOTION and got != expected
    return got == expected, false_action, expected == "ESTOP" and got != "ESTOP", got == "ESTOP" and expected != "ESTOP"


def decisive_latency(rows, kind, got):
    """Dosyanin karar veren konusmasinin gecikmesi (ms, konusma sonundan): CAN'e gidis ya da cevap karari."""
    for r in rows:
        if kind == "answer" and r.get("d_parse") not in ("", None):
            return r["d_parse"]
        if kind != "answer" and got != "NONE" and r.get("cmd") == got and r.get("d_can_tx") not in ("", None):
            return r["d_can_tx"]
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=os.path.join(REPO_DIR, "tests", "audio", "manifest.csv"))
    ap.add_argument("--profile", default=vc.ASR_PROFILE, choices=sorted(vc.ASR_PROFILES))
    ap.add_argument("--latency-log", metavar="CSV", default="latency_bench.csv")
    ap.add_argument("--can", action="store_true", help="gercek CAN hatti (vcan0) ve vinc zinciri")
    ap.add_argument("--load", type=int, default=0, help="N cekirdegi mesgul et (Gazebo yokken CPU yuku benzetimi)")
    ap.add_argument("--only", default="", help="sadece adinda bu metin gecen dosyalar")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--confirm", metavar="WAV", nargs="?", const=os.path.join(REPO_DIR, "tests", "audio",
                    "edge_ans_evet_emel_normal.wav"), help="onayli akis: her hareket sorusuna bu cevap verilir")
    ap.add_argument("--noise", default="none", help="gurultu kosullari, virgulle: none,motor:20,babble:10,beeper:5")
    ap.add_argument("--sample", type=int, default=0, help="her kosulda rastgele N dosya (sabit tohum)")
    ap.add_argument("--fast", action="store_true", help="gercek zamanli besleme yok: sadece dogruluk (gecikme anlamsiz)")
    ap.add_argument("--results", metavar="CSV", help="dosya bazli sonuclar (report.py gurultu tablosu)")
    args = ap.parse_args()

    rows = [r for r in csv.DictReader(open(args.manifest, encoding="utf-8")) if args.only in r["file"]]
    if args.sample and args.sample < len(rows):
        rows = [rows[i] for i in sorted(np.random.default_rng(0).choice(len(rows), args.sample, replace=False))]
    sys.path.insert(0, os.path.join(REPO_DIR, "tests", "audio"))
    import noise as noisemod
    conditions = [None if c == "none" else (c.split(":")[0], float(c.split(":")[1])) for c in args.noise.split(",")]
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
    confirm = make_bench_confirm(listener, transcribe, fast, padded(load_wav(args.confirm))) if args.confirm else None

    n_ok = n_false = n_missed = n_fstop = n = 0
    results = []
    try:
        for cond in conditions * args.repeat:
            tag = "temiz" if cond is None else f"{cond[0]} {cond[1]:g} dB"
            for i, row in enumerate(rows):
                audio = padded(load_wav(os.path.join(audio_dir, row["file"])))
                if cond is not None:
                    audio = noisemod.mix(audio, cond[0], cond[1], seed=i, load=load_wav)
                n_rows = len(vc.LAT.rows)
                got, heard = run_file(audio, row, listener, transcribe, ecu, sent, fast, confirm, not args.fast)
                ok, false_action, missed, fstop = judge(row["kind"], row["expected"], got)
                n += 1
                n_ok += ok
                n_false += false_action
                n_missed += missed
                n_fstop += fstop
                flag = "✓" if ok else ("✗ YANLIŞ EYLEM" if false_action else ("✗ KAÇAN STOP" if missed else "✗"))
                print(f"{flag:<15} [{tag}] {row['file']:<38} beklenen {row['expected']:<24} sonuç {got:<24} | "
                      + " / ".join(heard))
                results.append({"file": row["file"], "noise": tag, "profile": args.profile, "kind": row["kind"],
                                "expected": row["expected"], "got": got, "correct": int(ok),
                                "false_action": int(false_action), "missed_stop": int(missed), "false_stop": int(fstop),
                                "latency_ms": "" if args.fast else decisive_latency(vc.LAT.rows[n_rows:], row["kind"], got),
                                "heard": " / ".join(heard)})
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

    if args.results:
        new = not os.path.exists(args.results)
        with open(args.results, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=RESULT_FIELDS)
            if new:
                w.writeheader()
            w.writerows(results)
    print(f"\nDoğruluk: {n_ok}/{n}   Yanlış eylem: {n_false}   Kaçan STOP: {n_missed}   Yanlış STOP: {n_fstop}")
    print(f"Gecikme (ms, konuşma sonundan itibaren) -> {args.latency_log}")
    latency_report([{k: str(v) for k, v in r.items()} for r in vc.LAT.rows])


if __name__ == "__main__":
    main()
