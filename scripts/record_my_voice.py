"""
Gercek test seti: ekranda yazan cumleyi oku, kaydet -> tests/audio/<kisi>_<ad>.wav + manifest.csv satiri.
Bench (crane/bench_latency.py) bu kayitlari sentetik setle ayni sekilde olcer; gercek dogruluk tablosu buradan cikar.

    python3 scripts/record_my_voice.py --speaker selman                 # 30 cumle, ~5 dk
    python3 scripts/record_my_voice.py --speaker selman --ortam muzik   # ayni cumleler, arkada muzik
    python3 scripts/record_my_voice.py --speaker selman --list          # sadece cumleleri goster

Her cumle: Enter -> konus -> Enter. 'r' + Enter: son kaydi tekrarla, 'q' + Enter: cik (o ana kadarki kayitlar kalir).
Cumleler tests/audio/make_edge.py ile ayni listeden secilir (etiketler tek kaynakta).
"""
import argparse
import csv
import os
import queue
import sys
import wave

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIO = os.path.join(REPO, "tests", "audio")
sys.path.insert(0, AUDIO)
from make_edge import PHRASES   # noqa: E402

SR = 16000
# 30 cumle: her komut tipi, dur ailesi, cevaplar, olumsuz ve sohbet tuzaklari
SECIM = ["move_kirmizi_depo", "move_mavi_sevkiyat", "move_beyaz_stok", "move_beton_atolye", "move_kirmizi_yukleme",
         "move_mavi_depo", "pick_mavi", "pick_beton", "pick_beyaz_stoktan", "place_depo", "place_atolye_indir", "home",
         "wake", "stop_dur", "stop_durx3", "stop_vinc", "stop_toros", "stop_hemen", "stop_cumle",
         "ans_evet", "ans_evet_onay", "ans_hayir", "ans_iptal",
         "neg_sakin", "neg_gotur", "amb_two_loads", "question", "chat_durum", "chat_tasidik", "chat_hava"]


def record():
    import sounddevice as sd
    q = queue.Queue()
    with sd.InputStream(samplerate=SR, channels=1, dtype="float32", callback=lambda d, *_: q.put(d[:, 0].copy())):
        input("  ● kayıt... (bitince Enter)")
    parts = []
    while not q.empty():
        parts.append(q.get())
    return np.concatenate(parts) if parts else np.zeros(0, np.float32)


def save_wav(path, audio):
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speaker", required=True)
    ap.add_argument("--ortam", default="sessiz", help="dosya adina eklenir: sessiz, muzik, makine ...")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    table = {p[0]: p for p in PHRASES}
    items = [table[n] for n in SECIM]
    if args.list:
        for i, (_, text, kind, exp) in enumerate(items, 1):
            print(f"{i:2}. {text:<55} ({kind}: {exp})")
        return

    manifest = os.path.join(AUDIO, "manifest.csv")
    rows = list(csv.DictReader(open(manifest, encoding="utf-8")))
    prefix = f"{args.speaker}_{args.ortam}_"
    rows = [r for r in rows if not r["file"].startswith(prefix)]          # ayni kisi+ortam: yeniden kayit
    print(f"{len(items)} cümle. Her birinde: Enter -> konuş -> Enter.  (r: tekrar, q: çık)\n")
    i = 0
    while i < len(items):
        name, text, kind, exp = items[i]
        cmd = input(f"[{i + 1}/{len(items)}]  \"{text}\"   [Enter] ").strip().lower()
        if cmd == "q":
            break
        if cmd == "r" and i > 0:
            i -= 1
            rows.pop()
            continue
        audio = record()
        level = float(np.abs(audio).max()) if len(audio) else 0.0
        if level < 0.02:
            print(f"  ! ses çok kısık (tepe {level:.3f}) -> tekrar")
            continue
        fname = f"{prefix}{name}.wav"
        save_wav(os.path.join(AUDIO, fname), audio)
        rows.append({"file": fname, "kind": kind, "expected": exp, "text": text})
        print(f"  ✓ {fname}  ({len(audio) / SR:.1f} sn, tepe {level:.2f})")
        i += 1
    with open(manifest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "kind", "expected", "text"])
        w.writeheader()
        w.writerows(rows)
    print(f"\nmanifest güncellendi. Ölçüm: python3 crane/bench_latency.py --only {prefix} --results gercek.csv"
          f" && python3 report.py gercek.csv")


if __name__ == "__main__":
    main()
