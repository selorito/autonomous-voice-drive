# Final Planı — MPG sunumuna hazır sürüm

Sıra önemli: **F0 → F1 → F2** zorunlu, F3 ve sonrası zaman kalırsa yapılır.
Her fazın sonunda: testler geçer, Selman'a kısa bir özet verilir ve commit atılır.

---

## F0 — Temel: Gazebo'da doğrula ve ölçüm altyapısını kur
Büyük saha, hareketli kamyon ve kanca kamerası henüz **gerçek Gazebo'da hiç çalıştırılmadı**.
1. `./crane/start_demo.sh` ile başlat. "MOVE kirmizi_kasa sevkiyat" görevi uçtan uca çalışmalı (kamyon kasasıyla taşıma dahil).
   Kontrol edilecek riskler:
   - **Kamera yönü:** Varsayım şu: görüntünün üstü makaranın +x yönü, sağı makaranın -y yönü.
     Kanca kamerası penceresinde yük etiketleri gerçek yüklerin üstünde mi?
     Değilse `vision_core.pixel_to_world` / `world_to_pixel` içindeki işaretleri düzelt.
   - **Kamyon hareketi:** Kinematik gövde `set_entity_state` ile taşınıyor ve `joint_pose_trajectory` eklentisi kullanılıyor.
     Titreme ya da kayma var mı?
   - **Performans:** Gazebo'nun gerçek zaman oranı (RTF) 0.8'in altına düşerse gölgeleri kapatmayı ya da sahneyi sadeleştirmeyi öner.
