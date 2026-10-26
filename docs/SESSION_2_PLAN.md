Oturum 2 — 3-4 saatlik plan

Bu dosyayı docs/SESSION_2_PLAN.md olarak repoya koy ve sırayla uygula. Her bloğun sonunda: testler geçmeli, commit atılmalı, Selman'a 3-5 satırlık özet verilmeli (ne değişti, ölçüm, risk). Bir blok süresini %50'den fazla aşarsa durdur, durumu raporla ve devam edip etmeyeceğini sor.

Sorularının cevapları (Selman onayladı)
Vosk: onay. pip install vosk ve vosk-model-small-tr kurulsun. Model models/ altına iner ve git'e girmez. İndirme komutu README'ye yazılsın.
.gitignore düzeltmesi: evet, ayrı bir commit. Dosyanın adını .gitignore yap. Takip edilen *.pyc, __pycache__, *.wav, crane/voices/ dosyalarını git rm -r --cached ile takipten çıkar. Diskten silme. tests/audio/ için istisna koy, test sesleri repoda kalsın.
Adım 4-5 (bip, kısa onay sorusu): evet. Yeni cümle listesini çıkar, Selman gen_phrases.py ile bir kez üretecek.
Thread varsayılanı: Selman'ın Gazebo ölçümü gelene kadar 6 kalsın.
Gazebo / vcan / mikrofon: Bu oturum Selman'ın laptopunda çalışıyorsa (ros2, gazebo ve ip link show vcan0 erişilebilirse) ölçümleri kendin koş. Değilse her blok için Selman'ın tek seferde çalıştıracağı bir komut listesi hazırla.
Çalışma f0-f1-latency branch'inde devam etsin. Oturum sonunda main'e PR açılacak şekilde hazırla, merge'ü Selman yapar.

Blok 1 (≈75 dk) — Hibrit tanıma: Vosk hızlı yol + Whisper doğrulama + "dur" araya girme

Kavram: Whisper her sesi 30 s'ye tamamladığı için en kısa kelime bile ~1.3 s sürüyor. Vosk ise akış halinde ve küçük bir sözlükle çalışıyor; konuşma biterken sonuç zaten hazır oluyor. Güvenlik kararını iki tanıyıcının uyuşması veriyor.

Sözlük: sites.yaml, crane_commands.py ve wake word'den otomatik üretilsin. İçinde şunlar olsun:
toros
dur / durdur / stop
evet / hayır / iptal / onaylıyorum
yük ve alan adlarının ekli halleri (-ı/-yı/-ya/-dan/-e…)
fiiller
[unk]
Elle liste yazma.
fast_asr.py: KaldiRecognizer(model, 16000, grammar_json). Her 32 ms'lik parça doğrudan beslenir, VAD'i beklemez.
Kısmi sonuçta "dur" ailesinden bir kelime çıkarsa ESTOP hemen gönderilir. Kelime güveni (SetWords(True)) bir eşiğin üstünde olmalı.
Final sonuç parse()'a gider.
Karar mantığı. voice_crane.py'de, mevcut handle() akışını koruyarak:
STOP: Vosk ya da Whisper, hangisi önce duyarsa → ESTOP. Yanlış durdurma güvenli taraftır.
Evet / hayır / wake word: Vosk yeterli.
Hareket komutu: Vosk komutu ver, güven yüksek olsun ve Whisper'ın spekülatif sonucu aynı komutu versin → gönder. Vosk yüksek güvenle verdi ama Whisper henüz bitmediyse en fazla 400 ms daha Whisper beklenir. İkisi farklı komut söylerse → hareket yok, "Anlaşılmadı."
Bu kararı tek bir saf fonksiyona koy: decide(vosk_result, whisper_result) -> action. Tablo testleriyle kapsa.
Barge-in (F2). TTS çalarken mikrofon kapanmasın, Vosk dinlemeye devam etsin ve o sırada sadece STOP kabul edilsin. Kendi sesini duymama kuralı: içinde "dur" geçen cümleler ("Durduruldu.", "…durduruldu.") çalarken STOP yok sayılır. Bu liste all_phrases()'tan otomatik çıkarılsın. Test: onay sorusu okunurken "dur" → ESTOP; "Durduruldu." çalarken → ESTOP yok.
Bip ve kısa onay. Sadece "Toros" denince ~150 ms'lik bir bip çalsın (dosya numpy ile üretilir). Onay sorusu "Kırmızı kasa, depoya. Onay?" biçiminde olsun. Yeni cümleler all_phrases()'a girsin.
Bench: Bu üç profil karşılaştırılsın:
baseline
early (önceki oturum)
hybrid
Hedefler:
komut → CAN p50 ≤ 0.7 s
dur → ESTOP p95 ≤ 0.4 s
yanlış eylem = 0
"vinç dur" artık yakalanıyor

Blok 2 (≈30 dk) — Gerçekçi ve zor test seti

Piper'ın Türkçesi kötü ("evet" → "pivot"), bu yüzden doğruluk rakamları anlamsız kalıyor.

Sentetik seti edge-tts'in Türkçe sesleriyle yeniden üret: tr-TR-AhmetNeural ve tr-TR-EmelNeural, hız -10/0/+15%, perdeye küçük oynamalar. Selman'ın ElevenLabs sesi varsa o da kullanılsın. Komut başına 4-6 varyasyon, toplam ~250 dosya. Wake + komut, sadece wake, dur, evet/hayır, olumsuz cümleler ("sakın taşıma") ve hareket üretmemesi gereken sohbet cümleleri olsun.
Gürültü artırma: Şunlar SNR 20 / 10 / 5 dB'de karıştırılsın:
sentetik motor/hidrolik uğultusu (düşük frekanslı harmonikler + pembe gürültü)
insan uğultusu (başka cümlelerin üst üste bindirilmesi)
geri vites bip sesi
report.py sonuçları gürültü seviyesine göre ayrı versin. Kolonlar: doğruluk, yanlış eylem, kaçan STOP, yanlış STOP, gecikme p50/p95.
scripts/record_my_voice.py: Selman'ın 30 cümleyi ekranda okuyup kaydettiği ve manifest.csv'yi otomatik dolduran bir kayıt aracı. Gerçek tablo bununla çıkacak.

