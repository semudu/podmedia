# PodMedia Kullanım Kılavuzu

[English](USAGE.md) · [Türkçe](USAGE.tr.md) · [Akıllı Ev & REST API](SMART_HOME.md) · [README](../README.tr.md)

**PodMedia**'yı kurduktan sonra günlük hayatta verimli kullanmak, iPhone / iPad / Android / macOS'a tam ekran uygulama kısayolu olarak eklemek, harici arşivi `0 RPM` uyku moduna almak ve konteyner güncellemelerini güvenle yönetmek için pratik kullanım rehberidir.

---

## 1. İlk Açılış & Kurulum Sihirbazı

1. PodMedia'yı başlatın:
   - **Windows:** `.\scripts\start.bat` dosyasını çalıştırın (veya Başlat Menüsünden **PodMedia**'yı açın).
   - **macOS / Linux:** `./scripts/start.sh` betiğini çalıştırın.
2. Tarayıcınızda **`http://localhost:3000`** adresini açın ve **5 Adımlı Web Kurulum Sihirbazı**'nı tamamlayın:
   - **1. Sistem Hazırlığı:** Podman veya Docker durumunu kontrol eder; kapalıysa tek tıkla başlatma butonu sunar.
   - **2. Medya Sunucusu:** Varsayılan ücretsiz açık kaynak **Jellyfin** veya isteğe bağlı **Plex** (`PLEX_CLAIM`) seçimini yapın.
   - **3. Depolama & Harici Disk:** Yerel medya klasörünüzü ve varsa harici USB arşiv diskinizi seçin.
   - **4. Opsiyonel Modüller & Hesaplar:** Yalnızca istediğiniz eklentileri (İndirme Otomasyonu, Bazarr Altyazı, Gluetun VPN, Jellyseerr, Müzik/Slskd) aktif edin.
   - **5. Saat Dilimi & Tailscale:** Tarayıcıdan saat diliminizi (`TZ`) otomatik alır, Tailscale ağını kontrol eder ve kurulumu tek tıkla uygular.
3. **Windows + Podman Yerel Ağ & Mobil Erişim (Tek Seferlik):**  
   Ev ağındaki iPhone, iPad, Android telefon veya Apple TV / Smart TV'den `:3000`, Jellyfin (`:8096`) veya Plex (`:32400`) portlarına erişebilmek için `scripts\network\fix_plex_access.bat` dosyasına sağ tıklayıp **Yönetici olarak çalıştır** deyin.

---

## 2. Günlük Kullanım (Ana Sayfa, Yönetim & Sistem Tepsisi)

- **Ana Sayfa (`Home`):**
  - Kurulumda seçtiğiniz modüllere göre dinamik mod kartları sunar (**Video & Sinema**, **İndirme Otomasyonu**, **Müzik Arşivi**).
  - Tek tıkla modları başlatıp durdurabilir, medya oynatıcı linklerine geçebilir, üst bardan **Açık / Sinema Koyu** tema ile **TR / EN** dil değişimi yapabilirsiniz.
- **Yönetim (`Admin`):**
  - Servis açma/kapama anahtarları ve port bağlantıları sade bir listede tutulur.
  - Yalnızca katalogda test edilmiş yeni bir sürüm yayınlandığında ilgili servisin yanında tek tık **`↑ Güncelle`** düğmesi görünür.
  - Alt kısımdaki **Ayarlar** akordeonunda boşta kapanma tercihi, disk araçları, manuel sürüm kontrolü ve tek tık geri alma (**Rollback**) bulunur.
- **Sistem Tepsisi (Tray):**
  - İşletim sisteminizin açık/koyu görev çubuğu temasına uyum sağlar.
  - Seçili medya sunucunuza (**Plex Web** veya **Jellyfin**, varsa **Jellyseerr**) doğrudan geçiş, mod başlatma/durdurma, **Harici Diski Uyut (`0 RPM`) / Uyandır** ve temiz **Çıkış** seçeneklerini sunar.

---

## 3. Telefon ve Tablet'te Uygulama Gibi Kullanım ("Ana Ekrana Ekle")

PodMedia, Safari ve Chrome için tam opak siyah arka planlı özel **iOS App Icon** (`180×180` ve `512×512`) ile **Web App Manifest** (`/manifest.webmanifest`) sunar. Böylece adres çubuğu olmadan, yerel bir iOS/Android uygulaması gibi tam ekran çalışır.

### iPhone / iPad (iOS Safari)
1. Telefonunuzun ev Wi-Fi ağına (veya dışarıdayken **Tailscale** ağına) bağlı olduğundan emin olun.
2. **Safari**'yi açın ve adres çubuğuna yazın:
   - Ev ağında: `http://<BILGISAYAR_IP>:3000`
   - Ev dışından (Tailscale ile): `http://<TAILSCALE_IP>:3000`
3. Ekranın altındaki/üstündeki **Paylaş** (`□↑`) simgesine dokunun.
4. Menüden **Ana Ekrana Ekle** (*Add to Home Screen*) seçeneğine dokunun.
5. Adını **PodMedia** olarak onaylayıp sağ üstten **Ekle**'ye dokunun.

> **İkon Önbelleğini Yenileme İpucu:** Daha önce eski PodMedia kısayolunu ana ekrana eklediyseniz iOS eski simgeyi önbellekte tutabilir. Eski kısayolu ana ekrandan kaldırıp Safari'de sayfayı bir kez yeniledikten sonra **Paylaş → Ana Ekrana Ekle** adımını tekrarlayın; siyah arka planlı, kenarları pürüzsüz yeni ikon görünecektir.

### Telefondan Tek Dokunuşla Uyandırma İpucu (`idle_exit = false`)
PodMedia'yı çoğunlukla iPhone, Apple TV veya Siri Kestirmeleri üzerinden açıp kapatıyorsanız:
- **Yönetim → Ayarlar** bölümünden **Boşta Tamamen Kapan** seçeneğini **kapatın** (`idle_exit = false`).
- Medya konteynerleri ve harici disk durur (`0 RPM`), ancak PodMedia ~15 MB bellek kullanan hafif bir dinleyici olarak `3000` portunda bekler; böylece bilgisayara dokunmadan telefondan tek tıkla sinema modunu uyandırabilirsiniz.
- *(Arka planda hiç işlem kalmasını istemiyorsanız bu ayarı açık bırakabilirsiniz.)*

### Android (Chrome)
1. Chrome'da `http://<BILGISAYAR_IP>:3000` (veya `http://<TAILSCALE_IP>:3000`) adresini açın.
2. Sağ üst **`⋮`** menüsünden **Ana ekrana ekle / Uygulamayı yükle** seçeneğini seçin.

### macOS (Safari 17+)
1. Safari'de `http://localhost:3000` (veya yerel IP) sayfasını açın.
2. Üst menüden **Dosya → Dock'a Ekle…** seçeneğiyle masaüstü web uygulaması olarak kaydedin.

---

## 4. Harici Arşiv Diski Uyku Modu (`0 RPM`) ve Aktarım

- Windows'ta yalnızca `.podmedia_disk_id` imza dosyası ve donanım seri numarasıyla **kayıtlı arşiv diskinizi** hedef alır; sistemdeki diğer disklere kesinlikle müdahale etmez.
- **Aktar** düğmesi yerel geçici klasördeki içerikleri harici diske taşır.
- Diski kullanan tüm servisler durdurulduğunda (veya Ana Sayfa / Tepsi / `/api/v1/disk/sleep` ile uyku tetiklendiğinde) disk güvenle ayırılıp **`0 RPM`** bekleme moduna geçirilir; gereksiz ses ve aşınma önlenir.

---

## 5. Doğrulanmış Güncellemeler & Tek Tık Geri Alma (Rollback)

PodMedia konteynerleri arka planda **asla kendiliğinden otomatik güncellemez**:
- Tüm servisler testlerden geçmiş sabit sürümlerle ([`versions.json`](../versions.json)) çalışır.
- PodMedia yalnızca yeni doğrulanmış sürüm kontrolü yapar (sıfır telemetri, salt okunur `versions.json` sorgusu).
- Yeni bir sürüm hazır olduğunda **Yönetim** satırında **`↑ Güncelle`** düğmesi belirir.
- Dilerseniz **Yönetim → Ayarlar** altında tüm sürüm numaralarını görebilir, **Doğrulanmış Sürümleri Kontrol Et** diyebilir veya güncellediğiniz bir servisi tek tıkla önceki sürümüne (**Geri Al / Rollback**) döndürebilirsiniz.

---

## 6. Otomatik Ağ / IP Senkronizasyonu & Tailscale

- Başlangıçta ve her 120 saniyede bir aktif yerel ağ (LAN) ve Tailscale IP adreslerini izler (`run/network_state.json`).
- **Wi-Fi ↔ Kablolu Ethernet** geçişi veya modem kaynaklı IP değişiminde oynatıcı reklam adresleri, `*arr AllowedHosts`, Bazarr ve Plex webhook ayarları otomatik güncellenir.
- **Tailscale** ile ev dışındayken de `http://<TAILSCALE_IP>:3000` üzerinden kontrol paneline erişebilirsiniz.

---

## 7. Hızlı Sorun Giderme

| Durum | Çözüm |
| :--- | :--- |
| Telefon veya TV yerel ağdan `:3000` / Plex / Jellyfin'e bağlanamıyor | Windows'ta bağlı olduğunuz Wi-Fi/Ethernet profilinin **Özel (Private)** ağ olduğundan emin olun ve `scripts\network\fix_plex_access.bat` dosyasını bir kez **Yönetici olarak** çalıştırın. |
| Konteyner motoru çalışmıyor | Windows/macOS'ta `podman machine start` veya Docker Desktop'ı başlatın; ya da sihirbazdaki **Başlat** butonunu kullanın. |
| Gizli bilgileri paylaşmadan durum raporu almak istiyorum | Terminalde `python setup.py --doctor --json` çalıştırın (tüm anahtar ve şifreleri maskeler). |
| Siri Kestirmeleri / Home Assistant / Homebridge entegrasyonu | [Akıllı Ev & `/api/v1` REST API Rehberi](SMART_HOME.md) ve `GET http://127.0.0.1:3000/api/v1/schema` sayfasına bakın. |
