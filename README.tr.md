<p align="center">
  <img src="docs/assets/podmedia-logo.png" width="440" alt="PodMedia — Personal Media Center Orchestrator">
</p>

# <img src="docs/assets/logo-icon.png" width="32" align="absmiddle" alt="PodMedia"> PodMedia

**PodMedia**, **Windows, macOS ve Linux** için geliştirilmiş, tamamen yerel çalışan (zero-telemetry), **Podman veya Docker** tabanlı, ferah açık & sinema koyu temalı, açık kaynak **Kişisel Medya Merkezi Orkestratörü**dür.

[English](README.md) · [Türkçe](README.tr.md) · [Kullanım Kılavuzu](docs/USAGE.tr.md) · [AI Ajan Rehberi](AGENTS.md) · [Proje Sayfası](https://semudu.github.io/podmedia/)

---

## ✨ Öne Çıkan Özellikler

- **Podman & Docker Tam Uyumu:** `podman` veya `docker` kurulumunu otomatik algılar; standart Compose Specification uyumlu `compose.yaml` dosyaları (`external: true` ağ, parametrik `PUID`/`PGID` ve SELinux dostu `:z` izinleri) ile 3 işletim sisteminde sorunsuz çalışır.
- **Sabit Ana Sürüm & Tek Tıkla Geri Alma:** Konteynerler otomatik arka plan güncellemesi yerine doğrulanmış sabit sürümlerle çalışır; **Yönetim** sekmesinden istediğiniz servisi tekil olarak güncelleyebilir, sorun olursa tek tıkla ana sürüme geri dönebilirsiniz.
- **Yasal Uyumlu Varsayılan Kurulum:** Yeni kurulumlarda yalnızca kişisel medya sunucusu olarak başlar (**Jellyfin** varsayılan %100 ücretsiz/açık kaynak veya opsiyonel **Plex** + `PLEX_CLAIM`); otomasyon eklentileri isteğe bağlıdır.
- **5 Adımlı Sıfır-Dokunuş Web Kurulum Sihirbazı:**
  1. Sistem & Konteyner Motoru Hazırlık Kontrolü *(kapalıysa tek tık başlatma)*
  2. Medya Sunucusu (**Jellyfin** kullanıcı/şifre veya **Plex Claim**)
  3. Depolama & Harici Arşiv Diski Seçimi
  4. Opsiyonel Modüller & Harici Hesaplar *(VPN, Bazarr, Jellyseerr, Müzik)*
  5. Tarayıcıdan otomatik **Saat Dilimi (`TZ`)**, **Tailscale** kontrolü ve tek tıkla başlatma
- **Akıllı Altyazı (Bazarr + `ffsubsync` + Subzero):** TR/EN profili, dahili ücretsiz sağlayıcılar, 23.976/25 fps kayma düzeltmesi (`ffsubsync`), metin temizliği ve PGS/VobSub eleme kurulumda otomatik hazırlanır.
- **Harici Disk Uyku Modu (`0 RPM`):** Windows’ta yalnızca `.podmedia_disk_id` ile kayıtlı arşiv diskinizi tanır; servisler durduğunda diski güvenle ayırıp uyku moduna alır.
- **Otomatik Ağ & IP Bekçisi:** Wi-Fi ↔ Ethernet geçişi veya DHCP değişiminde yerel IP ve Tailscale adresini servislere ve webhook’lara otomatik eşitler.
- **Yapay Zeka Ajanları ile Tam Uyum:** `setup.py --doctor --json`, `setup.py --non-interactive --json`, `/api/v1/schema`, [llms.txt](llms.txt), [AGENTS.md](AGENTS.md) ve [SKILL.md](skills/podmedia/SKILL.md).

---

## 🚀 Hızlı Kurulum (Tek Satır)

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/semudu/podmedia/main/scripts/install.ps1 | iex
```

**macOS & Linux (Bash):**
```bash
curl -fsSL https://raw.githubusercontent.com/semudu/podmedia/main/scripts/install.sh | bash
```

Ardından tarayıcıda **`http://localhost:3000`** adresini açıp 5 adımlı kurulum sihirbazını tamamlamanız yeterlidir. *(Windows’ta Podman ile yerel ağdan telefon/TV erişimi için `scripts\network\fix_plex_access.bat` dosyasını bir kez Yönetici olarak çalıştırın.)*

### Yapay Zeka Ajanı (Headless) Kurulumu
```bash
git clone https://github.com/semudu/podmedia.git
cd podmedia
python setup.py --doctor --json
python setup.py --non-interactive --server jellyfin --modules bazarr --subtitles tr,en --tz Europe/Istanbul --json
```

---

## 📖 Gizlilik, Güvenlik ve Lisans
- [Kullanım Kılavuzu (Mobil Ana Ekran Uygulaması, Disk Uyku & Güncellemeler)](docs/USAGE.tr.md)
- [Gizlilik Politikası (Sıfır Telemetri — PRIVACY.md)](PRIVACY.md)
- [Güvenlik Rehberi (SECURITY.md)](SECURITY.md)
- [Üçüncü Parti Lisans & Marka Bildirimi (THIRD_PARTY_NOTICES.md)](THIRD_PARTY_NOTICES.md)
- [Akıllı Ev & `/api/v1` REST API Rehberi](docs/SMART_HOME.md)
- **Lisans:** [MIT License](LICENSE)

> **Bilgilendirme:** PodMedia yalnızca kullanıcının kendi kişisel medya arşivi ve yasal kaynaklarıyla kullanım içindir; önceden tanımlı tracker, indeks veya telifli içerik içermez.
