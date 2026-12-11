"""Akıllı İlaç Kutusu bulut uyumlu HTTP ve JSON API sunucusu."""

import hmac
import json
import os
import re
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# Render bulut loglarının anında görünmesi için satır tamponlamayı aç
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)

from database import VeritabaniYoneticisi
from scheduler import (
    arka_plan_zamanlayici_baslat,
    istanbul_simdi,
    otomatik_alarm_kontrol_et,
    sonraki_ilac_hesapla,
)

TABAN_KLASOR = os.path.dirname(os.path.abspath(__file__))


def _panel_klasoru_bul() -> str:
    """HTML şablonlarının bulunduğu klasörü Windows ve Linux'ta güvenli bulur."""
    for aday in ("akllıilacpaneli", "akilliilacpaneli", "templates"):
        aday_yol = os.path.join(TABAN_KLASOR, aday)
        if os.path.isfile(os.path.join(aday_yol, "index.html")):
            return aday_yol
    for oge in os.listdir(TABAN_KLASOR):
        aday_yol = os.path.join(TABAN_KLASOR, oge)
        if os.path.isdir(aday_yol) and os.path.isfile(
            os.path.join(aday_yol, "index.html")
        ):
            return aday_yol
    return os.path.join(TABAN_KLASOR, "akllıilacpaneli")


PANEL_KLASORU = _panel_klasoru_bul()
SABLON_YOLU = os.path.join(PANEL_KLASORU, "index.html")
VT_SABLON_YOLU = os.path.join(PANEL_KLASORU, "veritabani.html")

# Render dinamik PORT ortam değişkeni atar; yerelde varsayılan 8080 kullanılır
PORT = int(os.environ.get("PORT", "8080"))

# Bulutta Render Environment Variables üzerinden API_KEY okunur; yerelde 'ilac2026'
VARSAYILAN_YEREL_ANAHTAR = "ilac2026"
API_KEY = os.environ.get("API_KEY", "").strip() or VARSAYILAN_YEREL_ANAHTAR
YEREL_VARSAYILAN_KULLANILIYOR = not bool(os.environ.get("API_KEY", "").strip())

# ESP32'den bu süre (sn) içinde okuma geldiyse cihaz "Bağlı (Çevrimiçi)" sayılır
ESP32_CEVRIMICI_SURESI_SN = 15

db = VeritabaniYoneticisi()


class BulutHTTPServer(ThreadingHTTPServer):
    """Hem ESP32 hem Safari isteklerini aynı anda işleyen çoklu bağlantılı sunucu."""

    allow_reuse_address = True
    daemon_threads = True


