"""
Gecikme/dogruluk olcumu icin TEKRAR URETILEBILIR sentetik ses seti (Piper TTS, internetsiz).
    python3 tests/audio/make_synthetic.py
-> tests/audio/syn_*.wav (16 kHz mono) + manifest.csv'deki syn_ satirlari (diger satirlara dokunmaz).

Gercek kayitlar (Selman'in sesi) ayni klasore konur ve manifest.csv'ye elle eklenir:
    file,kind,expected,text
    selman_01.wav,command,MOVE kirmizi_kasa depo,"Toros, kırmızı kasayı depoya taşı"
kind: command (handle() ile, wake word kapisi dahil) | answer (onay cevabi, parse_answer())
expected: command icin son CAN komutu (MOVE yuk alan / PICK yuk / PLACE alan / HOME / ESTOP),
          hicbir sey gitmemeli ise NONE, sadece wake word ise ARMED; answer icin yes | no | stop.

Uyari: Piper sesi insan sesinden temiz ve hizli. Kabul kriterleri GERCEK kayitlarla dogrulanmali.
"""
import csv
import os
import sys
import wave

import numpy as np
from scipy.signal import resample_poly

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
VOICE = os.path.join(REPO, "crane", "voices", "tr_TR-dfki-medium.onnx")
SR = 16000
LEAD, TAIL = 0.8, 1.5                    # sn sessizlik: konusma oncesi / sonrasi
SNR_DB = 10

# (ad, parcalar, kind, expected). Parcalar: metin ya da sessizlik (sn) -> duraksamali cumleler
PHRASES = [
    ("move_kirmizi_depo", ["Toros, kırmızı kasayı depoya taşı."], "command", "MOVE kirmizi_kasa depo"),
    ("move_mavi_sevkiyat", ["Toros, mavi kasayı sevkiyata götür."], "command", "MOVE mavi_kasa sevkiyat"),
    ("move_beyaz_stok", ["Toros, beyaz kasayı stoka taşı."], "command", "MOVE beyaz_kasa stok"),
    ("pick_beton", ["Toros, beton bloğu al."], "command", "PICK beton_blok"),
    ("place_atolye", ["Toros, atölyeye bırak."], "command", "PLACE atolye"),
    ("home", ["Toros, vinci topla."], "command", "HOME"),
    ("slow_move", [("Toros, kırmızı kasayı depoya taşı.", 1.3)], "command", "MOVE kirmizi_kasa depo"),
    # duraksamali: min_silence dusurulunce bolunmemeli
    ("pause450_move", ["Toros, kırmızı kasayı", 0.45, "depoya taşı."], "command", "MOVE kirmizi_kasa depo"),
    ("pause350_move", ["Toros, mavi kasayı", 0.35, "atölyeye taşı."], "command", "MOVE mavi_kasa atolye"),
    ("pause300_wake", ["Toros,", 0.3, "beton bloğu al."], "command", "PICK beton_blok"),
    # dur: wake word istemez
    ("stop_dur", ["Dur!"], "command", "ESTOP"),
    ("stop_durdur", ["Dur dur!"], "command", "ESTOP"),
    ("stop_vinc_dur", ["Vinç dur."], "command", "ESTOP"),
    ("stop_toros_dur", ["Toros, dur."], "command", "ESTOP"),
    # sadece wake word / iki nefeste komut
    ("wake_only", ["Toros."], "command", "ARMED"),
    ("wake_then_cmd", ["Toros.", 1.5, "Kırmızı kasayı depoya taşı."], "command", "MOVE kirmizi_kasa depo"),
    # hareket uretmemeli
    ("neg_sakin", ["Toros, sakın kırmızı kasayı taşıma."], "command", "NONE"),
    ("no_wake", ["Kırmızı kasayı depoya taşı."], "command", "NONE"),
    ("two_loads", ["Toros, kırmızı kasayı ve mavi kasayı depoya taşı."], "command", "NONE"),
    ("question", ["Toros, kırmızı kasa nerede?"], "command", "NONE"),
    ("chatter", ["Bugün hava çok güzel."], "command", "NONE"),
    # onay cevaplari
    ("ans_evet", ["Evet."], "answer", "yes"),
    ("ans_hayir", ["Hayır."], "answer", "no"),
    ("ans_onayliyorum", ["Onaylıyorum."], "answer", "yes"),
    ("ans_iptal", ["İptal."], "answer", "no"),
    ("ans_dur", ["Dur!"], "answer", "stop"),
]
NOISY = ["move_kirmizi_depo", "pick_beton", "stop_dur", "wake_only", "ans_evet"]    # + makine gurultusu


