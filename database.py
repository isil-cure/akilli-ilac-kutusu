"""Akıllı İlaç Kutusu kalıcı veritabanı katmanı (SQLite ve PostgreSQL uyumlu)."""

import importlib
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")
TABAN_KLASOR = os.path.dirname(os.path.abspath(__file__))
YEREL_SQLITE_YOLU = os.path.join(TABAN_KLASOR, "ilac_kutusu.db")
SAAT_FORMAT_REGEX = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def istanbul_simdi_iso() -> str:
    """Türkiye (Europe/Istanbul) saat diliminde anlık zamanı metin olarak döndürür."""
    return datetime.now(ISTANBUL_TZ).strftime("%Y-%m-%d %H:%M:%S")


def saat_dogrula(saat_metni: str) -> str:
    """Saat bilgisinin 'HH:MM' (örn. 08:00, 14:30) formatında olduğunu doğrular."""
    if not isinstance(saat_metni, str):
        raise ValueError("Saat bilgisi metin olmalıdır (örn. 08:00).")
    temiz = saat_metni.strip()
    if re.match(r"^\d:[0-5]\d$", temiz):
        temiz = "0" + temiz
    if not SAAT_FORMAT_REGEX.match(temiz):
        raise ValueError("Geçersiz saat formatı. Lütfen 00:00 - 23:59 arasında seçin.")
    return temiz