class IlacBulutSunucusu(BaseHTTPRequestHandler):  # pylint: disable=invalid-name
    """HTTP ve REST API isteklerini yöneten sunucu sınıfı."""

    timeout = 15

    def _api_anahtari_dogrula(self) -> bool:
        """İstekteki X-API-Key başlığını güvenli şekilde doğrular."""
        gelen_anahtar = (self.headers.get("X-API-Key") or "").strip()
        if not gelen_anahtar:
            return False
        return hmac.compare_digest(
            gelen_anahtar.encode("utf-8"),
            API_KEY.encode("utf-8"),
        )

    def _govdeyi_tuket(self):
        """Gelen POST gövdesini okuyup boşaltarak HTTP bağlantısını temiz tutar."""
        uzunluk = int(self.headers.get("Content-Length", "0") or "0")
        if 0 < uzunluk <= 16 * 1024:
            _ = self.rfile.read(uzunluk)

    def _istek_govdesi_json_oku(self) -> dict:
        """POST / PUT isteklerindeki JSON verisini güvenli boyutta okur."""
        uzunluk = int(self.headers.get("Content-Length", "0") or "0")
        if uzunluk <= 0:
            return {}
        if uzunluk > 16 * 1024:
            raise ValueError("İstek boyutu çok büyük.")
        ham = self.rfile.read(uzunluk).decode("utf-8")
        return json.loads(ham)

    def yanit_ver(
        self,
        icerik: str,
        tip: str = "text/plain",
        durum_kodu: int = 200,
        sadece_baslik: bool = False,
    ):
        """HTTP yanıt başlıklarını ve gövdesini gönderir."""
        govde = icerik.encode("utf-8")
        self.send_response(durum_kodu)
        self.send_header("Content-Type", f"{tip}; charset=utf-8")
        self.send_header("Content-Length", str(len(govde)))
        self.send_header(
            "Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not sadece_baslik:
            self.wfile.write(govde)

    def json_yanit_ver(self, veri: dict, durum_kodu: int = 200):
        """JSON formatında HTTP yanıtı gönderir."""
        self.yanit_ver(
            json.dumps(veri, ensure_ascii=False), "application/json", durum_kodu
        )

    def yetkisiz_yanit_ver(self):
        """401 Yetkisiz Erişim yanıtı döndürür."""
        self.json_yanit_ver(
            {"hata": "Yetkisiz erişim. Geçerli X-API-Key başlığı gerekli."},
            durum_kodu=401,
        )

    def do_HEAD(self):
        """Render bulut sağlık kontrolleri (Health Check) HEAD isteği gönderebilir."""
        ayristirilmis = urlparse(self.path)
        if ayristirilmis.path in ("/", "/health"):
            self.yanit_ver("OK", "text/plain", 200, sadece_baslik=True)
        else:
            self.yanit_ver("", "text/plain", 404, sadece_baslik=True)

    def do_GET(self):
        """Sayfa, sağlık kontrolü, ESP32 durum ve panel okuma isteklerini işler."""
        ayristirilmis = urlparse(self.path)
        yol = ayristirilmis.path
        sorgu = parse_qs(ayristirilmis.query)

        if yol == "/health":
            self.json_yanit_ver({"durum": "OK", "saat_dilimi": "Europe/Istanbul"})
            return

        if yol == "/":
            try:
                with open(SABLON_YOLU, "r", encoding="utf-8") as dosya:
                    html = dosya.read()
                html = html.replace("{{ durum }}", "OFF")
                self.yanit_ver(html, "text/html", 200)
            except FileNotFoundError:
                self.yanit_ver(
                    "templates/index.html dosyasi bulunamadi.", "text/plain", 500
                )
            return

        if yol == "/veritabani":
            try:
                with open(VT_SABLON_YOLU, "r", encoding="utf-8") as dosya:
                    self.yanit_ver(dosya.read(), "text/html", 200)
            except FileNotFoundError:
                self.yanit_ver(
                    "templates/veritabani.html dosyasi bulunamadi.", "text/plain", 500
                )
            return

        if not self._api_anahtari_dogrula():
            self.yetkisiz_yanit_ver()
            return

        otomatik_alarm_kontrol_et(db)

        if yol == "/durum":
            cihaz_tipi = (
                sorgu.get("cihaz", [""])[0] or self.headers.get("X-Device", "")
            ).strip().lower()
            if cihaz_tipi == "esp32":
                db.esp32_goruldu_guncelle()

            durum_bilgisi = db.sistem_durumu_getir()
            self.yanit_ver(durum_bilgisi["alarm_durumu"], "text/plain", 200)
            return

        if yol == "/api/panel":
            sistem = db.sistem_durumu_getir()
            saatler = db.saatleri_listele()
            sonraki = sonraki_ilac_hesapla(saatler)

            son_gorulme = sistem["esp32_son_gorulme"]
            esp32_bagli = bool(
                son_gorulme is not None
                and (time.time() - float(son_gorulme)) <= ESP32_CEVRIMICI_SURESI_SN
            )

            self.json_yanit_ver(
                {
                    "alarm_durumu": sistem["alarm_durumu"],
                    "tetikleme_kaynagi": sistem["tetikleme_kaynagi"],
                    "son_degisim": sistem["son_degisim"],
                    "esp32_bagli": esp32_bagli,
                    "esp32_son_gorulme": son_gorulme,
                    "istanbul_saati": istanbul_simdi().strftime("%H:%M:%S"),
                    "saatler": saatler,
                    "sonraki_ilac": sonraki,
                }
            )
            return

        if yol == "/api/saatler":
            self.json_yanit_ver({"saatler": db.saatleri_listele()})
            return

        if yol == "/api/veritabani":
            vt_adi = (
                "Bulut PostgreSQL (DATABASE_URL)"
                if db.postgres_mi
                else "Yerel SQLite (ilac_kutusu.db)"
            )
            self.json_yanit_ver(
                {
                    "veritabani_tipi": vt_adi,
                    "istanbul_saati": istanbul_simdi().strftime("%H:%M:%S"),
                    "sistem_durumu": db.sistem_durumu_getir(),
                    "ilac_saatleri": db.saatleri_listele(),
                }
            )
            return

        self.json_yanit_ver({"hata": "Sayfa veya API ucu bulunamadı."}, 404)

    def do_POST(self):
        """Manuel ON/OFF, ESP32 fiziksel buton OFF ve ilaç saati eklemeyi işler."""
        if not self._api_anahtari_dogrula():
            self.yetkisiz_yanit_ver()
            return

        ayristirilmis = urlparse(self.path)
        yol = ayristirilmis.path
        sorgu = parse_qs(ayristirilmis.query)

        if yol == "/on":
            self._govdeyi_tuket()
            yeni = db.alarm_durumu_ayarla("ON", kaynak="manuel")
            print(">>> [SAFARI PANEL] KOMUT GELDI: ALARM ON")
            self.yanit_ver(yeni, "text/plain", 200)
            return

        if yol == "/off":
            self._govdeyi_tuket()
            cihaz_tipi = (
                sorgu.get("cihaz", [""])[0] or self.headers.get("X-Device", "")
            ).strip().lower()
            # O anki dakikada ilaç saati varsa günlük kilidi önce işle, sonra OFF yap
            otomatik_alarm_kontrol_et(db)
            if cihaz_tipi == "esp32":
                db.esp32_goruldu_guncelle()
                yeni = db.alarm_durumu_ayarla("OFF", kaynak="esp32_buton")
                print(">>> [ESP32 FIZIKSEL BUTON] BUTON BIRAKILDI -> ALARM OFF")
            else:
                yeni = db.alarm_durumu_ayarla("OFF", kaynak="manuel")
                print(">>> [SAFARI PANEL] KOMUT GELDI: ALARM OFF")
            self.yanit_ver(yeni, "text/plain", 200)
            return

        if yol == "/api/saatler":
            try:
                veri = self._istek_govdesi_json_oku()
                eklenen = db.saat_ekle(
                    saat=veri.get("saat", ""),
                    etiket=veri.get("etiket", "İlaç Hatırlatması"),
                )
                print(
                    f">>> [ILAC SAATI EKLENDI] {eklenen['saat']} - {eklenen['etiket']}"
                )
                otomatik_alarm_kontrol_et(db)
                self.json_yanit_ver(
                    {"mesaj": "İlaç saati kaydedildi.", "kayit": eklenen}, 201
                )
            except ValueError as hata:
                self.json_yanit_ver({"hata": str(hata)}, 400)
            except Exception as hata:  # pylint: disable=broad-exception-caught
                self.json_yanit_ver({"hata": f"Sunucu hatası: {hata}"}, 500)
            return

        self.json_yanit_ver({"hata": "Geçersiz POST adresi."}, 404)

    def do_PUT(self):
        """Mevcut ilaç saatini düzenleme isteklerini işler."""
        if not self._api_anahtari_dogrula():
            self.yetkisiz_yanit_ver()
            return

        yol = urlparse(self.path).path
        eslesme = re.match(r"^/api/saatler/(\d+)$", yol)
        if not eslesme:
            self.json_yanit_ver({"hata": "Geçersiz düzenleme adresi."}, 404)
            return

        saat_id = int(eslesme.group(1))
        try:
            veri = self._istek_govdesi_json_oku()
            guncel = db.saat_guncelle(
                saat_id=saat_id,
                yeni_saat=veri.get("saat", ""),
                yeni_etiket=veri.get("etiket", "İlaç Hatırlatması"),
            )
            print(
                f">>> [ILAC SAATI GUNCELLENDI] ID={saat_id} -> "
                f"{guncel['saat']} ({guncel['etiket']})"
            )
            otomatik_alarm_kontrol_et(db)
            self.json_yanit_ver(
                {"mesaj": "İlaç saati güncellendi.", "kayit": guncel}, 200
            )
        except LookupError as hata:
            self.json_yanit_ver({"hata": str(hata)}, 404)
        except ValueError as hata:
            self.json_yanit_ver({"hata": str(hata)}, 400)
        except Exception as hata:  # pylint: disable=broad-exception-caught
            self.json_yanit_ver({"hata": f"Sunucu hatası: {hata}"}, 500)

    def do_DELETE(self):
        """Mevcut ilaç saatini silme isteklerini işler."""
        if not self._api_anahtari_dogrula():
            self.yetkisiz_yanit_ver()
            return

        yol = urlparse(self.path).path
        eslesme = re.match(r"^/api/saatler/(\d+)$", yol)
        if not eslesme:
            self.json_yanit_ver({"hata": "Geçersiz silme adresi."}, 404)
            return

        saat_id = int(eslesme.group(1))
        silindi = db.saat_sil(saat_id)
        if not silindi:
            self.json_yanit_ver({"hata": "Silinecek ilaç saati bulunamadı."}, 404)
            return

        print(f">>> [ILAC SAATI SILINDI] ID={saat_id}")
        self.json_yanit_ver({"mesaj": "İlaç saati silindi."}, 200)

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        """Konsolun sürekli /durum sorgularıyla dolmaması için sessiz tutar."""


def yerel_ip_bul() -> str:
    """Bilgisayarın yerel Wi-Fi / Hotspot IP adresini otomatik bulur."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as soket:
            soket.connect(("8.8.8.8", 80))
            return soket.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def sunucuyu_calistir():
    """Zamanlayıcıyı ve HTTP sunucusunu başlatır."""
    arka_plan_zamanlayici_baslat(db, kontrol_araligi_sn=5)

    sunucu = BulutHTTPServer(("0.0.0.0", PORT), IlacBulutSunucusu)
    yerel_ip = yerel_ip_bul()
    vt_tipi = (
        "Bulut PostgreSQL" if db.postgres_mi else "Yerel SQLite (ilac_kutusu.db)"
    )
    simdi_saat = istanbul_simdi().strftime("%H:%M:%S")

    print("=" * 60)
    print(" AKILLI ILAC KUTUSU - BULUT UYUMLU IOT SUNUCUSU BASLATILDI")
    print("=" * 60)
    print(f" Saat Dilimi     : Europe/Istanbul (Su an: {simdi_saat})")
    print(f" Veritabani      : {vt_tipi}")
    print(f" Bilgisayar Test : http://localhost:{PORT}")
    print(f" Telefon Safari  : http://{yerel_ip}:{PORT}")
    if YEREL_VARSAYILAN_KULLANILIYOR:
        print(f" Yerel API Key   : {API_KEY}  (Safari panelinde bu anahtari girin)")
    else:
        print(" Bulut API Key   : Ortam degiskeninden (API_KEY) yuklendi")
    print("=" * 60)

    try:
        sunucu.serve_forever()
    except KeyboardInterrupt:
        print("\nSunucu kapatiliyor...")
    finally:
        sunucu.server_close()


if __name__ == "__main__":
    sunucuyu_calistir()