2. **Gecikme ölçümü (F1'in ön şartı).** Her sesli komut için aşama aşama zaman damgası tut ve logla:
   - `t_speech_end`: VAD'e göre konuşmanın gerçekten bittiği an
   - `t_segment`: Segmenter'ın sessizliği bekleyip utterance'ı teslim ettiği an
   - `t_asr`: Whisper sonucu geldiği an
   - `t_parse`
   - `t_can_tx`
   - `t_ack`
   - `t_motion`: vincin ilk hareketi (/crane/state'te `moving=true`)

   Bunları `--latency-log out.csv` ile CSV'ye yaz ve `report.py`'ye p50/p95 tablosu ekle.
3. **Tekrar üretilebilir ses seti:** `tests/audio/` altında 20-30 kısa wav dosyası. Selman kaydeder, istersen `gen_phrases` motoruyla
   sentetik olanlar da üretilir: wake word + komut, yalnız "Toros", "dur", "evet"/"hayır", gürültülü örnekler.
   `bench_latency.py` bu dosyaları gerçek zamanlı hızda listener'a besler, gerçek mikrofon gibi.
   Böylece her optimizasyon aynı veriyle karşılaştırılır.

## F1 — ANA İŞ: Sürekli dinlemede sesi geç algılama
**Şikayet:** Bas-konuş kalktı, sistem sürekli dinliyor, ama komut söylendikten sonra tepki çok geç geliyor.

### Gecikmenin kaynakları (önce ölçerek doğrula)
| Kaynak | Şu anki durum | Tahmini maliyet |
|---|---|---|
| Konuşma sonu bekleme | `Segmenter(min_silence_ms=600)` | +0.6 s, her cümlede |
| Whisper | small int8, `beam_size=5`, `vad_filter=True` (VAD ikinci kez çalışıyor), yarım çekirdek, Gazebo CPU'yu yiyor | 1.5–3 s |
| Sadece "Toros" denirse | Whisper, ardından "Dinliyorum." TTS, mikrofon TTS boyunca kapalı, sonra ikinci cümle için baştan | +2–4 s |
| Sesli onay | Soru TTS ile okunuyor (~2 s), cevap bekleniyor, yine 600 ms sessizlik + Whisper | +3–5 s |
| Ses bitiminden önce hiçbir şey yapılmıyor | ASR yalnızca konuşma bittikten sonra başlıyor | Tamamı seri |

### Çözüm merdiveni (sırayla uygula, her adımdan sonra F0'daki bench ile ölç)
1. **Ucuz ayarlar.** Whisper için:
   - `beam_size=1` (greedy)
   - `vad_filter=False` (segmentlenmiş ses zaten temiz)
   - `without_timestamps=True`
   - `condition_on_previous_text=False`
   - Kısa `initial_prompt` korunur.

   Whisper'ı ayrı bir **süreçte** çalıştır (GIL ve ses callback'iyle yarışmasın), Gazebo'yu `nice` ile arka plana al.
   `min_silence_ms`'i 350–400'e indir, ama "kırmızı kasayı ... depoya" gibi duraksamalı cümlelerin bölünmediğini test et.
2. **Erken bitiş (akıllı endpointing).** Konuşma sürerken her ~400 ms'de bir, o ana kadar biriken sesi kısa bir
   Whisper çağrısıyla çöz (ya da 3. adımdaki hızlı tanıyıcıyla). `parse()` **eksiksiz ve aynı** sonucu art arda 2 kez verirse,
   sessizliği beklemeden komutu işle. Böylece konuşma sonu bekleme ortadan kalkar.
   STOP için tek eşleşme yeterli: "dur" duyulduğu an gönder.
3. **Hızlı yol: kısıtlı sözlüklü akış tanıyıcı.** Vosk'un Türkçe küçük modeli (`vosk-model-small-tr`, CPU'da gerçek zamanlıdan çok hızlı)
   **grammar** ile kullanılır. Sözlük sadece komut kelimeleri olur: toros, dur, evet, hayır, iptal, yük adları ve ekli halleri,
   alan adları ve ekli halleri, fiiller (`sites.yaml`'dan otomatik üretilsin).
   Akış halinde kısmi sonuç verir, komut konuşma biterken hazır olur. Mimari:
   - **Hızlı yol (Vosk):** wake word, "dur", evet/hayır ve tam komut. Hedef: konuşma bittikten sonra 300 ms içinde.
   - **Doğrulama yolu (Whisper):** Vosk'un güveni düşükse ya da komut sözlük dışındaysa devreye girer.
   - İki yol farklı komut söylerse **hareket yok**, "Anlaşılmadı." denir. Bu güvenlik kuralı 2 ile tutarlı.

   Model değişikliği Selman'a sorulmadan yapılmaz. Vosk Türkçe modelinin gerçek doğruluğunu `tests/audio` ile ölç ve tabloyu göster.
4. **Konuşma akışını kısalt.**
   - "Toros" ile komut tek nefeste söylenirse "Dinliyorum." deme.
   - Sadece "Toros" denirse TTS yerine kısa bir **bip** çal (~150 ms).
   - Onay sorusunu kısalt: "Kırmızı kasa, depoya. Onay?"
   - Cevap kelimeleri hızlı yoldan algılanır.
   - İsteğe bağlı tek seferde onay: "Toros, kırmızı kasayı depoya taşı, onaylıyorum" → soru sorulmaz.
     Bunu ekleyeceksen önce Selman'a sor.
5. **Geri bildirim hissi.** Konuşma algılandığı an kısa bir "duydum" sinyali ver (terminalde gösterge ya da hafif bip).
   Algılanan gecikme gerçek gecikmeden daha önemli.

### Kabul kriterleri (Gazebo açıkken, Selman'ın laptopunda)
| Ölçüt | Hedef |
|---|---|
| Konuşma sonu → CAN'e komut (onaysız) | p50 ≤ 0.7 s, p95 ≤ 1.2 s |
| "dur" söylenişi → ESTOP 0x010 | p95 ≤ 0.4 s |
| Onaylı tam akış ("Toros, …" → vinç hareket) | ≤ 4 s |

Ayrıca:
- Komut doğruluğu mevcut seviyeden **düşmeyecek**. Yanlış eylem = 0, kaçan STOP = 0.
- Sonuç README'ye önce/sonra tablosu olarak girecek. Bu, MPG sunumunda "ölçtüm, darboğazı buldum, çözdüm" hikâyesi olacak.

## F2 — Güvenlik açığı: TTS konuşurken "dur" duyulmuyor
`tts.py` konuşurken mikrofonu tamamen kapatıyor (`listener.paused = True`). Bu yüzden vinç konuşurken söylenen "dur" kaybolur.
Gerçek bir vinçte bu kabul edilemez.
- Mikrofon TTS sırasında açık kalsın. O sırada **sadece STOP** kabul edilsin (barge-in).
- Hoparlörden kendi sesini duyma sorunu: Vinç cümlelerinin içinde "dur" geçenler var ("Durduruldu.", "Görev durduruldu.").
  Bu cümleler çalarken STOP'u yok say ya da enerji/yankı kontrolü yap. Vinç kendi sesiyle kendini durdurmamalı.
- Test: vinç onay sorusunu okurken "dur" denince ESTOP gitmeli, vinç bir şey söylerken ESTOP gitmemeli.

## F3 — Çarpışma kontrolü (sunumda "sonraki aşama" olarak duruyordu, zaman varsa yapılır)
Kaynak: Ecker et al. 2025, *Efficient Collision Detection for Long and Slender Robotic Links in Euclidean Distance Fields* (orman vinci).
- `sites.yaml`'daki engellerden (binalar, konteynerler, diğer yükler) önceden bir **Öklid mesafe alanı (EDF)** grid'i hesapla (`scipy.ndimage.distance_transform_edt`, 0.2 m çözünürlük).
- Bom ve taşınan yük ince uzun parçalar olarak modellenir: segment + yarıçap.
- `Plan` her hareketin yörüngesini örnekler. Herhangi bir noktada mesafe < yarıçap + emniyet payı ise:
  - önce alternatif dene (diğer yönden dön, yükü daha yükseğe kaldır),
  - olmazsa `UNREACHABLE`/yeni bir `COLLISION` koduyla reddet ve sesli söyle: "Bu hareket binaya çarpar, yapılmadı."
  - DBC'ye yeni bir ACK kodu eklenirse `gen_phrases` yeniden çalıştırılmalı.
- Makaledeki gibi küre ayrıştırmasıyla hız karşılaştırması küçük bir benchmark olarak README'ye eklenebilir.
- Demo senaryosu: atölye binasının arkasına doğru taşıma komutu verilir, vinç reddeder ya da yolunu değiştirir.

## F4 — Test ve CI (işe alımda kod kalitesini gösterir)
- `tests/` altında pytest:
  - `parse` (olumsuzluk, ek, iki komut, wake gate, ünsüz yumuşaması)
  - geometri / IK
  - `vision_core` sentetik sahne testleri (önceki oturumda 72/72 geçti, senaryo üreticisini repoya taşı)
  - DBC encode/decode
  - controller uçtan uca, ROS stub'larıyla
  - kamerada yanlış yük → `VISION_MISMATCH`
- GitHub Actions: ROS gerektirmeyen testler her push'ta çalışsın. README'ye rozet ekle.
- `report.py` crane komutlarını da kapsasın: doğruluk, yanlış eylem, kaçan STOP, gecikme p50/p95.

## F5 — Operatör paneli (opsiyonel, demo etkisi yüksek)
Tek pencerede şunlar görünsün:
- canlı transkript,
- wake/onay durumu,
- son CAN çerçeveleri (çözülmüş halde),
- vinç durumu,
- kanca kamerası,
- gecikme göstergesi.

Basit tut: FastAPI + WebSocket + tek HTML ya da OpenCV penceresi. Selman'a hangisini istediğini sor.

## F6 — Gürültü ve çok kişi testi (Aşama 6)
`collect_test.py` ile en az 3 kişi ve 2 gürültü tipi (müzik, makine/motor sesi kaydı) üzerinde test et.
Sonuçlar README'deki değerlendirme tablosuna girsin. Selman insan bulduğunda yapılacak; script ve talimat şimdiden hazır olsun.

## F7 — Demo paketi
- `DEMO.md`: sunum günü adım adım akış. Öncesi kontrol listesi, 3 senaryo (normal taşıma, kamerayla yanlış yük yakalama, "dur"),
  bir şey bozulursa B planı.
- Yedek video: `scripts/record_demo.sh`. Gazebo + kamera penceresi + terminal ekran kaydı (ffmpeg x11grab) ve ses birlikte alınsın.
- README son hali: mimari diyagramı, gecikme tablosu, güvenlik kuralları, yol haritası.
  Yol haritasında Jetson'a taşıma, Whisper ince ayarı, gerçek CAN donanımı (PCAN) ve konuşmacı doğrulama olsun.

## Kapsam dışı (şimdilik)
- Sunum slaytları (Claude uygulamasında ayrıca hazırlanacak)
- Nav2
- DBC'den otomatik kod üretimi
- TurtleBot tarafı (dondurulmuş)
