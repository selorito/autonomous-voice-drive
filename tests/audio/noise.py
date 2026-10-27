"""
Gurultu artirma (bench_latency --noise TIP:SNR). Sabit tohum -> her kosu ayni gurultu.

    motor   : motor/hidrolik ugultusu: dusuk frekansli harmonikler (rolanti 28 Hz temel) + pembe gurultu,
              yavas devir dalgalanmasi
    babble  : insan ugultusu: setteki SOHBET cumlelerinin (komut icermeyen) ust uste bindirilmesi
    beeper  : geri vites bipi: 1.1 kHz, 0.5 sn acik / 0.5 sn kapali + hafif pembe zemin

SNR, konusmanin (genligi esik ustundeki kisim) RMS'ine gore hesaplanir.
"""
import os

import numpy as np

SR = 16000
HERE = os.path.dirname(os.path.abspath(__file__))
TYPES = ("motor", "babble", "beeper")


def pink(n, rng):
    """1/f gurultu (Voss-McCartney yerine FFT ile sekillendirme)."""
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.arange(len(spec))
    spec[1:] /= np.sqrt(f[1:])
    spec[0] = 0
    x = np.fft.irfft(spec, n)
    return x / (np.sqrt(np.mean(x ** 2)) + 1e-12)


def motor(n, rng):
    t = np.arange(n) / SR
    rpm = 1 + 0.08 * np.sin(2 * np.pi * 0.4 * t + rng.uniform(0, 6))       # devir dalgalanmasi
    phase = 2 * np.pi * 28 * np.cumsum(rpm) / SR
    harm = sum(np.sin(k * phase + rng.uniform(0, 6)) / k ** 0.7 for k in range(1, 12))
    hyd = np.sin(2 * np.pi * 410 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t)) * 0.15   # hidrolik pompa
    x = harm / np.sqrt(np.mean(harm ** 2)) + 0.7 * pink(n, rng) + hyd
    return x / np.sqrt(np.mean(x ** 2))


def babble(n, rng, load):
    """load(dosya) -> ses. 3-4 farkli sohbet cumlesi rastgele kaydirmalarla ust uste."""
    import csv
    rows = [r["file"] for r in csv.DictReader(open(os.path.join(HERE, "manifest.csv"), encoding="utf-8"))
            if "_chat_" in r["file"] or r["file"].startswith(("syn_chatter", "syn_question"))]
    rows = [f for f in rows if os.path.exists(os.path.join(HERE, f))]
    x = np.zeros(n)
    for _ in range(4):
        a = load(os.path.join(HERE, rows[rng.integers(len(rows))]))
        a = np.tile(a, int(np.ceil(n / len(a))) + 1)
        off = rng.integers(len(a) - n)
        x += a[off:off + n] * rng.uniform(0.6, 1.0)
    return x / (np.sqrt(np.mean(x ** 2)) + 1e-12)


def beeper(n, rng):
    t = np.arange(n) / SR
    on = (np.floor((t + rng.uniform(0, 1)) / 0.5) % 2 == 0).astype(float)
    tone = np.sin(2 * np.pi * 1100 * t) + 0.3 * np.sin(2 * np.pi * 2200 * t)
    x = tone * on + 0.2 * pink(n, rng)
    return x / np.sqrt(np.mean(x ** 2))


def mix(speech, kind, snr_db, seed, load):
    """speech + gurultu (SNR dB). Doner: float32."""
    rng = np.random.default_rng(seed)
    n = len(speech)
    noise = {"motor": lambda: motor(n, rng), "beeper": lambda: beeper(n, rng),
             "babble": lambda: babble(n, rng, load)}[kind]()
    voiced = speech[np.abs(speech) > 0.02]
    s_rms = np.sqrt(np.mean(voiced ** 2)) if len(voiced) else np.sqrt(np.mean(speech ** 2))
    out = speech + noise * s_rms / 10 ** (snr_db / 20)
    peak = np.abs(out).max()
    return (out / peak * 0.9 if peak > 0.99 else out).astype(np.float32)