Blok 3 (≈60 dk) — Çarpışma kontrolü (EDF): MPG için en güçlü mühendislik parçası

Kavram: Sahadaki engellerden bir mesafe alanı önceden bir kez hesaplanır. Bom ve yük "kalın çizgi" (kapsül) olarak modellenir. Her hareket örneklenir; herhangi bir noktada mesafe kapsülün yarıçapı + emniyet payından küçükse hareket çarpar. Referans: Ecker et al. 2025 (orman vinci, EDF).

crane/collision.py:
3B voxel grid, 0.25 m çözünürlük. İçinde sites.yaml'daki binalar, konteyner yığınları, direkler ve diğer yükler olsun. Bunlar sites.yaml'da yoksa gen_world.py'deki sahne nesnelerinden ortak bir obstacles listesine taşı. Tek kaynak kuralını koru.
scipy.ndimage.distance_transform_edt kullanılsın, sonuç .npy dosyasına önbelleklensin.
check_segment(p0, p1, radius) fonksiyonu:
Bom için: mafsal → bom ucu, r ≈ 0.35 m.
Halat + yük için: bom ucu → yükün alt köşeleri, yükün yarı köşegeni kadar yarıçap.
Segment boyunca adım adım örnekle ve trilinear interpolasyonla mesafeyi oku.
Plan'a entegrasyon: her move adımı slew/luff/tele/hoist interpolasyonuyla 20-50 noktada kontrol edilsin. Çarpışma varsa sırayla:
diğer yönden dön,
yükü daha yükseğe kaldırıp öyle dön,
hâlâ çarpıyorsa reddet.
Ret sebebi uçtan uca gitsin:
controller'da COLLISION kodu,
DBC'de ACK Result değeri 10 "COLLISION",
sesli cevap: "Bu hareket binaya çarpar, yapılmadı." (SONUC_SESLI ve gen_phrases listesine eklenir).
Görselleştirme: hiçbir hareket şu an çarpmıyorsa bir demo senaryosu ekle, mesela engellerin arkasındaki bir hedef. Kanca kamerası penceresinde ya da RViz MarkerArray'de çarpışma noktası kırmızı küre olarak görünsün.
Benchmark: tek kontrolün süresi (µs), kontrol edilen nokta sayısı. Makaledeki gibi bir küre ayrıştırması alternatifiyle kısa karşılaştırma tablosu README'ye girsin.
Testler:
binanın içinden geçen segment → çarpışma
açık alandaki segment → serbest
planlayıcı yolunu değiştirdiğinde → kabul
hiçbir yol yoksa → COLLISION

Blok 4 (≈30 dk) — Test ve CI
tests/ altında pytest:
parse ve WakeGate (olumsuzluk, ek, iki komut, ünsüz yumuşaması)
decide() tablosu
geometri / IK gidiş-dönüş
vision_core sentetik sahneler (önceki oturumdaki 72 senaryoluk üreticiyi repoya taşı)
DBC encode/decode ve sites.yaml ↔ DBC tutarlılığı
controller uçtan uca, ROS stub'ları ile:
MOVE → kamyon kasasıyla taşıma
yanlış yük → VISION_MISMATCH
çarpışma → COLLISION
STOP her aşamada
.github/workflows/ci.yml: Ubuntu, Python 3.10, ROS gerektirmeyen testler, ruff ile lint. README'ye rozet eklensin.
Hedef: pytest -q 30 saniyenin altında bitsin.

Blok 5 (≈30 dk) — Demo paketi ve README
DEMO.md: sunum günü akışı.
5 dakikalık kontrol listesi: vcan0, sesler, mikrofon seviyesi, Gazebo RTF.
4 senaryo: normal taşıma (kamyon kasası ile), kamerayla yanlış yük yakalama, çarpışma reddi, vinç konuşurken "dur".
Her biri için B planı olarak --text modu.
scripts/record_demo.sh: ffmpeg x11grab ile ekran ve ses kaydı (yedek video).
README son hali:
mimari diyagramı (mermaid)
"Gecikme: 17.7 s → X s" önce/sonra tablosu ve darboğaz hikâyesi (temperature fallback, prompt sızıntısı)
güvenlik kuralları tablosu
çarpışma benchmark'ı
gürültü dayanıklılık tablosu
yol haritası: Jetson, gerçek CAN (PCAN), Whisper ince ayarı, konuşmacı doğrulama

Zaman kalırsa (öncelik sırasıyla)
Operatör paneli: FastAPI + WebSocket + tek HTML. İçinde canlı transkript (Vosk kısmi + Whisper final), karar sebebi, çözülmüş CAN çerçeveleri, vinç durumu, kanca kamerası (MJPEG) ve gecikme göstergesi olsun.
ros2 bag ile bir demo kaydı ve tekrar oynatma komutu.

Değişmez kurallar (hatırlatma)
CLAUDE.md'deki 6 güvenlik kuralı bozulmaz. Her blok bunları test ederek kapanır.
Mevcut yaklaşımın üstüne kurulur. Bir dosyayı baştan yazmak gerekirse önce sor.
Her performans iddiası bench tablosuyla desteklenir.
