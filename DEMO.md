# Sunum günü demo akışı (Toros — sesli kamyon vinci)

Hedef: Türkçe sesli komut → CAN hattı → vinç. Her şey offline. Toplam ~8 dakika.

## Ses donanımı (en önemli karar)
- **Kulaklık ya da yaka mikrofonu kullan.** Vincin sesi hoparlörden mikrofona sızarsa, vinç konuşurken
  söylenen "dur" kaçabilir (ölçüm: yankı engellemesiz 12 denemede 3 yakalandı; soru bittikten sonra her zaman).
- Hoparlör şartsa, ek katman olarak yankı engelleme: `./scripts/echo_cancel.sh on` (sonra `off` ile geri alınır).
- Vincin kendi "Durduruldu." cümlesi STOP üretmez; bu kural her durumda açık.

## 5 dakikalık kontrol listesi
1. `ip link show vcan0` → UP. Değilse `./crane/can/setup_vcan.sh`.
2. `ls models/vosk-model-small-tr-0.3` → var (yoksa README'deki indirme komutu).
3. `python3 -c "import json; print(len(json.load(open('crane/voices/phrases/index.json'))))"` → kayıtlı cümleler var.
   Eksik cümleler Piper sesiyle çalınır (çalışır ama farklı ses).
4. Mikrofon seviyesi: `python3 -c "import sounddevice as sd, numpy as np; a=sd.rec(32000, 16000, 1); sd.wait(); print(np.abs(a).max())"`
   konuşurken 0.1–0.8 arası olmalı.
5. `./crane/start_demo.sh` → Gazebo açılır. Gazebo alt çubuğunda **RTF ≥ 0.8** olmalı. Düşükse gölgeleri kapat
   (`crane/gen_world.py` → `<shadows>false</shadows>`, sonra `python3 crane/gen_world.py`).
6. İkinci terminal: `python3 crane/voice_crane.py` → "Hazır (sürekli dinleme, Vosk hızlı yol)" yazmalı.
7. Üçüncü terminal (isteğe bağlı, ekranda CAN): `candump vcan0 | python3 -m cantools decode crane/can/crane.dbc`

## Senaryolar

### 1) Normal taşıma (kamyon kasası ile)
- Söyle: **"Toros, kırmızı kasayı sevkiyata taşı."** → vinç: "Kırmızı kasa, sevkiyata. Onay?" → **"Evet."**
- Göster: hedef uzak olduğu için yük önce kamyon kasasına konur, kamyon sürülür, kasadan alınıp bırakılır
  (güvenlik kuralı 5: kancada yükle yol yapılmaz). candump'ta 0x100 CRANE_CMD → 0x201 ACK OK → 0x200 BUSY.
- B planı: `python3 crane/voice_crane.py --text` → `kırmızı kasayı sevkiyata taşı`, `evet`.

### 2) Kamerayla yanlış yük yakalama
- Vinç bir yükü almaya inerken kanca kamerası beklenen yükü doğrular. Yanlış yük görürse görev durur:
  "Kamera farklı bir yük gördü. Görev durduruldu." (`StopReason=VISION_MISMATCH`, CAN 0x200).
- Hazırlık (Gazebo'da): hedef yükün yerine başka bir yükü sürükle-bırak, sonra komutu ver.
- B planı: `--text` modu ile aynı komut; kamera penceresi açık olmalı (`vision:=true`, varsayılan).

### 3) Çarpışma kontrolü: vinç yolunu değiştirir
- Senaryo 1'deki sevkiyat görevi zaten bunu gösterir: sevkiyat alanının tam karşısında (x=32) aydınlatma direği var.
  Doğrudan park edilse bom direğin içinden geçerdi. Planlayıcı bunu öklid mesafe alanıyla (EDF) önceden görür,
  kamyonu **4 m kaydırıp** yükü **diğer yönden** döndürür. controller terminalinde:
  `kamyon suruluyor (+30 m) (engelden kacinmak icin -4.0 m kaydirildi)` ve `... (diger yonden)`.
- Depo görevinde ("Toros, mavi kasayı depoya taşı.") yük önce **yükseltilip** depo binasının önünden geçirilir:
  `yuk yukseltiliyor (engel)`.
- Ret davranışı (hiç yol yoksa): `COLLISION` (CAN ACK 10), "Bu hareket bir engele çarpar, yapılmadı." ve Gazebo'da
  çarpışma noktasında **kırmızı küre** (8 sn). Mevcut sahada hiçbir standart görev reddedilmiyor; bu dal
  `tests/test_controller.py::test_collision_rejects_and_marks_point` ile test ediliyor.
- Anlatılacak sayı: tek hareket kontrolü 3.6 ms (EDF) vs 114 ms (küre ayrıştırması), 40/40 aynı karar.
- B planı: `--text` modu.

### 4) Vinç konuşurken "dur"
- Bir taşıma başlat; vinç "Tamam. … taşınıyor." derken ya da onay sorusunu okurken **"Dur!"** de.
- Beklenen: konuşma kesilir, ESTOP (0x010, CAN'deki en yüksek öncelik) konuşma bittikten ~0.2 s sonra gider
  (Vosk hızlı yol), "Durduruldu.".
- B planı: `--text` modunda `dur`.

## Bir şey bozulursa
| Belirti | Ne yap |
|---|---|
| "vinçten cevap yok" | `ros2 node list` → `/crane_controller` ve `/can_bridge` birer kez olmalı; değilse `./crane/start_demo.sh` |
| Ses algılanmıyor | Mikrofon seviyesi (madde 4); `--text` moduna geç |
| Komut "Anlaşılmadı" | Vosk ve Whisper uyuşmadı (güvenlik: hareket için iki bağımsız kontrol şart): daha net ve tek nefeste tekrarla |
| Gazebo yavaş | Gölgeleri kapat; `CRANE_SPEED=3` ile vinci hızlandır |
| Her şey bozuldu | Yedek video: `scripts/record_demo.sh` ile önceden kaydedilen dosya |