class VeritabaniYoneticisi:
    """
    Hem yerel SQLite (bilgisayarınızda test için) hem de bulut PostgreSQL
    (Render üzerinde kalıcı veri saklamak için) ile çalışan veritabanı katmanı.
    """

    def __init__(self, database_url: str | None = None):
        ham_url = (
            database_url
            if database_url is not None
            else os.environ.get("DATABASE_URL", "")
        ).strip()

        # Bazı bulut sağlayıcılar 'postgres://' verir; 'postgresql://' standardına çeviririz
        if ham_url.startswith("postgres://"):
            ham_url = "postgresql://" + ham_url[len("postgres://") :]

        self.database_url = ham_url
        self.postgres_mi = self.database_url.startswith("postgresql://")
        self._kilit = threading.RLock()

        self._psycopg2: Any = None
        if self.postgres_mi:
            try:
                self._psycopg2 = importlib.import_module("psycopg2")
            except ModuleNotFoundError as exc:
                raise RuntimeError(
                    "Bulut PostgreSQL için 'psycopg2-binary' kurulu olmalıdır."
                ) from exc

        self.veritabani_baslat()

    @property
    def _param(self) -> str:
        """SQLite '?' kullanır, PostgreSQL '%s' kullanır."""
        return "%s" if self.postgres_mi else "?"

    @contextmanager
    def _baglanti_ac(self):
        """Güvenli veritabanı bağlantısı açar, işlem bitince commit edip kapatır."""
        with self._kilit:
            if self.postgres_mi and self._psycopg2 is not None:
                conn = self._psycopg2.connect(
                    self.database_url, connect_timeout=10
                )
            else:
                conn = sqlite3.connect(YEREL_SQLITE_YOLU, timeout=10)
                conn.row_factory = sqlite3.Row

            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def veritabani_baslat(self):
        """Tablolar yoksa oluşturur ve varsayılan sistem durumu satırını hazırlar."""
        with self._baglanti_ac() as conn:
            cur = conn.cursor()

            if self.postgres_mi:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS sistem_durumu (
                        id INTEGER PRIMARY KEY,
                        alarm_durumu TEXT NOT NULL DEFAULT 'OFF',
                        son_degisim TEXT,
                        tetikleme_kaynagi TEXT DEFAULT 'baslangic',
                        esp32_son_gorulme DOUBLE PRECISION
                    )
                    """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS ilac_saatleri (
                        id SERIAL PRIMARY KEY,
                        saat TEXT NOT NULL UNIQUE,
                        etiket TEXT NOT NULL DEFAULT 'İlaç Hatırlatması',
                        aktif INTEGER NOT NULL DEFAULT 1,
                        son_tetiklenme_tarihi TEXT DEFAULT '',
                        olusturulma_zamani TEXT
                    )
                    """)
                cur.execute(
                    """
                    INSERT INTO sistem_durumu
                        (id, alarm_durumu, son_degisim, tetikleme_kaynagi)
                    VALUES (1, 'OFF', %s, 'baslangic')
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (istanbul_simdi_iso(),),
                )
            else:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS sistem_durumu (
                        id INTEGER PRIMARY KEY,
                        alarm_durumu TEXT NOT NULL DEFAULT 'OFF',
                        son_degisim TEXT,
                        tetikleme_kaynagi TEXT DEFAULT 'baslangic',
                        esp32_son_gorulme REAL
                    )
                    """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS ilac_saatleri (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        saat TEXT NOT NULL UNIQUE,
                        etiket TEXT NOT NULL DEFAULT 'İlaç Hatırlatması',
                        aktif INTEGER NOT NULL DEFAULT 1,
                        son_tetiklenme_tarihi TEXT DEFAULT '',
                        olusturulma_zamani TEXT
                    )
                    """)
                cur.execute(
                    """
                    INSERT OR IGNORE INTO sistem_durumu
                        (id, alarm_durumu, son_degisim, tetikleme_kaynagi)
                    VALUES (1, 'OFF', ?, 'baslangic')
                    """,
                    (istanbul_simdi_iso(),),
                )

    def sistem_durumu_getir(self) -> dict:
        """Mevcut alarm durumunu ve ESP32'nin son görülme zamanını döndürür."""
        with self._baglanti_ac() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT alarm_durumu, son_degisim, tetikleme_kaynagi, esp32_son_gorulme "
                "FROM sistem_durumu WHERE id = 1"
            )
            satir = cur.fetchone()

        if not satir:
            return {
                "alarm_durumu": "OFF",
                "son_degisim": None,
                "tetikleme_kaynagi": "baslangic",
                "esp32_son_gorulme": None,
            }

        return {
            "alarm_durumu": satir[0],
            "son_degisim": satir[1],
            "tetikleme_kaynagi": satir[2],
            "esp32_son_gorulme": satir[3],
        }

    def alarm_durumu_ayarla(self, yeni_durum: str, kaynak: str = "manuel") -> str:
        """Alarm durumunu 'ON' veya 'OFF' olarak kalıcı veritabanına kaydeder."""
        temiz_durum = "ON" if str(yeni_durum).strip().upper() == "ON" else "OFF"
        p = self._param
        sorgu = (
            f"UPDATE sistem_durumu SET alarm_durumu = {p}, "
            f"son_degisim = {p}, tetikleme_kaynagi = {p} WHERE id = 1"
        )
        with self._baglanti_ac() as conn:
            cur = conn.cursor()
            cur.execute(sorgu, (temiz_durum, istanbul_simdi_iso(), kaynak))
        return temiz_durum

    def esp32_goruldu_guncelle(self):
        """ESP32 sunucudan durum okuduğunda son görülme zamanını günceller."""
        p = self._param
        with self._baglanti_ac() as conn:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE sistem_durumu SET esp32_son_gorulme = {p} WHERE id = 1",
                (time.time(),),
            )

    def saatleri_listele(self) -> list[dict]:
        """Kayıtlı tüm ilaç saatlerini kronolojik sırayla döndürür."""
        with self._baglanti_ac() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT id, saat, etiket, aktif, son_tetiklenme_tarihi, "
                "olusturulma_zamani FROM ilac_saatleri ORDER BY saat ASC"
            )
            satirlar = cur.fetchall()

        return [
            {
                "id": s[0],
                "saat": s[1],
                "etiket": s[2],
                "aktif": bool(s[3]),
                "son_tetiklenme_tarihi": s[4] or "",
                "olusturulma_zamani": s[5] or "",
            }
            for s in satirlar
        ]

    def saat_ekle(self, saat: str, etiket: str = "İlaç Hatırlatması") -> dict:
        """Yeni bir ilaç hatırlatma saati ekler."""
        temiz_saat = saat_dogrula(saat)
        temiz_etiket = (etiket or "").strip()[:40] or "İlaç Hatırlatması"
        olusturulma = istanbul_simdi_iso()
        p = self._param
        kolonlar = "(saat, etiket, aktif, son_tetiklenme_tarihi, olusturulma_zamani)"

        try:
            with self._baglanti_ac() as conn:
                cur = conn.cursor()
                if self.postgres_mi:
                    cur.execute(
                        f"INSERT INTO ilac_saatleri {kolonlar} "
                        f"VALUES ({p}, {p}, 1, '', {p}) RETURNING id",
                        (temiz_saat, temiz_etiket, olusturulma),
                    )
                    sonuc = cur.fetchone()
                    yeni_id = sonuc[0] if sonuc else 0
                else:
                    cur.execute(
                        f"INSERT INTO ilac_saatleri {kolonlar} "
                        f"VALUES ({p}, {p}, 1, '', {p})",
                        (temiz_saat, temiz_etiket, olusturulma),
                    )
                    yeni_id = cur.lastrowid
        except Exception as exc:  # pylint: disable=broad-exception-caught
            hata_metni = str(exc).upper()
            if "UNIQUE" in hata_metni or "DUPLICATE" in hata_metni:
                raise ValueError(f"{temiz_saat} saati zaten listede kayıtlı.") from exc
            raise

        return {
            "id": yeni_id,
            "saat": temiz_saat,
            "etiket": temiz_etiket,
            "aktif": True,
        }

    def saat_guncelle(self, saat_id: int, yeni_saat: str, yeni_etiket: str) -> dict:
        """Mevcut ilaç saatini günceller. Saat değiştiyse günlük kilidi sıfırlar."""
        temiz_saat = saat_dogrula(yeni_saat)
        temiz_etiket = (yeni_etiket or "").strip()[:40] or "İlaç Hatırlatması"
        p = self._param

        try:
            with self._baglanti_ac() as conn:
                cur = conn.cursor()
                cur.execute(
                    f"SELECT saat, son_tetiklenme_tarihi "
                    f"FROM ilac_saatleri WHERE id = {p}",
                    (saat_id,),
                )
                mevcut = cur.fetchone()
                if not mevcut:
                    raise LookupError("Düzenlenmek istenen ilaç saati bulunamadı.")

                eski_saat, eski_tetiklenme = mevcut[0], (mevcut[1] or "")
                yeni_tetiklenme = eski_tetiklenme if eski_saat == temiz_saat else ""

                cur.execute(
                    f"UPDATE ilac_saatleri SET saat = {p}, etiket = {p}, "
                    f"son_tetiklenme_tarihi = {p} WHERE id = {p}",
                    (temiz_saat, temiz_etiket, yeni_tetiklenme, saat_id),
                )
        except LookupError:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            hata_metni = str(exc).upper()
            if "UNIQUE" in hata_metni or "DUPLICATE" in hata_metni:
                raise ValueError(
                    f"{temiz_saat} saati zaten başka bir kayıtta mevcut."
                ) from exc
            raise

        return {
            "id": saat_id,
            "saat": temiz_saat,
            "etiket": temiz_etiket,
            "aktif": True,
        }

    def saat_sil(self, saat_id: int) -> bool:
        """Belirtilen ilaç saatini kalıcı olarak siler."""
        p = self._param
        with self._baglanti_ac() as conn:
            cur = conn.cursor()
            cur.execute(f"DELETE FROM ilac_saatleri WHERE id = {p}", (saat_id,))
            return cur.rowcount > 0

    def otomatik_tetikleme_isle(self, saat_id: int, bugun_tarih: str) -> bool:
        """
        Aynı gün içinde bir ilaç saatinin yalnızca 1 kez alarmı tetiklemesini sağlar.
        Daha önce bugün tetiklenmediyse True döner ve alarm_durumu'nu 'ON' yapar.
        """
        p = self._param
        with self._baglanti_ac() as conn:
            cur = conn.cursor()
            cur.execute(
                f"""
                UPDATE ilac_saatleri
                SET son_tetiklenme_tarihi = {p}
                WHERE id = {p}
                  AND aktif = 1
                  AND (son_tetiklenme_tarihi IS NULL OR son_tetiklenme_tarihi != {p})
                """,
                (bugun_tarih, saat_id, bugun_tarih),
            )
            if cur.rowcount == 1:
                cur.execute(
                    f"UPDATE sistem_durumu SET alarm_durumu = 'ON', "
                    f"son_degisim = {p}, tetikleme_kaynagi = 'otomatik' WHERE id = 1",
                    (istanbul_simdi_iso(),),
                )
                return True
            return False
