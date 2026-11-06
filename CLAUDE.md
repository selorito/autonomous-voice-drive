# CLAUDE.md — Toros: Sesle Kontrol Edilen Kamyon Vinci

Bu dosya Claude Code'un projeyi tanıması için. Önce bunu, sonra `docs/FINAL_PLAN.md`'yi oku.

## Amaç
Selman (Bilgisayar Mühendisliği öğrencisi) bu projeyi Konya'daki **MPG**'ye (savunma sanayii + kamyon vinçleri)
sunacak, hedef **aday mühendis** pozisyonu. Demo şunu göstermeli: Türkçe sesli komut → CAN hattı → vinç.
Hepsi **offline** ve **güvenli** çalışmalı, mühendislik tarafı da sağlam olmalı.
Her değişiklikte kendine şunu sor: "Bu, MPG'deki bir mühendisi etkiler mi, demoda bozulma riski var mı?"

## Selman ile çalışma kuralları
- Selman'la **Türkçe** ve samimi konuş. Kısa ve uygulanabilir yaz.
- **Kod yazmadan önce kavramı 2-3 cümleyle anlat**: neden yavaş, ne değişecek, hangi bedeli var.
- Mevcut yaklaşımı **sıfırdan yeniden yazma**. Var olanı eleştir, açığı göster, üstüne kur.
  Mimariyi değiştirmek gerekiyorsa önce gerekçesini anlat ve onay al.
- Büyük kararları (model değişimi, yeni bağımlılık, protokol/DBC değişimi) uygulamadan önce sor.
- **API anahtarı asla dosyaya, commit'e ya da sohbete girmez.** Anahtarlar sadece terminalde `export` ile verilir.
- Commit'leri küçük tut, her biri tek bir konu olsun. Mesajlar İngilizce.

## Mimari
```
Mikrofon ─► audio_listener.py (Silero VAD, 32 ms parça) ─► Whisper (faster-whisper small int8, CPU)
        ─► crane/crane_commands.py (fuzzy eşleştirme, olumsuzluk, ek/ön ek, fiil zorunlu)
        ─► crane/voice_crane.py  = "Voice ECU"  (wake word "Toros", sesli onay, TTS)
        ─► vcan0 (SocketCAN, crane/can/crane.dbc)
        ─► crane/can/can_bridge.py = "Crane ECU" (dead-man heartbeat, FAULT, tekrar sayacı)
        ─► /crane/command (ROS 2) ─► crane/crane_controller.py (planlayıcı + kinematik)
        ─► Gazebo Classic 11 (worlds/crane_site.world, crane/gen_world.py ile üretilir)
Kanca kamerası ─► crane/vision_node.py (+ vision_core.py) ─► /crane/vision ─► kaldırmadan önce yük doğrulama
```