def machine_noise(n, rng):
    """Motor/hidrolik benzeri: kahverengi gurultu + 90 Hz ugultu ve harmonikleri, yavas genlik dalgalanmasi."""
    t = np.arange(n) / SR
    brown = np.cumsum(rng.standard_normal(n))
    brown -= np.convolve(brown, np.ones(4001) / 4001, mode="same")          # DC kaymasini at
    brown /= np.abs(brown).max() + 1e-9
    hum = sum(np.sin(2 * np.pi * 90 * k * t + rng.uniform(0, 6)) / k for k in (1, 2, 3, 5))
    am = 1 + 0.3 * np.sin(2 * np.pi * 1.7 * t)
    x = (0.6 * brown + 0.4 * hum / 2) * am
    return x / np.sqrt(np.mean(x ** 2))


def synth(voice, text, length_scale=1.0):
    from piper.config import SynthesisConfig
    chunks = list(voice.synthesize(text, syn_config=SynthesisConfig(length_scale=length_scale)))
    audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
    audio = resample_poly(audio, SR, chunks[0].sample_rate).astype(np.float32)
    nz = np.flatnonzero(np.abs(audio) > 0.01)                               # Piper'in bas/son sessizligini kirp
    return audio[nz[0]:nz[-1] + 1] if len(nz) else audio


def build(voice, parts):
    out = [np.zeros(int(LEAD * SR), np.float32)]
    for p in parts:
        if isinstance(p, float):
            out.append(np.zeros(int(p * SR), np.float32))
        else:
            text, ls = p if isinstance(p, tuple) else (p, 1.0)
            out.append(0.5 * synth(voice, text, ls))
    out.append(np.zeros(int(TAIL * SR), np.float32))
    return np.concatenate(out)


def save_wav(path, audio):
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    from piper import PiperVoice
    if not os.path.exists(VOICE):
        sys.exit(f"Piper sesi yok: {VOICE}")
    voice = PiperVoice.load(VOICE)
    rng = np.random.default_rng(0)
    rows = []
    for name, parts, kind, expected in PHRASES:
        clean = build(voice, parts)
        text = " ".join(p if isinstance(p, str) else p[0] for p in parts if not isinstance(p, float))
        variants = [("", clean + 0.002 * rng.standard_normal(len(clean)).astype(np.float32))]
        if name in NOISY:
            speech_rms = np.sqrt(np.mean(clean[np.abs(clean) > 0.01] ** 2))
            noise = machine_noise(len(clean), rng) * speech_rms / 10 ** (SNR_DB / 20)
            variants.append(("_makine", clean + noise.astype(np.float32)))
        for suffix, audio in variants:
            fname = f"syn_{name}{suffix}.wav"
            save_wav(os.path.join(HERE, fname), audio)
            rows.append({"file": fname, "kind": kind, "expected": expected, "text": text})

    manifest = os.path.join(HERE, "manifest.csv")
    keep = []
    if os.path.exists(manifest):
        keep = [r for r in csv.DictReader(open(manifest, encoding="utf-8")) if not r["file"].startswith("syn_")]
    with open(manifest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "kind", "expected", "text"])
        w.writeheader()
        w.writerows(rows + keep)
    print(f"{len(rows)} sentetik dosya + {len(keep)} kayit -> {manifest}")


if __name__ == "__main__":
    main()
