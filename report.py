"""
results.csv -> sunum icin ozet metrikler.
Gecikme kaydi (voice_crane.py / bench_latency.py --latency-log) -> asama asama p50/p95 tablosu.
Kullanim: python3 report.py [results.csv | latency.csv]
"""
import csv
import statistics
import sys
from collections import defaultdict

# (sutun, etiket): t_speech_end'e gore kumulatif ms
LAT_STAGES = [("d_segment", "segment (sessizlik bekleme)"), ("d_asr", "Whisper sonucu"), ("d_parse", "parse"),
              ("d_can_tx", "CAN'e komut"), ("d_ack", "vinç ACK"), ("d_motion", "vinç hareket (BUSY)")]


def pct(vals, p):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(round(p / 100 * (len(vals) - 1))))]


def lat_group(r):
    if r.get("status") == "answer":
        return "Onay cevabı (evet/hayır)"
    if r.get("cmd") == "ESTOP":
        return "ESTOP (dur)"
    if r.get("t_confirm_ask"):
        return "Komut -> soru -> CAN (onaylı)"
    if r.get("t_can_tx"):
        return "Komut -> CAN (onaysız)"
    return "CAN'e gitmeyen (wake/anlaşılmadı/yok sayıldı)"


def latency_report(rows, out=print):
    """Konusma sonundan (t_speech_end) itibaren her asamanin kumulatif gecikmesi, ms."""
    groups = defaultdict(list)
    for r in rows:
        if r.get("t_speech_end"):
            groups[lat_group(r)].append(r)
    for name, rs in groups.items():
        out(f"\n{name}  (n={len(rs)})")
        out(f"  {'aşama':<30}{'p50':>7}{'p95':>7}{'maks':>7}   aşamanın payı (p50)")
        prev = None
        for col, label in LAT_STAGES:
            vals = [float(r[col]) for r in rs if r.get(col) not in ("", None)]
            if not vals:
                continue
            own = ""
            if prev:
                steps = [float(r[col]) - float(r[prev]) for r in rs if r.get(col) and r.get(prev)]
                own = f"+{pct(steps, 50):.0f}" if steps else ""
            else:
                own = f"+{pct(vals, 50):.0f}"
            out(f"  {label:<30}{pct(vals, 50):>7.0f}{pct(vals, 95):>7.0f}{max(vals):>7.0f}   {own}")
            prev = col
        conf = [r for r in rs if r.get("t_answer_end") and r.get("t_confirm_ask")]
        if conf:                                   # onayli akis: operatorun algiladigi iki bekleme
            ask = [1000 * (float(r["t_confirm_ask"]) - float(r["t_speech_end"])) for r in conf]
            ans = [1000 * (float(r["t_can_tx"]) - float(r["t_answer_end"])) for r in conf if r.get("t_can_tx")]
            out(f"  {'onaylı: komut sonu -> soru':<30}{pct(ask, 50):>7.0f}{pct(ask, 95):>7.0f}{max(ask):>7.0f}")
            if ans:
                out(f"  {'onaylı: cevap sonu -> CAN':<30}{pct(ans, 50):>7.0f}{pct(ans, 95):>7.0f}{max(ans):>7.0f}")


def noise_report(rows, out=print):
    """bench_latency --results: profil ve gurultu kosuluna gore dogruluk / guvenlik / gecikme tablosu."""
    groups = defaultdict(list)
    for r in rows:
        groups[(r["profile"], r["noise"])].append(r)

    def order(k):
        kind, _, db = k[1].partition(" ")
        return (k[0], kind != "temiz", kind, -float(db.split()[0]) if db else 0)
    out(f"{'profil':<12}{'gürültü':<16}{'n':>4}{'doğruluk':>10}{'yanlış eylem':>14}{'kaçan STOP':>12}"
        f"{'yanlış STOP':>13}{'p50 ms':>8}{'p95 ms':>8}")
    for key in sorted(groups, key=order):
        rs = groups[key]
        n = len(rs)
        acc = sum(int(r["correct"]) for r in rs)
        lat = [float(r["latency_ms"]) for r in rs if r.get("latency_ms") not in ("", None)]
        stops = [r for r in rs if r["expected"] in ("ESTOP", "stop")]
        p50, p95 = (f"{pct(lat, 50):.0f}", f"{pct(lat, 95):.0f}") if lat else ("-", "-")
        acc_s = f"%{100 * acc / n:.0f}"
        missed = f"{sum(int(r['missed_stop']) for r in rs)}/{len(stops)}"
        false_action = sum(int(r["false_action"]) for r in rs)
        false_stop = sum(int(r["false_stop"]) for r in rs)
        out(f"{key[0]:<12}{key[1]:<16}{n:>4}{acc_s:>10}{false_action:>14}{missed:>12}{false_stop:>13}{p50:>8}{p95:>8}")