| Dosya | Görev |
|---|---|
| `audio_listener.py` | `StreamingVAD`, `LevelGate` (uğultuya karşı), `Segmenter` (min_silence profilde 500 ms, min_speech 150 ms, pre_roll 300 ms, max 8 s), `SpeechListener` (+ `taps`), `WakeGate` (`peek`/`commit`), `FileStream` |
| `crane/fast_asr.py` | Vosk hızlı yol: sözlük `sites.yaml`'dan üretilir, "dur" duyulunca ana döngüyü beklemeden ESTOP, TTS sırasında da dinler |
| `crane/hybrid.py` | `decide(vosk, whisper)`: hareket için iki bağımsız kontrol (iki tanıyıcı ya da tanıyıcı + sesli onay) |
| `crane/collision.py`, `obstacles.py` | EDF + kapsül çarpışma kontrolü; engeller `sites.yaml`'da (tek kaynak) |
| `tests/` | pytest (ROS stub'ları `tests/ros_stubs.py`), `tests/audio/` ses seti + `noise.py` |
| `crane/voice_crane.py` | Sürekli dinleme (varsayılan), `--ptt`, `--text`, `--no-confirm`, `--no-tts`, `--latency-log`, `--asr-profile`. `handle()`, `make_voice_confirm()`, `OLAY_SESLI`, `ASR_PROFILES` |
| `crane/latency.py` | Aşama aşama zaman damgası (`t_speech_end` … `t_motion`) → CSV |
| `crane/bench_latency.py` | `tests/audio` setini gerçek zamanlı besler, gecikme + doğruluk ölçer (`--load N` ile CPU yükü) |
| `tests/audio/` | `manifest.csv` + `make_synthetic.py` (Piper ile sentetik set); wav'lar git'e girmez |
| `crane/crane_commands.py` | `parse()`, `parse_answer()` (evet/hayır/dur) |
| `crane/tts.py` | Önceden kaydedilmiş cümleler (`crane/voices/phrases/index.json`); yedek olarak Piper. Konuşurken ana hattı durdurur, hızlı yol dinlemeye devam eder (barge-in); `beep()`, `stop()` |
| `crane/gen_phrases.py` | Cümleleri ElevenLabs/OpenAI/edge ile bir kez üretir |
| `crane/crane_geometry.py` | **Tek ölçü kaynağı.** Kamyon, bom, IK (`boom_above`, `hoist_for`), kamera pozu |
| `crane/sites.yaml` | Alanlar, yükler, engeller (binalar); CAN ID'leri DBC ile eşleşmeli |
| `crane/crane_controller.py` | `Site`, `Plan` (sür → ayakları aç → al → kamyon kasasıyla taşı → bırak), kamera doğrulaması, `execute_command()` |
| `crane/can/` | `crane.dbc`, `can_bridge.py`, `setup_vcan.sh` |
| `crane/vision_core.py` / `vision_node.py` | HSV segmentasyon, yerel zemine göre beyaz/gri ayrımı (gölgeye dayanıklı), piksel → saha koordinatı |
| `voice_node.py`, `motion_node.py`, `worlds/demo.world` | Eski TurtleBot demosu. **Dondurulmuş**, sadece ek demo olarak duruyor |

## Çalıştırma
Ubuntu 22.04, ROS 2 Humble, Gazebo Classic 11. Proje kökünden:
```bash
python3 crane/gen_world.py                 # sites.yaml ya da geometri değişince
./crane/start_demo.sh                      # eski süreçleri öldürür, vcan0, Gazebo, controller, vision, bridge
python3 crane/voice_crane.py               # ikinci terminal: "Toros, kırmızı kasayı depoya taşı"
python3 crane/voice_crane.py --text        # mikrofonsuz test
candump vcan0 | python3 -m cantools decode crane/can/crane.dbc
python3 tests/audio/make_synthetic.py      # sentetik ses seti
python3 crane/bench_latency.py --latency-log out.csv && python3 report.py out.csv
```
Ortam değişkenleri:
- `CRANE_SPEED` (varsayılan 2): vincin hız çarpanı.
- `WHISPER_THREADS`: Whisper'ın kullanacağı çekirdek sayısı (varsayılan 6; Gazebo açıkken ölçülüp güncellenecek).
- `VOSK_MODEL`: Vosk model klasörü (varsayılan `models/vosk-model-small-tr-0.3`).
- `GAZEBO_MODEL_DATABASE_URI=""`: launch dosyası zaten ayarlıyor.

## Bilinen tuzaklar (daha önce yaşandı)
- `rclpy.Node` içinde `handle` adında metot tanımlama; rclpy'nin kendi `handle`'ı ile çakışıyor.
  Bu yüzden isimler `process_audio` ve `execute_command`.
- `ros2 launch` her zaman **proje kökünden** çalıştırılır.
- Kopya ya da zombi node kalırsa: `start_demo.sh` hepsini öldürür, ayrıca `ros2 daemon stop`.
- Gazebo çalışırken CPU dolu olur ve Whisper yavaşlar. Gecikme ölçümlerini **Gazebo açıkken** yap.
- `sites.yaml`'a yeni bir yük eklenirse `crane.dbc` VAL_ tablosu da güncellenmeli. Köprü açılışta ikisini karşılaştırır.
- `crane/voices/` ve `*.wav` git'e girmez.
- Whisper `initial_prompt`'undaki kelimeler kısa/belirsiz seste metne sızabilir ("Toros." → "iptal, dur, dur";
  gürültüde "kırmızı kasa nerede" → "kırmızı kasayı depoya taşı"). Prompt'a tam komut cümlesi yazma.
- Gecikme ölçmeden önce güç profiline bak: `powerprofilesctl get` → `power-saver` iken CPU ~800 MHz'e kilitlenir,
  Whisper 5 kat yavaşlar.
- Repo kökündeki `crane_controller.py` eski bir kopya; asıl dosya `crane/crane_controller.py`.

## Değişmez güvenlik kuralları (bozan değişiklik kabul edilmez)
1. **"dur" wake word istemez** ve her durumda en yüksek önceliktir: ESTOP 0x010, CAN'deki en küçük ID.
2. Olumsuz cümle ("sakın taşıma") ve iki farklı komut içeren belirsiz cümle **hareket üretmez**.
3. Anlaşılmayan cümle CAN'e **hiçbir şey göndermez**.
4. Heartbeat 1 sn kesilirse vinç durur. Kontrolcü 2 sn sessiz kalırsa FAULT verilir.
5. Vinç kancada yükle yol yapmaz. Yük taşınacaksa kamyon kasasına konur.
6. Kamera kancanın altında yanlış yükü görürse görev durur (`StopReason=VISION_MISMATCH`).

## Test
- Gazebo olmadan: ROS stub'larıyla controller ve vision uçtan uca test edilir (`tests/` altında toplanacak, bkz. plan F4).
- Kayıtlı ses dosyalarıyla: `audio_listener.utterances_from_array()` mikrofonsuz segmentasyon testi sağlar.
- Her performans iddiası **ölçümle** desteklenir. "Daha hızlı oldu" demeden önce önce/sonra tablosu göster.
