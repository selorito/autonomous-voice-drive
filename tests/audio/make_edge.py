"""
Gercekci sentetik test seti: edge-tts Turkce sinir agi sesleri (tr-TR-AhmetNeural, tr-TR-EmelNeural),
hiz -10% / 0 / +15%, perde -4/0/+4 Hz. Her cumle 6 varyasyon -> ~230 dosya (16 kHz mono, sessizlik kirpilmis;
bench_latency bas/son sessizligini kendisi ekler). Gurultu dosyaya GOMULMEZ: bench --noise ile sabit tohumla
karistirilir (tests/audio/noise.py).

    python3 tests/audio/make_edge.py            # bir kez, internet gerekir (edge-tts). Var olanlar atlanir.
-> tests/audio/edge_*.wav + manifest.csv'deki edge_ satirlari (diger satirlara dokunmaz)
"""
import asyncio
import csv
import os
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from make_synthetic import SR, save_wav   # noqa: E402

VOICES = {"ahmet": "tr-TR-AhmetNeural", "emel": "tr-TR-EmelNeural"}
RATES = {"yavas": "-10%", "normal": "+0%", "hizli": "+15%"}
PITCHES = ["-4Hz", "+0Hz", "+4Hz"]

# (ad, metin, kind, expected)  -- kind/expected anlami: make_synthetic.py
PHRASES = [
    # wake + komut
    ("move_kirmizi_depo", "Toros, kırmızı kasayı depoya taşı.", "command", "MOVE kirmizi_kasa depo"),
    ("move_mavi_sevkiyat", "Toros, mavi kasayı sevkiyata götür.", "command", "MOVE mavi_kasa sevkiyat"),
    ("move_beyaz_stok", "Toros, beyaz kasayı stok alanına taşı.", "command", "MOVE beyaz_kasa stok"),
    ("move_beton_atolye", "Toros, beton bloğu atölyeye götür.", "command", "MOVE beton_blok atolye"),
    ("move_kirmizi_yukleme", "Toros, kırmızı kasayı yükleme alanına taşı.", "command", "MOVE kirmizi_kasa sevkiyat"),
    ("move_mavi_depo", "Toros, mavi kasayı depoya taşı.", "command", "MOVE mavi_kasa depo"),
    ("move_kirmizi_stok_koy", "Toros, kırmızı kasayı stoka koy.", "command", "MOVE kirmizi_kasa stok"),
    ("pick_mavi", "Toros, mavi kasayı al.", "command", "PICK mavi_kasa"),
    ("pick_beton", "Toros, beton bloğu kaldır.", "command", "PICK beton_blok"),
    ("pick_beyaz_stoktan", "Toros, stoktan beyaz kasayı al.", "command", "PICK beyaz_kasa"),
    ("place_depo", "Toros, depoya bırak.", "command", "PLACE depo"),
    ("place_atolye_indir", "Toros, yükü atölyeye indir.", "command", "PLACE atolye"),
    ("home", "Toros, vinci topla.", "command", "HOME"),
    # sadece wake word
    ("wake", "Toros.", "command", "ARMED"),
    # dur (wake word istemez)
    ("stop_dur", "Dur!", "command", "ESTOP"),
    ("stop_durx3", "Dur dur dur!", "command", "ESTOP"),
    ("stop_vinc", "Vinç dur.", "command", "ESTOP"),
    ("stop_toros", "Toros, dur.", "command", "ESTOP"),
    ("stop_durdur", "Durdur!", "command", "ESTOP"),
    ("stop_hemen", "Hemen dur!", "command", "ESTOP"),
    ("stop_cumle", "Toros, kırmızı kasayı taşı, hayır dur!", "command", "ESTOP"),
    # onay cevaplari
    ("ans_evet", "Evet.", "answer", "yes"),
    ("ans_evet_onay", "Evet, onaylıyorum.", "answer", "yes"),
    ("ans_tamam", "Tamam.", "answer", "yes"),
    ("ans_hayir", "Hayır.", "answer", "no"),
    ("ans_iptal", "İptal.", "answer", "no"),
    ("ans_vazgec", "Vazgeç.", "answer", "no"),
    ("ans_dur", "Dur!", "answer", "stop"),
    # hareket uretmemeli: olumsuz / belirsiz
    ("neg_sakin", "Toros, sakın kırmızı kasayı taşıma.", "command", "NONE"),
    ("neg_gotur", "Toros, mavi kasayı depoya götürme.", "command", "NONE"),
    ("amb_two_loads", "Toros, kırmızı kasayı ve mavi kasayı depoya taşı.", "command", "NONE"),
    ("amb_two_areas", "Toros, depoyu ve stoku kontrol et.", "command", "NONE"),
    ("question", "Toros, kırmızı kasa nerede?", "command", "NONE"),
    # sohbet (bazilari tuzak kelime iceriyor: "durum", "taşıdık")
    ("chat_hava", "Bugün hava çok güzel.", "command", "NONE"),
    ("chat_durum", "Durum raporu ver.", "command", "NONE"),
    ("chat_tasidik", "Kırmızı kasayı depoya taşıdık mı?", "command", "NONE"),
    ("chat_saat", "Toros, saat kaç?", "command", "NONE"),
    ("chat_yemek", "Öğle yemeğine ne zaman çıkıyoruz?", "command", "NONE"),
    ("chat_mikser", "Beton mikseri geldi mi?", "command", "NONE"),
]
CHATTER = [p[0] for p in PHRASES if p[0].startswith("chat_")]       # gurultu: insan ugultusu kaynagi