def accuracy_report(rows):
    n = len(rows)
    correct = sum(int(r["correct"]) for r in rows)
    lat = sorted(float(r["asr_ms"]) for r in rows)
    p95 = lat[min(len(lat) - 1, int(0.95 * len(lat)))]

    cmd_rows = [r for r in rows if r["expected"] != "NONE"]
    none_rows = [r for r in rows if r["expected"] == "NONE"]
    stop_rows = [r for r in rows if r["expected"] == "STOP"]

    # En kritik iki metrik:
    #  - Yanlis hareket: arac hareket etmemeliyken bir hareket komutu uretilmesi
    #  - Kacirilan STOP: "dur" denmesine ragmen STOP uretilmemesi
    false_action = sum(r["predicted"] not in ("NONE", "STOP") for r in none_rows)
    missed_stop = sum(r["predicted"] != "STOP" for r in stop_rows)
    wrong_cmd = sum(r["predicted"] not in ("NONE", r["expected"]) for r in cmd_rows)

    print(f"Toplam deneme      : {n}  ({len({r['speaker'] for r in rows})} kişi)")
    print(f"Genel doğruluk     : %{100 * correct / n:.1f}  ({correct}/{n})")
    if cmd_rows:
        ok = sum(int(r["correct"]) for r in cmd_rows)
        print(f"Komut doğruluğu    : %{100 * ok / len(cmd_rows):.1f}  ({ok}/{len(cmd_rows)})")
    print(f"Yanlış komut       : {wrong_cmd}   (örn. LEFT yerine RIGHT)")
    print(f"Yanlış hareket     : {false_action}/{len(none_rows)}   (hareket etmemeliyken etti)")
    print(f"Kaçırılan STOP     : {missed_stop}/{len(stop_rows)}")
    print(f"ASR gecikmesi      : ort {statistics.mean(lat):.0f} ms, medyan {statistics.median(lat):.0f} ms, p95 {p95:.0f} ms")


    def group(key):
        g = defaultdict(lambda: [0, 0])
        for r in rows:
            g[r[key]][0] += int(r["correct"])
            g[r[key]][1] += 1
        return g


    for key, title in [("expected", "Komut bazında"), ("speaker", "Kişi bazında"), ("noise", "Ortam bazında")]:
        print(f"\n{title}:")
        for k, (c, t) in sorted(group(key).items()):
            print(f"  {k:<10} %{100 * c / t:5.1f}  ({c}/{t})")

    errors = [r for r in rows if r["correct"] == "0"]
    if errors:
        print("\nHatalar:")
        for r in errors:
            print(f"  [{r['speaker']}/{r['noise']}] '{r['prompt']}' -> duyulan '{r['heard']}' "
                  f"-> {r['predicted']} (beklenen {r['expected']})")


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "results.csv"
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    if not rows:
        sys.exit(f"{path} bos")
    if "false_stop" in rows[0]:
        print(f"Gürültü / profil raporu: {path}  (gecikme: karar veren konuşmanın sonundan CAN'e, ms)")
        noise_report(rows)
    elif "t_speech_end" in rows[0]:
        print(f"Gecikme raporu: {path}  (ms, konuşma sonundan itibaren)")
        latency_report(rows)
    else:
        accuracy_report(rows)