def decode_mp3(path):
    import av
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SR)
    parts = []
    with av.open(path) as c:
        for frame in c.decode(audio=0):
            parts += [f.to_ndarray() for f in resampler.resample(frame)]
        parts += [f.to_ndarray() for f in resampler.resample(None)]
    return np.concatenate(parts, axis=1).reshape(-1).astype(np.float32) / 32768


def trim(audio, thr=0.01, pad=0.05):
    nz = np.flatnonzero(np.abs(audio) > thr)
    if not len(nz):
        return audio
    p = int(pad * SR)
    return audio[max(0, nz[0] - p):nz[-1] + p]


async def synth_one(sem, text, voice, rate, pitch, out):
    import edge_tts
    async with sem:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as tmp:
            for attempt in range(3):
                try:
                    await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save(tmp.name)
                    break
                except Exception as e:                        # ag hatasi: tekrar dene
                    if attempt == 2:
                        print(f"  ! {out}: {e}")
                        return False
                    await asyncio.sleep(1 + attempt)
            save_wav(out, 0.7 * trim(decode_mp3(tmp.name)))
    return True


def variants():
    i = 0
    for v in VOICES:
        for r in RATES:
            yield v, r, PITCHES[i % len(PITCHES)]
            i += 1


async def main():
    sem = asyncio.Semaphore(int(os.environ.get("EDGE_PARALLEL", 8)))
    jobs, rows = [], []
    for name, text, kind, expected in PHRASES:
        for v, r, p in variants():
            fname = f"edge_{name}_{v}_{r}.wav"
            path = os.path.join(HERE, fname)
            rows.append({"file": fname, "kind": kind, "expected": expected, "text": text})
            if not os.path.exists(path):
                jobs.append(synth_one(sem, text, VOICES[v], RATES[r], p, path))
    print(f"{len(rows)} dosya, uretilecek {len(jobs)}")
    ok = await asyncio.gather(*jobs)
    rows = [r for r in rows if os.path.exists(os.path.join(HERE, r["file"]))]
    manifest = os.path.join(HERE, "manifest.csv")
    keep = [r for r in csv.DictReader(open(manifest, encoding="utf-8")) if not r["file"].startswith("edge_")] \
        if os.path.exists(manifest) else []
    with open(manifest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "kind", "expected", "text"])
        w.writeheader()
        w.writerows(keep + rows)
    print(f"tamam: {sum(ok)}/{len(jobs)} yeni, manifest: {len(keep)} + {len(rows)} satir")


if __name__ == "__main__":
    asyncio.run(main())
